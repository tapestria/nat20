# Grid

Combat resolves on a 2-D grid. `start_combat` requires a **`GridScene`**: its
square cells use Chebyshev (8-direction) distance, and one cell equals
`cell_size_ft` (default 5). (0.7.0 removed the abstract zone graph; the
[v0.6 → v0.7 migration guide](../migration/v0.6-to-v0.7.md) shows how to port a
zone layout.)

## Positioning

Combatant positions reuse the `zone_id` string already on
`PartyMemberSpec` and `EncounterMemberSpec`. On a grid, that string is a cell
encoded as `"col,row"`. Two helpers handle the encoding:

- `cell_id(col, row)` — build the `"col,row"` string for a cell.
- `parse_cell(zone_id)` — decode it back into coordinates.

A `GridScene` declares `width`, `height`, an optional `cell_size_ft`, and a
list of `blocked_cells`: impassable squares movement may not enter. Some
more fields are additive (each defaults empty, preserving prior behavior):

- `wall_segments` — a list of `WallSegment(x1, y1, x2, y2)` grid-corner
  endpoints (mirroring Foundry's `Wall.c` convention) that block line of
  sight between two cells.
- `cover_cells` — a `{cell_id: "half" | "three_quarters" | "total"}` map of
  obstruction cells granting cover (SRD 5.2 §Cover): half/three-quarters add
  +2/+5 to a target's AC and Dexterity saves; total makes it untargetable.
- `difficult_terrain_cells` — a list of cell ids that cost double to enter
  (SRD 5.2 §Difficult Terrain).
- `elevation_ft` / `stairs`: ground at different heights, see [Heights](#heights) below.
- `lighting` / `default_lighting` / `obscurement_cells` — the vision model, see
  [Vision and light](#vision-and-light) below.

## Movement

To move, submit a `PlayerIntent` with `intent_type="move"` and a
`target_zone_id` (built with `cell_id`).

### Pathing

The destination may be **any** cell, not just an adjacent one. The engine routes
with `GridTopology.shortest_path` and prices the *whole* route up front — each
leg's `edge_distance`, with a `difficult_terrain_cells` cell costing double — so
a route the budget cannot pay for is rejected atomically without moving. A route
it can pay for is walked, decrementing the budget cell by cell, and produces
one `ActorMoved` carrying the total distance — two or more when a step on the
way provokes an opportunity attack, which then lands between them.

A step is legal when it stays on the map, does not enter a `blocked_cells`
square, does not cross a `wall_segments` entry or a ledge
([Heights](#heights)), and, for a diagonal, does not cut an obstruction's corner. When the direct step to an adjacent destination is
illegal, the move takes the cheapest legal route around, priced and walked like
any other route. Occupancy follows SRD 5.2 §Moving Around Other
Creatures: **allies are passable, enemies are not**, unless the enemy is Incapacitated:
its space is then Difficult Terrain. A move may not *end* on a cell another creature
occupies, ally or enemy.

The monster AI's closing walk follows the same occupancy rules. It looks for a
free cell from which its attack reaches the target with line of sight, in this
order:

1. the first such cell on the cheapest route toward the target (enemy
   spaces skirted), when no creature stands on it;
2. otherwise the cheapest free cell in range, counting difficult terrain,
   ties going to the lowest column, then row.

It tries both within the movement it has left first, so a monster that can
reach range by walking walks and attacks. Only when neither fits does it take
the Dash (when its Action is unspent and its Speed is above 0), priced to that
cell rather than to the target's own; a Dash takes its Action, so it attacks on
a later turn. When no free cell in range is within reach even with a Dash, it
walks the route as far as its movement goes and stops on the last free cell;
with no route to the target at all, it goes for the cheapest cell in range, however far,
as it always does on ground of different heights. Whether it goes for that target or for
another is [its choice](monsters.md#how-the-ai-chooses). One too slow to get to the first free
cell of its route, as over a body or through a bog, Dashes there or goes round the bodies.
An opportunity attack
that stops it part-way can leave it on an ally's cell it was passing through; it then
fights whoever it reaches from there.

A step that takes the mover out of an enemy's reach draws that enemy's
opportunity attack first, whoever drives the mover: a `move` intent, the
monster AI's closing walk, or its flee. Reach is measured in Chebyshev cells, so
moving around inside it never provokes. A mover the attack drops to 0 HP, or to
Speed 0, stops on the cell it was leaving; a mover the attack pushes stops
where the push leaves it, keeping its unspent movement. Forced movement
provokes nothing.

A rejected move emits `MoveFailed` with one of:

| Reason | Meaning |
|---|---|
| `speed_zero` | the mover's Speed is 0 (Grappled, Restrained, Paralyzed, Petrified, Unconscious, or Exhaustion) — checked first |
| `not_adjacent` | no destination given, an untracked position, or the destination is the mover's own cell (the legacy reason name is kept for hosts) |
| `occupied` | the destination holds another creature — ally or enemy |
| `blocked_path` | the destination is adjacent, the direct step crosses a wall or a ledge or cuts a blocked corner, and no route goes around |
| `unreachable` | no legal route at all (an enemy's cell is impassable while it can act; allies and the Incapacitated may be passed) |
| `insufficient_movement` | a legal route exists but costs more than the remaining budget — atomic, nothing moves |
| `frightened` | every route the mover can pay for takes it closer to the source of its fear, by at least one step (SRD 5.2: "You can't willingly move closer to the source of fear"); [`condition_sources_by_entity`](combat.md#who-imposed-a-condition) names the source |

The route is the cheapest one: a mover goes round difficult terrain when that
costs less. Between routes of one price it takes the fewest squares. A Frightened mover takes
the cheapest route without a step closer to the source of its fear. No route tries to
avoid opportunity attacks. Distance for range and reach checks is measured in Chebyshev cells
scaled to feet.

### Forced movement

Movement a creature does not choose — Thunderwave's push today — goes through
`push_combatant(live, target_id, origin_cell, distance_ft)` and emits
`CombatantMoved(..., forced=True)` rather than `ActorMoved`, so a renderer can
distinguish "is pushed 10 feet" from "moves". Forced movement provokes no
opportunity attack and spends none of the target's budget.

### Teleporting

Misty Step, Dimension Door and a Goliath's Cloud's Jaunt take the actor to the cell
`target_zone_id` names, and so does an item that casts one of them (Cape of the
Mountebank). The cell must be free, within range and, for all but Dimension Door,
in sight; anything else is refused before the slot, the use or the action is spent:
`target_invalid` for a cell off the map, blocked or occupied, `out_of_range` for one
too far away or out of sight. `CombatantMoved` with `forced=False` reports the
teleport. It costs no movement and provokes no Opportunity Attack, and it ends a
grapple it takes the creature out of.

Dimension Door also takes along one ally within 5 feet whom `target_id` names; it
arrives next to the actor. A cast that names no cell spends its slot and moves
nobody. `activities/teleport.py` lists what teleports; everything else that does by
its text is for the host to play out (`BACKLOG.md`).

## Heights

`elevation_ft` says how high the ground of a cell lies, in feet: a multiple of
`cell_size_ft`, below 0 for a pit, and 0 for every cell you leave out. `stairs` lists the
pairs of cells between which one walks up or down. The two cells of a pair are side by
side and one `cell_size_ft` apart in height, so a way up 10 feet is two pairs in a row:

```python
from dnd5e_engine import GridScene

scene = GridScene(
    width=8,
    height=4,
    # A walk 10 ft up along columns 4 and 5, and a step at 5 ft in front of it.
    elevation_ft={"3,2": 5} | {f"{column},{row}": 10 for column in (4, 5) for row in range(4)},
    stairs=[("2,2", "3,2"), ("3,2", "4,2")],
)
```

For stairs two squares wide, name the pairs of both rows. A scene whose heights don't fit
this is refused when it is built.

- **Steps.** The edge between two heights is a ledge: nobody walks over it except by a
  pair in `stairs`, nor diagonally past its corner. A stair costs what level ground does.
- **Distance.** The height counts as a third direction: a creature 10 feet up next to you
  is 10 feet away, out of a longsword's reach and within a glaive's.
- **Sight.** A ledge doesn't stop sight, but higher ground hides what lies behind it: an
  archer on the edge of a wall and a wolf at its foot see each other, a creature two squares
  back from the edge and the wolf don't.
- **Cover.** A creature between two others covers half of the farther one only when it
  stands high enough: its head is above the line between the middles of the two. A wolf in
  a ditch covers nobody from an archer on the wall.
- **Pushes** stop at an edge. The creature doesn't fall.
- **Monsters** take the stairs, or go to where they can reach their target from below. One
  that no way leads to is passed over for the next enemy, as on level ground, unless you
  name it with `advance_monster_turn(target_id=...)`. With nobody else to fight, the
  monster waits.
- **Areas.** A Sphere reaches as far up and down as to the side. A Cone, a Cube and a Line
  have the same outline at every height and take in no ground farther up or down than
  their size. A Cylinder takes in ground at every height.

The SRD gives no bonus for standing higher, and neither does the engine. It says nothing of
height on a grid, of looking over an edge or of stairs either: those are the engine's
reading. Not modelled are climbing, jumping, falling, altitude for creatures that fly,
cover from an edge, and the height of walls, blocked cells and `cover_cells`, which reach
up without end. Every creature stands on one cell, a Large one too, so it has the height of
that cell. `GridTopology.elevation_ft(cell)` reads a height back.

## Line of sight, cover, and AoE templates

`GridTopology.has_line_of_sight` blocks sight when the straight line between two
cells' centers crosses a `wall_segments` entry **or passes through a
`blocked_cells` square**, and behind higher ground; a blocked ranged attack/cast is rejected the same way
an out-of-range one is. It is the same from both ends: a line that only grazes a
blocked cell on the way there, and none on the way back, is open.

`cover_between` folds three obstruction sources into one tier (SRD 5.2 §Cover):
`cover_cells`, `blocked_cells` (Total Cover), and **any other live creature
standing on the line** (Half Cover). Half / three-quarters add +2 / +5 to the
target's AC and Dexterity saves; total makes it untargetable. A save activity
carrying `ignore_cover` (Sacred Flame) skips the save-side bonus.

`GridTopology.cells_in_template(origin, shape, size_ft, *, direction=None)`
returns the cell set for a `"sphere"`, `"cone"`, `"line"`, `"cube"` or
`"cylinder"` area of effect. A `"cone"` and a `"line"` require a `direction`
vector; a `"cube"` extends that way too, or, without one, stands around `origin`.

### Areas of effect

Every cast, item use and feature use whose save, damage or heal activity
carries a measured template resolves as an area: a Fireball or a Sleep, a
Dragonborn's Breath Weapon, the Pipes of Haunting. (An attack roll is never an
area: it targets one creature.) Nor is a `use_item` that resolves several of
an item's activities at once because no `activity_id` names one and none is
charged. The engine places the template at its SRD 5.2 point of origin, expands
it, and keeps the cells with line of effect from that origin ("To block a line,
an obstruction must provide Total Cover").

**An area that appears within a range** (Fireball: "a point you choose within
range"; Web: "at a point within range") has its point of origin in the cell
`target_zone_id` names, else in the cell of the creature `target_id` names. The
point must be within the range and have a clear path from the actor
(`out_of_range`), and lie on the map and not in a blocked cell. With a cell, the
creatures in the area need no clear path from the actor. A Sphere or Cylinder with
neither starts at the actor. A Cube stands around its point, which is in the area.

**An area that starts at the actor** has the actor's own cell as its origin, which
is not in the area. An Emanation needs no aim. Aim a Cone, a Line or a Cube with
`PlayerIntent.direction`, one of eight; omit it, and the engine takes the direction
that covers the cell `target_zone_id` names, else the creature `target_id` names. If
none does, because it is too far away or between a Line's eight directions, it takes
the nearest one: `preview_area` tells you. A Cube within range extends from the
actor too when an intent gives a `direction` and no cell.

An area that needs an aim and has none is refused before anything is spent, with
`target_invalid`.

Who in the area is affected follows the activity's `target.affects`:

| The activity says | It affects |
|---|---|
| nothing more ("each creature in a 20-foot-radius Sphere") | every living creature in the area, the actor and its allies included (a Fireball still catches its caster) |
| "each enemy" / "each ally" (`affects.type`) | only that side, relative to the actor |
| "of your choice" (`affects.choice`) | the actor's enemies when the area harms (a save or damage), the actor and its allies when it heals — unless `PlayerIntent.excluded_target_ids` says otherwise |
| "up to N creatures" (a whole-number `affects.count`) | the creatures `target_ids` names (a lone `target_id` when N is 1), else the first N the default keeps, in initiative order |

`excluded_target_ids` lists the creatures an area of your choice spares, and
replaces the default: `("char:ally",)` spares that ally and nobody else, and
`()` spares nobody, so a caster standing in its own Sleep opts itself in. An
Evoker's Sculpt Spells uses it too: on the area of an Evocation spell it names
the creatures the spell leaves out, up to 1 plus the spell's level, never the
caster. Sent with any other intent — a Wizard 3's Fireball, a sword swing — or
naming a creature not in the combat, it refuses the intent with
`target_invalid` before anything is spent.

Each placed area emits `AreaTargeted` before anything in it rolls: the actor,
the source slug, the shape (`sphere`, `cylinder`, `emanation`, `cube`, `cone`
or `line`), its size, its origin cell and aim, the creatures it affects
(`affected_ids`) and the creatures standing in it that it spares
(`excluded_ids`), both in initiative order.

A template the engine can't place on the grid (the five `wall` spells: Blade
Barrier, Tsunami, Wall of Fire, Wall of Thorns and Wind Wall; and Confusion,
whose size is a formula) affects its named target only, and so does a counted
area whose creatures the intent names; neither emits `AreaTargeted`.
`BACKLOG.md` tracks both.

### Showing an area before it is placed

`preview_area(handle, actor_id, intent)` answers, for an intent nobody has
submitted yet, where its area would lie and whom it would affect:

```python
preview = preview_area(
    handle,
    "char:wizard",
    PlayerIntent(intent_type="cast_spell", spell_id="fireball", target_id="mon:goblin"),
)
if preview is not None:
    preview.cells  # the cells covered, walls and Total Cover taken into account
    preview.affected_ids  # who would be hit, allies and the caster included
    preview.spared_ids  # who stands in it and is spared
```

It runs the selection the submission runs, so the `AreaTargeted` that follows
reports the same origin, aim and creatures. It emits no events, draws no dice
and changes nothing. It returns `None` when the intent places no area: it
resolves against named targets, its aim would be refused (out of range, an
unaimed Cone), or the engine does not resolve it at all. It does not check that
the actor can pay for the intent or that it is the actor's turn.

### A monster's areas

The monster AI places its own areas — a breath, a stat-block spell, a
legendary action — under the same rules for whom they affect, with no
exclusions. It aims from the cell it stands in when its turn's action is
chosen (an area its Multiattack uses, from the cell the Multiattack's walk
ends on, skipped and unspent if it then affects no enemy) and takes the
placement that affects the most enemies minus allies,
never itself.

An ally on the characters' side (`EncounterMemberSpec.side="party"`) never places an area
that harms where it affects a character, one at 0 Hit Points included. It aims the area at
other foes, or does something else that turn. That is the AI's judgment, not a rule: an
area that spares its allies by its own words needs none of this, and other creatures on
its side, summons too, count as allies in the sum above. A player who commands the ally with
`submit_player_intent` aims as they like.

The placements it tries are an Emanation from its cell; a Cone, Cube or Line in each of the
eight directions (north first, then clockwise); a Sphere, Cylinder or Cube within
range centred on each foe it can see within the action's or spell's range. The area then
affects every creature it catches there, a creature at 0 Hit Points included —
only a choice or counted area spares the monster's own charmer — though the AI
scores the placement itself only against enemies above 0 Hit Points. A tie
goes to the placement that affects fewer allies, then to the one whose foes
sit nearest its centre line, then to the earlier candidate, so the aim is
deterministic and draws no dice. An area that would affect no enemy is not an
option that turn: the monster takes its next action, spell or legendary
action. An action whose template counts "one creature" (the Aboleth's Dominate
Mind) and a template the grid can't place keep the AI's single target. Each
placed area emits `AreaTargeted`, whose `source_id` is the action's slug
(`"fire-breath"`) or the spell's (`"fireball"`).

## Vision and light

Three optional `GridScene` fields model SRD 5.2 §Vision and Light:

- `lighting` — `{cell_id: "bright" | "dim" | "dark"}`.
- `default_lighting` — the level for unlisted cells (default `"bright"`).
- `obscurement_cells` — `{cell_id: "light" | "heavy"}` for fog, foliage and the
  like.

`GridTopology.can_see(a, b, senses)` answers whether a viewer at `a` perceives a
creature at `b`. It requires line of sight, then checks the target's cell:
Darkness and Heavy Obscurement make it unseen unless the viewer's senses reach —
darkvision covers a dark cell, blindsight and truesight see regardless of light.
A character's senses come from `PartyMemberSpec.senses` (`build_party_member`
fills them), a templated monster's from its stat block unless
`EncounterMemberSpec.senses` overrides them.
**Tremorsense is not sight**: the SRD defines it as sensing *location* through
vibration, which does not satisfy "a target you can see".

The result feeds attack rolls **both ways** (SRD §Unseen Attackers and Targets):
attacking a target you cannot see is Disadvantage, and attacking from a position
the target cannot see is Advantage, tagged with the `unseen` `AdvantageSource`.
The model is entirely opt-in — a scene with no lighting data resolves exactly as
a scene did before the fields existed. No light sources, and darkness does not
apply the Blinded condition.

A composite predicate (`orchestrator.py::_combatant_can_see`) layers Blinded
(viewer) and Invisible (target) on top of `can_see`: only Blindsight in range
sees through Blinded, and Blindsight or Truesight in range, with line of
sight, sees an Invisible target — never darkvision. Every SRD
5.2 rule phrased as "if you can see" other than the raw attack-roll `unseen`
row reads this composite: the Dodge action's attack-disadvantage half, Ranged
Attacks in Close Combat, the Opportunity Attack trigger in both directions,
Hide's "out of any enemy's line of sight" gate, and Frightened's line-of-sight
gate on its attack rolls and ability checks (its "can't willingly move closer to
the source of fear" rule has no sight clause and holds either way). See
[`docs/dev/spatial-geometry.md`](../dev/spatial-geometry.md#composite-predicate)
for the exact step order.
