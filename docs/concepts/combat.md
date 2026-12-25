# Combat model

Combat in Doomring, the 5e rules engine for Python, is a stateful, turn-based loop driven through an opaque
**`CombatHandle`**. You open a combat, submit intents turn by turn, and close
it — the engine owns all runtime state in memory behind the handle.

## The loop

`start_combat(...)` takes a `session_id`, a `party` (list of
`PartyMemberSpec`), an `encounter` (list of `EncounterMemberSpec`), an
`rng_seed`, and the `grid_scene` (a [`GridScene`](grid.md)) to fight on. It rolls
initiative, materializes runtime state, and returns a `StartCombatResult`
wrapping the `CombatHandle` plus the opening `CombatEvent` stream.

On a PC's turn, call `submit_player_intent(handle, actor_id, intent)` with a
`PlayerIntent`. The `intent_type` (an `IntentType` literal — `"attack"`,
`"cast_spell"`, `"move"`, `"dash"`, `"dodge"`, `"disengage"`, `"hide"`,
`"help"`, `"use_item"`, `"use_feature"`, `"pass"`, and more) selects which
optional fields the resolver consumes (`weapon_id`, `spell_id`,
`target_id`, `target_zone_id`, …). Monster turns advance via
`advance_monster_turn(handle)`, which runs the [built-in monster
AI](monsters.md); `advance_monster_turn(handle, target_id=...)` names the
creature it attacks instead ([Monsters](monsters.md#how-the-ai-chooses)).

A `"move"` intent names a destination cell, and the engine walks the
cheapest legal route there in one intent ([Grid](grid.md#pathing)). Off-turn reactions
are described in [Reactions](reactions.md): opportunity attacks happen by themselves,
and Shield and Counterspell are chosen by the host or pre-armed.

### Bonus attacks still open

A creature can have an attack left outside its Attack action: the Light
property's extra attack, a Monk's Bonus Unarmed Strike, or strikes a Flurry of
Blows still owes. `open_bonus_attacks(handle, actor_id)` lists the ones the
engine would accept now, so a host can offer them as buttons, or keep a turn
open while one is left:

```python
held = {"shortsword", "scimitar"}  # the engine does not know what a creature holds
for attack in open_bonus_attacks(handle, "char:hero"):
    attack.kind  # "light_offhand", "martial_arts_bonus" or "flurry"
    attack.paid_by  # "bonus_action", "attack_action" (Nick) or "already_paid" (Flurry)
    attack.count  # the strikes a Flurry still owes, else 1
    usable = [w for w in attack.weapon_ids if w in held or w == "unarmed-strike"]
```

To make one, submit an `attack` with one of its `weapon_ids` and
`use_bonus_action=True`. The query runs the submission's own checks, all but
those on the target (reach, line of sight, a charmer). It returns nothing when
it is not the creature's turn. After a Light swing, the weapon just swung is not
listed: a second weapon of the same slug does not make the extra attack.

### Summoned creatures

The initiative order can grow and shrink mid-combat. SRD 5.2 Summon Dragon
seats a Draconic Spirit that "shares your Initiative count, but it takes its
turn immediately after yours": the engine inserts it in the slot after its
caster and emits `CombatantJoined`, which carries everything a host needs to
seat the creature itself — its id, name, stat block, caster, spell, count, the
creature it acts after, its cell, Hit Point maximum and Armor Class. "The
creature disappears when it drops to 0 Hit Points or when the spell ends": the
engine removes it and emits `CombatantLeft` with the reason (`"zero_hp"`,
`"concentration_drop"` or `"spell_ended"`). If it was the current actor, the
next creature's turn starts once the intent or legendary action that removed
it has resolved; if it left during its own intent, its own turn first ends as
any turn does, with `TurnEnded`.

A summon's id starts with `summon:` and its `entity_type` is `"Monster"`, so a
host loop that calls `advance_monster_turn` whenever the engine's pointer names
a non-PC needs no summon tracking: on the summon's turn the engine plays the
SRD default, the Dodge action. To command it instead, submit its intents
through `submit_player_intent(handle, <summon id>, intent)` — each Rend is one
`attack` naming `stat_block_action_id="rend"`; an attack off its stat block,
or a spell, is refused. `LiveCombatView.summons` maps each summon's id to its
owner, spell, stat block and slot level. A summon is its caster's ally, but it
never enters `party_ids` or `encounter_ids`, and the `CombatOutcome` holds no
Hit Points, XP or death of its own. A `DeathRecord.killer_id` can still name
it, as the creature that dealt the blow: `CombatantJoined.origin_caster_id`
names its caster.

### Sides

Every creature fights on one of two sides: the party's or the encounter's.
The characters (`party`) are always on the party's side. An
`EncounterMemberSpec` is a hostile by default; `side="party"` seats it with the
characters instead, as an ally statted from a monster template (an escort, a
hired sword, a rescued prisoner). SRD 5.2 Summon Dragon states the relation
the engine already models for a summon: "The creature is an ally to you and
your allies."

A party-side ally joins `party_ids`, not `encounter_ids`, and every rule that
reads allegiance follows: Help, Pack Tactics, Sneak Attack's adjacent ally,
opportunity attacks and the monster AI's area aim. Foes target it like a
character, and on its own turn `advance_monster_turn` runs the AI for it
against the encounter side. To decide its turn yourself, command it through
`submit_player_intent(handle, <ally id>, intent)` as you would a summon
(`pass`, `move`, an `attack` naming `stat_block_action_id`).

An ally is still not a character. At 0 Hit Points it dies as a monster does
(`Death(reason="damage")`, no death saves), and its `DeathRecord.target_kind`
is `"npc"` or `"monster"`. It takes no share of the XP, which is divided among
the surviving characters only. `residual_hp` reports its Hit Points with the
party's, for you to persist.

`start_combat` raises `ValueError` unless at least one encounter member
fights on the encounter side. The end reason reads the sides: `victory` once
every encounter-side creature is out of the fight, `defeat_tpk` once every
party-side creature is. A standing ally keeps the party in the fight, so a
combat closed after every character has died while an ally still stands
reads `forced` (or `flee` when every foe still in the fight has fled), not
`defeat_tpk`. Legendary actions and Legendary Resistance stay with the
encounter side.

## Knocking a creature out

SRD 5.2 Knocking Out a Creature: "When you would reduce a creature to 0 Hit
Points with a melee attack, you can instead reduce the creature to 1 Hit
Point. The creature then has the Unconscious condition". A character makes
that choice with `PlayerIntent(intent_type="attack", knock_out=True, ...)`:
every melee hit the intent lands pulls the blow. The choice applies to the
attack's own damage (its weapon damage and riders, Sneak Attack, a Cleave
follow-up, Graze on a miss); a rider resolved by a saving throw after the hit
is not part of it and can still kill.

The intent is refused with `IntentRejectedError("knock_out_not_melee")`,
before anything is spent, unless every attack it resolves is a melee attack:
a ranged weapon, a Thrown weapon at a target beyond its reach, a multiattack
with a ranged part, or an `attack` naming a `spell_id` (a Spiritual Weapon's
repeat) is refused. A summon's or an ally's commanded stat-block melee attack
can pull its blow. `knock_out` on any other intent
type is ignored, so a melee spell attack from `cast_spell` still kills.

A blow that would drop the creature to 0 Hit Points leaves it at 1 and emits
`DamageApplied(knock_out=True)`, then `KnockedOut(target_id, attacker_id)`,
then `ConditionApplied("unconscious")`, so every Unconscious rule applies at
once: Incapacitated, Prone, Speed 0, Advantage on attacks against it, and a
Critical Hit for a hit from within 5 feet. It is not dying: no `Unconscious`
marker, no death saves. A summon is never knocked out (it leaves at 0 Hit
Points as always). A creature immune to Unconscious is left at 1 Hit Point,
conscious and still fighting, with no `KnockedOut`.

A knocked-out creature is listed in `LiveCombatView.knocked_out_ids` and is out
of the fight: no monster targets it, a host may not name it as a
`target_id`, and the end reason counts it with the dead on its side, so a
fight whose every foe is dead or knocked out ends in `victory`. It "remains
Unconscious until it regains any Hit Points": any healing wakes it
(`ConditionRemoved("unconscious")`, and it stays Prone), and so does a
monster's Regeneration. Damage that drops it to 0 Hit Points ends the knock-out
the ordinary way: a monster dies, a character starts dying. An effect that
also holds it Unconscious ending does not wake it.

At `end_combat`, `CombatOutcome.knock_outs` lists the creatures still knocked
out, in the order they went down, each a `KnockOutRecord` naming the
attacker. A foe still knocked out is worth its XP, as a dead one is (SRD 5.2
Experience Points: "XP is awarded for defeating the monster in combat or
otherwise neutralizing it"). What happens to it afterwards, and the Short
Rest the rule starts, is the host's to decide.

## Conditions a host adjudicates

The engine applies every condition rule that touches a roll it makes. Two SRD
5.2 rules touch only checks it never rolls, so they are a host's to apply:

- **Blinded and Deafened:** "You can't see and automatically fail any ability
  check that requires sight" (Deafened: hearing). No check the engine rolls
  needs a sense — Hide is Stealth, escaping a grapple is Athletics or
  Acrobatics. When a check of your own does (a Wisdom (Perception) check to
  spot something), read the creature's conditions from
  `get_live(handle).active_conditions` and fail the check without rolling it.
- **Charmed:** "The charmer has Advantage on any ability check to interact with
  you socially." When the charmer makes a social check against the creature it
  charmed, pass `CheckSpec(advantage=True)` to `resolve_check`.
  `get_live(handle).condition_sources_by_entity` names the charmer (below).

## Deciding what the engine doesn't resolve

`adjudicate(handle, Adjudication(...))` changes a creature by the host's word: `damage`,
`healing`, `condition` or `end_condition`, with a reason. Keep it for a rule the engine doesn't
resolve or an event no rule covers. It takes no turn and may come at any point between two calls.

The log always shows it. `Adjudicated` carries the reason and comes first; the usual events follow,
and a `DamageApplied` has `source_id="adjudication"`. The consequences are the engine's:
Resistances, Temporary Hit Points, a Concentration save, death. A dead or absent creature, a
condition the creature is immune to, and one that an effect still imposes are refused with
`IntentRejectedError("target_invalid")`.

## Who imposed a condition

`LiveCombatView.condition_sources_by_entity` maps an entity id to its conditions
and each condition to the creature that imposed it, the source the engine's own
rules read:

```python
view = get_live(handle)
view.condition_sources_by_entity
# {"mon:goblin": {"frightened": "char:wizard"}}
```

A condition with no known creature behind it (a Shove's Prone, the Unconscious
of a dying character, an effect whose `origin` names no creature) is absent.
`ActiveCondition.source_entity_id` is not the place to look: for a condition
imposed during the combat it holds a marker such as `implied:effect`.

Use it to preview movement. SRD 5.2 Frightened: "You can't willingly move closer
to the source of fear." The engine takes no step that shortens the distance to
the source, and refuses the move (`MoveFailed(reason="frightened")`) when no other
route can be paid for. That holds whether or not the mover sees the source, while
the source has an `initiative` row with `is_alive` true and a cell in `actor_zone`. The source is still named once it has died
(`dead_ids`) or left the combat (no `initiative` row), and neither blocks an
approach, so check that row before excluding a square.

When several creatures impose the same condition, one is named: the one the
engine enforces.

## Determinism and events

Every die roll flows through the seeded RNG you pass to `start_combat`, so a
given seed and intent sequence always reproduce the same combat. Each call
emits a stream of typed `CombatEvent`s (attacks, damage, deaths, turn and
round boundaries) that a host renders or narrates. The end of an effect names
itself: see [Narrating an effect's life](effects.md#narrating-an-effects-life).

### What a submitted intent emits

`IntentSubmitted` means "accepted". For `submit_player_intent`:

- **An accepted intent**, of any `intent_type`, emits exactly one
  `IntentSubmitted` for its actor, before any other event of the call. What the
  intent did follows it: `DashTaken` after a `"dash"`, `ActorMoved` after a
  `"move"`, `ConditionRemoved` after a `"stand_up"`, rolls and damage after an
  attack. Some intents have nothing to add (`"disengage"`, `"dodge"`).
- **A refused intent** emits no `IntentSubmitted` and spends nothing. It either
  raises `IntentRejectedError` and emits nothing, or emits one `CastFailed`,
  `AttackFailed` or `MoveFailed` as its only event. `CastFailed` names what was
  refused: `spell_id`, `item_id` (a `"use_item"`) or `feature_id` (a
  `"use_feature"`). A cast or an item use that names a spell, an item or an
  item's activity the loaded dataset does not hold, or names none, is refused
  `CastFailed(reason="unknown_content")`. One with no slot to pay for it, a slot
  level below the spell's own, a Ritual, or more targets than the spell affects
  is refused `no_slot`, `ritual_in_combat` or `target_invalid`. An `"attack"`
  with nothing to roll is refused `AttackFailed(reason="no_attack")`: it names no
  weapon, an unknown one, or a magic weapon the data states no damage for (an
  Unarmed Strike is `weapon_id="unarmed-strike"`, and a creature with a stat
  block names a `stat_block_action_id`).
  A dead creature (`dead_ids`) keeps its slot in the initiative order: on its
  turn every intent but `"pass"` raises `IntentRejectedError("actor_dead")`.
- **Accepted is not successful.** A cast that is countered emits `CastFailed`
  *after* its `IntentSubmitted`, with its casting time spent: the Action, the
  Bonus Action or the Reaction, and neither the others nor a spell slot. After a
  Bonus Action or a Reaction the caster keeps its turn; after an Action the turn
  ends. Both are as when the spell works.

A hit emits one `DamageApplied` per damage type, all but the last with
`hit_continues`, and is followed at once by what it causes, a `Death` included,
before the next creature's damage. A Magic Missile is the exception, because its darts "all
strike simultaneously": every dart's `DamageApplied` comes first, then the
deaths and drops to 0 Hit Points, in the order the creatures were first hit.

`IntentSubmitted.intent_type` is the submitted type, with one exception: a
`"use_feature"` of Cunning Action runs, and reports, the action it takes
(`"dash"`, `"disengage"` or `"hide"`), with no `feature_id`.

Match `actor_id` as well as the type: an opportunity attack emits an
`IntentSubmitted` of its own for the reactor, with `intent_type="reaction"`,
after the one of the move that provoked it.

`advance_monster_turn` differs, because the engine makes the choice. It emits
one `IntentSubmitted` for the creature, naming what its turn came to
(`"attack"`, `"cast_spell"`, `"dash"`, `"dodge"` or `"pass"`), after any
`DashTaken` and `ActorMoved` of its walk and before its attack or cast. A Prone
creature first rights itself when it can (`ConditionRemoved`). A
legendary action emits `LegendaryActionUsed` instead.

### When a creature's own act is refused

The engine also refuses what nobody submitted: an act it picked for a creature
whose formulas it can't evaluate (a roll-data token it doesn't read, a save that
names no ability, a malformed bonus on an active effect). It never raises for
one. It emits a `CastFailed` whose `action_slug` names the act:

| Field | Value |
|---|---|
| `actor_id` | the creature whose act it was |
| `action_slug` | the stat-block action's slug, or the weapon's for a character's opportunity attack (`"synth:legacy-swing"` for the attack built from `damage_dice`) |
| `spell_id` | the spell, when the action casts one; else `""` |
| `reason` | `"unsupported_activity"`, or `"no_spellcasting"` for a spell that needs a spellcasting ability the creature lacks |

`action_slug` is `None` on every refusal of a submitted intent, so it tells the
two apart. Nothing is spent on the act and no die is drawn, and the rest goes on:

- **A monster's turn**: the monster takes its next choice, without the refused
  spell, action or part of its Multiattack, and passes when none is left. Its
  Recharge, its N/Day use and its Action are kept, so it may ask again, and be
  refused again, next turn. The refusals come before its walk and its
  `IntentSubmitted`.
- **A legendary action**: the next entry is tried before a use is spent. With
  none left, `advance_monster_turn(legendary=True)` raises
  `IntentRejectedError("no_legendary_action")` as it does whenever nothing
  qualifies; the refusals are in the event stream.
- **An opportunity attack**: the creature keeps its Reaction and emits no
  `IntentSubmitted`, and the walk that provoked it goes on.

## Closing out

Between combats, `resolve_short_rest` / `resolve_long_rest` restore hit points,
hit dice, spell slots and feature uses; `resolve_check` resolves a one-off
ability, skill or saving throw with no handle at all.

`end_combat(handle)` returns an `EndCombatResult` carrying a `CombatOutcome`
— its `ended_reason` (victory, defeat, flee, forced), `residual_hp`,
`deaths`, `knock_outs`, `xp_awarded` and `loot_drops` — plus the final tuple of `ActiveEffect`s, which
the engine discards (effects are combat-scoped). The ended combat stays
readable — a repeat `end_combat`, `get_live`, a last `drain_pending_events`
— until 64 later combats have ended; its handle then raises
`UnknownHandleError`. `release_combat(handle)` lets go of a combat at once, live
or ended, for a host that needs no outcome or has read it: nothing is closed, no
event is emitted, and nothing of it stays in memory.

A host that keeps no combat open between two calls can hold it as bytes:
`freeze_combat(handle)` between two acts, and `thaw_combat(frozen)` for a new
combat that goes on with the same dice. The bytes belong in the memory of the
process that made them. They are no save format, and bytes from anywhere else
could run code. To save a combat, store its specs, its seed and its intents, and
play them again.

Each `DeathRecord.killer_id` names the creature that dealt the killing damage,
whoever's turn it was: an opportunity attack's reactor, a legendary action's
monster, a summon, a spell construct's caster. A death by death saves names the
creature whose damage at 0 Hit Points added the final failure, and nobody when
the failing save was rolled on the dying creature's own turn; a creature that
killed itself names nobody. `get_live(handle).deaths` holds the same records
while the fight runs.

Not every SRD rule is resolved. The [capability matrix](../capabilities.md) is
the per-mechanic inventory of what is and is not enforced.
