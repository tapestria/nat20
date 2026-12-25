# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.12.0]

Lockstep release with `dnd5e-srd-data` 0.12.0 and `nat20-bridge` 0.12.0. The floors
between the three rise to `>=0.12.0`: upgrade them together.
`docs/migration/v0.11-to-v0.12.md` has a checklist.

A creature gets free of a spell when and how the spell's own text says, and with an action where the
text gives one. Sneak Attack, Counterspell and Resistance follow the SRD where they strayed. Fights
are much faster, and a host can hold one in memory between two calls. **Recorded fights replay
differently:** when saves are repeated, when Sneak Attack is dealt, what a countered spell costs and
the order of some conditions have changed.

### Added

- `escape_grapple` also takes the action that a spell's text gives against it: the check against Web,
  Entangle, Black Tentacles, Ensnaring Strike, Freezing Sphere, Phantasmal Force, Earthquake or Maze,
  and Irresistible Dance's save. A grapple comes first, then the spells in the order they caught the
  creature. `IntentSubmitted.spell_id` names the spell. Creatures the engine plays try it when they
  can harm nobody from where they are.
- `help` on a creature on the same side within 5 feet shakes it out of Sleep, Eyebite, Hypnotic
  Pattern or Symbol, and makes the check against Ensnaring Strike for it.
- `LiveCombatView.ways_out_by_entity`: each way out of what holds a creature, as a `WayOut` with the
  check or save and its DC.
- `release_combat(handle)` lets go of a combat at once, live or ended. No event is emitted and nothing
  of it stays in memory. `end_combat` still keeps the last 64 ended combats readable.
- `freeze_combat(handle)` and `thaw_combat(frozen, choose_reaction=...)` hold a combat as bytes between
  two acts and go on from them with the same dice. The bytes are for the memory of the process that
  made them. They are no save format, and bytes from anywhere else could run code.
- `EffectExpired.reason` can be `"freed"`: the creature made the save it repeats or the check of its
  action, or somebody shook it awake. It was `"duration"`.
- Phantasmal Killer resolves, for the Night Hag too.
- `scripts/fight_check.py` plays 60 seeded fights and tells which of them a change altered.
  `CONTRIBUTING.md` says how to use it.

### Changed

- Fights are much faster, because `dnd5e-srd-data` now reads each entry once.

### Fixed

**Getting free of a spell**

- A spell's save is repeated when its text says so, and only then. Web, Entangle, Black Tentacles,
  Banishment, Suggestion, Eyebite, Compulsion, Modify Memory, Stinking Cloud and Storm of Vengeance no
  longer give a save at the end of each turn. Blindness/Deafness, Sunburst, Contagion and Power Word
  Stun now do, without Concentration. Dominate Beast, Person and Monster give it on damage, Hideous
  Laughter then too and with Advantage, Fear only out of the caster's sight, Sleep once.
- One spell gives one save, not one for each of its conditions, and a success ends everything the
  spell put on the creature.
- What a failed or a third save does: Phantasmal Killer and Weird deal their damage, Flesh to Stone
  petrifies, Sleep makes Unconscious. Contagion and Flesh to Stone count to three.
- Damage wakes a creature from Sleep, Eyebite, Hypnotic Pattern and the other spells that say so.
- Damage from the caster or the caster's side ends Suggestion, Mass Suggestion, Charm Person, Charm
  Monster and Animal Friendship on its target. SRD 5.2 Suggestion: "until you or your allies deal
  damage to the target".
- Stinking Cloud's Poisoned ends with the target's next turn, and the caster goes on concentrating on
  the cloud. SRD 5.2: "until the end of the current turn".
- The caster's Concentration ends when the last creature a spell holds is free, unless the spell goes
  on without one (Web, Entangle, Black Tentacles, Eyebite, Earthquake, Calm Emotions).
- Maze asks for its check on the target's own turn, not at the cast.
- `later_activities` no longer names Weird's damage, which its repeated save deals.

**Attacks and damage**

- Sneak Attack goes by the Advantage or Disadvantage of the attack roll itself. It read only effects on
  the attacker, and Vex. A Restrained or Prone target, or an Invisible rogue, gave Advantage but no
  Sneak Attack, and a rogue with Disadvantage from Poisoned or from shooting next to an enemy still
  got it beside an ally. When the sources cancel out, only an ally within 5 feet of the target gives
  it. Cleave's second attack follows the same rule.
- With Vex, Sneak Attack could be dealt more than once in a turn. It is once per turn now. Another
  creature's turn is another turn, so an opportunity attack can still deal it.
- The target of an attack no longer counts as the ally within 5 feet of itself when a rogue attacks
  somebody on their own side.
- An effect that gives Advantage on attacks and one that gives Disadvantage no longer cancel each other
  before the other sources are counted. SRD 5.2: "This is true even if multiple circumstances impose
  Disadvantage and only one grants Advantage or vice versa." Both are named in `AttackRolled.causes`.
- Resistance is applied before Vulnerability, as in SRD 5.2: 23 damage against both is 22, not 23.
  `DamageApplied.adjustments` lists them in that order.
- `CheckRolled.causes` names what gave Disadvantage on a check that an item, a spell or a stat block
  asks for. It was empty there.

**Counterspell**

- Only Counterspell answers a spell being cast. Any other spell readied with
  `reaction_trigger="cast_spell"` was cast at the caster as if it were Counterspell (a failed save
  against Vicious Mockery stopped a Cone of Cold), or was used up for nothing (Shield). Such a `ready`
  is now refused with `IntentRejectedError("trigger_invalid")`, a new reason, and spends nothing.
- A countered spell wastes only what it was cast with. SRD 5.2 Counterspell: "the action, Bonus
  Action, or Reaction used to cast it is wasted". A countered Bonus Action or Reaction spell ended the
  caster's whole turn; now the turn goes on with what is left. A countered Action spell still ends the
  turn, as the spell would have, but no longer takes an unspent Action Surge with it.
- A spell cast with the Reaction on one's own turn, such as Hellish Rebuke, no longer ends that turn.

**Replaying**

- An effect with several conditions applies them in the same order in every process, so a stored seed
  replays the same.

## [0.11.0]

Lockstep release with `dnd5e-srd-data` 0.11.0 and `nat20-bridge` 0.11.0. The floors
between the three rise to `>=0.11.0`: upgrade them together.
`docs/migration/v0.10-to-v0.11.md` has a checklist.

Monsters fight whoever they can get at, so a held door or corridor is harder than before. Grids
can have ground at different heights. Events say why a roll or an amount is what it is, and an
effect of one round ends when its text says so. A stored seed can replay differently: whom a
monster goes for, what an ally does with an area, when an effect of one round ends, and whom some
spells reach have changed.

### Added

- Ground at different heights. `GridScene.elevation_ft` gives cells a height in feet and
  `GridScene.stairs` lists the pairs of neighbouring cells between which one walks up or
  down. Reach, range and every other distance count the height, the edge between two
  heights stops steps and pushes but not sight, higher ground hides what lies behind it,
  and monsters find the stairs. A creature far below the line of an attack gives no cover
  against it.
  Counting the height as a third direction, looking over an edge along the line between
  the tops of two spaces, and stairs as ordinary ground are the engine's reading: the SRD
  is silent on them. Higher ground gives no bonus, as in the SRD.
- Not modelled with it: climbing, jumping and falling (a push stops at the edge), altitude
  for creatures that fly, cover from an edge, the height of walls and of things that give
  cover, and the slope of a Cone, a Cube or a Line. `docs/capabilities.md` has the list.
- `GridTopology.elevation_ft(cell)` and `GridTopology.has_heights`.
- `GridTopology.cells_from(start, avoid=...)` yields every cell one can walk to, and
  `edge_distance`, `shortest_path` and `reachable_cells` take `slow`: cells that are
  Difficult Terrain for this mover.
- `AttackRolled.causes`, `SaveRolled.causes` and `CheckRolled.causes` name what gave a roll Advantage
  or Disadvantage: "Dodge", "target Prone", "Pack Tactics". Both are named when they cancel out.
- `DamageApplied.adjustments` says whether the target's Vulnerability, Resistance or Immunity
  changed the amount. No roll and no result is different. The text of `nat20-bridge` tells both.
- The dying can be stabilized: Spare the Dying and a Healer's Kit do so (`Stabilized`), and Help on a
  dying creature within 5 feet makes the DC 10 Wisdom (Medicine) check for it. Each is refused for
  anybody who isn't dying.
- `PartyMemberSpec.physical_resistances_nonmagical_only`, as `EncounterMemberSpec` has it. Pass
  `False` for SRD 5.2, where a Resistance holds against magic weapons and spells too. `build_party_member`
  does. The default is still `True`, the rule of 2014.
- `nat20_bridge.narrate.act_names` gives the names of what monsters do, by slug. `narrate` takes them
  with its `names`, and the bridge's own fights do: "Captain's Charm", not "Captains Charm".

### Changed

- Divine Smite, Searing Smite, Shining Smite and Ensnaring Strike need the hit they go with: the
  caster's last attack of the turn, on the creature named, with a Melee weapon or an Unarmed Strike
  (Ensnaring Strike: with any weapon). When that attack Cleaves, either creature hit will do. Anything
  else is refused with `target_invalid`, and nothing is spent. A hit that such a spell can follow leaves the turn open. After a Critical Hit their dice are
  rolled twice.
- Grapple and Shove take one attack of the Attack action, as SRD 5.2 has it for Unarmed Strikes. They
  used to take the whole Action and end the turn.
- The ranged attacks of spells and of stat blocks have Disadvantage within 5 feet of an enemy, as those
  with a weapon have (`ranged_in_melee`). A stat block's "Melee or Ranged" attack has it beyond its reach.
- A monster that throws or shoots beside an enemy who sees it no longer walks on afterwards with the
  movement it has left.
- A spell on its caster alone, such as Mirror Image or Blink, is refused with `target_invalid` when
  somebody else is named. Some landed on them, and some ignored the name.
- `nat20_bridge.encounter.monster_member` makes a stat block's Resistances hold against magic.
- Monsters' turns take about half the time, most of all on big grids. No result is
  different. `GridTopology` remembers which cells see each other, and `forget()` drops that; the
  engine does so when a combat ends.
- An ally that the engine plays (`EncounterMemberSpec.side="party"`) no longer places a
  harmful area where it affects a character, down or not. It aims at other foes or does
  something else. It used to weigh enemies against allies alone: a Mage put a Fireball on
  three foes and the Fighter among them. `areas.best_aim` takes the creatures to spare
  as `never`.

### Fixed

- A spell on several creatures reaches everyone in `target_ids`, up to the number its text and its slot
  allow. Aid, Mass Healing Word, Fly, Heroism, Water Breathing, Water Walk, Freedom of Movement, Mass
  Suggestion and others affected only the first one named, and Mass Heal, Beacon of Hope, Seeming and
  Jump with a higher slot were refused. Everyone named must be in range, for a spell with an area only
  the first one, who is its point of origin. Chain Lightning leaps to
  three more, up to 30 feet from the first. Mass Heal's 700 Hit Points are shared out in the order
  named.
- A spell with a Range of Self reaches as far as its text says: Spirit Guardians 15 feet, Vampiric
  Touch 5. Monsters and allies keep to it as well. They reached any distance.
- Vampiric Touch heals its caster by half of what it deals. Spike Growth hurts nobody as it is cast.
- Two creatures see each other or neither does. Past the corner of a wall, one could see and shoot
  the other and not be seen. Total Cover follows the same line.
- Damage to a Stable creature starts its count of failed Death Saving Throws anew.
- A monster no longer passes its turn beside an enemy it could harm. It went for the enemy
  with the fewest Hit Points alone, also when that one stood behind somebody in the only
  door, or out of reach of a monster whose Speed is 0. Now it goes for the one with the
  fewest among those it can harm this turn, and only when it can harm nobody for one it
  has to walk to. So it also stops Dashing past the enemy beside it after a weaker one far
  away. With `advance_monster_turn(target_id=...)` it keeps to the enemy you name.
- An area counts against the enemies it catches. A monster could breathe on the hero beside
  it, name a weaker one far away as the target of its turn, and then walk off after that one
  past the hero's weapon. It now fights whom the area catches, and weighs the area against
  its other attacks on them. A legendary action is weighed the same way.
- A creature with the `RANGED` profile no longer repeats an area that does its enemies nothing
  new, or catches as many friends as enemies, when it can walk to where it does harm.
- A legendary action and a monster's Bonus Action go to an enemy in their reach. Both were
  lost when the one with the fewest Hit Points, or the turn's target, was out of it: with
  one hero beside it and a weaker one far off, 21 of the 30 creatures with legendary
  actions had none to take.
- A grappled monster that can harm nobody from where it is held tries to escape, and so
  does one that wants to flee. Its movement comes back with its freedom.
- A fleeing monster that can get no farther from an enemy beside it fights. It used to
  stand there and pass.
- A monster whose walk an opportunity attack stopped attacks whoever it reaches from there.
- A creature may pass through the space of an Incapacitated enemy, at the cost of Difficult
  Terrain, and may not stop there (SRD 5.2, "Moving Around Other Creatures"). That holds
  for characters and monsters. A body in the only door used to bar it. A monster too slow
  to step over it, or through a bog, in one move Dashes, or goes round the body.
- An effect that lasts one round ends at the moment its text names: the start or the end of the
  caster's or the target's next turn. Ray of Frost, Sunbeam's Blinded, Heat Metal and others lasted
  until the end of the caster's turn, or with their concentration, and what a Staff of Thunder and
  Lightning, a Hammer of Thunderbolts or a Mace of Disruption does ended with the target's turn.
  `ActiveEffect.flags["until_start_of_next_turn_of"]` is new beside `until_end_of_next_turn_of`.

## [0.10.0]

Lockstep release with `dnd5e-srd-data` 0.10.0 and `nat20-bridge` 0.10.0. The floors
between the three rise to `>=0.10.0`: upgrade them together. Builds that the rules
never allowed are refused, casts do what the spell does at that moment, and a stored
seed can replay differently. `docs/migration/v0.9-to-v0.10.md` has a checklist.

### Added

- `mastery:<weapon>` choice tokens name the kinds of weapons a character chose for
  Weapon Mastery, checked against its class's features, its proficiencies and the
  number in the class table. `DerivedSheet.weapon_masteries` lists them and
  `weapon_mastery_count` says how many the build may choose.
  `PartyMemberSpec.weapon_masteries` carries them into a fight.
- A `feat:` token may name the ability score the feat raises:
  `feat:fighter:4:grappler:strength+1`, `feat:fighter:19:boon-of-fate:charisma+1`.
  `derive_sheet` checks it against what the feat allows and stops at the feat's
  maximum, 20 for Grappler and 30 for an Epic Boon. A token without it stays
  valid and raises nothing. Needs the dataset's new `Feat.advancement`.
- A cast chooses between what its spell offers: `cast_options(spell)` lists the
  choices and `PlayerIntent.activity_id` names one. Hex's ability, Enlarge or
  Reduce, Blindness or Deafness, the damage type of Protection from Energy, a wall
  or a ring. A cast that names none takes the first; every effect used to land at
  once.
- `later_activities(spell)` and `unread_changes(effect)` say what a fight does not
  resolve, so a host can tell its table: what a spell does on later turns, and the
  changes of an effect that no number reads.
- `PartyMemberSpec.at_will_casts`: spells cast without a slot any number of times
  (Armor of Shadows). A spell named twice in `slotless_casts` is cast so twice
  (Favored Enemy).
- A stat-block action does what its text says besides damage, from the dataset's new
  `MonsterAction.outcome`: conditions with their size limit, duration, repeated save,
  second failure and escape DC, and the save a hit forces on some creatures. A
  Wolf's Bite never knocked anybody Prone. Sentences no field states come out as the
  new event `ActionOutcomeText` when the hit lands. `EffectExpiryReason` gains
  `"damage"`, for a condition that ends when its creature takes any.
- `start_combat(choose_reaction=...)` asks the host, with a `ReactionOffer`, when Shield
  would turn a hit into a miss, or Magic Missile or a spell to Counterspell is cast.
  Without it only a readied Reaction fires, as before. A raging creature isn't asked: it
  can't cast spells.
- `can_use_mastery(combatant, weapon)` says whether a weapon's mastery property
  works for the creature that swings it.
- `AttackRolled.weapon_id` names the weapon of an attack, or `unarmed-strike`, hit
  or miss. It is `None` for a spell attack and for a stat block's own.
- Teleporting: Misty Step, Dimension Door and Cloud's Jaunt, and an item that casts
  one of them, take the actor to the cell `PlayerIntent.target_zone_id` names.
  Range, sight and a free space are checked before anything is spent, no
  Opportunity Attack follows, and a grapple the creature leaves behind ends.
  Dimension Door takes along an ally within 5 feet whom `target_id` names.
  `CombatantMoved` reports each with `forced=False`. Without a cell the spells
  spend their slot and move nobody, as before.
- An area can be aimed at a cell: `PlayerIntent.target_zone_id` is the point where
  a Fireball lands, or the cell a Cone, Line or Cube from the actor should cover.
  `preview_area` answers for it too. It counts before `target_id`; it was ignored.
  Only that cell needs a clear path from the actor, not the creatures in the area.
  Of Slow and Mass Cure Wounds, the creatures named must be in it. Entangle leaves
  out its caster.
- `PlayerIntent.willing_target_ids`: creatures that "choose to fail the save without
  rolling" (SRD 5.2 Saving Throws), such as an ally who lets Polymorph change it.
- An Evoker's Sculpt Spells: `excluded_target_ids` on the area of an Evocation spell
  names whom it protects, up to 1 plus the spell's level. It was refused.
- `DamageApplied.sneak_attack` says that Sneak Attack's dice are in the amount, and
  `HealingApplied.regained` how many Hit Points came back of the ones rolled.
- `AttackRolled.target_cover`: the target's cover, whose bonus to AC the roll had to beat.
- A Life Domain Cleric's Disciple of Life and Blessed Healer add their Hit Points to a spell cast
  with a spell slot. Supreme Healing isn't applied.
- A build that picks Lessons of the First Ones may pick an Origin feat for it.
- `BuildRefusedError`, a `ValueError`: `derive_sheet` and `build_party_member` raise
  it for a build the rules refuse. A host that catches it, not `ValueError`, no
  longer takes a rules data file it can't read for a mistake in the character.

### Changed

- The engine is now called Doomring, the 5e rules engine for Python. It was Nat20, and
  its docs briefly said Glitnir, which is now the name of the toolkit built on it. The
  repository is `tapestria/doomring` and the docs are at <https://doomring.tapestria.quest/>.
  Package and import names are unchanged.
- A monster the engine plays uses far more of its stat block. It takes the act worth most, by the
  numbers of the block: average damage by the chance it lands; a condition its target lacks; both
  for each standing enemy an area catches, less the allies in it; double for a recharge, X/Day or N/Day ability. Before, a fixed
  order decided, and a Ghoul never clawed, an Adult Silver Dragon never used its Paralyzing
  Breath and a Stone Golem never cast Slow. In fights of every SRD monster 105 of 492 attack and
  save actions were never used, now 24 of 496. `activities/monster_choice.py` has the scale and
  its reasons. Parties lose more: 63% of their Hit Points where it was 58%.
- A Multiattack does what the stat block prints: exact counts, "in any combination", "or it makes",
  "uses ... if available" and "can replace one attack with". The Tarrasque made one Bite and none
  of its "three other attacks". For each attack the option worth most at that distance is made.
  When its target falls, what is left goes to another standing enemy within reach, or isn't made.
  The SRD leaves whom a monster attacks to the Game Master.
- An engine-rolled Initiative of a monster adds what its stat block prints, 7 for the Aboleth's
  "Initiative +7 (17)", and not its Dexterity modifier alone. Needs the dataset's new
  `Monster.initiative_bonus`.
- A monster chooses again where its walk ends, so it can walk up and breathe. After its
  action it uses a harmful Bonus Action, which took the action's place before, and it never
  uses a Reaction on its own turn.
- `activities.monster_actions`, which `docs/api.md` does not list, lost `rank_monster_actions`,
  `select_typed_monster_action`, `expand_action_to_parts` and `expand_action_to_activities`.
