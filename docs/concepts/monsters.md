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

1. **Target** the enemy with the fewest Hit Points of those it can harm this turn. When
   it can harm none, it goes for the one with the fewest that it can walk to, and when
   enemies bar every way, it comes up to the one in front. An enemy is a character, a
   [party-side ally](combat.md#sides) or a party-side summon, never a
   [knocked-out](combat.md#knocking-a-creature-out) creature. The host can name one with
   `target_id` instead. An area harms those it catches, whoever is weaker elsewhere. A
   legendary action and a Bonus Action are chosen the same way, against those they reach
   from where the monster stands.
2. **Flee** when badly hurt, unless the creature is `DEFENSIVE`. One that can get no
   farther from an enemy beside it turns and fights.
3. **Take the act worth most** among those it can use this turn, walking into
   reach first if needed: its Multiattack, another action or a spell. See
   [Monster action economy](#monster-action-economy).
4. **Dash** when nothing reaches this turn.
5. **Escape** the grapple or the spell that holds it (*Web*, *Entangle*) when it can harm
   nobody from there, or wants to flee: the check costs its action, and what is left of
   its movement takes it on. In a *Maze* it does nothing else.

An area of effect — a breath, a spell, a legendary action — the AI places
itself. From the cell the monster stands in, it takes the placement that
affects the most enemies minus allies and never the monster itself: an
Emanation from that cell; a Cone, Cube or Line in one of eight directions; a
Sphere or Cylinder centred on a foe it can see within the action's or spell's
range. Whom it affects follows the stat block ("each creature", "each enemy").
An area that would affect no enemy is not an option that turn: the monster
takes another action, spell or legendary action, and a charged breath stays
charged. It never walks in order to aim one, but it chooses again where its walk
ends, so it can walk up and breathe. Each placed area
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
it would without one. A monster that can't get to the named creature comes as near as it
can and leaves the others alone. An area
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
spends nothing on it, takes its next choice and doesn't try it again in that
fight. See
[When a creature's own act is refused](combat.md#when-a-creatures-own-act-is-refused).
In the bundled data only two creatures that a spell conjures have such an act, the Fiend
Steed and the Giant Insect.

## Multiattack

A Multiattack names its attacks only in prose, so the engine reads the sentence:
"makes two Claw attacks and uses Roar" becomes two Claws and one Roar.

All 181 Multiattacks in the corpus are read as printed: exact counts, "in any
combination", "or it makes", what is used besides the attacks, and what "can
replace one attack". For each attack the monster takes the option worth most at
that distance, so it is the Longsword beside its target and the Longbow from
afar. An action used "if available" sits out while its Recharge is spent, and an
area (the Sphinx of Valor's Roar) is aimed like any other. A sentence of your own
that names no action of its stat block means any of its unlimited attacks, as many
as it says, and logs `multiattack_names_no_action` at WARNING.

## Monster action economy

A monster takes the act worth most, by the numbers of its stat block and never
by its name: average damage by the chance it lands, for everyone an area catches,
and what a condition takes from a target that lacks it. An ability with a Recharge
or a number of uses counts double, so it comes first unless it would do next to
nothing. A harmful Bonus Action follows the action, and a Reaction is never used on
the monster's own turn. The scale and its reasons are in
`activities/monster_choice.py`. At the start
of a living monster's own turn the engine rolls
Recharge for each spent recharge action, applies Regeneration and refills its
legendary-action pool. Legendary actions are host-driven:
`advance_monster_turn(handle, legendary=True)` after another creature's turn
ends. Legendary Resistance is armed ahead of a save with
`resolve_legendary_resistance`. The capability matrix lists the traits the
engine consumes.

## What a hit does besides damage

`MonsterAction.outcome` is what the dataset reads out of an action's own text, and the engine applies
its `conditions` on each hit and failed save with the limits they carry: a largest size, an
escape DC, a duration, a repeated save, a second failure, a number of limbs. Nothing goes by a
monster's name, so a host's own stat block gets the same by filling `outcome`.

A sentence about a hit or a failed save that no field states is not dropped. The engine emits them as an `ActionOutcomeText`
right after the hit, with the creatures it concerns and the text in the dataset's markup, so
that a host can show the rule and apply it: a Boar's charge, a Behir's Swallow, a Giant
Spider's web. An action that needs a target with a condition, or with 0 Hit Points, says so in `only_against`, and the AI
uses it on no other. A quoted sentence is whole, so it can name a condition again that was applied;
where it stands in for the damage (`hp_at_most`), the damage isn't dealt. The [capability matrix](../capabilities.md#monsters) has the counts.

## What is not modelled

- **Lair actions** — the corpus ships none.
- **Changing its form.** The engine never picks a Shape-Shift. The Werebear, the Wereboar, the
  Wererat, the Weretiger and the Werewolf fight in their hybrid form, which can use every action of
  the block; others, such as the Imp and the Vampire, in their true form. The size stays as in the
  data. A Speed that is for one form only, such as the Werewolf's 40 feet, is text in
  `Monster.form_speeds`, and the fight uses `movement`. A lycanthrope's curse comes out as
  `ActionOutcomeText`.
- Some `special_abilities` (Flyby, Nimble Escape) and the ability-check half of
  Sunlight Sensitivity.
- Commanding a stat block's save actions (a Breath Weapon).
- Walking to the place from where an area would catch most.
- What only heals, protects or moves: the engine never chooses it.

All are tracked in `BACKLOG.md`. If you need them, resolve them host-side and
apply the results through the engine's normal paths.
