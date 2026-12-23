# Monsters

Monsters take their turns through `advance_monster_turn(handle)`. The engine
picks the action, resolves it, and emits events. A host can name the creature a
monster attacks (`target_id`, below), or command a creature's turn itself through
`submit_player_intent`, as it does a summon or a
[party-side ally](combat.md#sides).

## Getting a real monster

Pass `monster_template_slug` on an `EncounterMemberSpec` and the engine resolves
that creature from the bundled SRD corpus, giving it its actual actions,
resistances, saves, senses and condition immunities:

```python
EncounterMemberSpec(
    entity_id="mon:goblin",
    entity_type="Monster",
    name="Goblin Warrior",
    monster_template_slug="goblin-warrior",   # <- the SRD creature
    initiative=1,
    hp_current=7,
    hp_max=7,
    zone_id=cell_id(2, 0),
)
```

Omit it and you get a generic combatant driven by the inline `attack_bonus` /
`damage_dice` fields — fine for a training dummy, but it has no real repertoire.

The template supplies the creature's actions, ability scores (Dexterity too,
while the spec leaves it at 10), proficiencies, traits and spellcasting
ability. It also supplies the creature's senses — Blindsight, Darkvision,
Tremorsense, Truesight — unless the spec's `senses` is set
(`senses={}` gives it none, and any value gives an un-templated
creature its own), and its condition immunities while the spec's
`condition_immunities` is empty (a Skeleton can't be Poisoned). So a Goblin
Warrior sees a character standing in Darkness, and a Bat sees an Invisible one
within its Blindsight. Its Armor Class, Hit Points and speed
stay the spec's: copy them from the stat block (`Monster.ac`, `Monster.hp`).

A template monster's actions roll at the numbers its stat block prints, derived
from its ability scores and Proficiency Bonus: a Tough's Mace is +4 for 1d6 + 2,
its Heavy Crossbow +3 for 1d10 + 1, and an Adult Red Dragon's Fire Breath is
DC 21. Leave `attack_bonus` unset to get this. A number there is the to-hit of
every attack the creature makes, used exactly as given (`0` included); the damage
modifier and the save DCs still come from the stat block. The Draconic Spirit is
the exception: its numbers are its summoner's, so one seated as a foe with no
summoner rolls at the spec's `attack_bonus`.

A transformed creature — a druid in a Wild Shape form, or a creature under
*Polymorph* — rolls at its form's numbers, so a Wolf form bites at +4 for
1d6 + 2 (C21). A
host can command one attack from a creature's current stat block with
`PlayerIntent(intent_type="attack", stat_block_action_id=..., target_id=...)`.

## How the AI chooses

The built-in AI is deliberately simple and predictable:

1. **Target** the lowest-HP enemy still in the fight — a character, a
   [party-side ally](combat.md#sides) or a party-side summon, never a
   [knocked-out](combat.md#knocking-a-creature-out) creature — unless the host
   names one with `target_id`.
2. **Prefer Multiattack** when the creature has it — it is the full-action play.
3. **Otherwise** pick an action whose own range covers the target, closing the
   distance first if needed (and Dashing when that helps).
4. **Flee** when badly hurt, unless the creature is `DEFENSIVE`.

An area of effect — a breath, a spell, a legendary action — the AI places
itself. From the cell the monster stands in, it takes the placement that
affects the most enemies minus allies and never the monster itself: an
Emanation from that cell; a Cone, Cube or Line in one of eight directions; a
Sphere or Cylinder centred on a foe it can see within the action's or spell's
range. Whom it affects follows the stat block ("each creature", "each enemy").
An area that would affect no enemy is not an option that turn: the monster
takes its next action, spell or legendary action, and a charged breath stays
charged. It never moves first to bring a breath into reach. Each placed area
emits `AreaTargeted`, whose `source_id` names the action (`"fire-breath"`) or
the spell (`"fireball"`); `IntentSubmitted.target_id` still names the creature
the AI targets.

`advance_monster_turn(handle, target_id=...)` hands the choice of target to the
host. The monster walks toward that creature (Dashing when it must) and attacks
it, or targets it with a stat-block cast; `IntentSubmitted.target_id` and
`AttackRolled.target_id` name it. The id must be one the AI could have picked
itself: an enemy of the monster in the initiative order, alive, not knocked out
and not its charmer. Any other id, and any id on a summon's turn, raises
`IntentRejectedError("target_invalid")` before the turn starts, so no die is
rolled, nothing is spent and no event is emitted; there is no fallback to the
engine's own pick. On a character's turn `not_actor_turn` is raised first. A
fleeing or Incapacitated monster still checks the id, then takes its turn as
it would without one. An area
action keeps the engine's own aim, whether or not the area covers `target_id`.
With `legendary=True` the same keyword names the legendary action's target,
checked before `LegendaryActionUsed`.

`EncounterMemberSpec.behavior_profile` selects between three profiles:

| Profile | Behaviour |
|---|---|
| `AGGRESSIVE` (default) | Closes and attacks; flees below 10% HP |
| `RANGED` | Prefers to keep distance; flees below 25% HP |
| `DEFENSIVE` | Never flees |

This is a reasonable default opponent, not a tactical AI. If you want smarter
monsters, drive them yourself and use the engine as the resolver.

An action whose formulas the engine can't evaluate is refused rather than
resolved wrong: the monster emits a `CastFailed` naming it in `action_slug`,
spends nothing on it and takes its next choice. See
[When a creature's own act is refused](combat.md#when-a-creatures-own-act-is-refused).
In the bundled data that is one spell, the Night Hag's *Phantasmal Killer*.

## Multiattack

A multiattack names its sub-attacks only in prose, so the engine parses the
description to fan it out — "makes two Claw attacks and uses Roar" becomes two
claws and one roar.

**128 of the 180 multiattacks in the corpus resolve to the exact SRD attack
mix.** Of the remaining 52, 51 fall back to repeating one attack N times —
one the description names, when it names any: "three attacks, using Storm
Blade or Storm Bolt in any combination" repeats Storm Blade or Storm Bolt,
whichever reaches — and the Avatar of Death's, with no attack to repeat,
resolves nothing; each logs `multiattack_join_unresolved` at WARNING, so the
loss is always visible in your logs rather than silent. For homogeneous
multiattacks ("three Rend attacks")
the fallback is correct; for a heterogeneous one it repeats one of the attacks
named. An action a multiattack uses "if available" (the Doppelganger's
Unsettling Visage) sits out while its Recharge is spent, and an area it uses
(the Sphinx of Valor's Roar) is aimed like any other. See the
[capability matrix](../capabilities.md) for the specifics.

## Monster action economy

A monster's turn picks the most powerful option it has: a charged Recharge
action first, then a Spellcasting action whose N/Day offensive spell still has
a use left, then Multiattack, then its other attacks and at-will spells in
stat-block order — skipping any whose area would affect no enemy. At the start
of a living monster's own turn the engine rolls
Recharge for each spent recharge action, applies Regeneration and refills its
legendary-action pool. Legendary actions are host-driven:
`advance_monster_turn(handle, legendary=True)` after another creature's turn
ends. Legendary Resistance is armed ahead of a save with
`resolve_legendary_resistance`. The capability matrix lists the traits the
engine consumes.

## What is not modelled

- **Lair actions** — the corpus ships none.
- Some `special_abilities` (Flyby, Nimble Escape) and the ability-check half of
  Sunlight Sensitivity.
- Real stat-block numbers for a template monster that is not transformed, and
  commanding a stat block's save actions (a Breath Weapon).
- Moving into reach and then using an area: a monster chooses an area only
  from where its turn starts (an area its Multiattack uses is placed after
  the Multiattack's walk).

All are tracked in `BACKLOG.md`. If you need them, resolve them host-side and
apply the results through the engine's normal paths.