- `nat20-bridge` narration reads the new fields and event: a save names what it is against, or that
  it failed without rolling; healing says what came back of the dice; an Opportunity Attack names
  itself and its weapon; "Sneak Attack included"; "teleports"; "concentrates on Polymorph"; and the
  text that a stat block leaves to the host. A Dash is told once, and Dodge, Help, Hide, Grapple and
  Shove are in words. A roll and its outcome are joined by a comma: "rolls 18, hits."

### Fixed

- Acid or Fire damage stops a Troll's Regeneration on its next turn, as its trait says, and it
  heals 15. The Aboleth's Tentacle takes a DC 14 to escape, which its stat block prints
  (`ActionCondition.escape_dc`).
- The Ancient Gold Dragon's Multiattack makes three Rend attacks. The dataset's text named
  no attack, and it made one.
- A cast resolves what the spell does then, and not what it does on later turns.
  Haste made its target Incapacitated at once; Acid Arrow, Searing Smite and a
  dozen others dealt the damage of a later turn with the cast; Call Lightning
  struck twice, in 60 feet instead of 5; Freezing Sphere and every wall that can be
  a ring dealt their damage twice; Alter Self attacked its target three times.
  Divine Smite deals 2d8, and 3d8 to a Fiend or an Undead. Tsunami can be cast.
  Dimension Door hurt the creature it named, and Aura of Life healed at the cast.
  True Strike, whose attack needs a weapon a cast does not name, is refused with
  `unsupported_activity`; it rolled two attacks for no damage.
- Eldritch Blast makes two, three and four attack rolls at character levels 5, 11
  and 17, and Scorching Ray three and one more for each slot level above 2, for a
  monster and an item that casts it too. `target_ids` may name several creatures;
  the attacks go round them in order. Both made one roll.
- Mage Armor and Barkskin set the target's Armor Class, a spell's change to a
  walking Speed counts (Haste, Slow, Longstrider, Ray of Frost), and Advantage or
  Disadvantage an effect gives on one ability's saving throws is rolled (Haste,
  Enlarge/Reduce, Bestow Curse). None of them did anything.
- `derive_sheet` gives Truesight to a character with the Boon of Truesight.
- A weapon's mastery property works only for a character whose class has the Weapon
  Mastery feature, and only for the kinds of weapons it chose. Every character
  used every weapon's: a Wizard's Quarterstaff could Topple. A build that names no
  kinds keeps the mastery of every weapon it could have chosen, so a saved
  character keeps what it is owed with every weapon in the dataset; one whose
  class lacks the feature loses what it never had. A `PartyMemberSpec` with no
  class is not restricted. A magic weapon your host stored as whole JSON, such as
  one `nat20-bridge` forged, doesn't say which kind it is and can lose its
  mastery: forge it again, or add `base_weapon` to it.
- A magic weapon counts as the kind it is made from: a Rogue or a Monk adds its
  Proficiency Bonus with a Scimitar of Speed. Needs the dataset's new
  `Weapon.base_weapon`.
- `derive_sheet` checks a feat's ability score prerequisite, Grappler's "Strength
  or Dexterity 13+", against the highest score the build can have had when it took
  the feat. A build that never qualified is now refused with a
  `BuildRefusedError`, a saved one too, so a host must catch it when it derives a
  stored character.
- A Monk gets Unarmored Movement: +10 feet of Speed at Monk level 2, up to +30
  at level 18, while it wears no armor and wields no Shield. The dataset writes
  the bonus as a value from the class table, which `derive_sheet` skipped, so
  every Monk moved 30 feet, in a fight too. `interpret_passive_stats` takes that
  table as its optional `scale_values`.
- Fast Movement (Barbarian) and Roving (Ranger) no longer raise the Speed of a
  character in Heavy armor. Roving's Climb and Swim Speeds stay, equal to the
  Speed.
- The level 20 capstones raise ability scores: a Barbarian's Primal Champion adds
  4 to Strength and Constitution, a Monk's Body and Mind 4 to Dexterity and
  Wisdom, each to a maximum of 25, and Hit Points, Armor Class and every other
  number follow. `derive_sheet` adds them after the increases a build chose. A
  host that added the 4 to `ability_scores` itself must stop.
- Every move takes the cheapest legal route. `GridTopology.shortest_path` looked for
  the fewest cells, so a creature waded through Difficult Terrain it could have
  walked round, and a `move` it had the Speed for was refused with
  `insufficient_movement`. Monsters choose their way with it too. A route that was
  the cheapest already is still the one taken, so on a map without
  `difficult_terrain_cells` a stored seed walks as before. On others it can differ.
- A monster's action no longer resolves at once what its text puts later or elsewhere.
  The save a Ghoul's Claw forces was rolled on a miss too, a second save together with the
  first, the damage at the start of a swallowed creature's turns with the bite,
  and the check to escape a grapple in the moment it began.
- A monster uses an action that needs a Grappled, Prone, Charmed or Frightened target only
  on one: the Behir swallowed whoever stood near.
  The Will-o'-Wisp's Consume Life needs one with 0 Hit Points, and what it regained went to the
  target.
- A monster's ability with X/Day is limited to that; it was at will. One that the engine can't resolve
  is tried once a fight: the Night Hag tried Phantasmal Killer every turn.
- A legendary action that a monster "can't take again until the start of its next turn" is taken
  once until then: a Lich used Disrupt Life three times a round.
- A monster's action on one creature keeps to its distance: the Aboleth's Dominate Mind reached
  any creature on the map.
- A grapple can spare its target another action (`ActionCondition.spared_from`): a Giant Crocodile
  doesn't use its Tail on whom its Bite holds.
- A failed save against the Incubus's Nightmare, the Sea Hag's Death Glare or the Solar's Slaying
  Bow deals no damage to a target with few enough Hit Points for the other effect.
- Dwarven Resilience, Brave and Fey Ancestry give Advantage on the saves to avoid or end the
  Poisoned, Frightened and Charmed conditions, against stat blocks and spells alike.
- A grapple ends when the grappler dies or leaves the fight, and when the two are farther
  apart than its range.
- A readied Counterspell answers a monster's cast, unless its stat block needs "no spell
  components" for it, and a readied Shield its Magic Missile.
  Both answered characters alone.
- A Frightened creature's `move` is refused with `frightened` only when no route it can
  pay for avoids every step closer to the source of its fear. Before, one such step on the
  route the engine had picked was enough, even where another route had none. The new
  optional argument of `GridTopology.shortest_path`, `never_nearer_to`, finds that route.
- A Cone, a Line or a Cube aimed at a creature takes the direction that covers it.
  Burning Hands at a creature three squares east and one south pointed diagonally
  and missed it.
- A Cube that appears within a range (Web, Slow, Entangle, Faerie Fire, Grease,
  Hypnotic Pattern) is placed around the creature it is aimed at. It extended from
  the caster's own space, whatever the range. Given a `direction` and no cell it
  still does.
- A penalty leaves 0 damage and not less: an Unarmed Strike with Strength 6 gave its
  target a Hit Point.
- Teleporting or being pushed out of a Web ends its Restrained condition, whatever item cast it.
- A Swallow, a Reaping Scythe or a Deathly Teleport, which deal damage without an attack roll or a
  save, report the rest of their text as `ActionOutcomeText`.
- Nobody can Grapple or Shove themselves: `target_invalid`.
- The point of a Sphere, Cylinder or Cube that an item or a feature creates must be
  within its range and in a clear path, like a spell's: `out_of_range`.
- A spell with a range in miles needs a clear path to its target too (Meteor Swarm).
- A character makes an Opportunity Attack with the best melee weapon it carries:
  the one, or the Unarmed Strike, that deals the most on average to the creature that
  leaves. It was the first melee weapon listed in `equipment`, so a Wizard with
  Strength 8 swung the Quarterstaff with the Dagger at hand.
  It never picks a Two-Handed weapon beside a Shield.
  `PartyMemberSpec.opportunity_attack_weapon_id` still decides when it is set.
- Stinking Cloud and Silence no longer land on their caster when the cast names no
  creature. The host tells what happens in the cloud.
- Web restrains a creature that fails its save, and deals no Fire damage (the
  dataset's fix).

## [0.9.0]

Lockstep release with `dnd5e-srd-data` 0.9.0 and `nat20-bridge` 0.9.0. The floors
between the three rise to `>=0.9.0`: upgrade them together.

Three things stand out. Every monster now fights at the to-hit, damage and save DC
its stat block prints; most used to hit at +0. A cast or an item use the engine
can't evaluate is refused with a typed `CastFailed` before anything is spent; it
used to raise a bare `ValueError` with the slot, the charges and the Action already
gone. And a host can ask what a creature could do before it does it
(`preview_area`, `open_bonus_attacks`, `resolved_feature_activities`).

The project is now called Glitnir; it was Nat20. The packages keep their names and
imports. Nothing public was removed or renamed. The migration guide, `docs/migration/v0.8-to-v0.9.md`,
has every step and what plays out differently.

### Added

- **`adjudicate(handle, adjudication)`**, the `Adjudication` it takes and the
  `Adjudicated` event: a host changes a creature's Hit Points or conditions by its
  own word, for what the engine doesn't resolve. The event carries the reason and
  comes before what follows from it. A host that matches every event type sees a
  new one.
- **`resolved_feature_activities()`**: the feature activities `use_feature`
  resolves, as `(feature_id, activity_id)` pairs. Every other one is refused
  with `unsupported_activity` (or `not_in_combat`), so a host can build an
  action menu from this instead of keeping its own copy of the list. It
  includes Cunning Action's Dash, Disengage and Hide.
- **`open_bonus_attacks(handle, actor_id)`** and its result `BonusAttack`: the
  bonus attacks a creature could make now, each with what pays for it. It covers
  the Light property's extra attack (the Bonus Action, or the Attack action with
  a Nick weapon), a Monk's Bonus Unarmed Strike (the Bonus Action) and the
  strikes a Flurry of Blows still owes (already paid). `weapon_ids` lists the
  weapons the engine would accept, so a host can offer the attack or hold the
  turn open for it without copying the engine's rules. The answer comes from the
  checks `submit_player_intent` runs; only the target is not checked. It emits
  no events, draws no dice and changes nothing.
- **`DamageApplied.roll`**, a `DamageRoll`: the dice, flat bonus and total behind
  the event's `amount`, so a combat log can say "2d6 (3, 4)". `dice` lists each
  group rolled for that damage type as a `DiceGroup` (die size and the faces
  drawn, in draw order), a Critical Hit's and every bonus's dice included.
  `total` is the roll before vulnerability, resistance, immunity and a successful
  save's halving. A product keeps its shape: `(1d3) * 2d6` is the count and then
  one 2d6 group per dart, `1d4 * 10` one die with `multiplier=10`. A roll shared
  by several targets or darts is repeated on each event. Set on every path that
  deals damage and `None` by default, so existing constructors and stored events
  stay valid. No random draw changes. A host that compares a dumped event against
  an exact stored shape sees the new key.
- `activities.dice.rolled_expr` and `rolled_damage_part`, which return the
  breakdown (`RolledDice`) whose total `roll_expr` and `roll_damage_part` return,
  and the optional `rolls` argument of `activities.apply.apply_damage`.
- **`preview_area(handle, actor_id, intent)`** and its result `AreaPreview`:
  where an intent nobody has submitted yet would place its area of effect (its
  shape, size, origin, direction and cells) and the creatures it would affect
  and spare, or `None` when it places none. It runs the selection the
  submission runs, so walls, Total Cover, summoned allies, harmful and
  beneficial areas and `excluded_target_ids` come out the same. It emits no
  events, draws no dice and changes nothing, and does not check turn, action or
  slots.
- **`LiveCombatView.condition_sources_by_entity`**: the creature that imposed
  each condition, `entity_id -> condition -> source entity_id`, resolved by the
  code the engine's own rules use. After a wizard's Fear catches a goblin it
  holds `{"mon:goblin": {"frightened": "char:wizard"}}`, so a host can preview
  the moves `MoveFailed(reason="frightened")` refuses (SRD 5.2 Frightened: "You
  can't willingly move closer to the source of fear"). A condition with no
  known creature behind it is absent. A source that has died or left the combat
  is still named. The field is defaulted, and
  `ActiveCondition.source_entity_id` is unchanged: it keeps its `implied:*`
  marker (`implied:effect` for an effect), because its pattern admits only
  `prefix:<12 hex digits>` ids, not every entity id (`char:hero`).
- `EffectExpired.name` and `EffectExpired.source`: the ended effect's display
  name and the spell, item or feature it came from, so a host can narrate the
  end ("Rage ends") from the event alone. Set on every path that ends an
  effect: each kind of duration, concentration broken, dropped, replaced or run
  out, a successful repeat save, the owner dropping or dying, a moved Hunter's
  Mark, a spent Bardic Inspiration die, a form left or lost, an enchantment
  recast.
- `ConcentrationDropped.name` and `ConcentrationDropped.source`: the same two
  fields. `effect_name` still carries the effect's id.
- `ActiveEffect.source` and the `EffectSource` model (`kind`, `id`, `name`),
  exported from `dnd5e_engine`. The engine sets it on every effect a spell,
  item or feature applies during combat, so `EffectApplied` and
  `EndCombatResult.final_active_effects` carry it too. It matters because an
  effect's own name is often not its spell's: *Bless* leaves "Blessed". An
  effect seeded through `start_combat` keeps the `source` the host gave it,
  `None` when it gave none.
- `ActivityResolutionContext.effect_source` and the matching optional argument
  of `build_activity_context`.

  The effect and concentration fields above are optional and default to `None`.
  They change neither when effects end, in what order and why, nor any die
  roll. A host that compares a dumped event or effect against an exact stored
  shape sees the new keys.
- `activities.preflight.unresolvable_formula`: the error a list of activities
  would raise when resolved, found without rolling the combat's dice or
  emitting anything.
- `activities.formula.MissingSpellcastingAbilityError`, a `ValueError`: the
  formula reads a spellcasting ability the caster doesn't have.
- `ActivityResolutionContext.item_spell_modifier`, and the same optional
  argument of `build_activity_context`: the spellcasting ability modifier of a
  creature using an item.
- `DeathSaveRolled.natural` and `DeathSaveRolled.modifier`, with the same
  meaning as on `SaveRolled`: the kept d20 face and the sum of everything added
  to it. A host can now show the die of a death save whose total is reduced by
  Exhaustion. Both are optional and default to `None`, so existing
  constructors and serialized events stay valid. No random draw changes.
- `CastFailedReason` gains `"unknown_content"`: the intent names a spell or an
  item the loaded dataset does not hold.
- `ActivityResolutionContext.item_uses_remaining`, and the same optional
  argument of `build_activity_context`: the uses an item has left, which the
  roll-data token `@item.uses.value` resolves to.
- `SaveRolled.cause`, `SaveRolled.source_id` and `SaveRolled.source_entity_id`:
  what forced a save, so a host can attribute it from the event alone. `cause`
  is the new `SaveCause` literal: `activity` (a spell, item, feature, weapon
  rider or stat-block action), `mastery` (Topple), `contest` (Grapple, Shove),
  `repeat` (an end-of-turn repeat save) or `trait` (Undead Fortitude).
  `source_id` is the slug of what forced it, or `mastery:<slug>`,
  `contest:<option>` or `trait:<slug>`. `source_entity_id` is the creature
  behind it; for a trait's save, the saving creature itself. Set at every site
  that rolls a save, and `None` by default, so existing constructors and stored
  events stay valid. No random draw changes.
- `ActivityResolutionContext.activity_source_id`, the same optional argument of
  `build_activity_context`, and the `save_source_id` property: the weapon or
  stat-block action a resolution's save activity belongs to.
- `ActivityResolutionContext.passive_melee_attack_bonus`,
  `passive_ranged_attack_bonus`, `passive_melee_spell_attack_bonus` and
  `passive_ranged_spell_attack_bonus`: the to-hit siblings of the four
  per-category damage fields, empty by default. `passive_attack_bonus` keeps its
  meaning, a bonus to any attack; Bless and Bane now arrive in the four fields.
- `CastFailed.item_id` and `CastFailed.feature_id`: the item or feature a
  refused `use_item` or `use_feature` named, whichever gate refused it. The
  event said only that something was refused: its `spell_id` is empty for both,
  as before. A spell's refusal is unchanged.
- `IntentSubmitted.feature_id`, beside `item_id`. A `use_feature` of Cunning
  Action still reports the `dash`, `disengage` or `hide` it takes, with no
  `feature_id`. All three fields default to `None`, so existing constructors and
  stored events stay valid.
- `ActivityResolutionContext.summon_roll_data`, the same optional argument of
  `build_activity_context`, and `activities.conjuration.UNSUMMONED_ROLL_DATA`: the
  spell level and caster's modifier a summon stat block's own formulas read, and
  the values a block fought with no summoner takes.
- `CastFailed.action_slug`: the stat-block action or the weapon of an act nobody
  submitted that the engine refused, on a monster's turn, as a legendary action
  or as an opportunity attack. `None`, the default, on every refusal of a
  submitted intent. `nat20-bridge` narrates it as "Lich can't use Disrupt Life
  (unsupported activity)."
- `activities.preflight.unresolvable_formula` takes an optional `weapon`, and also
  evaluates an attack's own to-hit and damage bonuses, a critical hit's extra
  damage and a saving target's bonus.
- `Combatant.equipment`: the items a character carries, copied from
  `PartyMemberSpec.equipment` at `start_combat`, one entry per copy. Empty by
  default.
- `dice` on `AttackRolled`, `SaveRolled`, `CheckRolled`, `ConcentrationCheck` and
  `DeathSaveRolled`: every d20 drawn for the test, in draw order, so a host can
  show "17 and 4, kept 17" for a roll with Advantage or Disadvantage. One die on
  a normal roll, none on an automatic failure. Dice added to the total (Bless)
  are not in it. It defaults to an empty list, so existing constructors and
  stored events stay valid. No random draw is added or reordered.
- `D20Result.dice` and `SaveRoll.dice`, the same dice as a tuple.

### Changed

- `EncounterMemberSpec.attack_bonus` is `int | None`, `None` by default (it was
  `int = 0`): unset, a template monster's to-hit comes from its stat block. A
  number, `0` included, is the to-hit of every attack it makes and changes nothing
  else; it used to be its damage modifier where the data names `@mod`, and its save
  DC. A foe without a template still reads it for all of those, and +0 when unset.
- `nat20-bridge` narration reads the new fields: "Hunter's Mark on Goblin ends
  (moved)." and "Elara loses concentration on Bless." instead of the effect id.
- `nat20-bridge` narration writes names and reasons in words where it printed
  slugs and codes: "Elara's Burning Hands fills a 15-ft cone", "(no uses
  remaining)". A refused item or feature is named.

### Fixed

- **Potent Cantrip** (Evoker 3) works: a cantrip that misses, or that its target
  saves against, deals half its damage and nothing else. It dealt none.
- **Hide** behind a wall that stands between the hider and every living enemy is
  allowed, as SRD 5.2 Total Cover. Only cover on the hider's own cell counted.
- **A monster rolls at the numbers its stat block prints.** A foe seated with a
  `monster_template_slug` attacked at `EncounterMemberSpec.attack_bonus`, +0 unless
  the host set it, added no ability modifier to its damage and built its save DCs
  as `8 + attack_bonus`. An Ogre rolled d20 + 0 for 2d8 where SRD 5.2 prints +6 and
  2d8 + 4, and an Adult Red Dragon's Fire Breath was DC 8 where it prints 21. Its
  to-hit, damage modifiers, save DCs and escape DCs now come from its ability
  scores and Proficiency Bonus, on its own turn, for legendary actions and
  opportunity attacks, and when a host commands the action. An `NPC` seated from a
  stat block casts its spells at that block's numbers too.
- **An intent that can't resolve costs nothing.** These spent the Action and
  ended the turn, some without a word to the host; each is now one failure event
  with the Action, the slot and the turn untouched:
  - an `attack` that names no weapon, one the loaded dataset does not hold, or a
    magic weapon the data states no damage for (Flame Tongue):
    `AttackFailed(reason="no_attack")`, a new reason;
  - a `use_item` whose `activity_id` the item does not have, and a `cast_spell` or
    `use_item` that names nothing: `CastFailed(reason="unknown_content")`;
  - a cast with no slot, a cantrip asked for at a slot level, a Ritual, and more
    or other targets than the spell can affect: `no_slot`, `ritual_in_combat` and
    `target_invalid`, as before, without the `IntentSubmitted`.
- A spell can't be cast with a slot below its own level (SRD 5.2: "you expend a
  slot of that spell's level or higher"): a Fireball asked for at `slot_level=1`
  spent a level 1 slot and resolved. It is refused `no_slot`.
- **A hit that deals several damage types is one hit.** An Imp's Sting (Piercing
  and Poison) on a dying character cost it two Death Saving Throw failures, four
  on a Critical Hit, and the hit that dropped a character already charged one.
  SRD 5.2 charges one per hit, two on a critical. What a hit causes is now
  decided once, on all its damage: the failure, the remainder that kills
  outright, one Concentration save (it was one per type, each against its own
  DC) and one Undead Fortitude save. Damage an immunity reduced to 0 no longer
  calls for a Concentration save.
- **A Prone monster stands up.** `advance_monster_turn` never spent the "movement
  equal to half your Speed" that ends Prone, so a monster knocked down once
  attacked with Disadvantage, and was attacked with Advantage up close, for the
  rest of the fight. It now rights itself as its turn begins, when it can act and
  its Speed isn't 0. A summon left without a command does too.
- **Hunter's Mark and Hex add their damage to every hit.** Both read "you deal an
  extra 1d6 ... damage to the target whenever you hit it with an attack roll", but
  the 1d6 was dealt once, at the cast, without a hit, and never again. The cast
  now deals none; each weapon or spell attack roll of the caster's that hits the
  creature adds it, doubled on a Critical Hit, until the spell ends, and a moved
  mark takes it along.
- `start_combat` refuses two combatants with one `entity_id` with a `ValueError`.
  They shared a cell, Hit Points and a turn. `nat20-bridge` numbers characters
  who share a name (`char:brom`, `char:brom-2`) where it gave both one id.
- A character who carries two Potions of Healing can drink both in one fight. A
  single-use item (`uses.auto_destroy`) was refused `no_charges_remaining` after
  the first, however many copies `PartyMemberSpec.equipment` listed.
- `nat20-bridge` no longer narrates a normal cast of a spell with the Ritual tag
  as "casts Alarm as a ritual".
- A one-round spell effect outlasts the turn it was cast on. Ray of Frost's
  slower Speed, Sunbeam's Blinded and others ended with the caster's own turn,
  before they could matter.
- Charm Person, Longstrider, See Invisibility and other effects whose data has
  `rounds: 1` beside a duration of a minute or more last that long, not a round.
- A very large area no longer slows a turn down. Placing a Sphinx of Valor's
  500-foot Roar looked at every square within 500 feet, on the map or not, and
  took most of a second each time it was weighed.
- A monster `nat20-bridge` seats moves at its own speed, or its Fly Speed when
  that is higher (the grid has no altitude). Every monster moved 30 ft a turn.
- `nat20-bridge` reports a decided fight: `over` was always `false`, and is now
  `true` once every foe, or everyone on the party's side, is dead or knocked out.
  `/end` still closes the combat.
- A slain monster no longer reads as alive. A monster or NPC reduced to 0 Hit
  Points was listed in `LiveCombatView.dead_ids` while its `Combatant.is_alive`
  stayed `True`, and rules that asked only `is_alive` treated its body as a
  living creature. `is_alive` is now the one stored fact, cleared on every path
  that kills, and `dead_ids` is read from it: `dead_ids` is always exactly the
  `initiative` entries whose `is_alive` is `False`. Both fields keep their name
  and meaning. A dying character (0 Hit Points, rolling death saves) is still
  alive. What a slain monster or NPC no longer does:
  - bar the approach of a creature it had Frightened
    (`MoveFailed(reason="frightened")`);
  - keep Hunter's Mark from moving
    (`CastFailed(reason="target_invalid")` on `move_mark`);
  - give a Rogue on its side Sneak Attack by lying within 5 feet of the target.
- `move_mark` asks whether the marked creature is at 0 Hit Points, as SRD 5.2
  Hunter's Mark does: "If the target drops to 0 Hit Points before this spell
  ends, you can take a Bonus Action to move the mark to a new creature you can
  see within range." A dying character frees the mark too.
- Frightened's Disadvantage applies "while the source of fear is within line of
  sight", for a dead source as for a living one. A character killed outright
  imposed it on the creature it had Frightened even out of sight.
- One cast of Hunter's Mark marked its target twice (two `EffectApplied`), and
  ending or moving the mark removed one copy, so the old target stayed marked.
  A cast resolved every activity the spell carries, its "Move Mark" (the Bonus
  Action of a later turn) included. A cast now leaves out an activity that
  repeats it later: one that expends no spell slot and lands only effects the
  cast itself lands. In the dataset that is four spells, each now resolved
  once per cast, however it is cast (`cast_spell`, readied, a monster's, or
  from an item):
  - Hunter's Mark and Hex: each effect lands once.
  - Eyebite: the target makes one save, not two.
  - Sunbeam: each creature in the Line makes one save and takes its damage
    once, not twice.

  A seeded combat that casts Eyebite or Sunbeam rolls fewer dice than before.
  The later-turn use of Hex, Eyebite and Sunbeam has no intent (`BACKLOG.md`).

- A spell that adds the caster's spellcasting ability modifier, cast by a
  character with no spellcasting ability (a Rogue's or a Barbarian's Cure
  Wounds), is refused `CastFailed(reason="no_spellcasting")` and the turn is
  left exactly as it was. Nine SRD spells do: Arcane Vigor, Conjure Celestial,
  Cure Wounds, Flame Blade, Healing Word, Heroism, Mass Cure Wounds, Mass
  Healing Word and Sorcerous Burst. A `ready` of one is refused the same way:
  it used to raise when the reaction fired. Any other spell of such a
  character still resolves at the flat DC and to-hit, as before.
- A spell with its own ability in `PartyMemberSpec.spell_abilities` resolves
  as before, whatever the class. SRD 5.2 Magic Initiate, and the Elven Lineage
  and Fiendish Legacy traits, say "Intelligence, Wisdom, or Charisma is your
  spellcasting ability" for their spells; a host names the choice there.
- A healing spell cast from an item resolves for every user: a Staff of
  Healing's Cure Wounds and Mass Cure Wounds, the Dragon Orb's and the Necklace
  of Prayer Beads' Cure Wounds. It adds the user's spellcasting ability
  modifier, or +0 for a user with none (SRD 5.2 Spells Cast from Items). It
  raised for everyone, spellcasters included.
- A spell or an item use with a formula the engine evaluates for nobody is
  refused `CastFailed(reason="unsupported_activity")` with nothing spent:
  Delayed Blast Fireball, Phantasmal Killer, Sorcerous Burst and Tsunami, and
  activities of four items (`BACKLOG.md`).
- A multiclass caster whose `class_slug` has no spellcasting ability casts with
  that of its first other class that has one. A Rogue 3 / Cleric 2 with
  `class_slug="rogue"` cast its Cleric spells at the flat DC 10, and raised on
  Cure Wounds.
- Every accepted intent emits exactly one `IntentSubmitted` for its actor,
  before any other event of the call. Three intent types emitted none: `dash`
  (the Action's, Cunning Action's `use_bonus_action`, and `use_feature
  cunning-action` with its Dash activity), `move` and `stand_up`. A host that
  read `IntentSubmitted` as "accepted" took them for refused. `DashTaken`,
  `ActorMoved` and `ConditionRemoved` are unchanged and follow it; a `move`'s
  comes before the opportunity attacks it provokes. No die roll changes. A host
  that counts events, or pins an exact event list, sees one more event for each
  of these intents.
- A character whose death saving throw rolls a natural 20 has its movement for
  that turn, so it can stand up and move. It woke with its Action and Bonus
  Action but 0 feet of movement, and `stand_up` was refused
  `insufficient_movement`. SRD 5.2 sets Speed 0 only "while you have the
  Unconscious condition".
- The same holds whenever Speed 0 ends during a creature's own turn: healing
  above 0 Hit Points, a knocked-out creature woken by Regeneration, a grapple
  escaped with an action still left, or the end of an effect that made it
  Grappled, Restrained, Paralyzed, Petrified or Unconscious. The creature gets
  its effective Speed, less the movement it had already spent that turn.
- A Dash's movement survives a condition gained later in the turn. Any condition,
  effect or Slow mastery that landed on a creature after its Dash cut what it had
  left to its Speed, as if it had not Dashed: a Dashing creature Poisoned with 50
  feet left kept 30, and one hit by a Club's Slow could go 20 feet in all instead
  of 40. What is left is now capped at the creature's Speed plus the same again
  for each Dash of the turn, and what Speed 0 withholds is given back under the
  same cap. A seeded fight where that happens plays out differently from there;
  no other seeded fight changes.
- A dice expression may hold a product. `activities.dice.roll_expr` and
  `roll_damage_part` raised `ValueError: Unsupported binary op in dice
  expression: '*'` on one, so a `use_item` of the Poisoned Darts' level 5-10
  trigger (`(1d3) * 2d6`, also resolved by a use that names no activity) or of
  the Wand of Wonder's Stream of Gems (`1d4 * 10`) raised after the Action,
  and the wand's charge, were spent. Dice on both sides roll the left side
  once and the right side that many times, as SRD 5.2 Poisoned Darts says
  ("struck by 1d3 darts, taking 3 (1d6) Poison damage per dart"); a Critical
  Hit and a die floor act on the right side alone. Any other product
  multiplies the two totals. The left side draws first; an expression without
  a product draws exactly as before. Every other operator still raises.
- A `cast_spell` or a `ready` whose `spell_id`, or a `use_item` whose
  `item_id`, is not in the loaded dataset is refused
  `CastFailed(reason="unknown_content")` before any Action, slot or charge is
  spent, and the turn is kept. It was accepted: it emitted `IntentSubmitted`,
  spent the Action, resolved nothing and ended the turn, with only a log
  warning to say so. An item use that resolves a `cast` activity whose spell
  the dataset does not hold is refused the same way; one bundled item has one,
  the Rod of Alertness (its *Detect Evil and Good*).
- The Retributive Strikes of the Staff of Power and the Staff of the Magi, and
  the *Tsunami* a Ring of Elemental Command casts, resolve. Their formulas read
  the charges left in the item (`@item.uses.value`), which raised `ValueError`
  after the Action and the charges were spent. The value is read before the
  use's own charge is deducted. A strike deals 16 times the staff's charges to
  its wielder, whatever `target_id` names ("you take Force damage"), and 4 or 6
  times to each other creature in the 30-foot Emanation, by the activity chosen.
  The token stays unsupported for a spell cast with a slot, which has no item
  (Delayed Blast Fireball, Tsunami).
- A `use_item` whose `charges_to_spend` would cast the item's spell above level
  9 is refused `CastFailed(reason="invalid_charge_spend")` with nothing spent.
  It spent the charges and the Action and resolved nothing. No bundled item
  reaches that; an item a host defines can (a level 5 cast, no stated maximum,
  a pool of 6 charges or more).
- An `attack` with a Staff of Power or a Staff of the Magi resolves. It fired
  the staff's Retributive Strike save on every swing, which raised `ValueError`
  after the attack was spent and rolled. Breaking the staff is a Magic action,
  taken through `use_item`.
- A Monk with one attack per Attack action (level 1-4) can attack first and make
  its Bonus Unarmed Strike second. The attack ended its turn with the Bonus
  Action unspent. SRD 5.2 Martial Arts sets no order: "Bonus Unarmed Strike. You
  can make an Unarmed Strike as a Bonus Action." The turn now stays open after
  that attack while the Bonus Action is unspent and Martial Arts is active: the
  attack was an Unarmed Strike or used a Monk weapon, and the Monk wears no armor
  and has no Shield. The strike then ends the turn. Flurry of Blows can follow
  the attack too. Every other creature's turn ends as before.
- A dead creature takes no intent but `pass`. A character killed outright by
  massive damage holds no condition, so the gate that refuses an Unconscious one
  let it attack, cast and move on its own turn. The gate now reads
  `Combatant.is_alive`: every other intent raises
  `IntentRejectedError("actor_dead")` with nothing spent or emitted. The same
  holds for a slain party-side ally a host commands, and for a character dead by
  its death saves, whose `attack` was refused `actor_incapacitated` and whose
  `move` was accepted. A dying character is alive and still refused
  `actor_incapacitated`. The bundled SRD text has no rule sentence for instant
  death; it only tells it apart from dying (Relentless Endurance: "When you are
  reduced to 0 Hit Points but not killed outright").
- `advance_monster_turn` decides a monster's turn after its Regeneration, not on
  a copy taken before it. SRD 5.2 Regeneration heals "at the start of each of its
  turns if it has at least 1 Hit Point", and any heal wakes a knocked-out
  creature, so a knocked-out Troll now wakes and acts on that turn, where it
  passed it. A monster Regeneration lifts back over its flee threshold no longer
  flees. A seeded fight with such a monster plays out differently from there; no
  other seeded fight changes.
- A Homunculus's Bite that hits deals its 1 Piercing damage. It raised
  `ValueError: Unparseable dice expression: ''` out of `advance_monster_turn`,
  and out of a `move` that provoked its opportunity attack. The fix is in the
  dataset (`dnd5e-srd-data`).
- A to-hit bonus limited to one kind of attack raises only that kind. An active
  effect carries it under `system.bonuses.{mwak,rwak,msak,rsak}.attack` (melee
  weapon, ranged weapon, melee spell, ranged spell), and the engine read all four
  as one bonus to every attack: a Wand of the War Mage ("you gain a bonus to
  spell attack rolls") raised the holder's sword too. Each key now applies to its
  own kind of attack, as the `.damage` keys already do. An effect with all four
  (Bless, Bane) still adds its bonus once to any attack, with the same dice.
- A creature that Magic Missile kills is no longer reported hit after its death.
  SRD 5.2: "The darts all strike simultaneously", but the stream read damage,
  `Death`, damage. A volley now emits the `DamageApplied` of every dart first,
  then what reaching 0 Hit Points caused (`Death`, `Unconscious` and its
  `ConditionApplied`, `CombatantLeft`, and the concentration a dropped creature
  loses), one creature after the other in the order they were first hit. A
  `ConcentrationCheck` that damage forces stays right after that damage. The same
  holds for a volley cast from an item. Only the order of the events changes: the
  same events, damage, checks, death save failures and dice as before. Attack
  spells and areas report as before.
- An item that states its own area for the spell it casts places that area. The
  Cloak of Arachnida's *Web* is a 40-foot Cube (SRD 5.2: "The web created by the
  spell fills twice its normal area") and the Wand of Fear's *Fear* a 60-foot
  Cone ("Fear (60-foot Cone)"); both placed the plain spell's 20-foot Cube and
  30-foot Cone. A `cast` activity whose `target.override` is set and carries a
  template now places that template, and brings its `range` where `range.override`
  is set, in the submission, its `AreaTargeted` and `preview_area` alike. Whom
  the area affects is still the spell's to say. The Wand of Fear needs the
  matching `dnd5e-srd-data`. Both items now catch creatures they missed, so a
  seeded fight that uses one plays out differently from there.
- A Cloaker's opportunity attack no longer raises `ValueError`. Its Attach
  states the DC to detach it by ability (`check.dc.calculation: "str"`), which a
  check activity now reads as a save activity does: 8 + Proficiency Bonus + that
  ability's modifier. The Flesh Golem's Berserk and the Gelatinous Cube's Engulf
  carry the same form.
- A stat block's attack that adds `@mod` and names no ability resolves when its
  creature is fought as a foe. The Draconic Spirit's Rend and the Giant Insect's
  Poison Jab and Web Bolt raised `ValueError` on the creature's own turn and from
  its opportunity attack. Such an attack now reads Strength, or Dexterity when it
  is ranged, as it already did for a transformed or summoned creature. The
  modifier is still the foe's `attack_bonus`, as for its other numbers.
- An Animated Object fought as a foe slams. Its damage reads the summoning
  spell's level and its caster's modifier (`(@flags.dnd5e.summon.level - 3)d6 +
  @mod + @flags.dnd5e.summon.mod`), and all five sizes raised `ValueError` on their
  own turn and from their opportunity attack. With no caster, a Slam resolves as
  the stat block prints it at the spell's own level 5 (1d4, 2d6 or 2d12) and
  adds no spellcasting modifier.
- An opportunity attack no longer deals at once the damage a stat block's attack
  deals at a later turn's start, nor forces a save it repeats at a turn's end
  (activities whose `activation.type` is `turnStart` or `turnEnd`): the Stirge's
  attached 2d4 Necrotic, the Pit Fiend's 6d6 Poison and the Cockatrice's second
  save. A seeded fight in which one of them makes an opportunity attack plays out
  differently from there.
- The Pit Fiend's opportunity attack no longer raises `ValueError`: its Bite
  forces the Constitution save its stat block states. It needs the matching
  `dnd5e-srd-data`.
- The Air Elemental's turn no longer raises `ValueError` when it uses Whirlwind,
  given the matching `dnd5e-srd-data`.
- A formula error no longer escapes from `advance_monster_turn`, nor from the
  `move` that provokes an opportunity attack, where it left the combat between
  two events. An act of a creature's own that the engine can't evaluate is
  refused as a submitted cast is: one `CastFailed`, naming it in `action_slug`,
  before anything is spent. The monster goes on with its next choice, a legendary
  action with the next entry, and a creature refused its opportunity attack keeps
  its Reaction while the mover walks on. In the bundled data one act is still
  refused, the Night Hag's *Phantasmal Killer*, and she attacks instead.
- The Light property's extra attack was refused
  (`AttackFailed(reason="no_action_economy")`) when both weapons had the same
  slug, so a character with two Shortswords could not make it. SRD 5.2 Light
  asks for "a different Light weapon", and a second Shortsword is one. The
  extra attack now resolves with the same slug when `equipment` lists that
  weapon at least twice. With one copy, or with no `equipment` listed, it is
  still refused, so a host that builds its own `PartyMemberSpec` lists the
  weapon twice. Its cost (the Bonus Action, or none with Nick), its once per
  turn cap and its damage without a positive ability modifier are unchanged.

### Documentation

- `docs/concepts/combat.md` states the event contract of a submitted intent:
  what an accepted intent, a refused one and a creature's own turn emit.

## [0.8.6]

Lockstep patch release with `dnd5e-srd-data` 0.8.6 and `nat20-bridge` 0.8.6.
A character's spell cast from a magic item uses the character's own
spellcasting ability, as SRD 5.2 "Spells Cast from Items" says: "A magic item
may require the user to use their own spellcasting ability when casting a
spell from the item. If the user has more than one spellcasting ability, the
user chooses which one to use with the item. If the user doesn't have a
spellcasting ability, their spellcasting ability modifier is +0 for the item,
and the user's Proficiency Bonus applies." The SRD says an item "may
require" it; the engine applies it by default to every item `cast` activity
with no fixed challenge. 117 cast activities of the dataset's items print no
DC or attack bonus of their own. Most say so (Staff of Fire: "using your
spell save DC"); some name no source at all (Ring of Shooting Stars: "cast
*Faerie Fire* from the ring"), and they get the user's ability too.

### Added

- `ActivityResolutionContext.spell_attack_bonus`: the user's spell attack
  bonus for a spell cast from an item. A top-level `cast` activity with no
  fixed challenge hands it to the spell it casts.
- `ActivityResolutionContext.spell_save_dc_bonus`: the bonus to the spell
  save DC already folded into `spell_save_dc`.
- `build_activity_context` takes an optional `item_user_abilities`: every
  spellcasting ability a character using an item has. `None` (the default)
  leaves the context as before.

### Fixed

- A character's `use_item` of an item `cast` activity with no fixed challenge
  rolled the spell's save against `8 + 2 + max(0, attack_bonus - 2)`, a DC of
  10 when `attack_bonus` was not pinned, and its spell attack at the pinned
  `attack_bonus` or the Proficiency Bonus alone. A Wizard 5 with Intelligence
  18 casting Burning Hands from a Staff of Fire now rolls against DC 15
  (8 + Proficiency Bonus 3 + Intelligence modifier 4), and a spell attack from
  an item rolls at the Proficiency Bonus plus the same modifier. The modifier
  is the user's class spellcasting ability, each class's for a multiclass
  character, or a feat's (`spell_abilities`). The intent carries no choice
  between several, so the engine takes the highest modifier. A user with no
  spellcasting ability adds +0 and the Proficiency Bonus. Spellcasting
  granted by a subclass or a species is not read, so a user whose only
  spellcasting comes from one adds +0 (`BACKLOG.md`). A bonus to the spell
  save DC (`system.bonuses.spell.dc`) or to spell attacks still applies, once.
- An item `cast` activity that forces a casting ability (`spell.ability`,
  Foundry's "Ability to override the creature's normal spellcasting
  ability") sets both the DC and the spell attack from that ability:
  `8 + Proficiency Bonus + its modifier` and `Proficiency Bonus + its
  modifier`. In 0.8.5 the DC ignored it. No dataset item sets it, so this
  reaches only a host-defined item.
- These are unchanged: an item or a host-defined item whose `cast` activity
  states its own DC or attack bonus (`spell.challenge.override`) keeps it
  (Wand of Fireballs DC 15, Circlet of Blasting +5). An item's own `save`,
  `attack`, `damage`, `heal` and `check` activities, weapon attacks,
  `cast_spell`, `use_feature` and monster turns resolve as in 0.8.5. A
  monster's or an NPC's `use_item` keeps its `attack_bonus`-derived DC
  (`8 + attack_bonus` for a monster, `8 + 2 + max(0, attack_bonus - 2)` for an
  NPC) and to-hit (`BACKLOG.md`).

### Migration

A host that pinned `PartyMemberSpec.attack_bonus` (a weapon to-hit) saw that
pin set a character's item-cast save DC (`10 + max(0, attack_bonus - 2)`) and
item spell attack bonus. It no longer reaches either: both come from the
character's spellcasting ability and Proficiency Bonus. The pin still sets
weapon attacks and the `cast_spell` path as before. A host that built a
character without `class_slug`, `classes` or `spell_abilities` sees that
character cast from items at DC `8 + Proficiency Bonus` and to-hit
`+Proficiency Bonus`; give it its class to get its spellcasting ability.
`nat20-bridge` needs no change.

## [0.8.5]

Lockstep patch release with `dnd5e-srd-data` 0.8.5 and `nat20-bridge` 0.8.5.
`use_feature` resolves a short list of feature activities and refuses every
other one with a `CastFailed` reason before any Action, Bonus Action, use or
slot is spent. Each resolved activity is checked against SRD 5.2 values in
`tests/test_feature_activity_conformance.py`, which also pins the refusal of
every other activity of the dataset's feature files, the feature-choice picks
included; the deviations that remain are named in `docs/capabilities.md` and
`BACKLOG.md`.

### Added

- `CastFailedReason` gains `"feature_not_granted"`, `"no_feature_activity"`,
  `"activity_not_selected"`, `"not_in_combat"`, `"unsupported_activity"`,
  `"invalid_slot_level"`, `"nothing_to_regain"` and `"invalid_damage_type"`.
- `PlayerIntent.damage_type` (optional) names the damage type of a feature
  activity that offers a choice: Divine Spark's "Necrotic or Radiant damage
  (your choice)", or Breath Weapon's type for a character built without a
  Draconic Ancestry. A type the activity does not offer, or one other than the
  character's Draconic Ancestry, is refused with `invalid_damage_type`. With
  no type named, the activity's first type applies, as before.
- `PartyMemberSpec.chosen_features` and `Combatant.chosen_features` (with
  `DerivedSheet.chosen_features`): the options picked from feature-choice
  pools, such as an Eldritch Invocation, a Metamagic option or a Goliath's
  Giant Ancestry. `build_party_member` fills them from `selected_choices`, and
  `use_feature` treats them as granted features.
- `PartyMemberSpec.chosen_traits` and `Combatant.chosen_traits` (with
  `DerivedSheet.chosen_traits`), filled from the new `selected_choices` token
  `dr:<damage type>`: a damage resistance picked from a species trait choice,
  the Dragonborn's Draconic Ancestry. It grants that resistance, and Breath
  Weapon deals that type. A token outside the species' trait choices, or more
  than the choice allows, raises `ValueError`.
- `build_activity_context` takes optional `damage_type_choices` and
  `healing_minimums` (`ActivityResolutionContext.healing_minimums`: the fewest
  Hit Points a heal activity restores, by activity id).
- Font of Magic resolves. Creating Spell Slots (a Bonus Action) spends the
  Sorcery Points the SRD table gives for `PlayerIntent.slot_level` and adds a
  slot of that level, refused with `invalid_slot_level` above level 5 or below
  the table's minimum Sorcerer level. Converting Spell Slots (no action)
  expends a slot of `slot_level` and regains that many Sorcery Points, no more
  than were expended; it is refused with `no_slot` without such a slot and
  with `nothing_to_regain` (an engine choice, not SRD text) when no point is
  expended.
- `use_feature cunning-action` with its Dash, Disengage or Hide `activity_id`
  takes that action as the `dash`, `disengage` or `hide` intent does with
  `use_bonus_action=True`.
- A feature activity that acts on another creature is refused before anything
  is spent: with `target_invalid` when it names no creature, one not in the
  combat, a dead one, or (Divine Spark, Bardic Inspiration: "another
  creature") its user; with `out_of_range` beyond its range (30 feet and sight
  for Divine Spark, 60 feet for Bardic Inspiration, which needs no sight, 5
  feet for Lay on Hands: "you can touch a creature").

### Changed

- `use_feature` resolves these activities and refuses every other one with
  `unsupported_activity` (or `not_in_combat` for one that takes a minute or
  longer or happens at a rest): Rage, Second Wind, Action Surge, Bardic
  Inspiration, Channel Divinity's Divine Spark (Heal and Save), Lay on Hands
  (Heal and Remove Poison), Flurry of Blows, Wholeness of Body, Wild Shape,
  Font of Magic (both conversions), Cunning Action (Dash, Disengage, Hide),
  Fast Hands' Sleight of Hand and Breath Weapon (Cone and Line). Most of the
  activities now refused spent their cost and did nothing, raised `ValueError`
  after spending, or resolved something the SRD does not say (a hit rider with
  no hit, a Channel Divinity option without its use, Turn Undead on a creature
  that is not Undead); `BACKLOG.md` lists them by group. A host that invoked
  one of them gets the `CastFailed` instead. Those that did part of their
  rules text in 0.8.4 are listed under Behaviour removed.
- Breath Weapon replaces one attack of the Attack action, as SRD 5.2 says
  ("When you take the Attack action on your turn, you can replace one of your
  attacks with an exhalation"): it starts the Attack action if none is under
  way and spends one of its attacks, so a character with Extra Attack keeps
  its other attack. One exhalation per Attack action: a second one in the
  same Attack action is refused with `no_action_economy`, nothing spent. It is
  not a Magic action, so Action Surge's extra action can pay for it, and that
  Attack action may hold one exhalation of its own. With no attack left it is
  refused with `no_action_economy`. In 0.8.4 it took the whole Action.
- Cunning Action's Hide (the `hide` intent with `use_bonus_action=True`, or
  its `use_feature` activity) spends the Bonus Action and needs Cunning Action,
  as Dash and Disengage do. In 0.8.4 it spent nothing. The plain Hide is
  unchanged, and still costs nothing (`BACKLOG.md`), so Cunning Action's Hide
  costs a Bonus Action the plain Hide does not.
- Rage: entering Rage ends the barbarian's Concentration and drops any spell
  it readied (the armed reaction is removed; its slot was not spent), and a
  `cast_spell` or a `ready` of a spell while raging is refused with
  `no_spellcasting` ("No Concentration or Spells. You can't maintain
  Concentration, and you can't cast spells.").
- Healing restores nothing to a dead creature (one in `dead_ids`), and a
  resolution reports no `HealingApplied` or `TempHpApplied` on one (a spell's
  slot is still spent). In 0.8.4 a heal brought a creature that had died back
  to life, with its Unconscious condition removed; the engine has no way back
  from death yet (`BACKLOG.md`).
- A heal never takes Hit Points away: a total below 0 (a heal plus a negative
  modifier) restores 0, and Wholeness of Body restores at least 1 ("minimum
  of 1 Hit Point regained"). In 0.8.4 a negative total lowered the target's
  Hit Points.

### Behaviour removed

These activities did part of their SRD 5.2 text in 0.8.4 and are now refused
with `unsupported_activity`, nothing spent. A host that relied on them loses:

- Innate Sorcery: the +1 to the spell save DC for 1 minute (0.8.4 applied it
  to every spell rather than to Sorcerer spells only, never gave the Advantage
  on Sorcerer spell attack rolls, and put the effect on the creature
  `target_id` named when there was one), with a use and the Bonus Action
  spent.
- Divine Sense: a Channel Divinity use and the Bonus Action spent, and a
  marker effect with no rules effect.
- Stonecunning: a use and the Bonus Action spent, and a marker effect; no
  Tremorsense was given.
- Fast Hands' Thieves' Tools: a Bonus Action Dexterity check without the
  Proficiency Bonus a Rogue's tool proficiency gives (made by the creature
  `target_id` named when there was one); the engine holds no tool proficiencies
  yet (`BACKLOG.md`). Fast Hands' Use an Object spent the Bonus Action alone.
- Favored Enemy: a use and the Bonus Action spent to apply the Hunter's Mark
  effect without a slot, together with an immediate Force damage roll that
  Hunter's Mark does not deal (its extra damage comes "whenever you hit it
  with an attack roll").

### Fixed

- A `use_feature` refused at the feature gate emitted nothing, so a host
  reading events saw no refusal. It now emits `CastFailed`:
  `feature_not_granted` for a feature the creature's classes, subclass,
  species and picks do not grant at its level (or one absent from the data),
  `no_feature_activity` for a feature with no activity, `activity_not_selected`
  for a feature with several activities and no valid `activity_id`.
- Divine Spark's save raised `ValueError` after its Action and use were
  spent. Its DC is now the spell save DC of the class that grants the feature
  ("the DC equals the spell save DC from this class's Spellcasting feature").
- Lay on Hands' Remove Poison spent 5 points and left Poisoned in place. It
  now ends Poisoned, at any Hit Points, and is refused with `target_invalid`,
  nothing spent, on a creature that is not Poisoned or is dead.
- Divine Spark, Lay on Hands and Bardic Inspiration spent their use and
  budget when they named no creature, one not in the combat, or a dead one;
  see Added.
- Breath Weapon always dealt Acid damage and Divine Spark always Necrotic.
  Breath Weapon now deals the Draconic Ancestry's type, and Divine Spark the
  type `PlayerIntent.damage_type` names.
- A self-only feature activity (Second Wind, Rage, Wholeness of Body) applied
  to the creature `target_id` named. It now always affects its user, and so
  does a feature's ability check (Fast Hands' Sleight of Hand).
- `use_feature cunning-action` spent the Bonus Action and did nothing; see
  Added.

### Migration

A host that treated a `use_feature` with no `CastFailed` as a success must
handle the new reasons above, and must expect `unsupported_activity` for the
feature activities refused (see Changed and Behaviour removed). A refusal on
the `use_feature` path emits one `CastFailed`, with the turn, the budget and
every pool unchanged. Two refusals are not `CastFailed`, as before: an intent
from a creature whose turn it is not, or one that is Incapacitated, raises
`IntentRejectedError` like any other intent, and Cunning Action's Dash,
Disengage and Hide, which run as the `dash`, `disengage` and `hide` intents,
keep those intents' `IntentRejectedError` refusals (for example
`no_action_economy` once the Bonus Action is spent). Divine Spark must name a
creature other than its user; a host that used it to heal the cleric gets
`target_invalid`. A host that sends Breath Weapon expecting the turn to end
must now end it (or make the remaining attack). A host that builds characters
itself passes picks in `chosen_features` and the Draconic Ancestry in
`chosen_traits` (`dr:<type>`), or names the type on the intent. A host that
casts with a slot created by Font of Magic reads it from
`LiveCombatView.spell_slots_by_entity`; no event reports the new slot or
regained points (`BACKLOG.md`). The slot is combat state like any other, and
SRD 5.2 says it "vanishes when you finish a Long Rest". `nat20-bridge` needs
no change: an intent response carries every engine event as it is, so its
HTTP clients receive a refusal as a `cast_failed` event with the new
`reason`, in the events and the narration, under status 200, and its intent
body accepts `damage_type` as it accepts every `PlayerIntent` field.

## [0.8.4]

Lockstep patch release with `dnd5e-srd-data` 0.8.4 and `nat20-bridge` 0.8.4.
Closes the remaining path of the 0.8.3 attunement fix.

### Fixed

- An attack with a weapon that requires attunement, by a creature not attuned
  to it, now deals only the first entry of the weapon's own `damage_parts`.
  0.8.3 removed the extra parts on the weapon's attack but kept every entry of
  `Weapon.damage_parts`, so a host-defined weapon with a second part there
  (1d6 Piercing plus 1d6 Lightning, say) still dealt it to an unattuned
  wielder, on its turn and on an opportunity attack. An attuned wielder, and a
  weapon that does not require attunement, deal every part as before. No
  corpus weapon has more than one damage part.

## [0.8.3]

Lockstep patch release with `dnd5e-srd-data` 0.8.3 and `nat20-bridge` 0.8.3.
An item that requires attunement now gives its magic in combat only to a
creature attuned to it (SRD 5.2 Attunement: "Without becoming attuned to an
item that requires Attunement, you gain only its nonmagical benefits").

### Added

- `PartyMemberSpec.attuned_items` (default `()`) and `Combatant.attuned_items`:
  the slugs of the items a character is attuned to. `build_party_member` fills
  it from `CharacterBuildSpec.attuned_items`.
- `CastFailedReason` gains `"not_attuned"`.

### Fixed

- An attack with a weapon that requires attunement, by a creature not attuned
  to it, now swings the mundane weapon: no `magical_bonus` on the attack roll
  or damage, no extra damage parts, attack bonus or riders from the weapon's
  own attack, and its damage is not magical. This applies on the creature's
  turn and to its opportunity attacks, for corpus and host-defined weapons
  alike. A magic weapon that does not require attunement is unchanged.
- A `use_item` of an item that requires attunement, by a creature not attuned
  to it, is refused with `CastFailed(reason="not_attuned")` before any Action,
  Bonus Action or charge is spent.

### Migration

A host that builds `PartyMemberSpec` itself must list the attuned items in
`attuned_items`; otherwise a character loses the magic of every item it carries
that requires attunement (a Sun Blade's +2, a Wand of Fireballs' Fireball). A
host that uses `build_party_member` passes them in
`CharacterBuildSpec.attuned_items`, which `derive_sheet` already validates.

## [0.8.2]

Lockstep patch release with `dnd5e-srd-data` 0.8.2 and `nat20-bridge` 0.8.2.
Fixes a `ValueError` that 0.8.1 introduced when a Potion of Flying is used.

### Fixed

- An effect rider whose change reads the recipient's Speed
  (`@attributes.movement.walk`) now resolves to the walking Speed of the
  creature the effect lands on instead of raising `ValueError` after the
  intent was paid for. Drinking a Potion of Flying (which raised since 0.8.1)
  grants the drinker a Fly Speed equal to its Speed; Oil of Slipperiness's
  Cover Creature, Freedom of Movement, Spider Climb and Master of Myriad
  Forms' Aquatic Adaptation resolve the same way. The engine carries the
  resolved fly, swim and climb Speeds on the active effect; movement does not
  read them yet.

## [0.8.1]

Lockstep patch release with `dnd5e-srd-data` 0.8.1 and `nat20-bridge` 0.8.1.
Six fixes to how items resolve in combat. No API is removed; a host sees
different events where the old behaviour was wrong: a weapon swing no longer
fires the weapon's activated abilities, a Bonus Action item keeps the turn, and
an item's own save uses the item's DC.

### Fixed

- An `attack` with a weapon now resolves only its attacks and the riders its
  hit triggers; a weapon's activated abilities (Trident of Fish Command's
  Dominate Beast, Mace of Terror's Wave of Terror) fire only through
  `use_item`, which spends their charge.
- A `use_item` whose activity activates as a Bonus Action (Potion of Healing)
  now spends the Bonus Action and keeps the turn; a second Bonus Action that
  turn is refused with `CastFailed(reason="no_action_economy")`.
- An item's own `save` activity on `use_item` now rolls against the DC it
  states (a flat formula, or an ability calculation such as Acid's 8 +
  Dexterity modifier + Proficiency Bonus) instead of the user's spell save DC.
  An item's `cast` activity without a fixed DC still uses the user's spell DC.
- An item activity's effect riders now resolve from the item's own passive
  effects: a failed save (or any save when the rider's `on_save` is set)
  applies the referenced effect and its conditions to the target, with its
  duration.
- A `speed.walk.bonus` `add` change on a combatant's active effects now raises
  its walking Speed and movement budget for as long as the effect lasts;
  Speed-0 conditions, Exhaustion and the Slow mastery still apply on top.
- An untagged `damage.bonus` active-effect change (no
  `applicable_action_types`) now adds once to the damage of every attack roll
  that hits, weapon or spell, like its untagged `attack.roll.bonus`
  counterpart; weapon-tagged bonuses still apply to weapon swings only.

### Changed

- `configure_lib_loader` documents that a host may change an overlay's contents
  between combats while the installed loader object stays the same.
- `build_activity_context`'s `is_feature_invocation` parameter is renamed
  `activities_state_own_dc`, and `ActivityResolutionContext` gains
  `spell_save_dc` and `passive_damage_bonus`.

## [0.8.0]

Lockstep release with `dnd5e-srd-data` 0.8.0 and `nat20-bridge` 0.8.0. The
engine's floor rises to `dnd5e-srd-data>=0.8.0` (the dataset itself does not
change); `nat20-bridge` requires both at `>=0.8.0`.

An additive minor release: encounter members that fight on the party's side,
a host-chosen target on a monster's turn, SRD 5.2 knock-outs, item casts that
place their spell's area, a monster closing walk that honours occupancy, a
`move` that takes a detour, and a wall index for walled grids. Every new name
and field is defaulted, and a payload stored under 0.7.0 still validates. A
host that matches `CombatEvent` exhaustively handles the new `KnockedOut`;
`docs/migration/v0.7-to-v0.8.md` has every step and every moved seeded pin.

### Added

- **`EncounterMemberSpec.side`** and **`Side`** (`dnd5e_engine.specs`) —
  `"encounter"` (the default) or `"party"`: a party-side member joins
  `party_ids`, fights the encounter side and is fought by it, and dies at 0
  Hit Points as a monster does. `start_combat` raises `ValueError` unless at
  least one member fights on the encounter side.
- **`advance_monster_turn(..., target_id=None)`** — the creature the acting
  monster attacks or targets with a stat-block cast, legendary actions
  included. An id outside the monster's own target pool, or any id on a
  summon's turn, raises `IntentRejectedError("target_invalid")` before the
  turn starts, with nothing rolled, spent or emitted.
- **`PlayerIntent.knock_out`** — SRD 5.2 Knocking Out a Creature: every melee
  hit of the `attack` that would drop a creature to 0 Hit Points leaves it at
  1, Unconscious. Refused with the new `knock_out_not_melee` rejection reason,
  before anything is spent, unless every attack the intent resolves is a
  melee attack.
- **`KnockedOut`** and **`DamageApplied.knock_out`** (`dnd5e_engine.events`):
  `KnockedOut(target_id, attacker_id)` joins the `CombatEvent` union.
- **`KnockOutRecord`** (top level) and **`CombatOutcome.knock_outs`** — the
  creatures still knocked out when the combat ended, in knock-out order.
- **`LiveCombatView.knocked_out_ids`** and **`LiveCombatView.deaths`** — the
  creatures knocked out now, and the deaths so far with their killers.
- **`ActivityResolutionContext.knock_out`** and **`knock_out_exempt_ids`**, the
  same keywords on `build_activity_context`, `apply_damage(knock_out=...)` and
  **`is_melee_attack`** (`dnd5e_engine.activities.attack`).
- **`dnd5e_engine.testing.rng_factory`** — a test-support context manager
  that scripts or records every die a combat opened inside it draws,
  Initiative included. Process-wide for the block; not for production code.
- **nat20-bridge**: `POST /v1/combat` takes `allies` (monster slugs seated on
  the party's side); `/advance-monster` takes an optional
  `{"target_id": ...}` body; an intent body takes `knock_out`; the view
  reports `party_ids`, `encounter_ids`, `knocked_out_ids` and `deaths`; a
  knock-out narrates as a line. `target_invalid` and `knock_out_not_melee`
  answer 409.

### Changed

- **A `move` takes a detour**: a move to an adjacent cell whose direct step
  crosses a wall or cuts a blocked corner walks the shortest legal route
  around, priced and provoking like any route. `MoveFailed(reason=
  "blocked_path")` now means no route exists, and a detour that costs more
  than the movement left is `insufficient_movement`.
- **The monster AI's closing walk honours occupancy**: it passes through
  allies, never ends on another creature and never enters an enemy's cell,
  stopping on a free cell in range with line of sight. It walks before it
  Dashes, the Dash priced to the cell it stops on; with no reachable free cell
  in range it walks as far as it can and stops on a free cell, and with no
  route it stays put. A walk with no creature in the way is unchanged.
- **An item that casts a spell targets as that spell**: a `use_item` whose one
  resolved activity is a `cast` places the spell's area (`AreaTargeted`) and
  reads a scaling count (Magic Missile's darts) at the item's cast level; too
  many `target_ids` is refused before any charge is spent. A spell with an
  attack roll still places no area.
- **`DeathRecord.killer_id` names the creature that dealt the killing
  damage**, whoever's turn it was: an opportunity attack's reactor, a
  legendary action's monster, a summon, a construct's caster. It used to name
  the creature whose turn it was. `Combatant.last_damaged_by` follows the same
  source.
- **XP is divided among surviving characters only**, and a foe still knocked
  out at the end is worth its XP, as a dead one is.
- **`ended_reason` counts a knocked-out creature as out of the fight**; a
  standing party-side ally keeps the party in it, so a combat closed after
  every character has died while an ally stands reads `forced` (or `flee`),
  not `defeat_tpk`.
- **Wall segments are indexed by the cells they touch**: a step or sight test
  reads only nearby walls, so its cost no longer grows with the wall count.
  Every answer is unchanged.
- `end_combat` and `LiveCombatView.final_outcome` return a copy of the kept
  outcome each time.

### Fixed

- A character already Unconscious from an effect that drops to 0 Hit Points
  emits the `Unconscious` dying marker, as any character at 0 Hit Points does,
  and no longer wakes at 0 Hit Points when that effect ends.

## [0.7.0]

Lockstep release with `dnd5e-srd-data` 0.7.0 and `nat20-bridge` 0.7.0. The
engine now depends on `dnd5e-srd-data>=0.7.0` (it reads `Feat.repeatable` and
the canonical feat slug in `Background.starting_feat_slug`, and its areas rely
on the corrected area data); `nat20-bridge` requires both at `>=0.7.0`.

A breaking minor release: **C24 — grid movement and reactions** (opportunity
attacks and monster flee on the grid, resolved through the activity context),
**C25 — the zone graph and the duplicate concentration `SaveRolled` removed**
(`GridScene` is the only spatial backend), **C26a and C26b — areas of effect**
for every intent kind and for monsters, **C27 — monster senses and the
condition clauses**, **C28 — feats** (the background's Origin feat, Alert,
Savage Attacker, Grappler and Magic Initiate) and **C29 — bridge parity**,
closed out by **C30** (the 0.7.0 floors). A host passes `grid_scene=`, reads
`ConcentrationCheck` and handles the new `AreaTargeted` event;
`docs/migration/v0.6-to-v0.7.md` has every step and every moved seeded pin.

### Added

- **`PartyMemberSpec.opportunity_attack_weapon_id`** — the weapon a character
  makes its opportunity attacks with; `start_combat` raises `ValueError` for a
  slug that names no melee weapon (C24).
- **`GridTopology.reachable_cells(start, budget_ft, *, avoid=())`** — every cell
  reachable within a movement budget, with its cost and the cell its cheapest
  route enters it from (C24).
- **`PlayerIntent.excluded_target_ids`** — the creatures an area "of your
  choice" spares; `()` spares nobody. Refused with `target_invalid` where the
  intent resolves no area of your choice, or for an id not in the combat
  (C26a).
- **`AreaTargeted`** and **`AreaShape`** (`dnd5e_engine.events`) — each placed
  area of effect: its shape, size, origin and aim, and the creatures it
  affects and spares (C26a).
- **`best_aim`**, **`AreaAim`** and **`AIM_DIRECTIONS`** (`dnd5e_engine.areas`) —
  where a creature that aims for itself places an area: the most enemies minus
  allies, never itself (C26b).
- **`expand_action_to_parts`** (`dnd5e_engine.activities.monster_actions`) — a
  monster action's activities, each with the stat-block action it comes from
  (C26b).
- **`EncounterMemberSpec.senses`** — a foe's special senses; `None` (the
  default) takes its template's (C27).
- **`CONDITION_GRANTED_IMMUNITIES`** and **`granted_condition_immunities`**
  (`dnd5e_engine.rules.conditions`) — the immunities a condition grants:
  Petrified's to Poisoned (C27).
- **`fear_source_in_sight`** on `conditions_grant_disadvantage_on_ability_checks`
  and `project_passive_check_modifiers` — Frightened's line-of-sight gate for
  ability checks (C27).
- **`PartyMemberSpec.spell_abilities`** and **`slotless_casts`** (also on
  `DerivedSheet` and `Combatant`) — the ability each of a character's spells
  is cast with, and the spells it casts once without a slot (C28).
- **The `magic-initiate:` choice token** — one Magic Initiate's spell list,
  ability, cantrips and level 1 spell (`MagicInitiatePick`) (C28).
- **`recover_slotless_casts`** and **`SLOTLESS_CAST_COUNTER_PREFIX`**
  (`dnd5e_engine.rest`) — a Long Rest restores a spell cast without a slot
  (C28).
- **`Combatant.feats`**, **`Combatant.savage_attacker_spent_this_turn`** and
  **`SpellcastingAbility`** (`dnd5e_engine.types.combat`) (C28).
- **`CombatInstance.initiative` takes `None`**: `build_party_member` passes it
  through, so `start_combat` rolls a built character's Initiative with its
  derived Dexterity and Alert; `0` stays the default (C29).
- **nat20-bridge**: the intent body takes every `PlayerIntent` field and the
  build every `make_build_spec` keyword; the view reports `seed`, `turn`,
  `summons`, `transformations`, `constructs` and each row's `initiative`;
  `--max-combats` caps the live combats (C29).

### Changed

- **Opportunity attacks fire on the grid, for every walk** (C24): a
  character's or host-driven foe's `move`, the monster AI's closing walk and
  its flee. Reach-based (Chebyshev) from both sides; Disengage suppresses them
  from either side; the Charmed reactor spares its charmer; the walk stops at
  0 HP or Speed 0, or where a Push mastery hit carries the mover off, keeping
  its unspent movement.
- **`ActorMoved` splits at a provoking step** of a `move` intent, so the
  opportunity attack lands between the run before it and the rest (C24).
- **Opportunity attacks resolve through the activity context** (C24): the
  character's weapon (the new field, else its first melee weapon, else an
  Unarmed Strike) or the creature's stat-block attack, with cover, Fighting
  Styles, Martial Arts, proficiency, enchantments, weapon mastery, Sneak Attack
  and the target's readied Shield. `AttackRolled` and `DamageApplied` values
  change accordingly.
- **Sneak Attack's once-per-turn flag clears at every turn start** (C24).
- **Monsters flee on the grid** to the reachable, unoccupied cell farthest from
  their nearest enemy; an Incapacitated monster takes no flee stance (C24).
- **`start_combat(grid_scene=...)` is required** (C25): `grid_scene=None` raises
  `ValueError`, before any combat state exists.
- **`dnd5e_engine.orchestrator.__all__` exports `GridScene`** in place of
  `SceneTopology` and `ZoneEdge` (C25).
- **Rage**: an enemy's concentration check no longer counts as a saving throw
  the barbarian forced (C25).
- **nat20-bridge**: a concentration save narrates as its own
  `concentration_check` line (C25).
- **Areas of effect resolve for every intent kind** (C26a): a feature's or an
  item's area (a Breath Weapon, the Pipes of Haunting) catches the creatures
  in it, not only the named target. "Each enemy" or "each ally" keeps that
  side; an area "of your choice" spares the actor's side when it harms and
  the other side when it heals; "up to N creatures" takes the creatures named,
  else the first N; Phantasmal Force affects the one creature it names. An
  unaimed cone, cube or line from a feature or item is refused before its use
  is spent. An attack roll is never an area.
- **A template the engine can't map affects its named target only** (C26a),
  where it used to fall back to the creatures on one cell.
- **nat20-bridge**: an area narrates as one line naming whom it catches and
  spares (C26a).
- **Monsters aim their own areas** (C26b): a stat-block action, a stat-block
  spell and a legendary action with an area resolve against the creatures in
  it — a creature at 0 Hit Points included, with only a choice or counted
  area sparing the monster's charmer — placed where it affects the most
  enemies minus allies and never the monster itself, from where the monster
  stands; a Sphere centres on a foe it can see within range. Each placed area
  emits `AreaTargeted`. An area that would affect no enemy is not an option
  that turn: the monster takes its next action, spell or legendary action.
- **A Multiattack resolves an area it uses against that area** and spends a
  Recharge action it uses when it fires; an action it uses "if available"
  sits out while it isn't (C26b).
- **A templated monster takes its stat block's senses**, and its condition
  immunities while its spec lists none (C27): it sees in Darkness, through
  Blinded with Blindsight, and an Invisible creature within its Blindsight or
  Truesight, for its attacks, its opportunity attacks, its own Dodge and Hide.
- **Frightened's Disadvantage on ability checks needs its source in sight**,
  as its attack-roll half did; **Poisoned and Frightened impose Disadvantage on
  Hide's Stealth check and on escaping a grapple** (C27).
- **Frightened's "can't willingly move closer" holds whether or not its source
  is in sight** (C27).
- **Petrified resists Poison damage instead of being immune to it** (C27):
  `project_passive_damage_modifiers(["petrified"])` lists no immunity.
- **`LiveCombatView.initiative[*].conditions` lists one entry per effect
  imposing a condition**, mid-combat as seeded stacking already did;
  `active_conditions` stays deduplicated (C27).
- **`derive_sheet` adds the background's Origin feat** to `DerivedSheet.feats`,
  and raises `ValueError` for a feat taken twice that isn't repeatable and for
  an Epic Boon taken at an Ability Score Improvement below character level 19
  (C28).
- **Alert, Savage Attacker and Grappler apply in combat** (C28): Alert adds
  the Proficiency Bonus to an engine-rolled Initiative; Savage Attacker rolls
  a weapon's damage dice twice on the first weapon hit of each turn and keeps
  the higher roll; a Grappler has Advantage against a creature it grapples.
- **Magic Initiate's spells are cast with their chosen ability**, and its
  level 1 spell once without a slot before a slot is spent; a countered
  slotless cast is still spent, as SRD 5.2 Counterspell spares only a slot
  (C28).
- **nat20-bridge**: the engine rolls a combat's Initiative from the combat's
  own generator — the same values for a build whose Dexterity nothing
  adjusts, a background's increase and Alert counted — so every later roll
  moves (C29).
- **nat20-bridge (breaking)**: an intent body's unknown key is refused with
  422, as is an unknown `intent_type`; an intent the engine can't resolve, an
  empty side, or a side the grid can't seat is 422, not 500 (C29).
- **nat20-bridge**: at most 16 combats stay live, and starting one more ends
  the least recently used, which then answers 404; each response reports only
  its own request's events (C29).
- **nat20-bridge**: a summon narrates by its name, and its joining and
  leaving as lines (C29).
- **nat20-bridge**: the 404 detail reads `unknown or expired combat: '…'`,
  and a build without a class answers 422 with a string `detail`, not
  FastAPI's error list, on `/v1/party/validate` and `/v1/combat` (C29).

### Deprecated

- **`ZoneTransit`** — never emitted; it stays in the `CombatEvent` union so a
  host that imports it keeps working, and a later breaking release removes it
  (C25).

### Removed

- **The zone-graph backend** (C25): `start_combat(scene_zones=...)`,
  `SceneTopology` and `ZoneEdge` (from `dnd5e_engine`, `dnd5e_engine.specs` and
  `dnd5e_engine.orchestrator`), and `dnd5e_engine.testing.ZoneGraph`. Pass
  `grid_scene=GridScene(...)`; `docs/migration/v0.6-to-v0.7.md` has the porting
  recipe.
- **The concentration `SaveRolled` twin** (C25): a damage-triggered
  concentration save emits `ConcentrationCheck` alone.
- **nat20-bridge (breaking)**: `member.attack_bonus` in the
  `/v1/party/validate` response, always `0`; to-hit is per weapon (C29).

### Fixed

- An opportunity attack on a Prone creature beyond 5 ft now has Disadvantage
  (C24).
- A failed concentration check no longer stands in for the failed save behind a
  condition's end-of-turn repeat save (C25).
- A readied Shield no longer fires on a monster's save action (C26b).
- A spent Recharge action a Multiattack uses no longer resolves: the
  Doppelganger's Unsettling Visage (C26b).
- A Multiattack whose description offers alternatives repeats only an attack it
  names: the Djinni no longer conjures three whirlwinds (C26b).
- A Multiattack description is no longer cut short at an item whose id starts
  with a capital letter (C26b).
- A Multiattack's fallback join no longer repeats a Recharge or X/Day action,
  nor an area it can't place on an enemy: the Aboleth's Dominate Mind, the
  Ancient Gold Dragon's Fire Breath, and its Weakening Breath beyond 90 feet
  (C26b).
- A creature immune to Grappled or Prone (the Ghost) is no longer grappled or
  shoved Prone; the save still rolls (C27).
- A Petrified creature is immune to the Poisoned condition, an effect that
  brings both included, and a Poisoned it already had imposes no Disadvantage
  (C27).
- A condition two effects impose now outlives the first one's ending by a
  successful end-of-turn save or by concentration ending; previously it
  ended with the first effect (C27).
- After a `ConditionRemoved`, `active_conditions` now keeps a condition
  that another live effect still imposes, so the two condition stores
  agree (C27).
- `escape_grapple` from a creature whose Grappled stores no escape DC (a
  seeded Grappled, or one another effect keeps after the grapple ends) is
  refused with `target_invalid` before the Action is spent, instead of
  raising `AssertionError` (C27).
- nat20-bridge: `/v1/roll`, `/v1/check` and `/v1/combat` no longer reseed the
  process-global `random`, which concurrent requests raced; a combat's first
  attacks no longer repeat its Initiative d20s; a combat never ended no
  longer keeps a collector task and an event log (C29).

## [0.6.0]

Lockstep release with `dnd5e-srd-data` 0.6.0 and `nat20-bridge` 0.6.0. The
engine now depends on `dnd5e-srd-data>=0.6.0` (it reads the typed monster
traits and `spellcasting_ability`, the legendary pool sizes, and now-filled
`Monster.ac` values for every monster); `nat20-bridge` requires both at
`>=0.6.0`.

Core-mechanics **foundations** (F1 actor stat projection, F2 unified d20 test,
F3 turn lifecycle) and clusters **C12 — conditions enforced**, **C13 —
concentration lifecycle**, **C14 — action economy** (Dodge, Help, Hide,
Extra Attack, two-weapon fighting, Grapple/Shove/`stand_up`, engine-rolled
initiative with Surprise, and opportunity attacks through the shared d20
primitive), **C15 — attack rules** (weapon proficiency, range tiers,
thrown weapons, Ranged Attacks in Close Combat, Heavy, versatile grip,
damage attribution, crit-at-0-HP, Loading, and all eight 2024 weapon
masteries), **C16 — grid AoE targeting** (typed-template enumeration with
line-of-effect, creature cover, multi-cell grid movement and forced
movement), **C16b — vision & light** (scene lighting/obscurement and the
`_combatant_can_see` composite gating Dodge, Ranged Attacks in Close Combat,
Opportunity Attacks, Hide and Frightened), **C17 — spell slots, rests and
upcasting** (per-class/
multiclass/Pact Magic slot derivation, rest-based slot recovery and
Exhaustion reduction, upcast target-count scaling, Counterspell/readied-cast
slot+range gating, and out-of-combat Ritual resolution), **C18 — monster
action economy** (Recharge, Regeneration, Legendary Actions, Legendary
Resistance, stat-block spellcasting, and the remaining `MonsterTraitMechanic`
consumers), **C19 — character derivation** (`derive_sheet`/`DerivedSheet`,
`build_party_member` explicit-wins merge, `CheckSpec` Jack of All Trades /
Reliable Talent), **C20 — class feature mechanics** (Fighting Style feats,
Martial Arts, Flurry of Blows and the Focus economy, Action Surge, Bardic
Inspiration on attack rolls, Rage's end conditions, Lay on Hands' pool,
feature-gated Cunning Action, every corpus limited-use cap, and live
multiclass), **C21a — summons foundations** (every concentration spell
concentrates; Magic Weapon; Spiritual Weapon's caster-owned force; Wild Shape
and Polymorph as stat-block swaps with Temporary Hit Points; stat-block attack
commands) and **C21b — roster summons** (Summon Dragon's Draconic Spirit joins
the initiative order right after its caster, takes the Dodge action unless
commanded, and leaves at 0 Hit Points or with its caster's concentration),
closed out by **C23** (a bounded live-combat registry, sorted
`ActiveEffect.statuses`, three rules corrections and the 0.6.0 floors).
Nothing public is removed or renamed, but C19 reshapes two
existing `CombatInstance` fields — `ac` and `attack_bonus` widen from
defaulted `int`s to `int | None = None`, matching `hp_max`/`hp_current`/
`base_speed` — and every other new field across this release is optional
and defaults to the pre-0.6 behaviour.
C12/C14/C15/C17/C18 do change *results* for hosts that carry conditions,
exhaustion, turn-keeping attacks, weapon proficiency/mastery data, casters,
or monsters with a recharge/limited-use/legendary action or a
newly-consumed trait on a combatant; C19 changes results for hosts that
build through `build_party_member` and leave `ac`/`attack_bonus`/`hp_max`/
`hp_current`/`base_speed` unset (now derived instead of defaulted), or that
rely on the save/skill/weapon proficiencies it now derives.
C20 changes results for raging barbarians, Rogue 1s taking a Bonus-Action
Dash, any creature without Cunning Action sent a `disengage` with
`use_bonus_action=True` (now refused with
`IntentRejectedError("no_action_economy")` where it used to spend the Action),
newly capped features and unarmed strikes, for hosts that send `classes`,
`feats` or `fighting_style`, and wherever an effect makes a concentrating
caster or a grappler Incapacitated.
C21a changes results wherever a concentration spell applies no concentration
effect of its own (it now concentrates, so an earlier concentration ends and
later damage draws a Constitution save), for readied concentration spells,
for Magic Weapon, Wild Shape and Polymorph intents that name no weapon or
form (now refused before anything is spent), and for a host-driven attacker
with Pack Tactics (it now gets its Advantage).
C21b changes results only where a summon is in play: a Summon Dragon cast
seats a creature, or is refused before anything is spent when it has no legal
space; a `ready` that names it is refused; and foes may attack the creature.
Behavioural deltas (and the fixtures they move) are enumerated in
[`docs/migration/v0.5-to-v0.6.md`](../../docs/migration/v0.5-to-v0.6.md).

- **Action economy (C14).** Extra Attack reads a caster's granted
  `extra-attack` / `two-extra-attacks` / `three-extra-attacks` feature slugs
  (highest tier wins, never summed) into a per-Action `attacks_remaining`
  counter; a turn now keeps going after a main-hand attack until that
  counter — and any open two-weapon-fighting Bonus Action window — is spent
  (`LiveCombatView.turn: TurnCombatView`). A Light main-hand weapon opens a
  same-turn off-hand Bonus Action swing (SRD 5.2 §Two-Weapon Fighting). Dodge,
  Help (assist-an-attack-roll flavor) and Hide (DC 15 Stealth, cover/
  obscurement gate, Invisible-while-hidden) now have live dispatch handlers.
  New `IntentType` members `"grapple"`, `"shove"`, `"stand_up"`,
  `"escape_grapple"` resolve the Unarmed Strike Grapple/Shove options, the
  SRD 5.2 "Ending a Grapple" escape check and standing from Prone at half
  Speed. `PlayerIntent.shove_push: bool = False` picks the shover's Prone-or-
  push outcome. `PartyMemberSpec.initiative` / `EncounterMemberSpec.initiative`
  widen to `int | None`: `None` rolls an engine `d20 + DEX modifier` (spec
  order, before all other combat draws), with Disadvantage from the new
  `is_surprised: bool = False` field or a seeded incapacitated-implying
  status. Opportunity attacks now roll through `roll_d20_test` like every
  other attack, picking up condition/Dodge/Exhaustion sources.

- **Concentration lifecycle (C13).** The damage-triggered save DC is capped at
  the SRD 5.2 maximum of 30. A new concentration cast cascades the drop of the
  caster's prior concentration effect (SRD "the moment you start casting…").
  Concentration now ends on death and on gaining any Incapacitated-implying
  condition. New `IntentType` member `"drop_concentration"`: a voluntary,
  turn-keeping drop that costs no action economy. Concentration spells now
  expire at their maximum typed duration (1 minute = 10 rounds, …) at the
  caster's turn end via the new `engine:concentration-expiry` turn hook, with
  `EffectExpired(reason="duration")`. `LiveCombatView.concentration_chain`
  projects the caster-keyed ownership map for hosts.

- **Attack rules (C15).** Weapon proficiency is a real gate: a host that never
  sets `PartyMemberSpec.weapon_proficiencies` is assumed proficient (the unset
  sentinel — legacy behaviour, byte-identical); an explicit (possibly empty)
  list enforces proficiency by the weapon's category or slug, omitting
  Proficiency Bonus (never subtracting it) when unproficient. Attack range now
  has three tiers — normal, a middle disadvantage tier beyond normal range
  (`"range:long"`), and beyond max range is rejected — and a melee weapon with
  the Thrown property can now attack at range using its throw bands (both were
  previously flatly rejected). Ranged Attacks in Close Combat (SRD 5.2):
  disadvantage when a living, sighted, non-Incapacitated hostile is within 5
  ft of the attacker (`"ranged_in_melee"`). Heavy weapons impose disadvantage
  on a wielder with a raw Strength score below 13 — this and the Vex/Sap
  mastery riders below all ride the same `"trait"` advantage-source token.
  `PlayerIntent.two_handed: bool = False` selects a Versatile weapon's
  two-handed damage die on a melee swing. `DamageApplied` gains `source_id`
  (weapon slug / synthesized activity id / `"mastery:<slug>"`; spell/save/heal
  damage paths still report `None`, a C17+ seam) and `is_crit`; a critical hit
  against a target already making death saves now counts as two failures (SRD
  §Damage at 0 Hit Points). Loading weapons cap at one fired shot per actor
  per turn (`AttackFailed(reason="weapon_already_fired")`, gated ahead of the
  Charmed-target gate). All eight 2024 weapon masteries are live: Graze
  (miss-damage), Topple (Con save vs. `prone`, honoring condition immunity),
  Vex (a 2-round Advantage grant against the same target), Sap (a
  Disadvantage mark on the target until the source's next turn), Slow (a
  flat, non-stacking −10 ft Speed penalty, cleared at the source's next turn
  start), Push (a full 10 ft forced move via `push_combatant`; the "Large or
  smaller" size gate is unmodelled), Cleave (a deterministic, once-per-turn
  chained attack against the nearest eligible living hostile within 5 ft of
  the first target and within reach) and Nick (the off-hand extra attack
  spends no Bonus Action — SRD 5.2 lets it ride the Attack action instead).

- **Spell slots, rests and upcasting (C17).** `spellcasting.py` derives
  per-class Spellcasting slots (`derive_spell_slots`), multiclass slots
  (`derive_multiclass_slots`, per-class half/third rounding summed, SRD
  §Multiclassing) and Pact Magic (`derive_pact_slots`,
  `derive_multiclass_pact_slots`); `CharacterBuildSpec.classes: dict[str,
  int]` is the multiclass carrier, reconciled with the existing
  `class_slug`/`level` single-class fields. `resolve_long_rest` restores
  Spellcasting/Pact Magic slots and reduces Exhaustion by 1 (floored at 0);
  `resolve_short_rest` restores only Pact Magic (SRD's only
  Short-Rest-recovering slot pool). A Magic Missile-shaped cast now scales
  its DART COUNT, not just its damage dice, via `target.affects.count` /
  `spellcasting.resolve_target_count` and `PlayerIntent.target_ids`. An
  armed Counterspell/readied-cast reaction is now gated on slot
  availability at its readied level and, for Counterspell, its own 60 ft
  range with line of sight — an ineligible reactor's reaction is skipped,
  not consumed. A new `SpellCast` event carries component/material
  metadata (never enforced) on every PC cast path. `PlayerIntent.
  as_ritual` + `spellcasting.resolve_ritual_cast` resolve Ritual-tagged
  spells out-of-combat only; an in-combat ritual cast is rejected
  (`CastFailedReason` gains `"ritual_in_combat"`). An **upcast** Magic
  Missile previously over-rolled its single dart (`Nd4+1`, reading the
  corpus's empty `scaling.mode` as whole-mode scaling); it now rolls
  `1d4+1` once per cast and applies it to N darts, changing the RNG draw
  count for that one path (base-level Magic Missile is unaffected). See
  the migration guide for the full behavioural-delta list, including the
  Magic Missile event-count change and the `build_party_member`
  empty-pool fallback.

- **Monster action economy (C18).** A living monster's driven turn now
  runs legendary-pool reset, Recharge rolls (`RechargeRolled`, gates a spent
  recharge action until it succeeds) and Regeneration (unconditional — the
  bundled corpus trait text carries no suppression clause) before action
  selection; a dead monster runs none of them.
  `activities/monster_actions.py::rank_monster_actions` ranks a live
  recharge action first, a Spellcasting action whose N/Day offensive spell
  still has a use left second (it casts that spell, not an at-will one),
  `multiattack` third, then everything else (at-will spells included).
  Stat-block monster spellcasting now selects and casts: the spell book
  comes from the compendium uuids already in the data, the save DC and the
  spell attack bonus use the monster's own `Combatant.spellcasting_ability`
  (new dataset field `Monster.spellcasting_ability`) against its own
  ability score + proficiency bonus, and `SpellCast` is now emitted on the
  monster path too. Legendary Actions: `advance_monster_turn(handle, *,
  legendary=True, actor_id=...)` spends one legendary action from a pool
  that refills at the start of the creature's own turn
  (`LegendaryActionUsed`; pool size from the new dataset field
  `Monster.legendary_action_uses`, 3 for every bundled legendary monster).
  Legendary Resistance: a per-day pool (never reset at turn start) sized
  from the new dataset field `Monster.legendary_resistance_uses` (3, 4 or
  6); a new top-level `resolve_legendary_resistance(handle, entity_id) ->
  int` pre-arms a conversion of the entity's next failed save — every save
  path in the engine honors it, including the Grapple/Shove Unarmed Strike
  save and the damage-triggered concentration check — and emits
  `LegendaryResistanceUsed` after the converted `SaveRolled`. Five more `MonsterTraitMechanic`
  values are now consumed: Pack Tactics (attack advantage from an adjacent,
  non-Incapacitated ally), Sunlight Sensitivity (attack disadvantage via
  the new `GridScene.sunlight: bool = False` scene flag), Undead Fortitude
  (a CON save to hold at 1 HP instead of dropping to 0, live-path
  included), Swarm (no HP or temp HP gain) and Legendary Resistance itself.
  Corpus damage resistances/immunities now hydrate from the monster
  template when a host leaves both fields empty, unconditionally (no
  "nonmagical attacks" qualifier, matching SRD 5.2 stat blocks). `Combatant.
  has_fled: bool = False` persists a fleeing monster's stance across turns,
  and `ended_reason`/`CombatEnded.reason` can now actually be `"flee"` when
  every living foe has fled. See the migration guide for the full
  determinism-affecting delta list — a seeded replay reaching a monster
  turn with a recharge action, an unspent N/Day spell, a legendary action or
  a newly-consumed trait diverges from that point on.

- **Class feature mechanics (C20).** The four SRD 5.2 Fighting Style feats
  apply: Defense (+1 AC from `derive_sheet` while armor is worn), Archery (+2
  to Ranged-weapon attack rolls, on top of a pinned `attack_bonus`), Great
  Weapon Fighting (a 1 or 2 on a damage die counts as a 3, with no extra draw,
  for a weapon held in two hands and so never beside a Shield) and Two-Weapon
  Fighting (the Light off-hand swing keeps its ability modifier). Martial
  Arts: an unarmored, shieldless monk's Unarmed Strike or
  Monk weapon rolls the Martial Arts die when it beats the weapon's own, uses
  DEX when higher (the Grapple and Shove DC too), and gets a Bonus Unarmed
  Strike; Flurry of Blows spends 1 Focus Point for the next two Unarmed
  Strikes (three with Heightened Focus). Action Surge grants one extra action
  — never a Magic action, one surge per turn — counted on
  `LiveCombatView.turn.extra_actions_remaining`, and a `special`-activation
  feature that resolves nothing by itself (Action Surge, Sacred Weapon) costs
  no Action. A Bardic Inspiration die is redeemed on a failed attack roll
  (`PlayerIntent.redeem_granted_die`). Rage ends at the end of the
  barbarian's next turn unless an attack roll against an enemy, an enemy's
  saving throw or a Bonus Action (`use_feature rage` again, no use spent)
  extends it, and it ends at once on the Incapacitated condition, however it
  is applied; a Barbarian 15's Persistent Rage needs no extension and ends
  early only on Unconscious. Lay on Hands' Heal draws
  `PlayerIntent.pool_points` from a pool of five times the Paladin level.
  Cunning Action's Bonus-Action Dash and Disengage read the feature at the
  Rogue's own level (Rogue 2), not `class_slug`. Every corpus
  `uses.max` (`@prof`, `max(1, @abilities.<ab>.mod)`,
  `N * @classes.<class>.levels`) now caps its feature, and an invocation
  spends its activity's `consumption.targets` cost.
  `PartyMemberSpec.classes` carries a multiclass character's per-class levels
  into combat: features, scale values and `@classes.<class>.levels` per class.
  See the migration guide for every delta and the determinism notes.

- **Summons foundations (C21a).** Every concentration spell concentrates: one
  that applies no concentration effect of its own (Spiritual Weapon, a Hold
  Person every target saved against, a Polymorph whose save succeeded) leaves
  a caster-held anchor effect, on a turn, a monster's cast or a readied cast.
  Four SRD 5.2 sources on an allowlist resolve. Magic Weapon enchants the
  weapon `PlayerIntent.weapon_id` names (+1/+2/+3 to hit and damage, magical,
  on top of a pinned `attack_bonus`; a recast ends the old one; never an
  Unarmed Strike). Spiritual Weapon places a caster-owned force that attacks
  at once and, as a Bonus Action on later turns, moves up to 20 feet and
  attacks again (`attack` with `spell_id`); it ends with its concentration,
  and no monster casts it (BACKLOG). Wild Shape and Polymorph swap in the Beast
  stat block `PlayerIntent.form_id` names, checked before anything is spent
  (the Beast Shapes table; a Challenge Rating up to the target's), with
  ordinary Temporary Hit Points — the Druid level, or the form's Hit Points.
  Wild Shape ends on reuse, Incapacitated, death or a Bonus-Action leave;
  Polymorph with its concentration, when its Temporary Hit Points are gone
  (the rest of that hit landing on the creature) or with the combat (its grant
  stays out of `CombatOutcome.residual_temp_hp`). A transformed creature can't
  cast, ready or release a readied spell, or make a weapon attack; it attacks
  with its form's actions through `PlayerIntent.stat_block_action_id` (or on
  its own monster turn) at the form's real ability scores and Proficiency
  Bonus, with the form's Multiattack count. See the migration guide for every
  delta.

- **Roster summons (C21b).** Summon Dragon seats a Draconic Spirit in an
  unoccupied space its caster can see within 60 feet (`target_zone_id`, else
  the nearest free cell), in the initiative slot right after its caster at the
  caster's count, with the spell's numbers: AC 14 + the slot level, HP 50 + 10
  per slot level above 5, the caster's Proficiency Bonus, and half the slot
  level (round down) of Rends per Attack action at the caster's spell attack
  bonus for 1d6 + 4 + the slot level. `advance_monster_turn` has it take the
  Dodge action when uncommanded (a pass when it can't act); a host commands
  each Rend through `stat_block_action_id`, and any other attack, Grapple,
  Shove or spell it is commanded is refused before anything is spent. Its
  allegiance is its caster's, but it never enters `party_ids` or
  `encounter_ids`, and `CombatOutcome` holds no Hit Points, XP or death of its
  own, though a `DeathRecord.killer_id` can name it (resolve it through
  `CombatantJoined.origin_caster_id`). It leaves at 0 Hit Points — no death,
  no XP — or when its caster's concentration ends; if it was the current
  actor, the turn passes on once the intent or legendary action that removed
  it has resolved, and a turn it left during its own intent ends with
  `TurnEnded`. See the migration guide for every delta.

### Added

- **`activities/actor_stats.py`** — the per-actor D20-test modifier projection
  (SRD 5.2 §D20 Tests / §Proficiency). `save_modifier(combatant, ability)` and
  `check_modifier(combatant, ability, skill=None)` return a typed
  `D20Modifier(ability, ability_mod, proficiency, expertise, total)`;
  `ability_modifier_of` / `proficiency_bonus_of` / `skill_ability` are the
  supporting primitives.
- **`activities/d20.py`** — the single SRD 5.2 D20 Test primitive.
  `roll_d20_test(rng, modifier, sources, *, forced_natural=None) -> D20Result`
  with a typed `AdvantageSources(advantage, disadvantage)` and
  `resolve_mode(...)` implementing the SRD's cancel-to-normal rule. Normal mode
  still consumes exactly one RNG draw, so pre-0.6 seeded streams are unmoved.
- **`dnd5e_engine.AdvantageSource`** (new top-level export) — the closed
  `Literal` naming *why* a roll had advantage/disadvantage (`flag`,
  `condition:self`, `condition:target`, …), carried on the roll events.
- **Roll-breakdown fields on the roll events.** `AttackRolled`, `SaveRolled`,
  `CheckRolled` and `ConcentrationCheck` gained `natural` (the die kept after
  advantage/disadvantage), `modifier` (the flat bonus) and `sources`, plus
  `advantage` on `SaveRolled` / `CheckRolled` / `ConcentrationCheck`. All
  optional; hosts that ignore them are unaffected.
- **`TurnPhase(phase, actor_id, round_number)` event** — marks each
  `round_start` / `turn_start` / `turn_end` boundary immediately before that
  phase's hooks run. It is a marker event with no mechanical payload; renderers
  should skip event types they do not recognise.
- **`turn_lifecycle.py`** — the `TurnLifecycle` hook registry
  (`register` / `unregister` / `run`) that the single turn-advance path drives.
  Every "at the start/end of a turn" rule registers here instead of being
  open-coded into the advance path.
- **Timed effect expiry.** Effect durations in `seconds` (materialised as
  `ceil(seconds / 6)` rounds), `turns`, and `flags["until_end_of_next_turn_of"]`
  now expire, alongside the pre-existing `rounds` counter.
- **Proficiency fields on `PartyMemberSpec` and `Combatant`** —
  `save_proficiencies`, `skill_proficiencies`, `skill_expertise`,
  `weapon_proficiencies`, plus `Combatant.proficiency_bonus_override` (monsters
  carry their template's CR-derived bonus). All default to empty / `None`, so a
  host that sets none reproduces pre-0.6 behaviour exactly.
- **`test_capability_matrix.py::test_status_rows_match_code_probes`** pins
  `docs/capabilities.md` status rows to grep-level code probes, in both
  directions.
- **Conditions enforced (C12).** `rules/conditions.py` gains
  `d20_test_penalty`, `exhaustion_level_of`, `project_speed`,
  `conditions_block_actions`, `conditions_auto_crit_within_5ft`,
  `SPEED_ZERO_CONDITIONS` and `AUTO_CRIT_WITHIN_5FT_CONDITIONS`;
  `conditions_grant_advantage_on_attack` accepts keyword-only `distance_ft`,
  `grappler_id` and `target_id` (the Prone and Grappled rows).
  `SpatialTopology.distance_ft(a, b)` is a new Protocol method implemented by
  both backends. `ActivityResolutionContext` gains `target_distance_ft`,
  `attacker_grappler_id` and `d20_test_penalty`. New reasons on existing
  closed sets: `IntentRejectedError` `"actor_incapacitated"`,
  `MoveFailed.reason="speed_zero"`, `AttackFailed` / `CastFailed`
  `"target_is_charmer"`. No new event class and no new top-level export.
- **Grid AoE targeting (C16).** `_expand_aoe_target_list` enumerates the typed
  template (`sphere` / `cone` / `line` / `cube` / `cylinder`; Foundry `radius`
  = emanation, `circle`, `square` mapped) via `GridTopology.cells_in_template`
  and drops cells without line of effect from the point of origin (SRD 5.2
  §Point of Origin). New `PlayerIntent.direction: tuple[int, int] | None`
  aims cones, lines and cubes (defaults to caster → named target).
- **Creature cover.** `GridTopology.cover_between(a, b, occupied_cells=())`
  — every other live combatant on the line grants half cover; blocked cells
  grant total cover and block sight (`has_line_of_sight`). A `cover_cells` tag
  on the **target's own** cell now counts (the origin's still never does); a
  creature on a `"total"` cover cell is therefore untargetable.
- **AoE cover is measured from the point of origin** (SRD 5.2 §Cover), not from
  the caster: the AoE cast path threads the resolved template origin
  (`_aoe_cover_origin`) into the per-target cover map.
- **Multi-cell `move` intent — grid backend only.** `_handle_move` paths with
  `GridTopology.shortest_path` (walls block, no diagonal corner-cutting,
  enemies impassable, allies passable, no ending in an occupied cell) and
  charges each leg's `edge_distance`; new `MoveFailed.reason` members
  `unreachable`, `occupied`, `blocked_path`. The legacy zone graph keeps its
  pre-0.6 single-adjacent-step contract, `not_adjacent` rejection included.
- **Forced movement.** `orchestrator.push_combatant(live, target_id,
  origin_cell, distance_ft)` and the `CombatantMoved(forced=True)` event;
  `activities/forced_movement.py` wires Thunderwave's push.
- **Vision & light (C16b).** `GridScene.lighting`, `default_lighting`,
  `obscurement_cells` (`LightLevel` / `Obscurement` Literals) and
  `GridTopology.can_see(a, b, senses)`; `ActivityResolutionContext.target_unseen`
  / `attacker_unseen_by` feed the `unseen` `AdvantageSource` both directions.
- **Vision & light consumers (C16b).** A new composite predicate,
  `orchestrator.py::_combatant_can_see(live, viewer, target)`, folds Blinded
  (viewer; only blindsight in range sees through it) and Invisible (target;
  blindsight or truesight in range, with line of sight, sees it) — never
  darkvision — on top of `GridTopology.can_see`.
  It now backs every SRD 5.2 "can see" conjunct outside the raw `unseen`
  attack-roll row: Dodge's "if you can see the attacker" attack-disadvantage
  half (both the regular-attack context sites and opportunity attacks),
  Ranged Attacks in Close Combat's "enemy who can see you", the Opportunity
  Attack "creature that you can see" trigger (both PC↔monster directions — a
  sight-blocked reactor spends no Reaction), Hide's "out of any enemy's line
  of sight" gate (skipped only when the hider's own cell already carries
  Three-Quarters/Total cover), and Frightened's line-of-sight gate. The
  Invisible "can somehow see you" carve-out is threaded through
  `rules/conditions.py::conditions_grant_advantage_on_attack`'s new
  keyword-only `attacker_invisibility_pierced` / `target_invisibility_pierced`
  parameters (default `False`, preserving pre-C16b behaviour); Frightened's
  attack-roll disadvantage gets a matching `fear_source_in_sight` keyword.
  New `SpatialTopology.light_on_cell(cell) -> LightLevel` reports per-cell
  light, so a dark cell now also satisfies Hide's "Heavily Obscured" gate
  (SRD 5.2 glossary: "An area of darkness is Heavily Obscured"). New
  `MoveFailed.reason` member `"frightened"`: a `"move"` intent that would
  bring the mover strictly closer to a visible, known, living fear source is
  now rejected (SRD 5.2 "You can't willingly move closer to the source of
  fear"). `AttackRolled` gains additive `advantage_sources` /
  `disadvantage_sources: list[AdvantageSource]` fields — the directional
  split of `sources` — so a mutual-unseen swing now reports `["unseen"]` on
  each list instead of the old `sources = ["unseen", "unseen"]` merge
  (`sources` itself is unchanged).
- `SaveBlock.ignore_cover` is honoured when present (`roll_save(...,
  ignore_cover=)`); the dataset field itself ships with C22.
- **C22 dataset consumers.** `Combatant.trait_mechanics` (hydrated from the
  monster template's typed `special_abilities[].mechanic`): **Magic
  Resistance** now rolls saving throws against spells with Advantage
  (`AdvantageSource` gains `"trait"`). `roll_save(..., ignore_cover=)` +
  `SaveBlock.ignore_cover` — Sacred Flame's target gets no cover bonus.
  `apply_damage(..., magical=)` — a magic weapon's (`Weapon.magical`) or a
  spell's Bludgeoning/Piercing/Slashing damage overcomes resistance to
  *nonmagical* B/P/S; `Combatant.physical_resistances_nonmagical_only`
  (also on `EncounterMemberSpec`, default `True`) makes the qualifier explicit.
  Save-path target cover is hydrated for templated spell casts; when an AoE's
  origin cell IS the target's cell, the new `GridTopology.cover_on_cell` reads
  the tag on that cell (`cover_between` itself is unchanged — its target-cell
  walk shipped with C16). Multiattacks for the five opaque-key monsters
  resolve to their exact attack mix.
- **`dnd5e_engine.spellcasting` (C17)** — pure SRD 5.2 spell-slot tables and
  derivations, zero I/O. `derive_spell_slots(class_slug, progression,
  level)`, `derive_pact_slots(level)`, `multiclass_caster_level(classes)`,
  `slots_for_caster_level(caster_level)`, `effective_caster_level(
  progression, level)`, `resolve_target_count(count_formula, *,
  cast_level=)` (a restricted `ast`-walker roll-data evaluator — never
  `eval`), `count_scales_with_cast_level(count_formula)`,
  `spell_component_metadata(spell)`, `resolve_ritual_cast(spell, *,
  prepared, ritual_adept=False) -> RitualCast`, and the `SPELL_SLOT_TABLE`
  / `PACT_SLOT_TABLE` constants. `derive_spell_slots`, `derive_multiclass_
  slots`, `derive_pact_slots`, `resolve_ritual_cast` and `RitualCast` are
  new top-level `dnd5e_engine` exports.
- **`build_spec.derive_multiclass_slots` / `derive_multiclass_pact_slots`**
  — project `CharacterBuildSpec.classes` through a `loader` (explicit or the
  lazy default `get_lib_loader()`) into a Spellcasting/Pact Magic pool;
  `build_party_member` calls both to fill an empty `CombatInstance.
  spell_slots`/`pact_slots`.
- **`PartyMemberSpec.pact_slots` / `CombatInstance.pact_slots` /
  `LiveCombatView.pact_slots_by_entity`** — the Pact Magic pool, all
  defaulting to `{}` and mirroring the existing `spell_slots` shape.
- **`PlayerIntent.target_ids: tuple[str, ...] | None`** — explicit
  multi-target aiming for a count-scaled cast (Magic Missile darts);
  `PlayerIntent.as_ritual: bool = False` — request a Ritual cast (rejected
  in-combat).
- **`resolve_short_rest(..., *, pact_slots=None, pact_slot_max=None)`** and
  **`resolve_long_rest(..., *, spell_slots=None, spell_slot_max=None,
  pact_slots=None, pact_slot_max=None, exhaustion_level=None)`** — all
  keyword-only, all default `None`. `RestOutcome` gains `spell_slots`,
  `pact_slots`, `exhaustion_level`, each populated only when its matching
  input pair was supplied.
- **`SpellCast` event** — `actor_id`, `spell_id`, `slot_level`, `ritual`,
  `components`, `material`, `material_consumed`, `material_cost_gp`.
  Emitted after the slot gate on every PC cast path (on-turn, readied
  reaction, Counterspell). `CastFailedReason` gains `"ritual_in_combat"`.
- **Monster action economy surface (C18).** New events: `RechargeRolled
  (monster_id, action_slug, roll, threshold, succeeded)`,
  `LegendaryActionUsed(actor_id, action_slug, uses_remaining)`,
  `LegendaryResistanceUsed(actor_id, uses_remaining)`. New top-level
  function: `resolve_legendary_resistance(handle, entity_id) -> int`.
  `advance_monster_turn` gains keyword-only `legendary: bool = False`,
  `actor_id: str | None = None`. New `types.combat.MonsterActionUses`
  dataclass (`recharge_spent`, `uses_remaining`). `Combatant` gains
  `legendary_actions_max` / `legendary_actions_remaining` /
  `legendary_resistances_max` / `legendary_resistances_remaining` /
  `has_fled: bool = False` / `spellcasting_ability: str | None = None`.
  `LiveCombatView` gains `monster_action_uses_by_entity`,
  `legendary_actions_by_entity`, `legendary_resistances_by_entity` (a new
  `views.MonsterActionUsesView` projects the first). `GridScene.sunlight:
  bool = False` — a whole-scene Sunlight Sensitivity flag. All additive
  with defaults reproducing pre-0.6 behaviour.
- **Class feature surface (C20).** `PlayerIntent.pool_points: int | None`,
  `PlayerIntent.redeem_granted_die: GrantedDie | None`;
  `PartyMemberSpec.classes: dict[str, int]`, `.feats: tuple[str, ...]`,
  `.fighting_style: FightingStyle | None`; `Combatant.classes`,
  `.fighting_styles`, `.worn_armor`, `.shield_equipped`,
  `.flurry_strikes_remaining`, `.extra_actions_remaining`,
  `.action_surge_used_this_turn`; `TurnCombatView.extra_actions_remaining`;
  `types.combat.FightingStyle` / `WornArmor`;
  `ActivityResolutionContext.scaling_value` / `martial_arts` / `granted_die` /
  `granted_die_rolls` and the matching `build_activity_context` keywords;
  `build_scale_values(classes=)`; `roll_damage_part(die_floor=)`; the pure
  `rules/uses.py` (`UsesRollData`, `evaluate_uses_formula`).
  `EffectExpiryReason` gains `"expended"`, `"not_extended"` and
  `"incapacitated"`; `AttackFailed.reason` gains `"no_granted_die"`. All
  additive, with defaults that reproduce the pre-C20 behaviour.
- **Summons foundations surface (C21a).** `PlayerIntent.form_id: str | None`,
  `PlayerIntent.stat_block_action_id: str | None`; `views.ConstructView`,
  `views.TransformView`, `LiveCombatView.constructs` / `.transformations`; the
  pure `activities/conjuration.py` (`CONJURATION_ALLOWLIST`, `ConjurationKind`,
  `TransformSource`, `ConjurationCarrier`, `ConstructRequest`,
  `TransformRequest`, `ENCHANTED_WEAPON_FLAG`, `TRANSFORM_FORM_FLAG`,
  `enchant_weapon`, `ConstructSpec`, `CONSTRUCTS`, `construct_attack_activity`,
  `StatBlockMagnitudes`, `WildShapeTier`, `WILD_SHAPE_TIERS`,
  `wild_shape_tier`, `uses_summon_roll_data`, `TransformRider`,
  `TRANSFORM_RIDERS`); `ActivityResolutionContext.conjuration` /
  `construct_requests` / `transform_requests` / `weapon_enchantment_to_hit` /
  `stat_block_magnitudes` and the matching `build_activity_context` keywords;
  `extra_flags=` on `apply_activity_effects` and
  `passive_effect_to_active_effect`; `build_context.spell_attack_magnitudes`;
  `monster_actions.multiattack_count`. `CastFailedReason` gains
  `"invalid_form"` and `"no_spellcasting"`, `AttackFailed.reason`
  `"action_unavailable"`, `EffectExpiryReason` `"temp_hp_depleted"`. All
  additive, with defaults that reproduce the pre-C21a behaviour; no event type
  is added and `dnd5e_engine.__all__` is unchanged.
- **Roster summons surface (C21b).** `events.CombatantJoined(entity_id, name,
  stat_block_slug, origin_caster_id, spell_id, initiative_count,
  after_entity_id, zone_id, hp_max, ac)`, `events.CombatantLeft(entity_id,
  reason)` and `events.CombatantLeftReason` (`"concentration_drop"`,
  `"spell_ended"`, `"zero_hp"`); both classes join the `CombatEvent` union and
  `ALL_COMBAT_EVENT_TYPES`. `views.SummonView`, `LiveCombatView.summons`. In
  `activities/conjuration.py`: `SummonSpec`, `SUMMONS`, `SummonRollData`,
  `evaluate_summon_formula`, `summon_attack_count`, `summon_magnitudes`,
  `SummonRequest`, the `"summon"` member of `ConjurationKind`, and
  `StatBlockMagnitudes.attack_bonus` / `.attack_damage_bonus`;
  `ActivityResolutionContext.summon_requests`. All additive, with defaults
  that reproduce the pre-C21b behaviour; `dnd5e_engine.__all__` is unchanged.

### Changed

- **Saving throws apply real modifiers.** All three save paths (activity saves,
  the damage-triggered concentration check, the end-of-turn repeat save) now add
  `ability modifier + proficiency bonus (if proficient)` for all six abilities,
  where v0.5 projected DEX only and the two orchestrator paths rolled a raw d20.
  Monster ability scores, save/skill proficiencies and proficiency bonus hydrate
  from `monster_template_slug`.
- **Ability checks apply the actor projection** and fold the
  `abilities.check` / `abilities.skill` / `abilities.<ab>.save` (and Foundry-native
  `system.bonuses.abilities.*`) effect-change families, where
  `build_activity_context` previously hard-coded `check_modifiers={}`.
- **Activity attack rolls honour advantage/disadvantage**: attacker
  `flags.advantage.attack` / `flags.disadvantage.attack` effects plus the
  condition-derived sources, cancelling per SRD §Advantage and Disadvantage.
  Opportunity attacks still roll flat `normal`.
- **Every d20 in the engine goes through `roll_d20_test`** — attacks, saves,
  ability/skill checks, death saves and the concentration check.
- **`ConcentrationCheck` is now emitted** for the damage-triggered concentration
  save. *Transitional:* the legacy `SaveRolled(ability="con")` for the same roll
  is emitted alongside it until v0.7; a host that counts saves must filter one
  of the pair out.
- **`D20Result.first`** is the first die drawn, deliberately not named
  `natural` — `AttackRolled.natural` is the *kept* die (the one the natural-20
  crit / natural-1 fumble test reads).
- Turn advancement runs through one shared path, so every boundary rule fires
  in a single, registration-ordered place.
- **The SRD 5.2 conditions now have teeth (C12)** — the Incapacitated
  action/bonus/reaction gate, Speed 0, exhaustion's `-2 × level` on every D20
  Test (death saves included) and `-5 ft × level` Speed, the Prone and Grappled
  attack rows, auto-crit within 5 ft of a Paralyzed/Unconscious target, the
  Charmed target restriction (on the monster turn path as well as the player's
  — a charmed monster will not select its charmer), and Unconscious at 0 HP —
  including a Character *hydrated* into combat already at 0 HP — with
  massive-damage instant death plus one death-save failure per damaging hit
  while down. Four SRD condition rows remain unenforced and the capability row
  stays `⚠️ Partial`; see `docs/capabilities.md` and `BACKLOG.md`.
- **`conditions_grant_disadvantage_on_ability_checks` /
  `project_passive_check_modifiers` changed their answer for two slugs**
  (both PyPI-live): `exhaustion` no longer reports disadvantage (SRD 5.2
  replaced the 2014 rule with the numeric penalty), and `frightened` now does.
  See the migration guide.
- **Condition immunity is honoured by the state folds, not only the event.**
  A status on a creature listed in `Combatant.condition_immunities` no longer
  lands on `Combatant.conditions` or `active_conditions` — neither through the
  `start_combat` effect seed nor the runtime `EffectApplied` fold, which
  previously unioned it in behind the already-suppressed `ConditionApplied`.
  Before C12 that was near-cosmetic; with the gates above it decided whether an
  immune creature could act at all.
- **`ConditionApplied` / `ConditionRemoved` now materialise on
  `Combatant.conditions`**, so a condition applied mid-combat reaches every
  condition consumer (a Topple-proned target is attacked at advantage in
  melee). Reviving from 0 HP leaves the creature Prone: `ConditionRemoved`
  (`unconscious`) followed by `ConditionApplied` (`prone`).
- **The two orchestrator-level save paths** (the concentration check and the
  end-of-turn repeat save) now honour the condition projections: STR/DEX
  auto-fail, Restrained DEX disadvantage and the exhaustion penalty.
  Effect-derived `passive_save_bonus` (Bless/Bane) on these two paths is
  still unenforced; see `BACKLOG.md`.
- Walls now block movement as well as sight; `edge_distance` returns `None` for
  an illegal step. On the grid, `ActorMoved` carries the whole intent's distance
  (one event per `move`); the zone backend still emits one per step.
- **`start_combat(grid_scene=...)` raises `ValueError`** when a combatant's
  `zone_id` is out of bounds or blocked, instead of silently seating them on an
  unusable cell.
- **A main-hand attack keeps the turn (C14)** when `attacks_remaining > 0`
  after the swing, or when a two-weapon-fighting off-hand window is still
  open; the turn ends only once neither condition holds. A subsequent swing
  in the same Attack action no longer re-pays the Action: only the
  first swing hard-gates on `action_available`, and an exhausted
  `attacks_remaining` on a later swing is a turn-KEEPING `AttackFailed`
  rather than the "no Action" rejection every other Action-costed intent
  raises. `AttackFailed` / `CheckRolled` (Hide, `escape_grapple`) /
  `SaveRolled` (Grapple, Shove) / `CombatantMoved` (Shove's push option) are
  new observable events on these paths; see the migration guide for the
  exact keep-turn predicate and draw discipline.
- **A monster with no `monster_template_slug` now attacks.** The legacy
  evaluator that used to swing template-less monsters was retired without a
  replacement, so they silently passed every turn; `_synthesize_attack_from_legacy_fields`
  now builds one typed `AttackActivity` per turn from the spec-level
  `attack_bonus` / `damage_dice` / `damage_type` fields (unparseable dice
  still no-op). Hosts with template-less monster party members will see them
  start attacking; seeded streams containing a template-less monster's turn
  move.
- **Weapon proficiency gates the Proficiency Bonus on an attack roll (C15).**
  `Combatant.weapon_proficiencies: list[str] | None` — `None` (the field
  never explicitly set on `PartyMemberSpec`) assumes proficient with every
  weapon; an explicit list, even empty, is enforced by weapon category or
  slug. Monsters are always proficient (never carry the field explicitly).
- **Attack range widens to three tiers (C15).** `_weapon_attack_range_ft`
  returns `(normal, max)`; a shot between `normal` and `max` now resolves at
  disadvantage (`"range:long"`) instead of the pre-C15 binary in-range/
  rejected split, and a melee weapon carrying the Thrown property can attack
  beyond its melee reach using its thrown bands instead of being rejected.
- **Ranged Attacks in Close Combat (C15).** A ranged (or effectively-ranged
  thrown) attack rolls with disadvantage (`"ranged_in_melee"`) when a living,
  sighted (`SpatialTopology.can_see`), non-Incapacitated hostile is within 5
  ft of the attacker.
- **Heavy-property disadvantage (C15).** A wielder with a raw Strength score
  below 13 rolls a Heavy weapon's attack with disadvantage.
- **Versatile grip (C15).** `PlayerIntent.two_handed: bool = False` — when
  `True` and the weapon carries `versatile_damage`, a melee swing uses the
  two-handed damage die instead of the one-handed die.
- **Damage attribution and crit tracking (C15).** `DamageApplied.source_id:
  str | None` (weapon slug / synthesized activity id / `"mastery:<slug>"`)
  and `DamageApplied.is_crit: bool = False`. A critical hit against a target
  already making death saves counts as two failures instead of one (SRD
  §Damage at 0 Hit Points).
- **Loading property (C15).** `Combatant.loading_weapon_fired_this_turn:
  bool = False`, reset at the actor's own turn start. A second Loading-weapon
  shot in the same turn is rejected pre-resolution with
  `AttackFailed(reason="weapon_already_fired")`, gated ahead of the Charmed
  target gate.
- **All eight 2024 weapon masteries (C15).** `activities/mastery.py`
  resolves Graze (flat governing-ability-mod damage on a miss) and Topple
  (Constitution save vs. `8 + proficiency + governing-ability mod`, prone on
  a failure, gated by the shared `is_condition_immune` helper) directly.
  Vex, Sap, Slow, Push, Cleave and Nick report through
  `ActivityResolutionContext.mastery_procs`, which the orchestrator folds
  into live combat state: Vex grants Advantage against the same target for
  the attacker's next 2 attack-roll turns (one-use); Sap marks the target
  with Disadvantage until the attacker's next turn start (one-use); Slow
  applies a flat, non-stacking −10 ft Speed penalty cleared at the source's
  next turn start; Push forces a full 10 ft move via `push_combatant`
  (always the full distance; the "Large or smaller" size
  gate is unmodelled); Cleave chains one extra attack+damage roll against the
  nearest eligible living hostile within 5 ft of the first target and within
  reach (deterministic tie-break by `entity_id`, once per turn, no re-proc);
  Nick's off-hand extra attack spends no Bonus Action and does not require
  one — `_offhand_window_open` now keeps the turn open after any Light
  main-hand swing even when the Bonus Action is already spent, so a host
  must submit `"pass"` to end such a turn (see the migration guide).
- **`test_capability_matrix.py`** gains six probes pinning the C15 rows in
  `docs/capabilities.md` (attack rolls, conditions, forced movement, weapon
  mastery).
- **A count-scaled cast now emits N `DamageApplied`, not one (C17).** A
  `damage`-kind activity whose `target.affects.count` formula references
  `@item.level` (Magic Missile) resolves N separate `DamageApplied` events
  sharing one rolled damage instance — 3 darts at slot level 1, +1 per slot
  level above 1. Total damage now scales ×N for every such cast; the draw
  count is unchanged (shared roll, applied N times). Targeting more
  entities than the resolved count, or an unknown `target_ids` entry, is
  rejected pre-slot with `CastFailed(reason="target_invalid")`.
- **An armed Counterspell/readied-cast reaction with no slot at its readied
  level is now skipped, not fired (C17).** `_pop_pending_reaction` gained
  an `eligible=` predicate; an ineligible reactor's reaction stays queued
  and its Reaction/slot are untouched. Counterspell is additionally gated
  on its own 60 ft range with line of sight (`_in_range_with_los`) — an
  out-of-range or LoS-blocked reactor's Counterspell is likewise skipped.
- **`build_party_member` fills an empty `spell_slots`/`pact_slots` from
  `CharacterBuildSpec.classes` (C17).** Previously an empty
  `CombatInstance.spell_slots` was copied verbatim (a caster with no
  slots); now an empty (falsy) pool falls back to `derive_multiclass_slots`
  / `derive_multiclass_pact_slots`. A host that relied on an empty
  `spell_slots` dict to make every cast fail with `CastFailed(reason=
  "no_slot")` will now see real, derived slots instead. A non-empty pool
  is untouched.
- **`CharacterBuildSpec.classes: dict[str, int]`** is the multiclass
  carrier (C17), reconciled with the single-class `class_slug`/`level`
  fields by a `model_validator(mode="before")`; `model_copy(update=...)`
  bypasses that validator (Pydantic does not re-run `mode="before"` on
  `model_copy`), so changing only one of `level`/`classes` via `model_copy`
  can desync them — construct a fresh instance instead.
- **Pack Tactics applies to a host-driven attacker (C21a).** SRD 5.2: "The
  tough has Advantage on an attack roll against a creature if at least one of
  the tough's allies is within 5 feet of the creature and the ally doesn't
  have the Incapacitated condition." The trait resolved only on a monster's
  own `advance_monster_turn`; an attack through `submit_player_intent` by a
  creature carrying it (a template NPC or monster the host drives: a Tough, a
  Hobgoblin Warrior, a Kobold Warrior, a Wolf) now rolls with Advantage too,
  one more d20, whenever such an ally stands within 5 feet of the target. A
  seeded stream that has one moves from that roll on.
- **Summon Dragon seats a creature, or is refused before anything is spent
  (C21b).** The cast used to spend its slot and Action and anchor its
  concentration, with nothing else. With no legal space it is now refused with
  `CastFailed` — `target_invalid` for a named cell that is off the map,
  blocked, occupied or not the grid's own `col,row` id, `out_of_range` for one
  beyond range or out of sight, when no cell in range is free, or when the
  caster is Blinded (unless its Blindsight reaches the space) —
  and a `ready` naming it with `target_invalid`.
- **Allegiance reads a summon's caster (C21b).** The monster AI picks its
  lowest-HP target among every enemy (`_is_enemy`), a summon included, instead
  of among `party_ids`; Help, Cleave, Sneak Attack and Pack Tactics adjacency,
  the ranged attack's close-combat check, Hide and grid movement treat a
  summon as its caster's ally. For a roster without a summon each reads as
  before.
- **Monster turn-start mechanics are keyed on the creature (C21b).** The
  legendary action reset, recharge rolls and regeneration run once per round
  and creature rather than per round and turn index, so a removal mid-round
  neither skips nor repeats them. Unchanged while the roster never changes.
- **`ActiveEffect.statuses` serializes sorted (C23).** The field stays a
  `set[str]`; every dump mode emits a sorted list, so a multi-status
  effect's JSON no longer follows the process's hash seed.

### Fixed

- **A `PartyMemberSpec` that never set `attack_bonus` was pinned to a 0
  to-hit bonus (2026-09-02, C15).** `Combatant.attack_bonus` widens
  from `int = 0` to `int | None = None`; `None` (the host never explicitly
  set `PartyMemberSpec.attack_bonus`) now correctly falls through to the
  real governing-ability-modifier + proficiency-bonus computation instead of
  being silently treated as a genuine `0` override. A host-supplied value
  (including every monster's, always threaded as a concrete int) is
  unaffected — byte-identical to every pre-C15 fixture. The engine's own
  `build_party.py` host-party-building path always sets `attack_bonus`
  explicitly (from the pre-computed character sheet), so this fix does not
  change its output — pre-existing behaviour there, unchanged.
- **Lay on Hands' Heal no longer crashes (C20).** Its `@scaling` healing
  formula raised `ValueError: Unhandled roll-data token` out of
  `submit_player_intent` after the Bonus Action was spent; `@scaling` now
  resolves to the points drawn.
- **The free Patient Defense no longer spends a Focus Point (C20).** A feature
  activity is charged its own `consumption.targets` cost, and one that declares
  none is free when a sibling activity of the same feature declares one.
- **An Incapacitated condition an effect imposes now breaks concentration and
  releases grapples (C20).** Hold Person's Paralyzed, or any effect status that
  is Incapacitated or implies it, left the creature concentrating and
  grappling: the effect's fold wrote the condition onto the combatant first,
  so the `ConditionApplied` fold that runs those consequences found it already
  there and skipped them. Whichever fold writes the condition first now runs
  them once, Rage's end included; for an effect, their events follow its
  `EffectApplied`.
- **A readied concentration spell now concentrates (C21a).** A readied cast
  ran none of the concentration bookkeeping, so it never started
  concentration, never ended an earlier one and never made later damage draw
  a Constitution save.
- **A stat-block on-hit trait's escape DC no longer crashes (C21a).**
  `activities/formula.py` had no handler for `@skills.<code>.passive` — the
  attacker's own passive score for a Foundry skill code, e.g. the Crocodile's
  Bite: "the target ... has the Grappled condition (escape DC 12)" — so any
  caster hitting the token, transformed or not, raised `ValueError: Unhandled
  roll-data token`. It now resolves `10 + ability modifier + proficiency bonus
  (doubled with Expertise) when the caster is proficient in that skill`: a
  transformed creature's form gives the SRD escape DC (a Crocodile's 12), while
  a template monster's uniform `attack_bonus` numbers give `10 + attack_bonus`
  (BACKLOG).
- **A save action whose DC names an ability no longer crashes (C21a).**
  `activities/save.py` resolved only the `spellcasting` and `flat` DC
  calculations, so a save resolved without a fixed DC — a transformed
  creature's stat-block action, a feature's save through `use_feature` —
  raised `ValueError` on an ability-code DC (a Giant Spider's Web, a
  Dragonborn's Breath Weapon) or a bare formula (a Swarm of Ravens'
  Cacophony), and `@mod` in a monster save action's damage raised on the
  monster's own turn. The DC is now 8 + that ability's modifier + the
  Proficiency Bonus, or the formula, and `@mod` reads the ability the DC names
  (Giant Constrictor Snake Constrict: 2d8 + 4).
- **Ended combats no longer stay in memory for the life of the process
  (C23).** `end_combat` keeps the 64 most recently ended combats readable
  (a repeat close, `get_live`, `drain_pending_events`, `narration_events`)
  and releases older ones; their handles raise `UnknownHandleError`. A live
  combat, or a new one registered under a reused handle id, is never
  released.
- **Truesight no longer lets a Blinded creature see (C23).** SRD 5.2 lets
  only Blindsight work "even if you have the Blinded condition"; the "can
  see" composite and Summon Dragon's placement now agree. Truesight still
  sees an Invisible creature.
- **A host-moved foe no longer draws opportunity attacks from its own side
  (C23).** The monster-reactor direction takes only the mover's foes.
- **An engine-rolled Initiative reads a template's Dexterity (C23).** An
  encounter member with a resolvable `monster_template_slug` and
  `dexterity` left at 10 adds the template's modifier, the Dexterity it
  fights with.
- **`nat20-bridge` reports its own version (C23).** `/v1/health` said
  `"0.3.2"` since 0.3.2; `nat20_bridge.__version__` now reads the installed
  package.
- **`GET /v1/combat/{cid}` returns a `grid` block.** The response now
  carries the combat's `GridScene`, or `null` for a zone-graph combat — the
  SillyTavern extension's map view reads it.

### Deprecated

- `start_combat(scene_zones=...)` — `DeprecationWarning` since 0.6.0, removed in
  0.7.0. Pass `grid_scene=GridScene(...)` instead.

## [0.5.0]

Lockstep release with `dnd5e-srd-data` 0.5.0 and `nat20-bridge` 0.5.0.

Removes the legacy (Gen 1) rules surface deprecated in 0.4.0. The engine now
ships exactly one, seedable, documented rules implementation
(`orchestrator` + `activities/`). See `docs/migration/v0.4-to-v0.5.md`.

### Removed

- Modules `dispatch`, `event_dicts`, `types.dice`, `types.intent`, and
  `rules.{combat, combat_data, combat_helpers, equipment, gambits, resolution,
  spells}` (plus the private `rules._parsing` / `rules._class_meta`).
- `dnd5e_engine.ActionType`, `CombatNPC`, and the lazy
  `dnd5e_engine.types.{ActionType, CombatOutcome, DiceOutcome, CombatNPC}`
  re-exports; the 0.4.0 `DeathSaveState` / `BehaviorProfile` re-export shims.
- The cross-generation parity test; its Gen 2 assertions live on in
  `tests/test_attack_classification.py`.

## [0.4.0]

Lockstep release with `dnd5e-srd-data` 0.4.0 and `nat20-bridge` 0.4.0.

Deprecates the legacy (Gen 1) rules surface. **Nothing is removed**; every
deprecated import warns. Removal lands in 0.5.0 — see
`docs/migration/v0.3-to-v0.4.md`.

### Deprecated

- **The legacy (Gen 1) rules surface — removed in 0.5.0.** `dispatch`,
  `event_dicts`, `types.dice`, `types.intent`, and `rules.{combat, combat_data,
  combat_helpers, equipment, gambits, resolution, spells}` emit a
  `DeprecationWarning` on import. The top-level `dnd5e_engine.ActionType` and
  `dnd5e_engine.types.{ActionType, CombatOutcome, DiceOutcome, CombatNPC}`
  re-exports now resolve lazily and warn on access. Every symbol's supported
  route is in `docs/migration/v0.3-to-v0.4.md`. Rationale: two drifting
  implementations of the same SRD rules, a non-seedable legacy path, and host
  transport/persistence shapes inside a zero-I/O package.

### Changed

- `DeathSaveState` canonical home is now `dnd5e_engine.death_saves`;
  `BehaviorProfile` is now `dnd5e_engine.types.combat`. The old locations
  re-export until 0.5.0. The supported engine's import tree no longer reaches
  any legacy module (pinned by `tests/test_gen2_has_no_gen1_imports.py`).

### Added

- Cross-generation attack-roll parity test
  (`tests/test_generation_parity_attack.py`): `rules/combat.attack_roll` /
  `resolve_player_attack` and `activities/attack.py` are fed the same d20
  stream and must keep the same natural die and agree on hit / crit / miss
  under advantage, disadvantage and flat rolls. This is the guard that would
  have caught the drift fixed in 0.3.1 (#11). No runtime behavior change.

## [0.3.2]

Lockstep release with `dnd5e-srd-data` 0.3.2 and `nat20-bridge` 0.3.2.

Additive maturity pass from an independent review of the packages as a
standalone engine. **No public name is removed or changed shape.**

### Fixed

- **Multiattack fan-out resolved the wrong attack mix for most monsters.** The
  prose parser only matched `[[/item .id]]{label}`, but the corpus mostly ships
  `[[/item Name]]` or bare mnemonic ids, so 174 of 180 multiattacks fell back to
  "repeat one sibling N times" — silently wrong for every heterogeneous
  multiattacker. The parser now reads per-token counts from the multiattack's
  first sentence (excluding "It can replace one attack with …" riders) and
  recovers names from Foundry's mnemonic ids. Precise joins: **6/180 → 119/180**.
  Chuul, Otyugh, Cloaker, Unicorn, Mummy, Pit Fiend, Xorn and Marilith now make
  their correct attack sequences. **Behaviour change for consumers:** affected
  monsters deal their correct (higher) damage per round and consume more of the
  dice stream, so combat transcripts seeded against 0.3.x will diverge.
- `__version__` now derives from installed package metadata instead of a
  hand-maintained literal, so it cannot drift from `pyproject.toml` (0.3.0 shipped
  reporting `0.2.0`). Pinned by `tests/test_determinism_contract.py`.

### Added

- **`CheckSpec.rng`** — `resolve_check` previously drew its d20 from the
  process-global `random` module with no way to inject a generator,
  contradicting the documented determinism guarantee. Pass a seeded
  `random.Random` for a reproducible standalone check; `None` preserves the old
  behaviour. `rules.dice`, `rules.skills` and `roll_dice_str` /
  `apply_changes_to_check` gain matching optional `rng` parameters. Combat
  resolution was already seeded and is unchanged.
- **`docs/capabilities.md`** — a per-mechanic matrix of what the engine
  resolves, what loads but produces no events, and what is not modelled. Its
  published counts are recomputed from the corpus by
  `tests/test_capability_matrix.py`.
- Concept pages for reactions (the pre-armed model) and monsters (the built-in
  AI, multiattack join rate, absent legendary actions).
- `tests/test_docstrings_are_host_agnostic.py` — fails the build on a docstring
  that names a private downstream application, retired tooling, or a doc path
  that does not exist in this repo. 104 such references were rendered onto the
  public API site; all removed.

### Changed

- `CONDITION_EFFECTS[EXHAUSTION]` / `[PRONE]` descriptive strings corrected from
  2014 to SRD 5.2 wording and labelled as not-enforced; the enforced exhaustion
  rule is still the 2014 one (tracked in `BACKLOG.md`).
- Sphinx cross-reference roles in docstrings, which rendered as literal markup
  on the API site, converted to inline code.
- Monkeypatching `roll_dice_str` now requires a two-parameter double
  (`lambda expr, rng=None: …`).

## [0.3.0]

Lockstep release with `dnd5e-srd-data` 0.3.0 — the item charge lifecycle: gate
→ spend → cast-delegate → upcast → recharge → observe. See
`docs/migration/v0.2-to-v0.3.md` for the full, host-facing migration guide.
The engine now depends on `dnd5e-srd-data>=0.3.0` (the charge-gate and
cast-delegation paths read the new `Item.uses` / `Spell.foundry_uuid` schema).

### Added

- **Item charges** — `use_item` now validates and spends `consumption.targets[type=itemUses]`
  costs against the item's `uses.max` pool, tracked in the `custom_counters` sidecar under
  `item_use:<slug>` (`{"spent": n}`). Exhausted pools reject with
  `CastFailed(reason="no_charges_remaining")` before the action budget is touched. Items
  without a pool are unaffected. `CastFailedReason` also gains `invalid_charge_spend`, emitted
  when a `charges_to_spend` request violates the activity's `consumption.scaling` (see
  "Charge upcasting" below).
- **Item recharge** — `dnd5e_engine.rest.recover_item_uses` (+ `ITEM_USE_COUNTER_PREFIX`,
  submodule-only export): pure recharge over `item_use:` pools. The engine's own
  `rest.RecoveryPeriod` gains `"dawn"`/`"day"`/`"dusk"` (previously just `"sr"`/`"lr"`;
  the data package's `RecoveryRule` already knew `"day"` — this widens the engine's
  narrower rest-period literal to match); formula recovery now rolls dice ("1d6 + 1")
  through an optional `rng` (also available on `recover_feature_uses`).
- **Cast delegation** — a used item's `CastActivity` now resolves its referenced spell
  (uuid→Spell via `dnd5e-srd-data`'s `get_spell_by_uuid`) on the PC-intent path, honoring
  the item's flat DC / attack / level overrides. `cast_spell_unresolved` now signals a
  genuinely missing uuid, not missing plumbing.
- **Charge upcasting** — `PlayerIntent.charges_to_spend` casts at
  `base level + extra charges`, validated against `consumption.scaling`
  (`invalid_charge_spend` on violation). New `ActivityResolutionContext.cast_level_override`.
- **Charge read path** — `LiveCombatView.custom_counters_by_entity` (three-level snapshot
  copy): hosts mirror `item_use:` / `feature_use:` pools per turn the same way they mirror
  `spell_slots_by_entity`.

## [0.2.0]

Lockstep release with `dnd5e-srd-data` 0.2.0 — the outcome of the gap-closing
campaign (ten scenario clusters). See `docs/migration/v0.1-to-v0.2.md` for the
full, host-facing migration guide. The engine now depends on
`dnd5e-srd-data>=0.2.0` (the rest-cap path reads the new `Feature.uses` schema).

### Added

- **Rest & recovery** — new public, zero-I/O module `dnd5e_engine.rest`, called
  *between* combats: `resolve_short_rest`, `resolve_long_rest`,
  `recover_feature_uses`, the `HitDicePool` / `RestOutcome` value types, the
  `RecoveryPeriod` literal — all added to the top-level `__all__`.
  `FEATURE_USE_COUNTER_PREFIX` is also public, but is exported from the
  submodule only: `from dnd5e_engine.rest import FEATURE_USE_COUNTER_PREFIX`.
- **Spatial (grid) surface** — `WallSegment` value type (also a top-level
  export); `GridScene.wall_segments`, `GridScene.cover_cells`, and
  `GridScene.difficult_terrain_cells` fields (all default empty/off);
  `SpatialTopology.cover_between(...)`; and `GridTopology.cells_in_template(...)`
  for sphere/cone/line AoE templates.
- **Passive-stat fields** — `condition_immunities` and `damage_vulnerabilities`
  on `PartyMemberSpec` / `EncounterMemberSpec` / `Combatant`, and
  `movement_modes` (`CombatantMovementModes`) plus `walk_speed_bonus` on
  `PartyMemberSpec` / `Combatant`. All default empty and only take effect when
  the backing dataset carries the trait.
- **Intent field** `PlayerIntent.activity_id` (default `None`) — disambiguates a
  `USE_FEATURE` invocation of a multi-activity feature (Channel Divinity,
  Cunning Strike).
- `PartyMemberSpec.reach_ft` (default `5`) — threads onto the live
  `Combatant.melee_reach_ft`, making a reach weapon's opportunity-attack reach
  reachable from the boundary spec.
- **Reaction surface** — `"ready"` intents now register a pre-armed reaction;
  `PlayerIntent.reaction_trigger` narrows to the `ReactionTrigger` literal.
- `CastFailedReason` gained the values `"countered"` (Counterspell) and
  `"no_uses_remaining"` (a capped, rest-recharged feature invoked over its cap).
- New additive `ActivityResolutionContext` sidecar fields backing the above
  (cover, per-category damage-bonus buckets, Sneak Attack gates, reaction AC
  bonus) — all default empty.

### Changed

- **Spell save DC is now the real SRD 5.2 formula** (`8 + proficiency +
  spellcasting-ability modifier`) for PC caster spells, replacing a flat
  Avrae-era approximation — the campaign's widest-blast-radius change. Any host
  casting a PC save-DC spell sees a different, SRD-correct DC. Item casts and
  monster casters are unchanged.
- **Sneak Attack rider** — a qualifying finesse/ranged rogue hit now deals the
  `@scale`-resolved extra damage, doubled on a critical hit.
- **Passive-projection behavioral flips** — Rage damage resistance now halves
  matching damage; an immune condition never attaches; a matching damage
  vulnerability doubles the hit; movement-mode / walk-speed bonuses (Fast
  Movement, Roving) now fold onto `base_speed`.
- **Monster behavior** — fleeing monsters now retreat away from their nearest
  threat instead of standing still; a mixed melee+ranged multiattack now fires
  the weapon that fits the current distance instead of always the first-listed
  one; monsters Dash to close an out-of-reach movement gap.
- **Reactions & action economy** — a countered `cast_spell` does **not** expend
  its spell slot; a reaction-applied 1-round buff (Shield's +5 AC) now survives
  until the owner's next turn; `"disengage"` is now a real turn-non-ending
  action; PCs moving out of a monster's reach now provoke opportunity attacks.
- **Active-effect changes** — `multiply` / `upgrade` / `downgrade` change modes
  now apply; the `rwak` / `msak` / `rsak` damage and `spell.dc` bonus buckets
  now fold; a weapon-tagged `damage.bonus` change now reaches swing damage.
- Feature-owned `@scale` ids now resolve; the Foundry `(@scale.x)dN` dice-count
  idiom now normalizes; capped features (Second Wind) are now per-rest limited.

### Removed

- `ActionType.SHORT_REST` (`dnd5e_engine.types.intent`) — a dead, unreachable
  member of the legacy dispatch enum with no handler. It was never the
  live-combat intent surface (`events.py::IntentType` has no `"short_rest"`).
  Hosts wanting rest resolution use the new `dnd5e_engine.rest` module.
- `rules/gambits.select_action` (with the private helpers `_PASS_ACTION` /
  `_get_alive_targets` only it used) — the legacy per-profile gambit AI the live
  monster-turn path never called. Every behaviour it offered now lives in
  `advance_monster_turn` / `activities/monster_actions.py`. Verified caller-free;
  it was not a top-level `__all__` export.
  (`rules/gambits.assign_behavior_profile` was reviewed and **retained** — it is
  a host-facing utility for constructing `EncounterMemberSpec.behavior_profile`
  from raw monster stats, not dead code.)
## [0.1.2]

### Added
- `ActionType.USE_ITEM` parser-facing action member.

## [0.1.1]

### Added
- `LiveCombatView` — public read-model projection of live combat state.
- `get_live(handle) -> LiveCombatView` is now part of the public API (`__all__`);
  it returns a point-in-time snapshot view instead of the private `_LiveCombat`.
- `roll_dice_str` — the dice-expression evaluator is now a public test seam
  (renamed from the private `_roll_dice_str`).

## [0.1.0]

First public release.

### Added

- Pure-Python, host-agnostic D&D 5e SRD rules engine: combat orchestration,
  ability checks and saving throws, and combat-scoped effects.
- SRD 5.2 (2024) content resolution against the typed-Activity corpus via
  `BundledAssetLoader`, reading the canonical dataset from the
  `dnd5e-srd-data` package.
- Curated public API surface (`__all__`) with a surface guard test.
- `py.typed` marker — the package ships inline type information.
- Zero-I/O guarantee: no DB, network, or async dependencies in the engine.
