# Glitnir — Backlog & Gap Inventory

Known gaps in the Glitnir libraries: the `dnd5e-engine` rules/combat engine and
the `dnd5e-srd-data` canonical SRD dataset. This is the single source of truth
for "what the engine does not yet do." It tracks **library** gaps only — host
application concerns (narrators, persistence, world state, UI) are out of scope.

**Update protocol:** when you close a gap, delete its entry in the same PR that
closes it. When you discover one, add it under the right section with a date and
a `packages/…` file anchor. Keep entries engine/data-centric — no host-app paths.

Anchors are current as of `dnd5e-engine` / `dnd5e-srd-data` **v0.8.2**
(re-verified 2026-11-14: every anchor names a file that exists, and any
symbol it names is in that file; never a line number).

The user-facing summary of the same information is
[`docs/capabilities.md`](docs/capabilities.md) — the per-mechanic matrix of what
resolves today. When you close a gap here, update that page too; its published
counts are pinned by `packages/dnd5e-engine/tests/test_capability_matrix.py`.

---

# dnd5e-engine

## Unimplemented activity kinds (2026-08-22)

- **Most `summon`, `transform` and `enchant` activities are narrative no-ops
  (amended 2026-09-25, C21a; 2026-09-26, C21b).**
  `activities/resolver.py::resolve_activity` routes them to a logged no-op, as
  it does a `utility` activity carrying no effect riders, unless the
  orchestrator hands the resolution a conjuration carrier for an allowlisted
  source: Spiritual Weapon, Magic Weapon, Wild Shape and Polymorph resolve
  (C21a), and Summon Dragon seats its Draconic Spirit (C21b; the other
  summons are under "Roster summons"). The measured consequence: **105 of 339
  SRD spells (31%) load correctly and emit no events**, 30 of them
  concentration spells — *Blur, Darkness, Fog Cloud,
  Wall of Force, Silent Image, Globe of Invulnerability, Expeditious
  Retreat* — which at least concentrate now. Several are combat staples a host
  will reach for immediately.
  (`packages/dnd5e-engine/src/dnd5e_engine/activities/resolver.py`)
- **About 65 spell effects are only a name (2026-12-22).** Their
  `passive_effects` entry has no `changes` and no condition, so
  `EffectApplied` lands and nothing reads it: Vicious Mockery's Disadvantage,
  Guiding Bolt's and Faerie Fire's Advantage, Chill Touch's stopped healing,
  Shocking Grasp's lost Opportunity Attacks. The effect ends on time but never
  acts. A host can spot one by its empty `changes` and `statuses`.
  (`packages/dnd5e-engine/src/dnd5e_engine/activities/effects.py::passive_effect_to_active_effect`)
- **Some changes a spell's effect makes are never read (2026-12-24).**
  `unread_changes` lists them for a host: Advantage or Disadvantage on ability
  checks (Hex, Enhance Ability, Enlarge/Reduce), a skill's bonus (Guidance, Pass
  without Trace), a raised Hit Point maximum (Aid), a Fly, Climb or Swim Speed,
  senses, immunity to conditions. Advantage on a saving throw is read for the
  save a spell or a feature calls for, not for a Grapple, a Shove or the save an
  effect repeats at the end of a turn. Haste's additional action has no change
  at all.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::unread_changes`)
- **Enchantments other than Magic Weapon, and shape-shifts other than Wild
  Shape and Polymorph, stay narrative (2026-09-25, C21a).** `enchant_weapon`
  reads two item-change keys (`system.magicalBonus`, `system.properties`);
  Sacred Weapon, Shillelagh, True Strike, Contingency, Pact of the Blade and
  40 item enchantments need a general item-change interpreter (a damage die,
  an attack ability, a damage type) and a carrier naming their item. True
  Polymorph, Animal Shapes and Shapechange ship no `transform` activity.
  (`packages/dnd5e-engine/src/dnd5e_engine/activities/conjuration.py::CONJURATION_ALLOWLIST`)
- **A weapon's on-hit save on `attack` reads neither its DC nor its riders
  (2026-10-06, C27; narrowed 2026-11-27).** `use_item` resolves an item's
  save against its stated DC with the item's own effect riders, but an
  `attack` gives the save its hit triggers the attacker's spell save DC and no
  rider source: the Mace of Disruption's save ("DC 15 Wisdom saving throw ...
  have the Frightened condition") rolls against the wrong DC and never
  Frightens.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_resolve_intent_activities`)
- **Monster summon riders stay narrative (2026-09-25, C21a).** A monster
  attack or an item never gets a conjuration carrier, so the 16 monster
  `summon` riders resolve nothing. Monster casts of a construct or summon
  spell are deferred too (see "No monster casts a construct or summon spell"
  under Conjurations and shape-shifting).
  (`packages/dnd5e-engine/src/dnd5e_engine/activities/monster_actions.py::rank_monster_actions`)

## Monster action economy (2026-08-22)

- **Monster-side ranged-in-melee/Vex/Sap threading is wired but inert
  (2026-09-02, C15).** `orchestrator.py`'s monster attack site
  passes `attacker_ranged_in_melee`, `attacker_vex_advantage`, and
  `attacker_sapped` into the activity context and pops vex grants/sap marks
  after resolution, mirroring the PC site exactly — but a monster attack
  carries its damage on the `AttackActivity` itself, not a separate typed
  `Weapon` (`resolve_activity(activity, actx, weapon=None)`), so
  `attack.py`'s weapon-gated "effectively ranged" check and mastery-proc
  fold never fire for a monster attacker. A monster can still be the
  RECEIVING end of a vex grant or sap mark from a prior PC weapon hit
  (that half is live). Needs a monster weapon-mastery/property model;
  confirmed still open after C18 (2026-09-03), which left it out of scope.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py`)
- **Two Multiattack conditional clauses are not modelled (amended
  2026-10-04, C26b).** An action a Multiattack uses "if available" sits out
  while it isn't, and a Recharge action it uses is spent when it fires (C26b),
  but two other conditions are not read: the Aboleth's "uses either Consume
  Memories or Dominate Mind if available" (its fallback repeats Tentacle, or
  Consume Memories at 30 ft, never the 2/Day Dominate Mind) and the Clay
  Golem's "three Slam attacks if it used Hasten this turn" (always two).
  Limited-use gating is only partial: see "Typed
  `MonsterAction.uses_per_day` is never consulted" below.
  (`packages/dnd5e-engine/src/dnd5e_engine/activities/monster_actions.py::expand_action_to_parts`)
- **The Vampire's Multiattack never Bites (2026-10-06, C27).** SRD 5.2: "The
  vampire makes two Grave Strike attacks and uses Bite." The precise join
  doesn't strip the form qualifier from "Bite (Bat or Vampire Form Only)" —
  only the fallback does — so it falls back to two Grave Strikes. Joining the
  Bite needs its own target clause read first: "one creature within 5 feet
  that is willing or that has the Grappled, Incapacitated, or Restrained
  condition", an `affects.special` nothing reads, and Grave Strike's grapple
  never lands (see "A monster action's effect riders" under the dataset).
  (`packages/dnd5e-engine/src/dnd5e_engine/activities/monster_actions.py::expand_action_to_parts`)
- **A Multiattack alternative with its own count repeats the leading count
  (2026-10-06, C26b).** SRD 5.2 Planetar: "makes three Radiant Sword attacks
  or uses Holy Burst twice." Out of sword reach the fallback repeats Holy
  Burst three times, and the three resolve as one placement (one
  `AreaTargeted`, three saves for each enemy in it) rather than two bursts,
  each aimed.
  (`packages/dnd5e-engine/src/dnd5e_engine/activities/monster_actions.py::expand_action_to_parts`,
  `packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_resolve_monster_parts`)
- **A Multiattack with a choice repeats one attack (2026-12-23).** A clause
  with "or" is not read, so the fallback repeats one attack that reaches, and
  logs `multiattack_join_unresolved`. For 31 stat blocks worded like the
  Knight's ("two attacks, using Greatsword or Heavy Crossbow in any
  combination") that is a legal choice, only never a mix. Others lose attacks:
  the Tarrasque makes its one Bite and none of the "three other attacks", the
  Weretiger one attack of two, the Barbed Devil one of two, the Medusa two of
  three, and the Glabrezu, Kraken, Mummy Lord and Succubus leave out what they
  also use. So do two without an "or": the Hydra ("as many Bite attacks as it
  has heads") bites once, and the Roper, whose Reel has no attack or save to
  join, makes two attacks of one kind instead of two Tentacles and two Bites.
  (`packages/dnd5e-engine/src/dnd5e_engine/activities/monster_actions.py::expand_action_to_parts`)
- **Only the first attack of a Multiattack is checked for range
  (2026-12-23).** The walk brings the monster within the range of the first
  attack its turn resolves, and the rest land from there. A clause with exact
  counts that lists a 15-foot Tail before a 5-foot Bite bites from 15 feet
  away. No bundled stat block lists a longer attack before a shorter one, so
  this reaches host-supplied monsters only.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_monster_attack_range_ft`)
- **Typed `MonsterAction.uses_per_day` is never consulted, and a non-cast
  N/Day `uses.max` is never decremented** (2026-09-23).
  `_hydrate_monster_action_uses` reads only activity-level `uses.max`, so the
  24 bundled actions typed with `uses_per_day` (Aboleth Dominate Mind 2/Day,
  Quasit Scare 1/Day, Vrock Stunning Screech 1/Day, Dretch Fetid Cloud,
  Troll Loathsome Limbs 4/Day, …) are at will to the engine; and a
  non-cast activity with an integer `uses.max` (Sphinx of Valor's Roar) is
  hydrated into `uses_remaining` but only the cast path
  (`_resolve_monster_cast`) ever decrements it. Not a regression —
  Multiattack still outranks every such action — but none of them is
  limited. Fix shape: seed `uses_remaining` from `uses_per_day` when no
  activity carries a digit, and decrement non-cast uses on selection.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_hydrate_monster_action_uses`)
- **An at-will save action is never used beside a Multiattack (2026-12-23).**
  Multiattack ranks above every offensive action without a Recharge or an
  N/Day cast, and it is always available, so 38 save actions on 37 monsters
  never happen: the Ghost's Horrific Visage, the Djinni's Create Whirlwind,
  the Bulette's Deadly Leap. For most of them the stat block says that the
  Multiattack "can replace one attack with" the action (the Gladiator's Shield
  Bash, the Lion's Roar, the metallic dragons' second breath), a sentence the
  engine cuts.
  (`packages/dnd5e-engine/src/dnd5e_engine/activities/monster_actions.py::rank_monster_actions`,
  `packages/dnd5e-engine/src/dnd5e_engine/activities/monster_actions.py::_multiattack_clause`)
- **A Recharge cast action never ranks first (2026-10-06, C26b).** Tier 1
  requires `_action_has_offense` — an `AttackActivity` or `SaveActivity` on
  the action itself — so a Recharge action whose only activities are
  `CastActivity` (the Stone Golem's Slow: "Recharge 5–6") never qualifies,
  unlike a non-cast Recharge action (a dragon's breath). It falls to tier 4
  instead, behind Multiattack and, in stat-block list order, behind its own
  attacks.
  (`packages/dnd5e-engine/src/dnd5e_engine/activities/monster_actions.py::rank_monster_actions`)
- **The monster AI chooses an area only from where its turn starts
  (2026-10-04, C26b).** It never moves into reach and then breathes: a young
  red dragon 45 feet from its foes walks (or Dashes) closer rather than
  closing to 30 feet and using its 30-foot Fire Breath the same turn, though
  SRD 5.2 lets a creature move before and after its action. The same holds
  for a spell's or a legendary action's area. Only an area a Multiattack
  uses is placed after the Multiattack's walk, and only if it was already an
  option where the turn started.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_monster_aim`)
- **Every behaviour profile aims an area the same way (2026-10-04, C26b).**
  The AI always takes the placement that affects the most enemies minus
  allies and never catches itself, trading allies for enemies one for one:
  one enemy is enough, so it still fires when every placement catches more
  allies than enemies. No profile weighs friendly fire differently, holds an
  area back for a better turn, or prefers the target it would attack.
  (`packages/dnd5e-engine/src/dnd5e_engine/areas.py::best_aim`)
- **A monster's "one creature" area action lands at any range (2026-10-04,
  C26b).** An action whose template counts one creature keeps the AI's single
  target, as before, with no range check: the Aboleth's Dominate Mind ("one
  creature the aboleth can see within 30 feet"), the Chuul's Paralyzing
  Tentacles, the Chain Devil's Conjure Infernal Chain and Unnerving Gaze, the
  Bugbear Stalker's Quick Grapple and the Stone Giant's Deflect Missile. (Two
  of these, Deflect Missile and Unnerving Gaze, are reactions: see the row
  below.)
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_monster_area`)
- **A monster's offensive reaction is ranked as an action (2026-10-06,
  C26b).** `rank_monster_actions` ranks every offensive entry in
  `Monster.actions`, reactions included: the Stone Giant's Deflect Missile
  (Recharge 5–6; "Trigger: The giant is hit by a ranged attack roll …") is
  its first choice on its own turn and applies its damage-reduction heal to
  its target before the save, and the Chain Devil's Unnerving Gaze ranks
  after its Multiattack.
  (`packages/dnd5e-engine/src/dnd5e_engine/activities/monster_actions.py::rank_monster_actions`)
- **A monster's offensive Bonus Action takes its action (2026-12-23).**
  `rank_monster_actions` does not read the activation type, so a Bonus Action
  with a save competes with the actions and uses up the turn. The Centaur
  Trooper's Trampling Charge, the Nalfeshnee's Horror Nimbus and the Incubus's
  Nightmare replace the Multiattack on the turns they are charged. The
  Will-o'-Wisp uses Consume Life every turn, on a target that has Hit Points
  though it needs one with 0, and never Shocks.
  (`packages/dnd5e-engine/src/dnd5e_engine/activities/monster_actions.py::rank_monster_actions`)
- **The Lich's Deathly Teleport bursts on an enemy, not on the space it leaves
  (2026-10-04, C26b).** SRD 5.2: "The lich teleports up to 60 feet to an
  unoccupied space it can see, and each creature within 10 feet of the space it
  left takes 11 (2d10) Necrotic damage." Its activity carries a 10-foot circle
  with the teleport's 60-foot range, so the AI centres the burst on a foe up to
  60 feet away; the teleport itself is not modelled (nor the Solar's Radiant
  Teleport).
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_take_legendary_action`)
- **A Multiattack that uses a Recharge action is passed over while that action
  is charged (2026-10-04, C26b).** SRD 5.2 Doppelganger: "makes two Slam
  attacks and uses Unsettling Visage if available." A charged Recharge action
  ranks first, so the Doppelganger uses Unsettling Visage on its own rather
  than with its two Slams; its Multiattack runs only while the visage is
  spent or reaches no one.
  (`packages/dnd5e-engine/src/dnd5e_engine/activities/monster_actions.py::rank_monster_actions`)
- **Utility-only and cost > 1 legendary actions are never selected by the
  built-in AI** (2026-09-03, C18). `_take_legendary_action` only considers
  entries whose `legendary_cost` is unset or `1` and that carry an
  attack/save/damage activity (or a castable spell) — a `utility`-only entry
  (e.g. Pounce) and a multi-point legendary action are skipped even when
  legal. The bundled corpus carries no multi-point legendary action today.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_take_legendary_action`)
- **A legendary action's "can't take this action again until the start of
  its next turn" is not enforced (2026-10-06, C26b).** 38 bundled legendary
  actions carry the clause, the Lich's Disrupt Life, the green dragons'
  Noxious Miasma, the silver dragons' Cold Gale, the white dragons' Freezing
  Burst and the Kraken's Toxic Ink among the areas, but
  `_take_legendary_action` takes the first available entry in every window:
  a Lich beside the party uses Disrupt Life (a 20-foot Emanation) three
  times a round.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_take_legendary_action`)
- **Legendary Resistance is host-armed only — no AI policy decides when to
  spend it** (2026-09-03, C18). `resolve_legendary_resistance` is a pure
  seam a host calls before submitting the intent that will force a save;
  the built-in monster AI never calls it itself, so a monster never
  protects its own concentration or avoids a status condition unless a host
  makes that call on its behalf.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::resolve_legendary_resistance`)
- **Lair-variant Legendary Resistance counts are not modelled** (2026-09-23,
  noted at C18 final review). The corpus carries no "or N/Day in Lair"
  text for any monster's Legendary Resistance — e.g. the Ancient Gold
  Dragon keeps Foundry's flat 3 — so a monster fought in its own lair gets
  no extra uses.
  (`packages/dnd5e-srd-data/src/dnd5e_srd_data/canonical/monsters/`)
- **Magic Resistance still does not reach the orchestrator-level save
  paths** (2026-09-03, C18 — unchanged from the prior "Typed traits" entry).
  The end-of-turn repeat save, the damage-triggered concentration check, and
  the Grapple/Shove Unarmed Strike save all bypass the typed activity
  resolver (`activities/save_primitive.py`) where Magic Resistance's
  advantage is granted; C18 wired Legendary Resistance's *conversion* onto
  all three via `_consume_armed_legendary_resistance`, but Magic Resistance's
  advantage grant was not threaded onto the same three paths.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py`)
- **Recharge state does not persist across combats** (2026-09-03, C18).
  `MonsterActionUses` (recharge_spent, uses_remaining) lives on
  `_LiveCombat`, discarded at `end_combat` like every other combat-scoped
  engine state (by design, per this engine's effects-are-combat-scoped
  convention) — a monster that used its recharge ability in one encounter
  always starts its next encounter fully recharged, with no cross-combat
  "still on cooldown" model.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py`)
- **Neither PC nor monster cast path drains a readied Shield reaction on a
  spell ATTACK** (2026-09-03). Both `hit_by_attack`-trigger drain sites gate
  on an ATTACK activity, not any attack roll: the PC's
  `_drain_pre_resolution_reactions` fires the drain only for
  `intent.intent_type == "attack"` (and Spiritual Weapon's cast, whose force
  attacks at once: C21a), and the monster's shared
  `_resolve_monster_attack_activities` fires it only from the mundane
  attack/legendary-action attack path. A spell attack roll
  (`intent_type == "cast_spell"` on the PC side, `_resolve_monster_cast` on
  the monster side) never pops a target's readied Shield, even though a
  spell attack roll is exactly the kind of "attack roll" Shield's SRD 5.2
  text protects against.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py`)
- **Undead Fortitude's trigger ignores temporary HP on the live combat
  path** (2026-09-23). `activities/apply.py::apply_damage` gates the trait's
  CON save on `final_amount >= target.hp_current` — the pure resolver's
  snapshot of REAL HP only. Temp HP is a separate bucket the orchestrator
  absorbs damage from AFTER this event is emitted
  (`_emit_apply_damage`/`_emit_apply_temp_hp`), so a hit that the bearer's
  temp HP would have fully absorbed (no real-HP loss at all) can still force
  a needless CON save and, on a failure, an incorrect Death. Relatedly, the
  gate compares EACH damage part's amount against the same un-decremented
  `hp_current` snapshot, so a multi-type hit whose parts each fall short of
  the bearer's HP but together exceed it never triggers the save at all and
  the bearer drops without rolling.
  (`packages/dnd5e-engine/src/dnd5e_engine/activities/apply.py`)

## Core combat rules not modelled (2026-08-22)

- **An opportunity attack never Cleaves, takes a versatile weapon in two hands,
  or redeems a Bardic Inspiration die (2026-10-03, C24).** SRD 5.2 Cleave
  follows any melee hit with the weapon and Bardic Inspiration any failed D20
  Test, but each is a choice the engine can only take from an intent, and an
  opportunity attack has none (the engine never pauses mid-resolution); a
  Versatile weapon rolls its one-handed die for the same reason — never the
  Versatile die, and never Great Weapon Fighting either, since that style's
  own gate for a Versatile (as opposed to strictly Two-Handed) weapon reads
  the same never-set `use_versatile_damage` flag.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_resolve_opportunity_attack`)
- **A character's `reach_ft` reaches only its opportunity attacks (2026-10-03,
  C24).** An Unarmed Strike opportunity attack threatens
  `PartyMemberSpec.reach_ft`, but the character's own on-turn Unarmed Strike
  is range-gated at the Unarmed Strike's 5 ft (SRD 5.2 Unarmed Strike: "a
  target within 5 feet of you"), so a host that sets `reach_ft=10` sees a
  10-ft opportunity attack its on-turn attack can't match.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_pc_attack_out_of_range`)
- **An `attack` that names no weapon resolves nothing but spends the Action
  (2026-09-27, C23).** A character's `attack` with neither `weapon_id` nor
  `stat_block_action_id` emits only `IntentSubmitted` and ends the turn: no
  attack roll, the Action gone. It should be refused before anything is spent.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::submit_player_intent`)
- **An `attack` still resolves every attack and every activation-less
  activity on its weapon, and an unchosen `use_item` with no charged activity
  resolves every activity on its item (2026-10-04, C26a; narrowed
  2026-11-27).** An `attack` no longer fires a weapon's activated abilities
  (an activity with an activation of its own that is not an attack), but it
  still swings every attack activity (Mace of Smiting's Attack Construct
  beside its plain attack, the Rod of Lordly Might's buttons, the Dwarven
  Thrower's throw) and resolves every activation-less activity on every
  swing, hit or miss: optional on-hit riders that should spend a charge (the
  Staff of Withering, the Staff of Thunder and Lightning's Thunder and
  Lightning) fire free, and the follow-ups of an activated ability (Thunderous
  Greatclub's Earthquake fissure and object damage) fire as if it had been
  activated. An on-hit rider the data gives an activation (the Hammer of
  Thunderbolts' critical-hit save, the Staff of Striking's charge damage)
  fires only through `use_item`, detached from the hit. An item's
  alternative modes with no charged activity (Javelin of Lightning, Horn of
  Blasting) all resolve together on an unchosen `use_item`. C26a's area
  resolver guards the one visible symptom (none of these intents ever
  area-expands), but the proper fix resolves only the chosen activity,
  requiring `activity_id` when an item carries alternatives, as a feature
  already does, and gates on-hit riders on the hit. Three items also
  carry a formula that reads `@scaling`, which the item path never supplies:
  the Hat of Many Spells' Unknown Spell Check (`10 + @scaling`), the Helm of
  Brilliance's Explosive Emanation and the Staff of Striking's Charge Damage
  (`(@scaling)d6`). An unchosen use resolves that activity too, so it is
  refused `unsupported_activity` with nothing spent (amended 2026-12-21;
  before, it raised `ValueError` after the Action was spent).
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_resolve_intent_activities`)
- **An `attack` naming a magic weapon whose activities hold no attack makes
  no attack roll (2026-11-14).** Flame Tongue, Frost Brand, Vorpal Sword,
  Holy Avenger and twelve more magic weapons in the dataset carry only
  `enchant`, `save`, `summon`, `utility` or `cast` activities and no damage of
  their own ("any Melee weapon"), so an `attack` naming one is refused
  `no_attack` with nothing spent (amended 2026-12-22; before, it spent the
  Action and rolled nothing) and a pulled blow `knock_out_not_melee`. Needed: a
  base weapon for the enchantment to ride.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_resolve_intent_activities`)
- **Some stat-block natural attacks carry no attack type (2026-11-14).** The
  Chimera's Bite and Claw, the Giant Scorpion's Claw, the Grick's Beak and
  the Bite of the Otyugh, Purple Worm and Wyvern ship `attack.type.value ==
  ""` and a `self` range with no reach, though each reads "Melee Attack Roll"
  in the SRD stat block. With no weapon to
  classify either, `is_melee_attack` cannot tell them from a ranged attack,
  so a commanded multiattack of any of these refuses a pulled blow with
  `knock_out_not_melee`. The fix is in the dataset: carry the attack type
  (or the reach) from the stat block.
  (`packages/dnd5e-engine/src/dnd5e_engine/activities/attack.py::is_melee_attack`)
- **A seeded Incapacitated effect ends nothing (2026-09-27, C23).** SRD 5.2
  Incapacitated: "Your Concentration is broken." `_seed_active_effects` writes
  a seeded effect's statuses onto the combatant without
  `_end_what_incapacitation_ends`, so a Paralyzed effect passed to
  `start_combat(active_effects=...)` leaves a seeded Rage, concentration or
  grapple in place, where the same effect applied during the combat ends
  them (C20).
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_seed_active_effects`)
- **Grapple's/Shove's size gate, free-hand gate, and distance-exceeded
  auto-release are not modelled** (2026-09-01). SRD 5.2 Grapple/Shove
  require "a hand free" (Grapple only) and cap the actor at one size larger
  than the target; "Ending a Grapple" also ends the condition when a forced
  move separates the pair beyond reach. None of the three block or
  auto-release `grapple`/`shove`/`escape_grapple` today: no combatant has a
  size attribute to read. The Push weapon mastery's "if it is Large or smaller" gate
  (2026-09-02, C15) shares the same missing creature-size attribute
  and pushes every target.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_handle_grapple`,
  `::_handle_shove`, `::_fold_mastery_procs`)
- **Ritual casting is out-of-combat only (2026-09-03, C17).** `spellcasting.
  resolve_ritual_cast(spell, *, prepared, ritual_adept=False)` is the host
  seam: it validates the Ritual tag + prepared/Ritual-Adept gate and returns
  the `RitualCast` (10-minute tax, no slot expended). An in-combat
  `PlayerIntent.as_ritual=True` is rejected (`CastFailed(reason=
  "ritual_in_combat")`) before any slot logic — the turn economy has no model
  for a 10-minute action, so ritual casting only resolves between combats,
  through the host calling `resolve_ritual_cast` directly.
  (`packages/dnd5e-engine/src/dnd5e_engine/spellcasting.py`)
- **Spell components are metadata-only, not enforced (2026-09-03, C17).**
  `SpellCast` now carries `components` / `material` / `material_consumed` /
  `material_cost_gp` (via `spellcasting.spell_component_metadata`) on every
  PC cast path, but nothing gates a cast on a gagged/Silenced caster, a free
  hand, a component pouch/focus, or a costed material's gold cost — a host's
  decision.
  (`packages/dnd5e-engine/src/dnd5e_engine/spellcasting.py`,
  `packages/dnd5e-engine/src/dnd5e_engine/events.py::SpellCast`)
- **Rules that suppress or alter an opportunity attack are not modelled
  (2026-10-03, C24).** The trigger knows only Disengage, sight, Charmed and
  Incapacitated. Unmodelled: the Agile trait (Deer, Rat: "doesn't provoke an
  Opportunity Attack when it moves out of an enemy's reach"); "can't make
  Opportunity Attacks" riders (Shocking Grasp, Open Hand Technique's Addle,
  Improved Brutal Strike's Staggering Blow, Mace of Terror); moves "without
  provoking Opportunity Attacks" (Tactical Shift, Cunning Strike's Withdraw,
  Brutal Strike's Forceful Blow, Remarkable Athlete); Disadvantage on
  opportunity attacks against a creature (Hunter's Escape the Horde, Boots of
  Speed). Flyby and Nimble Escape are recorded under "Typed traits are
  hydrated".
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_opportunity_attackers`)
- **The Cleave chain's damage routes through `_apply_on_hit_damage`, which
  folds Sneak Attack BEFORE the orchestrator writes the once-per-turn cap
  — the chained hit is structurally unguarded against a second Sneak
  Attack fold on the same turn** (2026-09-02, C15). Not
  reachable today: no shipped Cleave weapon (greataxe, halberd) carries
  Finesse or a ranged category, so `sneak_attack_triggers`'s qualifying-
  weapon gate always excludes them — but nothing in `_resolve_cleave_chain`
  itself re-checks `ctx.sneak_attack_spent` between the main hit and the
  chained one, so a future data change (a Finesse/ranged weapon gaining
  the `cleave` mastery) would silently double-fold the rider.
  (`packages/dnd5e-engine/src/dnd5e_engine/activities/attack.py::_resolve_cleave_chain`)
- **An earlier concentration ends only after the new concentration spell
  resolves (2026-09-25, C21a; amended 2026-09-26, C21b).** SRD 5.2: "You lose
  Concentration on an effect the moment you start casting a spell that
  requires Concentration". The engine drops the old chain after the new
  spell's resolution, so a self-cast Bless's d4 still applies to Spiritual
  Weapon's immediate attack roll, and a recast of Summon Dragon places its new
  spirit while the old one still stands: the old spirit's space counts as
  occupied, though the old spirit leaves before the new one joins.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_record_effect_lifecycle_links`)
- **A cast longer than a turn resolves as an Action (2026-09-25, C21a;
  amended 2026-09-26, C21b).** `_classify_action_cost` special-cases only
  Bonus Action and Reaction casts, so a 1-minute or 1-hour cast resolves
  within one turn. Of the creature summons, Find Familiar (1 hour or a
  ritual), Animate Dead and Create Undead (1 minute each) can't be cast in a
  combat turn at all, and `start_combat` has no input for a creature summoned
  before the combat that outlives it, so all three stay narrative.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_classify_action_cost`)
- **Concentration can start for a caster who fell Unconscious during its own
  cast (2026-09-26, C21a).** SRD 5.2 Incapacitated: "Your Concentration is
  broken." The fold records concentration after the resolution — C13's
  writeback and the anchor alike — without checking the caster, so a readied
  Wall of Ice that drops its own caster to 0 Hit Points (see "A readied spell
  always targets its own caster") leaves it concentrating until its death.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_apply_concentration_anchor`)
- **A monster's concentration has no duration cap (2026-09-26, C21a).** SRD
  5.2 Concentration: "If the effect has a maximum duration, the effect's
  description specifies how long the creator can concentrate on it: up to 1
  minute, 1 hour, or some other duration." The monster cast site folds its
  cast without `concentration_max_rounds`, so a monster's concentration, an
  anchored one included, outlives the spell's duration and ends only by
  damage, the Incapacitated condition, death or a new concentration spell.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_resolve_monster_cast`)
- **A concentration spell cast from an item concentrates only through an
  effect of its own (2026-09-26, C21a).** SRD 5.2 Staff of Frost: "you can
  cast one of the spells on the following table from it" — a cast, so its Fog
  Cloud or Wall of Ice concentrates. The anchor runs at the three cast sites
  (a turn, a monster's stat block, a Ready) but not at `use_item`, whose fold
  gets no spell: a Staff of Frost's Fog Cloud leaves no concentration, while a
  Necklace of Prayer Beads' Bless, which applies a concentration effect, does
  concentrate. Potions are the SRD's stated exception (see "A potion's spell
  concentrates").
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_fold_resolution_outcome`)
- **A user with several spellcasting abilities can't choose one for an item
  (2026-12-04).** SRD 5.2 Spells Cast from Items: "If the user has more than
  one spellcasting ability, the user chooses which one to use with the item."
  `PlayerIntent` has no field for that choice, so a character's spell cast
  from an item takes the ability with the highest modifier among its classes'
  and its feat spells' (`spell_abilities`).
  (`packages/dnd5e-engine/src/dnd5e_engine/activities/build_context.py::_item_cast_magnitudes`)
- **Every item cast with no fixed challenge uses the user's spellcasting
  ability (2026-12-04).** SRD 5.2 Spells Cast from Items: "A magic item may
  require the user to use their own spellcasting ability". Most items say so
  ("using your spell save DC"); some name no DC source (Ring of Shooting
  Stars: "cast *Faerie Fire* from the ring"). The engine applies the user's
  ability to all 117 such cast activities as its default; the dataset has no
  field that tells an item which requires it from one that names nothing.
  (`packages/dnd5e-engine/src/dnd5e_engine/activities/cast.py::_unfixed_challenge`)
- **Subclass and species spellcasting is not read for an item cast
  (2026-12-04).** `Subclass.spellcasting` exists in the schema, but a spell
  cast from an item reads only the user's classes' spellcasting abilities and
  its feat spells' (`spell_abilities`), so a host-defined subclass caster (an
  Eldritch Knight, an Arcane Trickster) or a species caster with no other
  spellcasting adds +0. The SRD 5.2 dataset ships no such subclass;
  `cast_spell` has the same limit: a spell that adds the modifier itself (Cure
  Wounds) is refused `no_spellcasting` for such a caster until the host names
  the spell's ability in `PartyMemberSpec.spell_abilities`, and any other uses
  the flat approximation (amended 2026-12-21).
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_spellcasting_abilities_of`)
- **A monster's or an NPC's spell cast from an item ignores its spellcasting
  ability (2026-12-04).** SRD 5.2 Spells Cast from Items reads the user's own
  spellcasting ability, whoever the user is. Only a character's `use_item`
  reads it; a monster's keeps `8 + attack_bonus` as the DC and its
  `attack_bonus` as the to-hit, and an NPC's `8 + 2 + max(0, attack_bonus -
  2)`, as before 0.8.6.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_resolve_intent_activities`)
- **`CombatOutcome.expended_resources` counts a concentration spell where its
  effect lands (2026-09-26, C21a).** SRD 5.2: "When you cast a spell, you
  expend a slot of that spell's level or higher" — the caster's resource,
  whatever the save. The fold charges a concentration-flagged
  `EffectApplied` to its target when that target is a party member: a PC's
  Hold Person or Polymorph that the monster saves against is counted (the
  anchor sits on the caster), one it fails is not (the effect sits on the
  monster), and a Polymorph on a PC ally charges the ally.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_emit_apply_effect_applied`)
- **"Of your choice" targeting is unmodelled on a `utility` activity or a
  templateless save (2026-10-04, C26a).** Spirit Guardians, Holy Aura and
  Nature's Sanctuary carry their `affects.choice` flag on a `utility`
  activity, and Rod of Rulership's choice save carries no measured template;
  none of the four resolves an area, so `PlayerIntent.excluded_target_ids`
  sent with any of them is refused with `target_invalid`. Spirit Guardians'
  "designate creatures to be unaffected" stays unexpressed until a persistent
  emanation is modelled (see "No ongoing-damage producer").
  (`packages/dnd5e-engine/src/dnd5e_engine/areas.py::is_choice`,
  `packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_area_target_failure`)

## Movement (2026-08-22)

- **No elevation.** The grid is strictly 2-D, so flying creatures have no
  altitude and `movement_modes` beyond walk speed do not affect positioning.
- **No multi-tile creature footprints (amended 2026-09-26, C21b; amended
  2026-10-04, C26b).** Every creature occupies one cell regardless of size, a
  Large summoned Draconic Spirit included: its placement needs one free cell.
  An area in a monster's own space can catch no one else: the Water
  Elemental's Whelm ("each creature in the elemental's space") is never used.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_summon_placement`,
  `::_monster_aim`)
- **`start_combat` seats two combatants on one cell (2026-10-03, C25).** It
  checks that each start cell is in bounds and unblocked, not that it is free,
  so two creatures can start on one cell, which no move can produce (SRD 5.2:
  "You can't willingly end a move in a space occupied by another creature").
  The demo's burning-hands scenario stacks four giant rats this way, and 18
  engine tests start two creatures on one cell (under
  `packages/dnd5e-engine/tests/`: `e2e/test_c20_class_features.py`,
  `test_dodge_help_hide.py`, `test_c20_fighting_styles.py`,
  `test_loading_property.py`, `e2e/test_c21_summons.py`,
  `test_c21_polymorph.py`, `test_c21_wild_shape.py`); refusing a shared
  start cell means re-seating them first.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_resolve_topology`)

## Event stream observability (2026-08-22)

- **`ZoneTransit` is never emitted (2026-10-03, C25).** It stays in the closed
  `CombatEvent` union only because a host imports it. Drop it in a later
  breaking minor, once no host does.
  (`packages/dnd5e-engine/src/dnd5e_engine/events.py::ZoneTransit`)
- **`DeathRecord.killer_id` names the current actor, not the attacker
  (2026-09-27, C23).** Every death is recorded with `live.current_actor_id`,
  so a kill landed off the killer's own turn names whoever's turn it is: an
  opportunity attack that kills a moving creature credits the mover itself,
  and a readied spell or a reaction credits the creature whose turn it is.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_record_death`)
- **A second late `narration_events` consumer on an ended combat awaits
  forever (2026-09-27, C23).** `end_combat` enqueues a `None` sentinel;
  `narration_events` takes it off the queue and returns without putting it
  back, unlike `drain_pending_events`, which re-queues it so another
  consumer still sees it. A first late consumer started after `end_combat`
  gets the sentinel and returns cleanly; a second one finds the queue empty
  and blocks on `event_queue.get()` with nothing left to ever wake it.
  Pre-existing, but this release's migration guide now advertises a late
  consumer draining `combat_ended` after close.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::narration_events`)
- **Spell/save/heal damage is not attributed (2026-09-02, narrowed by C15).**
  C15 added `DamageApplied.source_id` (weapon slug / synthesized activity id
  / `"mastery:<slug>"` for a mastery proc) and `is_crit`, and threads both
  through the weapon-attack path. Spell, saving-throw, and healing-adjacent
  damage paths still emit `source_id=None` — a C17+ seam. (The roll-breakdown
  half of the original entry closed in F2c: `AttackRolled` / `SaveRolled` /
  `CheckRolled` now carry `natural`, `modifier` and `sources`; the target's
  effective AC is still not reported.)
  (`packages/dnd5e-engine/src/dnd5e_engine/events.py`)

## Character building (2026-08-22)

- **A multiclass caster's spellcasting ability comes from its primary class
  (amended 2026-09-24, C20).** `CharacterBuildSpec.classes` carries the build
  (C17 slot tables; C19 per-class features, HP, hit dice, proficiencies and
  non-stacking Extra Attack), and `PartyMemberSpec.classes` carries it into
  combat (C20: features, scale values and `@classes.<class>.levels` per
  class). `_resolve_caster_spellcasting_ability` reads one class for every
  spell, `class_slug`'s or, when that has no spellcasting ability, the first
  other class that has one (amended 2026-12-21): a Cleric/Wizard whose
  `class_slug` is the Cleric casts its Wizard spells with Wisdom. A host can
  name a spell's ability in `PartyMemberSpec.spell_abilities` meanwhile
  (amended 2026-10-06, C28: Magic Initiate's carrier).
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_resolve_caster_spellcasting_ability`)
- **A build holds one subclass (2026-12-23).**
  `CharacterBuildSpec.subclass_slug` is a single slug, so a Fighter 3/Wizard 3
  is a Champion or an Evoker, never both.
  (`packages/dnd5e-engine/src/dnd5e_engine/build_spec.py::CharacterBuildSpec`)
- **Most feat benefits are recorded, not applied (amended 2026-10-06,
  C28).** The engine applies the four SRD 5.2 Fighting Style feats (C20), and
  Alert's Initiative bonus, Savage Attacker, Grappler's Attack Advantage and
  Magic Initiate's spells (C28), each by slug. Grappler's Advantage carries
  two limits of its own: its construct attack (Spiritual Weapon) gets none,
  since the construct path builds no "grappled by you" map, and only the
  first grappler of a creature counts — a creature an ally grapples first,
  then the Grappler grapples, counts as the ally's. Still not applied: Alert's
  Initiative Swap ("Immediately after you roll Initiative, you can swap your
  Initiative with the Initiative of one willing ally" — the choice follows the
  rolls, so it needs a host decision point); Grappler's Punch and Grab (a
  Grapple riding an Unarmed Strike hit; the engine's Grapple takes the Action
  and ends the turn) and Fast Wrestler (see Grappled's "Movable");
  Skilled's three proficiencies (the `skill:` tokens are uncapped); and every
  Epic Boon's benefits but its ability score increase and the Boon of
  Truesight's sense: Boon of the Night Spirit's activity can't be
  used, since the feature gate covers class, subclass and species features
  only. A Polymorphed character keeps its feats in combat, though SRD 5.2
  Polymorph replaces "The target's game statistics" (Wild Shape keeps
  "feats"). The dataset `Feat` schema has no `passive_effects`, so the effects
  Foundry ships on feats (Archery's and Defense's among them) are dropped at
  translation.
  (`packages/dnd5e-engine/src/dnd5e_engine/build_spec.py::_asi_level_feats`,
  `packages/dnd5e-srd-data/src/dnd5e_srd_data/schema/feat.py`,
  `packages/dnd5e-srd-data/tools/translators/foundry.py`)
- **The sheet names no spell a class, subclass or species grants
  (2026-12-23).** The dataset lists them as `ItemGrant` advancements, with the
  ability and the free cast for a species' spells, but
  `DerivedSheet.spell_abilities` and `slotless_casts` hold Magic Initiate's
  only: a Life Cleric 3 has no Cure Wounds and an Infernal Tiefling no Fire
  Bolt until the host adds them to `spells_known` and `spell_abilities`. The
  same goes for the casts a class feature gives (Favored Enemy, Armor of
  Shadows): `slotless_casts` and `at_will_casts` play them, and nothing in the
  dataset says which spell or how often. The Circle of the Land's spells are
  only a table in its prose, and no token names the land. `glitnir-mcp` works
  all of them out for itself (`packages/glitnir-mcp/src/glitnir_mcp/grants.py`).
  (`packages/dnd5e-engine/src/dnd5e_engine/build_spec.py::derive_sheet`)
- **Two choices have no `selected_choices` token (2026-12-23).** A Draconic
  Sorcerer's Elemental Affinity damage type (`dr:fire` is read as a species
  choice, so its Resistance is missing too), and a second pick of a repeatable Eldritch Invocation such as Agonizing Blast
  (refused as a repeated token).
  (`packages/dnd5e-engine/src/dnd5e_engine/rules/choices.py::parse_selected_choices`,
  `packages/dnd5e-engine/src/dnd5e_engine/build_spec.py::_trait_choices`)
- **`derive_sheet` does not apply several SRD inputs (2026-09-23, C19 scope
  cuts).** Recorded but not applied: languages and tool proficiencies. Not
  validated at all: multiclass ability
  prerequisites (the sheet has no score history, and enforcing them would
  reject the corpus's own default-STR/DEX builds in C19-S09), choice-pool
  capacity (how many skills/invocations/styles a build may pick — Skilled's
  grants are not in the corpus) — and since C20 applies Fighting Style feats
  in combat (2026-09-24), a build listing more styles than its pools allow (a
  Fighter 1 with two) gets every one, `attunement_constraint`, untrained-armor
  penalties (`armor_training` is reported so a host can apply them), and
  magic items' own passive effects (hosts pass them as `active_effects`).
  Nor which spell list a Magic Initiate spell is on — no corpus spell or class
  carries spell lists — or that an Acolyte's Magic Initiate uses the Cleric
  list and a Sage's the Wizard list, which only the background's prose names
  ("Feat: Magic Initiate (Cleric)") (amended 2026-10-06, C28).
  (`packages/dnd5e-engine/src/dnd5e_engine/build_spec.py::derive_sheet`)
- **In-combat consumers of several C19-derived sheet fields don't exist yet
  (2026-09-23, C19 scope cut).** `DerivedSheet.stealth_disadvantage`,
  `jack_of_all_trades` and `reliable_talent` are computed but never read
  in combat — `orchestrator.py`'s Hide handler applies no Stealth
  disadvantage for a hidden PC in noisy armor, and no in-combat skill/
  ability check applies Jack of All Trades or Reliable Talent (the
  standalone `check.py::resolve_check` is the only consumer today). A Mage
  Armor cast does not flip a target's derived `ac_calc_mode`. Feature-
  driven skill bonuses (Divine Order Thaumaturge, Primal Order Magician,
  Primal Knowledge) are similarly unread anywhere.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py`)

## Architecture (2026-08-22)

- **Reactions are not data-driven.** `orchestrator.py` recognizes reactions
  through a closed `ReactionTrigger` literal that names a specific spell
  (`"targeted_by_magic_missile"`), plus per-spell branches
  (`_apply_magic_missile_shield_carveout`, `_hellish_rebuke_target_invalid`,
  `_drain_counterspell_reaction`). This contradicts the project's central design
  claim that new content is a data change, not an engine change: The typed
  vocabulary now ships (`ActivationBlock.reaction_conditions` /
  `ReactionTriggerKind`, C22); the orchestrator's `ReactionTrigger` Literal and
  the per-spell branches still need to read it (no cluster owns it). Note the
  shipped canonical still stores the inheriting activity's own `type` (e.g.
  Shield's utility activity says `action` while carrying populated
  `reaction_conditions`) — consumers must not gate on
  `activation.type == "reaction"` until the inheritance regen lands; also, an
  empty `reaction_conditions` does not mean "not a reaction" (only the four
  SRD spell phrasings plus exact shape matches are typed).
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py`)
- **Engine does not yet read `canonical/conditions/`.** The dataset category
  exists (C22, `AssetLoader.get_condition`), mirroring `rules/conditions.py`;
  the engine should prefer the data when present and
  fall back to the Python registry. Still open after C12 and C18 (neither
  reads the category); unowned.
  (`packages/dnd5e-engine/src/dnd5e_engine/rules/conditions.py`)
- **`orchestrator.py` is ~13.4k lines**, well over a third of the engine,
  holding the reaction queue, item/feature charge accounting, the monster
  turn, the effect lifecycle, the conjurations and the turn loop. Each is a
  coherent module; splitting them would make the combat loop readable
  without changing behaviour.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py`)

## Spatial mechanics (grid backend is in place; these are additive)

- **Route choice is fewest-squares, not cheapest.** `GridTopology.shortest_path`
  (`spatial.py`) is BFS over legal steps — walls, diagonal corner-cutting and
  enemy-occupied cells are all honoured (C16) — and `_handle_move` charges each
  leg's `edge_distance` to the movement budget, but the SEARCH does not minimise
  that cost. A mover is therefore routed straight through difficult terrain when
  a same-length detour would be cheaper (pinned by C16-S06). No threat-aware
  routing, no multi-tile creatures.
  (`packages/dnd5e-engine/src/dnd5e_engine/spatial.py::GridTopology.shortest_path`)

- **Thunderwave's push is an engine-side registry, not data** (2026-08-27).
  `activities/forced_movement.py::FORCED_MOVEMENT_RIDERS` names the spell by
  slug because the canonical activity carries the push only as prose. C22 seam:
  a typed push field on the save activity + a translator rule, then delete the
  registry.
  (`packages/dnd5e-engine/src/dnd5e_engine/activities/forced_movement.py`)
- **Line width is not modelled** (2026-08-27). `cells_in_template("line")` is
  one cell wide, so a 5-ft-wide Lightning Bolt is treated as a 1-cell ray and a
  wider `template.width` is ignored.
  (`packages/dnd5e-engine/src/dnd5e_engine/spatial.py::cells_in_template`)
- **An opportunity attack can leave a walking monster on its ally's cell**
  (2026-11-14). The closing walk passes through an ally's space and plans to end
  on a free cell (SRD 5.2: "You can't willingly end a move in a space occupied by
  another creature"), but an opportunity attack that drops its Speed to 0
  mid-route (a Slow hit on a Speed-10 monster) leaves it on the cell it was
  leaving, which may be that ally's. It did not choose to end there; the SRD's Prone consequence for
  ending a turn in another creature's space is not applied.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_plan_closing_route`)
- **A spaced cell id is stored as written (2026-09-27, C21b).**
  `GridTopology.is_valid_cell` parses with `int()`, which also reads `"1, 1"`
  or `" 1,1"`, so `start_combat` seats a combatant at such a `zone_id` and
  Spiritual Weapon places its force at such a `target_zone_id` verbatim: a
  string no other position check matches (another creature can enter that
  space, an area of effect misses it). A `move` to one fails `unreachable`,
  and Summon Dragon refuses one with `target_invalid`.
  (`packages/dnd5e-engine/src/dnd5e_engine/spatial.py::GridTopology.is_valid_cell`)
- **Truesight sees into Heavily Obscured cells (2026-09-27, C23).** SRD 5.2
  Truesight: "your vision pierces through" Darkness, Invisibility, visual
  illusions, transformations and the Ethereal Plane — not fog or foliage. The
  scene model treats Truesight like Blindsight at an `obscurement_cells`
  "heavy" cell (pinned by `test_can_see_heavy_obscurement_beats_darkvision_but_not_blindsight`),
  and a grid cell can't say whether its heavy obscurement is magical
  Darkness or fog, so the fix needs that distinction first. (C23 stopped
  Truesight from working through the Blinded condition.) Since C27 a
  templated monster has its stat block's senses, so the 17 SRD creatures with
  Truesight see into fog this way (amended 2026-10-06, C27).
  (`packages/dnd5e-engine/src/dnd5e_engine/spatial.py::GridTopology.can_see`)
- **Vision is scene-lit only** (2026-08-27, amended 2026-09-02, 2026-09-03).
  No light sources (torches, *Light*, *Darkness*), no viewer-side
  obscurement, no Blinded emission from darkness; `can_see` reads
  `GridScene.lighting` / `obscurement_cells` plus the viewer's projected
  senses. Sunlight Sensitivity's attack-roll half closed C18 (the new
  whole-scene `GridScene.sunlight` flag); its ability-check half (the
  trait disadvantages ALL ability checks in sunlight) is still open (see
  "Typed traits are hydrated..." under "Audit 2026-08-26 — monsters" below).
  No *See Invisibility*-style effect flag
  pierces the Invisible condition either (C16b) — only
  blindsight/
  truesight in range with line of sight do, via
  `orchestrator.py::_pierces_invisibility`; an effect-vocabulary carve-out is
  a future cluster's seam.
  (`packages/dnd5e-engine/src/dnd5e_engine/spatial.py::GridTopology.can_see`)
- **An area the engine can't map onto the grid affects only its named target
  (2026-10-03, C25; amended 2026-10-04, C26a).** A `wall` template (Blade
  Barrier, Tsunami, Wall of Fire, Wall of Thorns, Wind Wall) or a size written
  as a formula (Confusion's `@item.level`) has no grid geometry, so the engine
  logs `aoe_template_unsupported` and resolves it against the named target
  alone (nobody, if the intent names none), with no `AreaTargeted`. A
  monster's (the Efreeti's Wall of Fire, the Glabrezu's Confusion) resolves
  against the creature the AI targets (amended 2026-10-04, C26b).
  (`packages/dnd5e-engine/src/dnd5e_engine/areas.py::area_template`,
  `packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_area_targets`,
  `::_monster_area`)
- **A counted area's named creatures aren't checked against its template
  (2026-10-04, C26a).** For "up to N creatures" (Slow's six, Mass Cure Wounds'
  six, Phantasmal Force's one) the engine takes the creatures
  `PlayerIntent.target_ids` names — or a lone `target_id` when N is 1 —
  wherever they stand: it anchors a Cube, Cone or Line at the caster and can't
  place Slow's 40-foot Cube "within range", and Phantasmal Force's Cube is the
  illusion's size, not its target area. Only too many names, a repeated name
  and a name not in the combat are refused.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_area_plan`)
- **An area's point of origin is a creature's cell, never an empty one
  (2026-10-04, C26a).** A Sphere or Cylinder centres on the named target's cell
  (else the caster's), and a Cone, Cube, Line or Emanation starts at the
  caster's; SRD 5.2's "a point you choose within range" on an empty cell
  (`target_zone_id`) is not accepted for an area. The monster AI centres a
  Sphere or Cylinder on a foe it can see, so it never places one on an empty
  cell between two groups (amended 2026-10-04, C26b). A monster's own ranged
  Cube spell inherits the caster-anchor too: see the row below.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_area_origin`,
  `packages/dnd5e-engine/src/dnd5e_engine/areas.py::best_aim`)
- **A monster's ranged Cube spells land only next to it (2026-10-06,
  C26b).** Web, Entangle, Faerie Fire, Hypnotic Pattern and Slow anchor at
  the caster's cell under the point-of-origin model above (see
  `docs/concepts/grid.md`): whatever the spell's own range, the built-in AI
  can only place the Cube at its own feet, in one of the eight directions,
  never offset toward a foe it can see at range.
  (`packages/dnd5e-engine/src/dnd5e_engine/areas.py::best_aim`)
- **A monster's Magic Missile fires one dart (2026-11-14).** A stat-block
  cast resolves the spell's activities against the turn's one target (or the
  area it places), and never expands a count-bearing activity: the Night Hag's
  level 4 Magic Missile deals one dart's damage, not six. A player's cast and
  an item's cast split their darts (`_count_scaled_targets`).
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_resolve_monster_cast`)
- **An item's cast is not range-gated (2026-11-14).** The spell range gate
  reads only a `cast_spell` intent, so a `use_item` that casts a spell (a
  Necklace of Fireballs bead, thrown "up to 60 feet") reaches a named target
  or centres its area at any distance.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_spell_out_of_range`)
- **Monster-cast AoE applies no forced-movement rider** (2026-08-27). Only the
  player-intent cast path calls `activities/forced_movement.py`, so a monster
  casting Thunderwave deals damage but pushes nobody.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::advance_monster_turn`)
## Effect-change sidecars (2026-07-02)

- **Two effect-key namespaces for check/save bonuses (2026-08-26).** The public
  standalone check resolver folds `check.bonus` / `check.skill_check.bonus` /
  `check.ability_check.bonus` / `save.bonus` / `save.saving_throw.bonus` /
  `save.<long ability>.bonus` (e.g. `save.wisdom.bonus`), while the activity path
  (F1d) folds `abilities.check` / `abilities.skill` / `abilities.<ab>.save` (plus
  the Foundry-native `system.bonuses.abilities.*` / `system.abilities.<ab>.
  bonuses.save` spellings) into the `check_modifiers` / `save_modifiers`
  sidecars. An ActiveEffect authored against one key set is therefore INERT on
  the other surface. Recommended resolution: alias the standalone resolver's key
  set onto the `abilities.*` family (one normalization table, both consumers).
  Not aliased, deliberately, so F1d stayed behaviour-preserving; neither C12
  nor C19 took it up.
  (`packages/dnd5e-engine/src/dnd5e_engine/check.py::_KIND_TO_BUCKETS`,
  `packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_fold_d20_test_bonus`).
## Class / species feature mechanics

- **Unconsumed `system.bonuses.heal.*` buckets (2026-08-26).**
  `activities/heal.py::resolve_heal` never reads any bonus sidecar off
  `ActivityResolutionContext` (unlike `attack.py`'s `passive_*_damage_bonus`
  fields), so a `system.bonuses.heal.*` change on an active effect is inert.
  (The attack/damage, `spell.dc` and — as of F1d — `abilities.check` /
  `abilities.skill` / `abilities.<ab>.save` families are folded.)
  (`packages/dnd5e-engine/src/dnd5e_engine/activities/heal.py`)
- **Rage's Heavy-armor rules and its 10-minute cap are not modelled
  (2026-09-24, C20 scope cut).** SRD 5.2: "You can enter it as a Bonus Action
  if you aren't wearing Heavy armor"; it "ends early if you don Heavy armor";
  "You can maintain a Rage for up to 10 minutes." Entry isn't gated on
  `Combatant.worn_armor` and armor is never donned in combat. The corpus
  effect's `rounds: 10` (one minute) stays the outer cap, because `rounds`
  wins over its `seconds: 600`. Its "No Concentration or Spells" rule applies
  (2026-12-04): entering Rage ends Concentration and removes any spell the
  barbarian readied from the pending reactions, and a `cast_spell` or a
  `ready` of a spell while raging is refused `no_spellcasting`. A
  `use_item` that casts a spell is not checked.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_hook_rage_extension`)
- **Persistent Rage's Rage recovery on rolling Initiative is not applied
  (2026-09-25).** SRD 5.2 Persistent Rage (Barbarian 15): "When you roll
  Initiative, you can regain all expended uses of Rage. After you regain uses
  of Rage in this way, you can't do so again until you finish a Long Rest."
  The corpus carries it as an activity triggered "When you roll initiative"
  (`dnd5eactivity000`), which `start_combat` never runs, so Rage uses a host
  seeds as spent (`PartyMemberSpec.custom_counters`) stay spent. The rest of
  the feature applies (no extension needed; only Unconscious ends it early),
  under the same one-minute outer cap as above where SRD 5.2 says it "now
  lasts for 10 minutes".
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::start_combat`,
  `packages/dnd5e-srd-data/src/dnd5e_srd_data/canonical/features/persistent-rage.json`)
- **Monk's Focus features other than Flurry of Blows don't reach the action
  economy (2026-09-24, C20 scope cut).** SRD 5.2 Patient Defense: "You can take
  the Disengage action as a Bonus Action. Alternatively, you can expend 1
  Focus Point to take both the Disengage and the Dodge actions as a Bonus
  Action." Step of the Wind: "You can take the Dash action as a Bonus Action.
  Alternatively, you can expend 1 Focus Point to take both the Disengage and
  Dash actions as a Bonus Action, and your jump distance is doubled for the
  turn." Their corpus effects are markers (a "Disengaged" effect, a `dodging`
  status) that never set `Combatant.disengaging_this_turn` or `dodging`, Step
  of the Wind adds no movement, and the corpus ships only its Focus Point
  version, so `use_feature` refuses both (`unsupported_activity`) before
  anything is spent (amended 2026-12-03). Stunning Strike's Focus Point is
  another feature's pool (see "Feature options that spend another feature's
  use").
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_feature_activity_cost`)
- **A one-attack actor's turn still ends with its Attack action (2026-09-24,
  C20 scope cut; narrowed 2026-12-21).** C14 ends the turn of an actor with one
  attack per Attack action at its first swing (the back-compat pin
  `test_one_attack_actor_ends_turn_on_first_swing_back_compat`), so a Fighter
  2–4 has to use Action Surge, and any such actor its movement and its other
  Bonus Actions (a Rogue's Cunning Action, a Bonus Action spell), before the
  Attack action. A Light off-hand attack, strikes a Flurry still owes and a
  Monk's Bonus Unarmed Strike keep the turn open; that strike then ends it, so
  the Monk moves before striking. SRD 5.2 imposes no such order.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_attack_action_is_spent`)
- **Flurry of Blows strikes still owed are lost when a turn-ending Action
  comes next (2026-09-25).** SRD 5.2 Flurry of Blows: "You can expend 1 Focus
  Point to make two Unarmed Strikes as a Bonus Action." The Focus Point and
  the Bonus Action are paid when the Flurry is committed, and the strikes are
  the monk's next Unarmed Strike attacks. They keep the turn open after the
  Attack action, but a Dodge, Help, Grapple or Shove still ends the turn at
  once, so the paid strikes lapse unmade.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_end_action`)
- **A Monk's Grapple or Shove can't be its Bonus Unarmed Strike or a Flurry
  strike, and `use_bonus_action` on either is ignored (2026-09-25).** SRD 5.2
  Martial Arts: "Bonus Unarmed Strike. You can make an Unarmed Strike as a
  Bonus Action." An Unarmed Strike is "a melee attack that involves you using
  your body to damage, grapple, or shove a target within 5 feet of you", and
  Flurry of Blows makes "two Unarmed Strikes". The `grapple` and `shove`
  intents always take the Action, even with `use_bonus_action=True` or Flurry
  strikes owed; the flag is silently ignored rather than refused.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_handle_grapple`,
  `packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_handle_shove`)
- **Action Surge: a refused cast still ends the turn, and the extra action
  funds no feature or item (2026-09-24, C20 scope cut).** A cast refused for
  want of a slot, countered, attempted as a Ritual or over-counted ends the
  turn as before, even with an extra action left. SRD 5.2 bars only the Magic
  action ("On your turn, you can take one additional action, except the Magic
  action."), but the corpus doesn't mark which features and items need one,
  so every `use_feature` and `use_item` counts as a Magic action, except
  Breath Weapon, which replaces an attack of the Attack action (amended
  2026-12-04).
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_MAGIC_ACTION_INTENTS`)
- **Action Surge refuses an Attack action followed by a Magic action
  (2026-09-25).** SRD 5.2 Action Surge: "On your turn, you can take one
  additional action, except the Magic action." A surged turn may hold one
  Magic action and one other action in either order, but the engine pays
  each Action-costed intent with the base Action first and the extra action
  second, and the extra action can't fund a Magic action. So an attack, then
  a `cast_spell`, is refused (`CastFailed(reason="no_action_economy")`,
  nothing spent, turn kept), while the cast, then the attack, works, although
  the attack could have used the extra action.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_action_payment`)
- **A Loading weapon gets no second shot on Action Surge's extra action
  (2026-09-25).** SRD 5.2 Loading: "You can fire only one piece of ammunition
  from a Loading weapon when you use an action, a Bonus Action, or a Reaction
  to fire it, regardless of the number of attacks you can normally make." The
  engine caps a Loading weapon at one shot per turn, a cap that assumed one
  action per turn: after a surge, a Heavy Crossbow shot on the extra action is
  refused with `AttackFailed(reason="weapon_already_fired")`, although that
  action starts a new Attack action.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_loading_weapon_already_fired_failure`)
- **Two Hand Crossbows get no Light extra attack (2026-12-21).** The same
  one-shot-per-turn Loading cap refuses the Bonus Action shot with a second
  Hand Crossbow (`AttackFailed(reason="weapon_already_fired")`, nothing
  spent), although the Loading text above allows one shot per action, Bonus
  Action or Reaction. The Hand Crossbow is the only dataset weapon with both
  properties.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_loading_weapon_already_fired_failure`)
- **Magic Weapon enchants every copy of a weapon (2026-12-21).** SRD 5.2
  Magic Weapon: "You touch a nonmagical weapon." An intent names a weapon by
  slug and the enchantment binds to that slug, so for a character with two
  Shortswords the bonus reaches both, the Light extra attack's included.
  Telling them apart needs an intent that names one copy.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_conjuration_carrier`)
- **Brutal Strike isn't tied to a Reckless Attack hit (2026-09-25; predates
  C20).** SRD 5.2 Brutal Strike (Barbarian 9): "If you use Reckless Attack,
  you can forgo any Advantage on one Strength-based attack roll of your choice
  on your turn. The chosen attack roll mustn't have Disadvantage. If the
  chosen attack roll hits, the target takes an extra 1d10 damage of the same
  type dealt by the weapon or Unarmed Strike, and you can cause one Brutal
  Strike effect of your choice." The corpus carries it as a
  `special`-activation damage activity, and Reckless Attack has no activity,
  so nothing binds it to an attack roll: `use_feature brutal-strike` is
  refused (`unsupported_activity`) before anything is spent (amended
  2026-12-03).
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_resolve_feature_invocation`,
  `packages/dnd5e-srd-data/src/dnd5e_srd_data/canonical/features/brutal-strike.json`)
- **Bardic Inspiration applies to weapon attack rolls only (2026-09-24, C20
  scope cut).** SRD 5.2: "Once within the next hour when the creature fails a
  D20 Test, the creature can roll the Bardic Inspiration die and add the number
  rolled to the d20". `redeem_granted_die` rides only an `attack` intent:
  `cast_spell` ignores it, so a spell attack roll never uses the die. Saves and
  ability checks have no intent field to carry the holder's choice, so the die
  never helps them either. The grant is gated on 60 feet but not on "who can see or hear
  you" (amended 2026-12-03), and a die whose bard isn't in the combat can't be
  redeemed (its size is read from that bard's `@scale.bard.inspiration`).
  (`packages/dnd5e-engine/src/dnd5e_engine/activities/attack.py`,
  `packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_redeemed_die`)
- **Font of Inspiration and Superior Inspiration are not modelled
  (2026-09-25).** SRD 5.2 Font of Inspiration (Bard 5): "You now regain all
  your expended uses of Bardic Inspiration when you finish a Short or Long
  Rest. In addition, you can expend a spell slot (no action required) to
  regain one expended use of Bardic Inspiration." Superior Inspiration (Bard
  18): "When you roll Initiative, you regain expended uses of Bardic
  Inspiration until you have two if you have fewer than that." Now that
  Bardic Inspiration is capped (C20), this bites: the corpus feature recovers
  on a Long Rest only, so `recover_feature_uses` after a Short Rest leaves a
  Bard 5's spent uses spent, and nothing restores a use from a spell slot or
  at Initiative.
  (`packages/dnd5e-srd-data/src/dnd5e_srd_data/canonical/features/bardic-inspiration.json`,
  `packages/dnd5e-engine/src/dnd5e_engine/rest.py::recover_feature_uses`)
- **`use_feature` resolves only an allowlist of feature activities
  (2026-12-03).** Every other feature activity is refused before anything is
  spent, with `unsupported_activity` (or `not_in_combat`, below), because the
  engine cannot yet do what its SRD 5.2 text says. The allowlist, and the
  group each refused activity belongs to, are pinned activity by activity in
  `packages/dnd5e-engine/tests/test_feature_activity_conformance.py`; the
  groups follow.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_RESOLVED_FEATURE_ACTIVITIES`)
- **Features that ride a hit, a spell or another activity (2026-12-03).**
  Sneak Attack ("Once per turn, you can deal an extra 1d6 damage to one
  creature you hit with an attack roll"), Cunning Strike, Devious Strikes,
  Hunter's Prey, Superior Hunter's Prey, Foe Slayer, Frenzy, Brutal Strike and
  Improved Brutal Strike, Stunning Strike, Open Hand Technique, Quivering
  Palm's Instill Vibrations, Empowered Strikes, Heightened Focus, Hurl Through
  Hell ("Once per turn when you hit a creature with an attack roll"),
  Elemental Affinity, Empowered Evocation, Overchannel, Disciple of Life,
  Blessed Healer, Improved Blessed Strikes, Dark One's Blessing, Land's
  Aid's healing, and the picks Blessed Strikes (Divine Strike, Potent
  Spellcasting), Elemental Fury's Primal Strike, every Metamagic option
  ("When you cast a spell"), Eldritch Smite, Lifedrinker ("when you hit a
  creature with your pact weapon") and the Goliath's Fire's Burn, Frost's
  Chill and Hill's Tumble add to a hit, a spell or another activity. Their corpus
  activities carry no such link, so they are refused rather than resolved on
  their own; several also use formula shapes the activity layer cannot
  evaluate (see "Feature formula shapes" below).
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_resolve_feature_invocation`)
- **Reaction and triggered features have no trigger (2026-12-03).** Cutting
  Words, Countercharm, Deflect Attacks, Deflect Energy, Slow Fall, Uncanny
  Dodge, Retaliation, Superior Hunter's Defense, Multiattack Defense,
  Relentless Rage, Relentless Endurance, Tactical Mind ("When you fail an
  ability check, you can expend a use of your Second Wind"), Indomitable,
  Stroke of Luck, Dark One's Own Luck, Peerless Skill, Survivor, Disciplined
  Survivor, and the picks Stone's Endurance and Storm's Thunder ("When you
  take damage"), Gift of the Protectors' protection and Investment of the
  Chain Master's Resistance act on an event (a hit, a failed save or check, a drop
  to 0 Hit Points) that `use_feature` on the user's own turn cannot name. They
  are refused (see "Reactions are not data-driven").
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_classify_action_cost`)
- **Activities that regain or convert a resource (2026-12-03).** Uncanny
  Metabolism ("When you roll Initiative, you can regain all expended Focus
  Points"), Persistent Rage, Archdruid, Font of Inspiration's recharge, Intimidating Presence's, Holy Nimbus's, Dragon
  Wings' and Hurl Through Hell's use restores, Wild Resurgence, Natural
  Recovery, Sorcerous Restoration, Sorcery Incarnate, Signature Spells'
  expended casts and Eldritch Master restore a use, a slot or a point, often
  at Initiative or at a cost no `use_feature` field carries. They are refused,
  and no event reports a regained slot or point (see "Event stream
  observability"); Font of Magic is the one resolved conversion.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_apply_feature_resources`)
- **Enchantments other than Magic Weapon (2026-12-03).** Sacred Weapon ("imbue
  one Melee weapon that you are holding with positive energy"),
  Martial Arts' Master weapons, Spell Mastery's and Signature Spells' choices,
  and the picks Eldritch Spear and Repelling Blast (a chosen cantrip) and Pact
  of the Blade (a bonded pact weapon, and its attack with that weapon) change
  a weapon or a spell the engine does not change mid-combat; they are
  refused.
  (`packages/dnd5e-engine/src/dnd5e_engine/activities/effects.py`)
- **Features that cast a spell (2026-12-03).** Favored Enemy ("You always
  have the Hunter's Mark spell prepared. You can cast it twice without
  expending a spell slot"), Wild Companion ("cast the Find Familiar spell"),
  Dragon Companion, Natural Recovery's cast, Divine Intervention, Greater
  Divine Intervention, Pact of the Chain ("You learn the Find Familiar spell
  and can cast it") and the Eldritch Invocations that cast a spell "without
  expending a spell slot" (Armor of Shadows, Ascendant Step, Fiendish Vigor,
  Gift of the Depths, Mask of Many Faces, Master of Myriad Forms, Misty
  Visions, One with Shadows, Otherworldly Leap, Visions of Distant Realms,
  Whispers of the Grave) cast a spell on the feature's use. The cast does not run
  through the spell's own rules (a free cast's damage rides the cast, not a
  later hit; Find Familiar has no summon), so they are refused. A host plays
  most of them as casts instead, with `PartyMemberSpec.slotless_casts` and
  `at_will_casts` (2026-12-24). Not covered that way: Fiendish Vigor takes the
  highest number of False Life's die, which is still rolled; One with Shadows
  needs Dim Light or Darkness, which nothing checks; and the slots that
  Natural Recovery, Arcane Recovery and Magical Cunning give back.
  (`packages/dnd5e-engine/src/dnd5e_engine/activities/cast.py`)
- **Feature options that spend another feature's use (2026-12-03).** Sear
  Undead and Preserve Life (a use of Channel Divinity), Abjure Foes ("expend
  one use of this class's Channel Divinity") and Land's Aid ("expend a use of
  your Wild Shape") name another feature's pool in their
  `consumption.targets`; `_feature_activity_cost` charges only the feature's
  own pool, so they are refused rather than resolved for free. Sear Undead
  also needs its "minimum of 1d8" on a Wisdom modifier of 0 or less.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_feature_activity_cost`)
- **Feature effects the engine does not apply (2026-12-03).** Turn Undead
  ("Each Undead of your choice within 30 feet of you": the activity hits one
  named creature of any type), Divine Sense, Innate Sorcery, Steady Aim ("You
  can use this feature only if you haven't moved during this turn"), Aura of
  Protection, Aura of Courage, Holy Nimbus, Nature's Sanctuary, Nature's Veil,
  Tireless, Restoring Touch, Superior Defense, Quivering Palm's End
  Vibrations, Intimidating Presence, Dragon Wings, Fast Hands' Use an Object,
  the picks Gaze of Two Minds, Gift of the Protectors' names and Cloud's
  Jaunt, and the species' Adrenaline Rush, Draconic Flight, Stonecunning and
  Large Form
  apply a marker effect, an aura, movement, a check or a condition change the
  engine does not model for a feature. They are refused.
  (`packages/dnd5e-engine/src/dnd5e_engine/activities/effects.py`)
- **Activities that take a minute or a rest (2026-12-03).** Magical Cunning
  ("an esoteric rite for 1 minute"), Arcane Recovery ("When you finish a
  Short Rest"), Investment of the Chain Master's Find Familiar casts (an
  hour's activation in the dataset), and any other activity that takes a minute or longer or
  happens at a rest, are refused `not_in_combat`; a host applies them between
  combats.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_OUT_OF_COMBAT_ACTIVATIONS`)
- **A Font of Magic slot and a regained point emit no event (2026-12-03).**
  Creating a slot or converting one into Sorcery Points changes
  `LiveCombatView.spell_slots_by_entity` and the feature's use counter, but no
  event reports either, so a host following only the event stream misses them.
  (`packages/dnd5e-engine/src/dnd5e_engine/events.py`)
- **No read model of what a creature can do now (2026-12-03; amended
  2026-12-21).** The feature activities the engine resolves at all are public
  (`resolved_feature_activities`), but that list is the same for every
  creature. A host still learns that a feature, an item or an action is
  unavailable to one creature only by submitting it and reading the refusal;
  nothing lists the features, activities and resources a creature can use
  this turn.
  (`packages/dnd5e-engine/src/dnd5e_engine/views.py`)
- **Feature formula shapes the activity layer cannot evaluate (2026-09-25;
  predates C20; amended 2026-12-21).** Until 0.8.5 these 19 feature
  activities raised `ValueError` out of `submit_player_intent` after their
  cost was spent; `use_feature` now refuses them before anything is spent
  (they are outside its allowlist), but each needs its formula shape before
  it can resolve. By cause:
  - a save DC by ability (`save.dc.calculation` `wis`, `dex` or empty), which
    `activities/save.py::_resolve_dc` refuses — SRD 5.2 Monk's Focus: "Some
    features that use Focus Points require your target to make a saving
    throw. The save DC equals 8 plus your Wisdom modifier and Proficiency
    Bonus.": Stunning Strike, Open Hand Technique (2 activities), Deflect
    Attacks, Deflect Energy and Quivering Palm; Cunning Strike: "If a Cunning
    Strike effect requires a saving throw, the DC equals 8 plus your
    Dexterity modifier and Proficiency Bonus." (2), and Devious Strikes (3),
    whose effects "are now among your Cunning Strike options"; Relentless
    Rage: "you can make a DC 10 Constitution saving throw … Each time you use
    this feature after the first, the DC increases by 5."; and Intimidating
    Presence: "a Wisdom saving throw (DC 8 plus your Strength modifier and
    Proficiency Bonus)";
  - an unhandled roll-data token in `activities/formula.py`: `@scaling` in
    Disciple of Life, Blessed Healer and Cunning Strike, `@item.uses.spent` in
    Overchannel;
  - a dice expression `activities/dice.py` can't parse: `max(…)` in Tireless
    and Dark One's Blessing.
  (`packages/dnd5e-engine/src/dnd5e_engine/activities/save.py`,
  `packages/dnd5e-engine/src/dnd5e_engine/activities/formula.py`,
  `packages/dnd5e-engine/src/dnd5e_engine/activities/dice.py`,
  `packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_resolve_intent_activities`)
- **An Emanation never includes its creature of origin, even when its text
  says otherwise (2026-10-04, C26a).** SRD 5.2 Dust of Sneezing and Choking:
  "forcing yourself and every creature in a 30-foot Emanation originating
  from you to make a DC 15 Constitution saving throw." `area_template`'s
  `radius` row always sets `includes_origin=False`, so its `use_item` now
  catches everyone else within 30 feet, but never the user. Preserve Life's
  "which can include you" (below) is the healing twin.
  (`packages/dnd5e-engine/src/dnd5e_engine/areas.py::area_template`)
- **Preserve Life's "divide those Hit Points among them" is not modelled
  (2026-10-04, C26a).** Its heal is an area of your choice (a 30-foot
  Emanation), and an area heal gives every creature it affects the whole
  amount, so if `use_feature` resolved it each ally in range would regain the
  whole `5 * @classes.cleric.levels` pool rather than a share. The cleric's
  own space is outside its Emanation (an Emanation never includes its
  creator — see above), so it can't heal itself ("which can include you"),
  and the "no more than half its Hit Point maximum" cap is not applied.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_area_targets`)
- **`affects.special` creature-type restrictions are not honoured
  (2026-10-04, C26a).** Sear Undead's save and the Helm of Brilliance's
  Diamond Light both carry `target.affects.special == "Undead"`; a Calm
  Emotions-style "Each Humanoid" is narrower still — its restriction lives
  only in description prose, with no typed field at all. `select_affected`
  reads `affects_type` (`"enemy"`/`"ally"`), `choice` and `count`, but never
  `special`, so now that these feature and item areas resolve (C26a), they
  catch every creature, or every enemy, in range rather than only the
  named creature type.
  (`packages/dnd5e-engine/src/dnd5e_engine/areas.py::select_affected`)
- **Item text that changes whom a delegated spell targets is not honoured
  (2026-11-14; amended 2026-12-22).** An item's one `cast` places the template
  its own `target.override` states (the Cloak of Arachnida's 40-foot Cube, the
  Wand of Fear's 60-foot Cone), but whom the area affects is still read off the
  spell. The Ring of Animal Influence casts "Fear (affects Beasts only)", a
  restriction that lives only in the activity's name and the description, so its
  Cone catches allies and non-Beasts alike and can Frighten creatures the item
  text excludes. The `affects` of an override is not read either: the Ring of
  Jumping ("can target only yourself") and the Ring of Water Walking
  ("targeting only yourself") override it to `self`, and the use still lands on
  the creature `target_id` names. An override's range is carried onto the area,
  but nothing checks it: see "An item's cast is not range-gated".
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_with_item_template`)
- **Item formulas the engine cannot evaluate (2026-11-27; amended
  2026-12-21).** A `use_item` that resolves one is refused
  `unsupported_activity` with nothing spent (`activities/preflight.py`); it
  used to raise `ValueError` after the intent was accepted. By cause:
  - `@mod` in the Shield of the Cavalier's own melee attack, which names no
    ability and which `use_item` resolves without its weapon;
  - `@scaling`: see the Hat of Many Spells and the Helm of Brilliance above.
  (`packages/dnd5e-engine/src/dnd5e_engine/activities/preflight.py`)
- **A Retributive Strike is two uses, and leaves the staff whole
  (2026-12-21).** SRD 5.2 Staff of Power: "You can take a Magic action to break
  the staff ... The staff is destroyed ... You have a 50 percent chance to
  instantly travel to a random plane of existence, avoiding the explosion."
  The dataset splits the wielder's damage and the others' save into two
  activities, and a `use_item` resolves the one it names, so the whole strike
  takes two Actions. The staff keeps its charges and can strike again, and the
  50 percent chance is not rolled. The Staff of the Magi has the same shape.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_item_activities`)
- **`@item.uses.value` inside a spell an item casts reads the item's charges,
  not the spell's own count (2026-12-21).** Tsunami's and Delayed Blast
  Fireball's formulas mean the spell's uses, a round counter Foundry keeps on
  the spell; the engine has no such counter and reads the item's remaining
  charges (`activities/formula.py`). For the one bundled case, the Ring of
  Elemental Command's Tsunami, both are 5. An item a host defines that casts
  either spell from another pool rolls the wrong number of dice.
  (`packages/dnd5e-engine/src/dnd5e_engine/activities/cast.py::delegate_cast`)

### Passive-stat projection (`activities/passive_stats.py`)

The interpreter now projects always-on `dr` (damage resistance), `di`
(immunity), `dv` (vulnerability), `ci` (condition immunity), `senses`, and
`movement` (walk-speed bonus + typed non-walk modes) at combat start, plus the
activation-gated Rage `dr` fold on the active-effect path. One entry
of the passive-projection spec allowlist remains recognized-but-deferred for lack of a landing
zone + apply logic:

- **Ability scores (direct passive overrides) and languages** (amended
  2026-09-23, C19) — each still needs its own landing zone + apply logic.
  `ac.calc`, `weaponProf`, `armorProf` and HP bonuses are now read by
  `derive_sheet` — outside this interpreter's own allowlist,
  `rules/character.py` reads the same always-on `changes` list directly
  (`ac_modes_from_changes`, `armor_training_from_changes`,
  `weapon_proficiencies_from_changes`, `hit_point_bonus`). A feature that
  overrides an ability score directly (rather than through a
  `background:`/`asi:` choice token) and species/feature language grants
  are still routed to `skipped_keys`.

## Conjurations and shape-shifting (2026-09-25, C21a)

- **Only attack-roll actions of a stat block can be commanded, and a
  Multiattack's composition is not enforced (2026-09-25, C21a; amended
  2026-09-26, C21b).** `stat_block_action_id` refuses a save action (a Breath
  Weapon, Venomous Spew, a Roar) and the Multiattack itself; the host picks
  every swing of the Attack action, so "one Bite attack and one Claw attack"
  can be two Bites. A summoned Draconic Spirit's Breath Weapon is refused too,
  so its Multiattack ("…and it uses Breath Weapon") gives only the Rends;
  Summon Dragon's `match.saves` (the caster's spell save DC) lands with the
  first commandable save action. Commanding a save action (deferred,
  2026-10-04, C26a) needs: `_stat_block_attack_failure` to accept one; the
  whole Action as its cost, not one Multiattack swing; aim from `direction` or
  `target_id` through the area resolver; `action_unavailable` when it is spent
  or used up and `out_of_range` when its origin is beyond its range;
  `_mark_monster_action_used` when it commits; and, for a summon, the caster's
  save DC and the Draconic Spirit's damage-type choice.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_stat_block_attack_failure`)
- **A form's melee reach is 5 feet (2026-09-25, C21a; amended 2026-09-26,
  C21b; amended 2026-10-03, C24).** The corpus carries no melee reach for a
  monster, so a transformed creature swings at 5 feet whatever its form — its
  opportunity attack too, now that one resolves through the stat block
  (`_stat_block_opportunity_attack` falls back to the same
  `Combatant.melee_reach_ft` the on-turn path does). A summoned Draconic
  Spirit's `melee_reach_ft` is 5 too, though its Rend reaches 10 feet; a
  commanded Rend reads the action's own range, so only a reader of the field
  sees 5.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_physical_stat_fields`,
  `::_stat_block_opportunity_attack`)
- **A shape-shifted creature keeps its items and class features
  (2026-09-25, C21a).** Casting, readying a spell and weapon attacks are
  refused, but `use_item` is not — SRD 5.2 Wild Shape: "Your ability to
  handle objects is determined by the form's limbs rather than your own";
  Polymorph: "The creature can't use or otherwise benefit from any of that
  equipment" — and a polymorphed creature can still `use_feature`, though
  Polymorph replaces its game statistics (only its Wild Shape is refused).
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_shape_shifted_failure`)
- **Beast Spells (Druid 18) is not modelled (2026-09-25, C21a).** SRD 5.2:
  "While using Wild Shape, you can cast spells in Beast form, except for any
  spell that has a Material component with a cost specified or that consumes
  its Material component." A Druid 18 in a form is refused every spell.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_shape_shifted_failure`)
- **A form can't be carried into a combat (2026-09-25, C21a).** An effect
  flagged `transform_form` passed to `start_combat(active_effects=...)` sits
  on the creature without swapping its statistics, so a Wild Shape or
  Polymorph begun before the combat is lost.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_seed_active_effects`)
- **Temporary Hit Points are one bucket (2026-09-25, C21a).** SRD 5.2: "If
  you have Temporary Hit Points and receive more of them, you decide whether
  to keep the ones you have or to gain the new ones." The engine keeps the
  larger and can't tell sources apart: Polymorph's end empties the bucket
  only when its grant raised it; otherwise the creature keeps the older
  Temporary Hit Points, and their running out ends the spell.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_revert_transform_on_expiry`)
- **No monster casts a construct or summon spell (2026-09-26, C21a; amended
  2026-09-26, C21b).** The monster AI skips a spell with no attack, save or
  damage activity of its own, so no monster casts Spiritual Weapon or Summon
  Dragon, whose only activity is a `summon`. Counting Spiritual Weapon as
  offensive waits until the Priest's data slip is fixed (see "The Priest's
  Spiritual Weapon is a data slip" under Conjuration and monster data): with
  the uuid followed, the bundled Priest opens with a Spiritual Weapon the SRD
  5.2 Priest doesn't have, where its SRD Multiattack belongs. The SRD 5.2
  caster, the Cultist Fanatic ("Spiritual Weapon (2/Day)"), then also needs a
  cell for the force (the AI picks none), its uses cap and the Bonus-Action
  move-and-repeat on later turns. A monster's Summon Dragon would also need a
  conjuration carrier (`_resolve_monster_cast` builds none, so the cast would
  stay narrative), and a foe the host drives can't cast it either: an
  `EncounterMemberSpec` carries no spell slots. A summon's allegiance already
  resolves through its caster, on either side.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_monster_cast_candidate`)
- **Spiritual Weapon's force moves through walls (2026-09-25, C21a).** Its
  Bonus-Action move is checked as a distance (the force floats), with no
  pathing, so it can cross a wall to a cell 20 feet away.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_construct_attack_failure`)
- **A monster-turn attacker's ally-enchanted weapon grants no Magic Weapon
  bonus (2026-09-25, C21a; amended 2026-10-03, C24).** Magic Weapon's
  `enchanted_weapon` flag and `weapon_enchantment_to_hit` reach only the
  on-turn `submit_player_intent` attack path; `_monster_context_kwargs` never
  threads either one, and a monster attack carries no `Weapon` object to
  enchant in the first place, so an ally's Magic Weapon on a monster
  combatant's weapon gives no bonus to hit or damage on that monster's own
  driven turn, its legendary action, or (since C24) its opportunity attack —
  all three share `_resolve_monster_attack_activities`.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_monster_context_kwargs`)
- **A Multiattack that "uses" an action counts it as a swing (2026-09-26,
  C21a).** SRD 5.2 Giant Constrictor Snake: "The snake makes one Bite attack
  and uses Constrict." `multiattack_count` sums every item the clause names,
  so the form's Attack action admits two swings and a creature polymorphed
  into the snake can Bite twice, where the SRD gives one Bite plus Constrict
  (a save action a host can't command yet). The other 17 corpus Beast
  Multiattacks count right.
  (`packages/dnd5e-engine/src/dnd5e_engine/activities/monster_actions.py::multiattack_count`)
- **A form's Multiattack count outlives the form within its Attack action
  (2026-09-26, C21a).** SRD 5.2 Wild Shape: "Your game statistics are replaced
  by the Beast's stat block" — only while in the form. The revert doesn't
  re-clamp `attacks_remaining`, so a Druid 4 who Rends once as a Black Bear,
  takes the Bonus-Action leave and then swings a Scimitar still gets the
  form's second swing. A monster's own turn has the same shape: a Giant
  Constrictor Snake form whose Bite breaks the Polymorph's concentration still
  resolves its Constrict, at the form's DC, after the revert.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_revert_transform_on_expiry`)
- **A second caster's Polymorph ends the first caster's concentration
  (2026-09-26, C21a).** SRD 5.2 Combining Spell Effects: "The most recent
  effect applies if the castings are equally potent and their durations
  overlap" — the first casting is overridden while both run, and its caster
  keeps concentrating. Polymorphing an already-polymorphed creature ends the
  first form with `remove_ieffect`, which drops the first caster's
  concentration.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_apply_transform`)
- **A form's skill modifiers lose its stat block's Expertise (2026-09-26,
  C21a).** SRD 5.2 Polymorph: "The target's game statistics are replaced by
  the stat block of the chosen Beast"; Wild Shape: "If a skill or saving throw
  modifier in the Beast's stat block is higher than yours, use the one in the
  stat block." A form adds only its skill proficiencies, so the 25 corpus
  Beast skills printed above the ability modifier plus the Proficiency Bonus
  come out low: a polymorphed Wolf's Perception is +3 against the printed +5,
  a Giant Spider's Stealth +5 (+6 wild-shaped at Druid 8) against +7.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_form_stat_fields`)

## Roster summons (2026-09-26, C21b)

- **Only Summon Dragon seats a creature (2026-09-26, C21b).** `SUMMONS` maps
  one spell to its stat block. Giant Insect's SRD stat block is variant-gated
  (its profiles point at excluded variant actors). Animate Objects needs
  objects as targets, count formulas and the caster's own level and modifier in
  `ActivityResolutionContext.summon_roll_data`, which today only the stat
  block's printed level fills (`UNSUMMONED_ROLL_DATA`, for an Animated Object
  fought as a foe, amended 2026-12-22); `@item.level` still raises in
  `activities/formula.py`. Finger of Death's Zombie ("A Humanoid killed by this spell rises at
  the start of your next turn as a Zombie") joins a turn later, with no
  concentration to end it. The remaining spell summons — illusions, sensors,
  lights, Mage Hand, Unseen Servant, Floating Disk, Secret Chest, Arcane Eye,
  Arcane Hand, Arcane Sword, Flaming Sphere, Guardian of Faith, Conjure
  Animals, Conjure Elemental, Conjure Fey, Faithful Hound — stay narrative.
  The spell-to-stat-block mapping is engine data; `Monster.foundry_uuid` with
  an `AssetLoader.get_monster_by_uuid` would move it into the dataset.
  (`packages/dnd5e-engine/src/dnd5e_engine/activities/conjuration.py::SUMMONS`)
- **An uncommanded summon doesn't move (2026-09-26, C21b).** SRD 5.2 Summon
  Dragon: "If you don't issue any, it takes the Dodge action and uses its
  movement to avoid danger." The engine plays the Dodge and leaves the
  creature where it stands.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_run_uncommanded_summon_turn`)
- **Summons take no reactions (2026-09-26, C21b).** A summon is in neither
  side set, and the opportunity-attack trigger takes reactors only from
  those, so it makes no opportunity attack, whoever leaves its reach.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_opportunity_attackers`)
- **The Draconic Spirit's chosen damage type is not modelled (2026-09-26,
  C21b).** SRD 5.2 Shared Resistances: "When you summon the spirit, choose one
  of its Resistances. You have Resistance to the chosen damage type until the
  spell ends." The caster gains no Resistance, and Breath Weapon's "2d6 damage
  of a type this spirit has Resistance to (your choice when you cast the
  spell)" has no choice to read. The spell's `match.saves` (Breath Weapon's
  "DC equals your spell save DC") is not carried either; it lands with the
  first commandable save action (see "Only attack-roll actions of a stat
  block can be commanded").
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_seat_summon`)
- **Summons end with the combat (2026-09-26, C21b).** Summon Dragon lasts up
  to an hour, but `EndCombatResult` and `CombatOutcome` report no surviving
  summon, and
  `start_combat` has no input for one: a concentration anchor seeded through
  `start_combat(active_effects=...)` concentrates with no creature.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_project_outcome`)
- **A departed creature can still be named (2026-09-26, C21b).** Another
  caster's concentration on a creature that left keeps running (SRD 5.2 is
  silent on a spell whose target vanishes), so its later `EffectExpired` or
  `ConditionRemoved` names the departed id. The rest of the resolution that
  drops a summon — a multiattack's later swing, an on-hit rider's save or
  condition, a weapon-mastery mark — still names it after its `CombatantLeft`
  and may leave a stale entry keyed by its id, read by nothing that walks the
  roster.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_purge_entity_state`)
- **A readied conjuration is refused (2026-09-27, C21b).** SRD 5.2 Ready:
  "When you Ready a spell, you cast it as normal (expending any resources used
  to cast it) but hold its energy, which you release with your Reaction when
  the trigger occurs." A `ready` naming Summon Dragon is refused with
  `CastFailed(reason="target_invalid")`, as C21a's Spiritual Weapon, Magic
  Weapon and Polymorph are: the reaction queue's `_PendingReaction` carries
  only the spell and its slot level, never the space, weapon or form the
  conjuration needs.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_readied_conjuration_failure`)
- **Summon Dragon's "space that you can see" ignores light (2026-09-27,
  C21b).** SRD 5.2: "It manifests in an unoccupied space that you can see
  within range." Placement reads range, line of sight, total cover and a
  Blinded caster (with its Blindsight), but not the light or
  obscurement at the space against the caster's senses: a caster without
  Darkvision can place the spirit in Darkness or a Heavily Obscured cell.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_summon_placement`)

## Rest & recovery

- **Non-literal feature-recovery formulas are unhandled** (2026-07-04).
  `rest.recover_feature_uses` honours each feature's typed `uses.recovery`
  rules: `recoverAll` fully recharges, a literal-integer
  `formula` regains that many uses, and a period-miss (with recovery data
  supplied) correctly preserves `spent` (lr-only features do not recharge on a
  Short Rest). The residual: a NON-literal recovery formula (e.g. an
  `@abilities.*` expression) is not evaluated — the counter is left unchanged
  rather than guessed. Zero corpus occurrences today (a structural scan of
  `canonical/features` shows all 5 `formula` recovery entries are the literal
  `"1"`); thread roll-data evaluation through if such data ever lands
  (`packages/dnd5e-engine/src/dnd5e_engine/rest.py`).

## Audit 2026-08-26 — rolls & modifiers

- **Standalone out-of-combat `resolve_check` has no exhaustion seam**
  (2026-08-27) — the in-combat activity path folds `ctx.d20_test_penalty`, but
  the host-facing `CheckSpec` carries no conditions/exhaustion field, so a
  library consumer rolling a check outside combat cannot express the SRD 5.2
  `-2 x level` D20 Test penalty. Additive fix: an `exhaustion_level: int = 0`
  (or projected `modifier`) on `CheckSpec`.
  (`packages/dnd5e-engine/src/dnd5e_engine/check.py::CheckSpec`)
- **`ammunition` is parsed and never read (2026-09-02, narrowed by C15).**
  C15 wired `finesse`, `reach`, `loading` (one-shot-per-turn cap),
  `thrown` (thrown-at-range attacks), `light` (Nick's off-hand-swing
  exemption), `two_handed`/`versatile` (grip selection via
  `PlayerIntent.two_handed`; `versatile_damage` is now chosen when
  two-handed), and `heavy` (the raw-Strength-13 disadvantage gate) into the
  attack-resolution path. `ammunition` — tracking how many pieces of
  ammunition a combatant carries, and blocking an attack when the supply
  runs out — is deliberately out of scope: it is host inventory-tracking
  state, not a rules computation, and the engine models no inventory.
  (`packages/dnd5e-engine/src/dnd5e_engine/activities/attack.py`)
- **Two-Handed weapon equip legality is out of engine scope (2026-09-02).**
  SRD 5.2 requires both hands free to wield a Two-Handed weapon (and bars
  it alongside a shield); the engine has no equipped-item/hand-occupancy
  model, so `PlayerIntent.two_handed` is accepted at face value with no
  legality check, even beside a Shield the combatant has equipped
  (`Combatant.shield_equipped`, which only Great Weapon Fighting and Martial
  Arts read). Equip-slot bookkeeping is a host concern.
  (`packages/dnd5e-engine/src/dnd5e_engine/activities/attack.py`)

## Audit 2026-08-26 — action economy & turn structure

- **A Reaction-activated item spends the Action (2026-11-27).** A
  `use_item` whose activity activates as a Reaction (the Quarterstaff of the
  Acrobat's Attack Deflection, the Staff of the Magi's Spell Absorption, the
  Shield of the Cavalier's Protective Field) spends the Action and ends the
  turn: only a spell's `casting_time` routes to the Reaction budget, and an
  item reaction has no off-turn trigger path to fire from. A Bonus
  Action item already spends the Bonus Action.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_classify_action_cost`)
- **`search`/`study`/`influence`/`utilize` do not exist as `IntentType`
  values at all, and neither does stabilising a creature (amended
  2026-12-04: Fast Hands' Sleight of Hand check resolves through
  `use_feature`; its Thieves' Tools and Use an Object activities are refused)** (`dodge`, `help`'s assist-an-attack-roll flavor and `hide`
  closed in C14, 2026-09-01; Help's ability-check flavor is still open, no
  check-advantage producer exists). Deliberately deferred from C14 in full:
  none of the four has an agreed intent shape or acceptance scenario yet.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py`)
- **Hide costs no Action** (2026-09-01). SRD 5.2 costs an Action to Hide;
  `_handle_hide` deliberately charges no Action/Bonus-Action budget (the
  same turn-keeping shape as Dash/`drop_concentration`) because the
  approved S02 catalog script requires a hide-then-attack sequence inside
  one turn, and the first attack swing hard-requires the Action — an
  Action-consuming Hide would make that script unsatisfiable. Tighten once
  strict Attack-action accounting lands. Cunning Action's Hide
  (`use_bonus_action`, or its `use_feature` activity) charges the Bonus Action
  (amended 2026-12-04), as SRD 5.2 Cunning Action says, so until the plain
  Hide costs its Action, Cunning Action's Hide costs a Bonus Action that the
  plain Hide, with the same check, does not.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_handle_hide`)
- **Help's ability-check flavor is unimplemented.** No check-advantage
  producer exists on the check-resolution path, so a helper cannot grant
  Advantage on an ally's upcoming ability check (only the attack-roll
  flavor is wired).
  (`packages/dnd5e-engine/src/dnd5e_engine/activities/check.py`)
- **Help has no "target is an enemy of the helper" gate.** SRD 5.2 Help's
  ability-check flavor requires the helped creature to be "an enemy of the
  one you're helping"; the attack-roll flavor's `help_grants` bookkeeping
  accepts any `target_id`, including the helper's own ally or self, with no
  validation.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_dispatch_simple_turn_ending_intent`)
- **A redundant second Grapple attempt appends an orphaned, inert
  `ActiveEffect`.** `_handle_grapple` never checks whether the target is
  already Grappled by the same attacker before rolling a fresh save and
  appending another `"Grappled"` effect; the pre-existing condition's
  `source_effect_id` still wins, so the second effect sits in
  `live.active_effects` doing nothing until combat ends. Compounding this:
  `escape_grapple`/`_handle_escape_grapple` clears the Grappled condition
  outright on a successful escape check rather than decrementing a
  grappler-count, so a victim held by TWO grapplers (the original plus this
  redundant-attempt orphan) is freed from BOTH by a single successful escape
  — a one-check-escapes-two leniency — while the second, never-consulted
  `ActiveEffect` remains orphaned in `live.active_effects` regardless.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_handle_grapple`,
  `::_handle_escape_grapple`)
- **A grappler killed without a `ConditionApplied` (Incapacitated) path
  does not auto-release its victim.** `_release_grapple_victims_of` fires
  only from the Incapacitated fold inside `_fold_condition_onto_combatant`;
  a grappler removed from combat by a path that never applies Incapacitated
  leaves its victim's Grappled condition stuck. SRD 5.2 "Ending a Grapple"
  names only the Incapacitated case, so this is RAW-arguable rather than a
  clear defect — recorded for a future decision.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_release_grapple_victims_of`)
- **Monster AI never selects Dodge, Hide, Help, Grapple, or Shove.**
  `advance_monster_turn` has no branch that chooses any of the five C14
  actions; a monster only ever attacks, casts, moves, or flees.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::advance_monster_turn`)
- **No ongoing-damage producer.** (2026-08-26, narrowed 2026-09-03 C18) F3a
  gave it a place to land — `turn_lifecycle.py` runs `round_start` /
  `turn_start` / `turn_end` hooks off the single `_end_turn_and_advance` path —
  but the only registered hooks are the pre-existing duration tick and
  reaction-effect expiry, plus F3b's timed-effect expiry. Start-of-turn damage
  (Acid Arrow, Spirit Guardians) still has no producer. (Regeneration and
  recharge rolls closed C18 — they run at the head of a driven monster turn,
  `_run_monster_turn_start`, rather than as a registered `turn_start` hook;
  see `docs/migration/v0.5-to-v0.6.md`.)
  (`packages/dnd5e-engine/src/dnd5e_engine/turn_lifecycle.py`,
  `packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_register_default_turn_hooks`)
- **Initiative has no "Delay" option.** C14 (2026-09-01) added the
  engine-rolled `d20 + DEX modifier` path (`initiative=None`) with Surprise
  and Incapacitated Disadvantage; the SRD "Delay" combat option (holding
  your Initiative count to act later) is still absent.
  (`packages/dnd5e-engine/src/dnd5e_engine/specs.py`)
- **Movement rules beyond the budget are absent:** crawling, climb/swim
  cost, jumping; `Combatant.movement_modes` is hydrated and never read.
  Standing from Prone (half Speed, rounded down) closed in C14
  (2026-09-01) via the `stand_up` `IntentType`
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_handle_stand_up`).
  Occupancy (C16) treats every enemy space as
  impassable — the SRD's Tiny / two-sizes-larger pass-through and the "another
  creature's space is Difficult Terrain" cost both need creature size, which is
  not modelled; the forced-Prone consequence of ending a turn in a shared space
  is not applied either.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_handle_move`)

## Audit 2026-08-26 — spellcasting & concentration

- **A monster seated at 0 Hit Points is not dead (2026-12-21).** A monster dies
  when damage drops it to 0; one a host seats with `hp_current=0` never took
  that damage, so it starts alive at 0, takes no action on its turn, and keeps
  the fight from ending in `victory`. A host leaves its dead out of the
  encounter. Making it dead from the start needs a decision first:
  `test_remove_poison_cures_a_dying_creature` seats a monster at 0 as its
  creature "at 0 Hit Points that is not dead" and asserts it is not in
  `dead_ids`.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::start_combat`)
- **No spell returns the dead to life (2026-12-04).** Once a creature dies
  (`Death`, in `live.dead_ids`) nothing removes it from the dead: healing
  restores nothing to a dead creature, and Revivify's and Raise Dead's
  activities do not bring it back (Revivify's healing is carried as a damage
  part of type "healing", which is rejected; Raise Dead's heal now changes
  nothing, where it used to set the creature alive while it stayed among the
  dead). A resolution reports no `HealingApplied` on a dead creature, but a
  heal spell cast on one still spends its slot. A host returns a creature to
  life between combats.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_emit_apply_healing`)
- **What a spell does on a later turn has no intent, Hunter's Mark's move
  excepted (2026-12-21; widened 2026-12-24).** A cast leaves out the activities
  of a later turn (`spellcasting.later_activities`), and only Hunter's Mark has
  an intent for that turn (`move_mark`). Hex's "Curse New Creature", Eyebite's
  "While Concentrating", Sunbeam's "Create New Sunbeam", Heat Metal's "Reheat",
  Detect Thoughts' "Probe Deeper", Freezing Sphere's held globe and Alter Self's
  natural weapons can't be used. Flame Blade and Dragon's Breath resolve their
  first use with the cast, a turn's action early. The mark `move_mark` lands
  also lacks the `marked` status the cast's carries.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_handle_move_mark`)
- **What a spell deals at a turn boundary never happens (2026-10-04, C26a;
  narrowed 2026-12-24).** A cast no longer resolves the activities Foundry fires
  on a later turn, and nothing fires them on that turn: Acid Arrow's lingering
  acid, Weird's and Incendiary Cloud's end-of-turn saves, Vitriolic Sphere's
  "End of Turn Damage", Aura of Life's Hit Point, a wall's damage to who enters it, Storm of Vengeance's
  turns 2 to 5, Ensnaring Strike's and Searing Smite's start-of-turn damage, the
  Lethargy that follows Haste. `later_activities` names them so a host can tell
  its table. Conjure Celestial, Spirit Guardians and Stinking Cloud, whose cast
  is their first use, still resolve it at the cast and never again. Needs a
  per-activity timing signal and a turn-boundary producer (see "No
  ongoing-damage producer").
  (`packages/dnd5e-engine/src/dnd5e_engine/spellcasting.py::later_activities`)
- **Divine Word and Prismatic Spray land every effect they list (2026-12-24).**
  Divine Word's four effects go by the target's Hit Points and Prismatic Spray's
  by a d8 rolled for each target; the data holds neither, so a failed save lands
  all of them.
  (`packages/dnd5e-engine/src/dnd5e_engine/spellcasting.py::cast_options`)
- **An item's hazard area saves at use time, not when a creature enters it
  (2026-10-04, C26a).** SRD 5.2 Ball Bearings and Caltrops: "A creature that
  enters this area for the first time on a turn must succeed on a DC …
  Dexterity saving throw." A `use_item` now makes every creature already
  standing in the square save at once — an ally included — rather than
  waiting for a creature to walk into it on a later turn (v0.6: the named
  target only). This is the item-side sibling of the turn-boundary row
  above.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_area_targets`)
- **A creature caught by its own effect repeats the save at the end of the
  current turn, not "the end of its next turn" (2026-10-04, C26a).** Sleep
  cast with `excluded_target_ids=()` catches its own caster: the caster
  saves at the cast, then again when that same casting turn ends, because
  the repeat-save hook fires for whichever actor's turn is ending without
  checking whether the effect was applied on this very turn.
  `test_c26_s05_sleep_spares_its_caster` slices `[:3]` around the extra
  save.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_hook_run_end_of_turn_saves`)
- **Empty `scaling.mode` is treated as whole-mode dice scaling on upcast
  (2026-09-03, C17).** `activities/dice.py::_scaling_steps` scales dice for
  any leveled spell whose damage part carries the corpus-default
  `scaling {number: 1, mode: ""}`; Foundry treats `mode: ""` as no scaling.
  C17 added a narrow guard in `activities/damage.py` (count-bearing
  activities — those whose `target.affects.count` contains `@item.level`,
  per `spellcasting.count_scales_with_cast_level` — roll at base level so
  Magic Missile darts stay 1d4+1), but every OTHER leveled spell with an
  empty mode still gains dice per slot above base. Needs a corpus scan and
  a decision on whether `""` should mean "none" (would shift results for
  hosts upcasting such spells).
  (`packages/dnd5e-engine/src/dnd5e_engine/activities/dice.py`)
- **Magic Missile darts share ONE damage roll applied N times, not N
  independent rolls (2026-09-03, C17).** SRD RAW rolls each
  dart's `1d4+1` separately; `resolve_damage` rolls the part once per
  activity and applies that single result to every target in the
  count-scaled fan-out, so all darts in one cast always deal identical
  damage. This is a documented deviation kept deliberately for draw-count
  determinism (a seeded replay's RNG draw count does not grow with slot
  level) rather than a gap to close.
  (`packages/dnd5e-engine/src/dnd5e_engine/activities/damage.py::resolve_damage`)
- **Pool choice for a multiclass Warlock cast is Spellcasting-first
  (2026-09-03, C17); no per-class spell-list gate or `use_pact_slot`
  flag.** `_slot_available`/`_take_spell_slot` always try the regular
  Spellcasting pool before Pact Magic; SRD §Multiclassing lets either pool
  cast either prepared spell, so this is correct for slot AVAILABILITY, but
  a caller cannot force a specific pool to be spent (e.g. to bank
  Spellcasting slots and burn Pact Magic first, or vice versa).
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_take_spell_slot`)
- **Long Rest 16-hour cooldown / rest interruption are host time-model
  concerns (2026-09-03, C17).** SRD 5.2 §Long Rest: "After you finish a
  Long Rest, you must wait at least 16 hours before starting another one."
  It also lists interrupting activity (walking, fighting, casting a spell)
  as voiding progress; `resolve_long_rest`/
  `resolve_short_rest` are pure functions with no calendar/clock input, so
  neither the cooldown nor interruption tracking exists — a host wanting
  either must gate its OWN call to these resolvers.
  (`packages/dnd5e-engine/src/dnd5e_engine/rest.py`)
- **Absorb Elements has no reaction path**; Hellish Rebuke is only a
  `last_damaged_by` target validator, not a trigger. (See "Reactions are not
  data-driven" above.)
- **Four spells the engine cannot evaluate are refused (2026-09-26; amended
  2026-12-24).** Delayed Blast Fireball reads `@item.uses.value`,
  which resolves for an item use only: a spell cast with a slot has no item
  whose uses it could read, and the rounds it counts are not tracked.
  Phantasmal Killer's save names no ability, Sorcerous Burst's damage is an
  exploding-dice formula (`1d8x@mod=8`) `activities/dice.py` cannot parse, and
  True Strike's attack is made with a weapon a cast does not name.
  `cast_spell` and `ready` refuse them `unsupported_activity` before anything
  is spent (before, they raised `ValueError` once the slot was gone; Sorcerous
  Burst only on a hit). All four are SRD 5.2 spells and should resolve.
  (`packages/dnd5e-engine/src/dnd5e_engine/activities/preflight.py`)
- **A readied spell always targets its own caster (2026-09-26,
  pre-existing).** SRD 5.2 Ready: "When you Ready a spell, you cast it as
  normal ... but hold its energy, which you release with your Reaction when
  the trigger occurs." The engine resolves a readied spell with its reactor as
  the sole target and ignores the `ready` intent's `target_id`, so a readied
  Sunbeam or Wall of Ice hits its own caster; only a self-targeted spell
  (Shield) resolves as written.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_resolve_readied_spell_cast`)
- **A potion's spell concentrates (2026-09-26, pre-existing).** SRD 5.2
  potions give a spell's effect "(no Concentration required)" — Potion of
  Speed: "the effect of the *Haste* spell for 1 minute (no Concentration
  required) without suffering the wave of lethargy". A potion's effects keep
  the spell's concentration flag and join the drinker's concentration chain,
  and both options land at once: Potion of Speed applies `effect:hasted` and
  `effect:lethargy`, Potion of Growth `effect:enlarged` and `effect:reduced`.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_writeback_concentration`)

## Audit 2026-08-26 — character derivation

`derive_sheet` (C19) closed most of this audit's findings: HP, AC, hit dice
and skill/save proficiencies are now computed engine-side from
`CharacterBuildSpec`, and `build_party_member` folds them into
`PartyMemberSpec` for any value a host leaves unset. The bridge's `sheet.py`
now calls the engine rather than standing in for it. Residual gaps:

- **Group checks and tool proficiencies are absent.** Neither is derived from
  class/background/equipment, nor accepted as an explicit build input. The
  Core Rogue Traits table grants "Tool Proficiencies Thieves' Tools", and checks
  use tool proficiencies as they use skills (Reliable Talent: "an ability check
  that uses one of your skill or tool proficiencies"), so a tool check would
  roll without the Proficiency Bonus: Fast Hands' Thieves' Tools activity is
  refused (`unsupported_activity`) before anything is spent (amended
  2026-12-04).
  (`packages/dnd5e-engine/src/dnd5e_engine/build_spec.py`)
- **Feature-choice picks ignore their prerequisites (2026-12-04).** SRD 5.2
  Lifedrinker: "Prerequisite: Level 9+ Warlock, Pact of the Blade
  Invocation"; Ascendant Step, Gift of the Protectors, Investment of the Chain
  Master and Master of Myriad Forms name a level or another pick too.
  `derive_sheet` checks only that a pick is an option of a pool the build has
  reached, so a Warlock 1 may pick Lifedrinker, and `use_feature` treats the
  pick as granted. Every pick with an activity is refused today, so no pick
  resolves on a build that could not have it; the conformance test builds
  each pick at the level its pool opens.
  (`packages/dnd5e-engine/src/dnd5e_engine/build_spec.py::_split_picks`)
- **Divine Smite is prose-only in the corpus (amended 2026-12-04).** Nothing
  ties a Divine Smite cast to the Melee weapon or Unarmed Strike hit it rides,
  and Paladin's Smite's free cast ("you can cast it without expending a spell
  slot, but you must finish a Long Rest before you can cast it in this way
  again") has no activity. The Metamagic options and the Eldritch Invocations
  are picks with activities that `use_feature` reaches and refuses (see the
  feature groups above). None of these has an approved scenario.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_feature_activity_cost`,
  `packages/dnd5e-srd-data/src/dnd5e_srd_data/canonical/features/paladins-smite.json`)
- **Equipment:** ammunition decrement, shield don/doff and encumbrance are
  absent (C19 validates `attuned_items` against the attunement limit and
  `requires_attunement`; C15 picks versatile damage from
  `PlayerIntent.two_handed`). Magic-item charges are the one other equipment
  mechanic that is real.
  (`packages/dnd5e-engine/src/dnd5e_engine/build_spec.py`)
- **Attunement has no item-specific exceptions (2026-12-03).** SRD 5.2
  Attunement: "Without becoming attuned to an item that requires Attunement,
  you gain only its nonmagical benefits unless its description states
  otherwise." Combat applies the rule to every item that requires attunement
  (`PartyMemberSpec.attuned_items`): an unattuned weapon swings as the mundane
  weapon it is made from (its first `damage_parts` entry, without its magic),
  and `use_item` refuses the item. No item field
  records a property its description grants without attunement, so the
  "unless its description states otherwise" clause is not modelled. Nor are
  attunement prerequisites (`attunement_constraint`) or the Short Rest it
  takes to attune: the host decides what `attuned_items` lists.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_wielded`)
- **No Heroic Inspiration** (reroll) anywhere; XP is summed at `end_combat`
  but no threshold table / level-up path exists (host concern; noting the hook).

## Audit 2026-08-26 — monsters

- **Typed traits are hydrated; only Flyby, Nimble Escape, Keen Senses and
  Aggressive are still unconsumed (amended 2026-09-03, C18).**
  `Combatant.trait_mechanics` carries the 14 `MonsterTraitMechanic` values
  (C22). Magic Resistance grants save advantage against spell-sourced saves
  only ("other magical effects" — magic-item and spell-like monster saves —
  are not yet recognised, and the orchestrator-level save paths — repeat
  save, concentration, Grapple/Shove — still do not read it). C18 landed
  Pack Tactics (attack advantage), Sunlight Sensitivity (attack
  disadvantage — its ability-check half is not modelled: the bundled trait
  text is "While in sunlight, the monster has Disadvantage on ability checks
  and attack rolls.", so every ability check the bearer makes in sunlight
  should roll at Disadvantage), Undead Fortitude
  (CON save to hold at 1 HP), Swarm (no HP/temp-HP gain) and Legendary
  Resistance. Flyby (no flying-movement tracking) and Nimble Escape
  (untyped bonus action; the monster AI takes no bonus actions) are not
  modelled; Keen Senses and Aggressive are absent from the SRD 5.2 corpus
  entirely.
  (`packages/dnd5e-engine/src/dnd5e_engine/activities/save_primitive.py`)
- **An engine-rolled Initiative reads a monster's Dexterity modifier, never
  its own Initiative modifier (2026-09-27, C23).** SRD 5.2: "A monster's
  Initiative modifier is typically equal to its Dexterity modifier, but some
  monsters have additional modifiers, such as Proficiency Bonus."
  `_initiative_dexterity` (C23) reads only `Monster.ability_scores.dex`, and
  the dataset carries no separate Initiative-modifier field to read
  instead. Measured over the 329 SRD stat blocks, the true Initiative
  modifier differs from the Dexterity modifier in 110 of them (e.g. the
  Aboleth: DEX modifier +0, SRD Initiative modifier +3) — C23 moved the
  rolled total closer to the SRD value for most of them, but not onto it.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_initiative_dexterity`,
  `packages/dnd5e-srd-data/src/dnd5e_srd_data/schema/monster.py::Monster`)
- **A monster's skills lose its Expertise (2026-12-23).** Seating a stat block
  keeps the names of its skills and not their modifiers, so each adds the
  Proficiency Bonus once. 158 printed modifiers on 126 monsters are higher: an
  Adult Black Dragon's Perception is +6 against the printed +11. "A form's
  skill modifiers lose its stat block's Expertise" is the same loss for a
  form.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::start_combat`)
- **Target selection is hard-coded lowest-HP living enemy** (a PC or a
  party-side summon since C21b), with no reach/LoS/threat
  consideration — the monster AI never consults
  `_combatant_can_see` or a Frightened monster's own line-of-sight/
  no-approach rule when choosing a target or walking; confirmed still open
  after C18 (2026-09-03) — a rule card scoped it out as not an SRD rule, so
  this stands as a deliberate scope cut, not an oversight.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_select_monster_targets`)
- **`PartyMemberSpec` has no `physical_resistances_nonmagical_only`
  counterpart** (2026-08-30). PCs are pinned to the nonmagical-only reading of
  host-authored B/P/S resistances; a PC whose resistance should be
  unconditional cannot express it.
  (`packages/dnd5e-engine/src/dnd5e_engine/specs.py`)
- **Bridge does not serve the `conditions` / `traits` categories**
  (2026-08-27) — `routes_content._CATEGORIES` predates C22.
  (`packages/nat20-bridge/src/nat20_bridge/routes_content.py`)
- **One stat block's act is refused: the Night Hag's Phantasmal Killer
  (2026-10-07, C29; corrected 2026-12-22).** Its Spellcasting picks the 2/Day
  spell first, whose record names no save ability (see "Four spells the engine
  cannot evaluate are refused"), so each of its turns opens with a `CastFailed`
  and goes on with its Claws. This row listed six stat blocks that raised
  `ValueError`; there were eleven, all resolved but this one:
  `test_every_stat_block_resolves.py` fights the whole corpus and lists what is
  still refused. An act the engine can't evaluate no longer raises from a
  monster's turn, a legendary action or an opportunity attack.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_choose_monster_act`)
- **On its own turn, a stat-block attack still resolves what it does at a later
  turn boundary (2026-12-22).** The Stirge's Proboscis deals its attached 2d4
  Necrotic ("at the start of each of the stirge's turns") with the attack
  itself, and the Cockatrice's Petrifying Bite forces its second save at once.
  Their opportunity attacks leave those activities out. Resolving them when they
  are due needs a per-turn rider on the target, which would also deal the Pit
  Fiend's 6d6 Poison: its Bite is made by Multiattack, which takes the attack
  alone, so that damage is never dealt.
  (`packages/dnd5e-engine/src/dnd5e_engine/activities/monster_actions.py::expand_action_to_parts`,
  `packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_TURN_BOUNDARY_ACTIVATIONS`)

## Not modelled by design (recorded so nobody re-audits them)

Hiding vs passive
Perception, falling, suffocation/drowning, underwater, extreme weather,
hazards/traps, objects as targets, mounted combat, elevation, multi-tile
footprints. Exploration-tier; revisit only if a host asks. Mounted combat
covers the steeds Find Steed and Phantom Steed summon (SRD 5.2 Find Steed:
the steed "functions as a controlled mount while you ride it"), so both
spells stay narrative (2026-09-26, C21b;
`packages/dnd5e-engine/src/dnd5e_engine/activities/conjuration.py::SUMMONS`).

Two condition rules touch only checks the engine never rolls, so a host
applies them (2026-10-06, C27): Blinded's and Deafened's "automatically fail
any ability check that requires sight" (or hearing) — Hide is Stealth and
escaping a grapple is Athletics or Acrobatics, so no engine check needs a
sense — and Charmed's "The charmer has Advantage on any ability check to
interact with you socially" — the engine rolls no social check.
`docs/concepts/combat.md` gives the recipe for both
(`packages/dnd5e-engine/src/dnd5e_engine/rules/conditions.py`).

## Foundations follow-ups (2026-08-26)

Reviewed and deliberately deferred during the F1–F3 foundations pass (actor
stat projection, unified d20, turn lifecycle). Each is additive and none blocks
a cluster; they are consolidated here so they are not re-discovered.

- **`AdvantageMode` and `TurnPhase` are not top-level exports.** Both live on
  `dnd5e_engine.events` and are reachable there, and the package exports no
  other event class or roll-mode alias from `__init__.py`, so the asymmetry is
  consistent rather than an omission. Revisit only if the whole event surface is
  re-exported. (`packages/dnd5e-engine/src/dnd5e_engine/__init__.py`,
  `packages/dnd5e-engine/src/dnd5e_engine/events.py`)
- **`EncounterMemberSpec.dexterity: int = 10` is a lossy sentinel.** The monster
  template hydration cannot distinguish "host left the default" from "host
  explicitly set 10", so an explicit 10 always defers to the template's DEX.
  Retyping to `int | None = None` changes results for a host that passes an
  explicit 10 for a template whose Dexterity differs, so it waits for a minor
  release with a migration note; an engine-rolled Initiative reads the same
  sentinel since C23.
  (`packages/dnd5e-engine/src/dnd5e_engine/specs.py`)
- **Roll events cannot report bonus DICE.** `roll_total == natural + modifier`
  only when no Bless/Bane-style bonus die applied; `modifier` deliberately
  excludes them (they are rolled after the d20 to keep the seeded stream
  stable), so the printed breakdown does not add up in that case. Fix shape: an
  additive `bonus_dice_total: int | None` on `AttackRolled` / `SaveRolled` /
  `CheckRolled` / `ConcentrationCheck`.
  (`packages/dnd5e-engine/src/dnd5e_engine/events.py`)
- **`TurnLifecycle` has no public registry introspection.** The registration
  ORDER of turn hooks is a determinism contract, and the only way to assert it
  is reading the private `_hooks` list (`tests/test_turn_lifecycle.py` does).
  A `registered_keys(phase) -> tuple[str, ...]` accessor is the clean fix.
  (`packages/dnd5e-engine/src/dnd5e_engine/turn_lifecycle.py`)
- **The turn-start log index is recomputed per candidate effect.**
  `_effect_applied_during_current_turn` rescans the event log for each
  until-end-of-next-turn effect at a turn boundary. Bounded and immaterial at
  today's scale (C18 added no such hook — its monster turn-start mechanics
  run from `_run_monster_turn_start`); if a *second* log-reading turn hook is
  ever added, hoist a
  single `current_turn_start_index` computed once in `_begin_turn` and have
  both hooks read it.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_begin_turn`)
- **The two orchestrator-level save paths skip effect-derived save bonuses.**
  The concentration check and the end-of-turn repeat save now honour the
  condition projections (auto-fail, Restrained DEX disadvantage, exhaustion)
  but still not the effect-derived `passive_save_bonus` (Bless/Bane). The
  repeat-save path also honours `passive_save_dis` but not `passive_save_adv`.
  Unowned since C13.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py`)
- **A turn-start or round-start hook that removes a creature would strand
  the turn (2026-09-27, C23).** A current actor that leaves the initiative
  order hands its turn on through `_hand_off_departed_turn` once the intent
  or legendary action that removed it has resolved. `_begin_turn` runs the
  `round_start` and `turn_start` hooks and the pending death save with no
  such hand-off, so a removal there would leave `departed_actor_id` set and
  no `TurnStarted`. No registered hook can remove a creature today (the
  turn-start one expires reaction effects); whoever adds one needs the
  hand-off too.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_begin_turn`)

## Damage at 0 Hit Points (2026-08-29)

Surfaced while landing C12-S06 (Characters fall Unconscious at 0 HP).

C15 added `DamageApplied.is_crit` (a Critical Hit on a creature at 0 Hit Points
costs two failures) and `DamageApplied.hit_continues` makes a hit of several
damage types one failure.

- **A death-save failure from damage at 0 HP surfaces no event.** The failure is
  written straight onto `Combatant.death_saves`; hosts narrating from the event
  stream see the `DamageApplied` but never learn a failure landed (only
  `DeathSaveRolled`, from the turn-start roll, carries counters). The fix needs
  a new `CombatEvent` member or a counters payload on an existing one.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_apply_zero_hp_to_character`)

## Sides and knocking out (2026-11-14)

- **First aid is not an action.** SRD 5.2 Knocking Out a Creature: the
  creature "remains Unconscious until it regains any Hit Points or until
  someone uses an action to administer first aid to it, which requires a
  successful DC 10 Wisdom (Medicine) check." Only healing wakes a knocked-out
  creature in combat; no intent spends an action on first aid. The Short Rest
  the knock-out starts (at the end of which the condition ends) is left to
  the host, after the fight.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_knock_out`)
- **A melee spell attack cannot knock a creature out.** `PlayerIntent.knock_out`
  is read on an `attack` intent only: a `cast_spell` ignores it, so a Shocking
  Grasp that drops a creature to 0 Hit Points kills it, though the rule covers
  any melee attack. An `attack` naming a `spell_id` (a Spiritual Weapon's
  repeat) is refused with `knock_out_not_melee`.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_reject_knock_out_not_melee`)
- **A monster-driven turn never pulls a blow.** `advance_monster_turn` has no
  knock-out choice, and an opportunity attack never carries one, so a foe or an ally the engine drives always kills at 0 Hit Points. A
  host that wants a creature to pull its blow commands it through
  `submit_player_intent`.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::advance_monster_turn`)
- **A party-side creature has no legendary actions or Legendary Resistance.**
  Both read `encounter_ids` only, so a legendary monster seated with
  `side="party"` never spends a legendary action, and
  `resolve_legendary_resistance` refuses it with `no_legendary_resistance`.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_eligible_legendary_actor`,
  `packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::resolve_legendary_resistance`)
- **Two sides only.** `Side` is `"party"` or `"encounter"`: a third faction, or
  a creature hostile to everyone, cannot be seated.
  (`packages/dnd5e-engine/src/dnd5e_engine/specs.py::Side`)

## Conditions — SRD 5.2 rows not enforced (2026-08-27)

C12 gave all 15 conditions teeth on the live combat path (see
`docs/capabilities.md`). These rows are what is left; each needs a seam another
cluster owns.

- **An engine-rolled Initiative ignores a seeded Poisoned, Frightened or
  Invisible status (2026-10-06, C27).** Initiative is a Dexterity check (SRD
  5.2: "they make a Dexterity check"), so a Poisoned creature, or one
  Frightened of a creature in sight, should roll it at Disadvantage, and SRD
  5.2 Invisible gives "Advantage on the roll"; `_resolve_initiative` reads
  only Surprise and a seeded Incapacitated status, set before any immunity
  check (`_seeded_incapacitated_ids`) — so a Ghost seeded Paralyzed still
  rolls Initiative at Disadvantage.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_resolve_initiative`)
- **A condition immunity an active effect grants is not honoured (2026-10-06,
  C27).** The `system.traits.ci.value` change is read only from a character's
  always-on features when it is built (Nature's Ward), so Heroes' Feast
  (Frightened, Poisoned), Heroism (Frightened), Freedom of Movement
  (Paralyzed, Restrained), Mind Blank (Charmed), Calm Emotions (Charmed,
  Frightened), Gaseous Form and Wind Walk (Prone), Mindless Rage while raging
  (Charmed, Frightened) and the Periapt of Proof against Poison (Poisoned)
  grant no immunity in combat. Nor does a spell a stat block casts before
  combat: the Archmage's Spellcasting lists "Mind Blank (cast before
  combat)", and its Charmed immunity comes only from that spell (amended
  2026-10-06, C28). The dying rules don't consult
  `is_condition_immune` either: a character that regains Hit Points, or
  rolls a 20 on a death save, is left Prone even when immune to it (Wind
  Walk, or a host-listed `condition_immunities`).
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_fold_active_effect_changes`,
  `packages/dnd5e-engine/src/dnd5e_engine/activities/effects.py::is_condition_immune`,
  `packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_emit_apply_healing`)
- **Invisible's "Concealed" is not modelled (2026-10-06, C27).** SRD 5.2: "You
  aren't affected by any effect that requires its target to be seen unless
  the effect's creator can somehow see you." No spell or effect checks that
  its creator can see its target, so Hold Person ("a Humanoid that you can
  see") holds an Invisible one.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_combatant_can_see`)
- **Grappled's "Movable" is not modelled (2026-10-06, C27).** SRD 5.2: "The
  grappler can drag or carry you when it moves, but every foot of movement
  costs it 1 extra foot unless you are Tiny or two or more sizes smaller than
  it." A grappler's move leaves the creature it grapples where it stands.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_handle_grapple`)
- **Only one source of a condition is enforced (2026-12-21).** SRD 5.2
  Frightened: "You can't willingly move closer to the source of fear." A
  creature two others Frighten may still approach the second, even once the
  first is dead or gone: `_condition_source_entity` returns the first known
  source, and `LiveCombatView.condition_sources_by_entity` names that one.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_condition_source_entity`)
- **An ending effect also clears a same-name condition entry no effect owns
  (2026-10-06, C27).** `_emit_apply_effect_expired` keeps an entry only when
  a different live effect still owns it (`source_effect_id`); an entry with
  no owning effect at all — an action's Prone (Shove), or the dying rules'
  Unconscious — is cleared too when an unrelated effect that names the same
  status in its own `statuses` expires. The reverse also holds: a condition
  an action applies to a creature that already holds it from an effect gets
  no entry of its own (`_fold_condition_onto_combatant` keeps one entry per
  name), so a Shove's Prone ends with that effect, and a Grapple's escape DC
  is never stored, so `escape_grapple` is refused.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_emit_apply_effect_expired`,
  `packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_fold_condition_onto_combatant`)
- **`ConditionRemoved` announces an ending effect's condition even while
  another live effect keeps it (2026-10-06, C27).** `_drop_concentration`
  and the end-of-turn repeat-save path emit it for every condition the
  ending effect installed, unconditionally. The state is right — the typed
  list and `active_conditions` keep the entry the other effect owns — but
  narration reading the event stream may report a removal that did not
  happen.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_drop_concentration`,
  `packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_run_end_of_turn_saves`)
- **A non-condition status an effect brings mid-combat reaches only the typed
  condition list (2026-10-06, C27).** Foundry statuses that are not SRD
  conditions (Hunter's Mark's `marked`, and `cursed`, `ethereal`, `stable`
  and the rest) land on `Combatant.conditions`, and so in
  `LiveCombatView.initiative[*].conditions`, through the `EffectApplied`
  fold. No `ConditionApplied` follows, so `active_conditions` never lists
  them, while a seeded effect writes them to both stores. No rule reads
  them; the two stores just disagree on them.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_emit_apply_effect_applied`)

## C12 deferred minors (2026-08-27)

Small, real and deliberately not worth their own task; recorded so they are not
re-discovered.

- **`activities/check.py::_check_modifier`'s skill-branch penalty fold is
  untested.** The exhaustion penalty is pinned on the ability branch only; the
  `return int(skills[key]) + penalty` line has no direct test.
  (`packages/dnd5e-engine/src/dnd5e_engine/activities/check.py`)
- **`_monster_dash_movement_budget`'s parameter is still named `base_speed`**
  although its caller now passes the condition/exhaustion-PROJECTED speed. A
  rename to `effective_speed` is cosmetic but removes a real reading trap.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_monster_dash_movement_budget`)
- **The `enumerate(live.initiative)` → `model_copy` → slot-replace loop is
  still open-coded 38 times**, although `_update_combatant(live, entity_id,
  **fields)` now exists (C21) and 9 call sites use it.
  (`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py`)

## Blocked

- **Lair actions are blocked on translator support** (2026-09-03, C18).
  All 341 bundled monsters ship `lair_actions == []` (schema field exists,
  the translator never populates it from a Foundry source), so there is
  nothing for the engine to spend. The initiative-20 pseudo-turn a lair
  action needs (a scene-owned action outside any creature's own turn) is
  designed but unimplemented; blocked on dataset/translator work to source
  lair-action content before an engine seam is worth building.
  (`packages/dnd5e-srd-data/src/dnd5e_srd_data/schema/monster.py`,
  `packages/dnd5e-engine/src/dnd5e_engine/activities/monster_actions.py`)
- **`custom` `ActiveEffectChange` mode — needs a product decision** (2026-07-02).
  No Foundry-core semantics to port: Foundry itself delegates `custom` to
  host-registered `applyChangeCustom` callbacks, so there is no SRD or
  in-repo ground truth for what it should do in this engine
  (`packages/dnd5e-engine/src/dnd5e_engine/rules/effects.py`,
  `apply_changes_to_check` — `multiply`/`upgrade`/`downgrade` are
  implemented; `custom` is left a documented no-op). Downstream data
  carries none today — verified: `grep -rn '"mode": "custom"'
  packages/dnd5e-srd-data/src/dnd5e_srd_data/canonical/` returns zero
  matches. Blocked on a maintainer decision for what (if anything) `custom`
  should mean in a host-agnostic engine with no callback registry.

---

# nat20-bridge

The SillyTavern sidecar (`packages/nat20-bridge`) is a thin FastAPI routing
layer over the engine — see `docs/bridge.md`. Gaps found while shipping it:

- **No legendary routes (2026-10-07, C29).** `/advance-monster` takes no
  body, so a client can't spend a legendary action
  (`advance_monster_turn(legendary=True, actor_id=...)`) or arm a Legendary
  Resistance (`resolve_legendary_resistance`).
  (`packages/nat20-bridge/src/nat20_bridge/routes_combat.py::_advance_monster_route`)
- **`/v1/check` takes no Expertise, Jack of All Trades or Reliable Talent
  (2026-10-07, C29).** `CheckSpec` has `expertise_skills`,
  `jack_of_all_trades` and `reliable_talent`; the route's request model
  doesn't.
  (`packages/nat20-bridge/src/nat20_bridge/app.py::_CheckRequest`)
- **A bridge combat starts rested, and its view shows no spell slots or
  feature uses (2026-10-07, C29).** `/v1/combat` passes no `spell_slots`,
  `pact_slots` or `custom_counters`, so every fight starts with full slots and
  feature uses, Magic Initiate's slotless cast included; and
  `LiveCombatView.spell_slots_by_entity`, `pact_slots_by_entity` and
  `custom_counters_by_entity` stay engine-side, so a client can't show what a
  character has left. The view omits Temporary Hit Points
  (`tracked_temp_hp`), concentration (`concentration_chain`) and a foe's
  recharge and legendary pools (`monster_action_uses_by_entity`,
  `legendary_actions_by_entity`, `legendary_resistances_by_entity`) too.
  (`packages/nat20-bridge/src/nat20_bridge/routes_combat.py::_build_party_specs`,
  `packages/nat20-bridge/src/nat20_bridge/routes_combat.py::_view_route`)

---

# dnd5e-srd-data

## Oracle coverage (2026-08-22)

- **The monster oracle covers 3 of 341 monsters (0.9%).** `tests/oracle/
  srd_monster_oracle.json` holds three entries; `test_canonical_against_oracle.py`
  compares only slugs the oracle contains, so **338 monsters have no fidelity
  check at all** and the suite still reports green. Spells (93%) and items (75%)
  are well covered by comparison. `tests/test_oracle_coverage_floor.py` now pins
  the current ratios so they cannot regress — raise the `monsters` floor as
  entries are added. Subclasses are similarly thin at 4 of 12 (33%).
  (`packages/dnd5e-srd-data/tests/oracle/srd_monster_oracle.json`)

## Shipped prose quality (2026-08-22)

- **All 341 monsters ship `description: ""`.** A host has nothing to render for
  any creature in the corpus. The translator populates per-action descriptions
  but never the top-level one.
  (`packages/dnd5e-srd-data/tools/translators/`)
- **Residual Foundry enricher markup and HTML entities in shipped prose.**
  Roughly 1,000 of 1,545 canonical files carry unresolved markup: 728
  `&Reference[…]`, 2,162 `[[lookup …]]`, 717 `&amp;` double-escapes, 1,018 HTML
  tags. **268 of the 931 monster action descriptions (28%) are essentially raw
  macros** — goblin-warrior's Scimitar reads
  `"[[/attack extended]]. [[/damage average extended]]…"`. A `cleanup_prose`
  translator exists and is unit-tested but is evidently not applied to these
  fields. Note that `[[/item …]]` tokens are load-bearing — the engine's
  multiattack fan-out parses them — so cleanup must preserve them while
  resolving `[[lookup]]`, `&Reference[]` and entity escapes.
  (`packages/dnd5e-srd-data/tools/translators/prose_cleanup.py`)
- **`monsters/ancient-gold-dragon.json` ships an unfilled template (amended
  2026-10-06, C26b).** Its multiattack description is literally
  `"makes {count} [[/item]] attacks and uses [[/item]]."`, so the action
  cannot fan out: the engine's Multiattack join reads one attack or breath
  where SRD 5.2 says "The dragon makes three Rend attacks". Every sibling
  ancient dragon names its Rend attack, and the upstream Foundry actor ships
  the same unfilled text, so the translator is faithful: the fix is a
  translator correction plus a regen, or an upstream fix. Registered in
  `tests/oracle/known_prose_defects.json` and gated by
  `tests/test_corpus_prose_integrity.py`; re-check on the next
  `make refresh-upstream` and de-register if upstream has fixed it.
  (`packages/dnd5e-srd-data/tools/translators/foundry.py::_build_monster_action`)
- **Inherited activation `type` is not resolved** (2026-08-27). An activity
  with `activation.override: false` inherits the item-level activation in
  Foundry (Shield's utility activity is a Reaction, but canonical stores the
  activity's own `type: action`). C22 derives `reaction_conditions` from the
  effective block but leaves `type` as shipped. Resolving it changes bytes on
  every inheriting activity — do it as its own regen PR.
  (`packages/dnd5e-srd-data/tools/translators/foundry.py::_effective_activation`)

## Monster spellcasting ability gaps (2026-09-04)

- **`mummy-lord.spellcasting_ability` is `None` despite the monster casting
  spells.** Its Foundry source (`actors24/undead/mummy-lord.yml`) carries no
  usable signal: the top-level `attributes.spellcasting` is the `"str"`
  non-caster placeholder and every one of its cast activities' own
  `spell.ability` is empty — the ability is stated only in trait prose. It is
  the sole cast-bearing monster (of 65) the translator cannot resolve.
  (`packages/dnd5e-srd-data/tools/translators/foundry.py::_spellcasting_ability`)
- **Coven-shared casting can outvote a monster's own spellcasting ability.**
  `sea-hag.spellcasting_ability` resolves to `"int"` because its shared
  "Coven Magic" trait contributes 6 cast activities at `int` versus 1 at its
  true personal ability (`con`, per `attributes.spellcasting: con` and its
  own "Illusory Appearance" cast activity) — majority-vote-by-activity-count
  picks the coven ability over the personal one. `green-hag` has the
  equivalent issue (resolves `"int"` via Coven Magic instead of its personal
  `"wis"`). A future pass could special-case or exclude coven/shared-trait
  cast activities from the vote.
  (`packages/dnd5e-srd-data/tools/translators/foundry.py::_spellcasting_ability`)

## Magic-armor category and template defects (2026-09-23, C19)

`derive_sheet`'s AC formula reads each worn armor's `armor_category` and
`dex_bonus_max`. Several corpus items disagree with real armor math:
`dwarven-plate` ships `armor_category: "light"` with `dex_bonus_max: null`
(uncapped) on a base AC of 18, so a derived sheet adds the wearer's FULL
Dexterity modifier on top of 18 instead of a capped or ignored one;
`elven-chain`, `demon-armor` and `plate-armor-of-etherealness` carry the
same class of category/cap defect. The `armor-1-2-or-3`, `shield-1-2-or-3`,
`adamantine-armor` and `mithral-armor` crafting templates all ship
`base_ac: 10` regardless of the real armor they are meant to modify —
placeholders for a translator rule that never resolves the underlying base
item. None of this is a `derive_sheet` bug; the fix belongs in the
translator/dataset.
(`packages/dnd5e-srd-data/src/dnd5e_srd_data/canonical/items/dwarven-plate.json`,
`elven-chain.json`, `demon-armor.json`, `plate-armor-of-etherealness.json`,
`armor-1-2-or-3.json`, `adamantine-armor.json`, `mithral-armor.json`)

## Unattuned weapon damage types (2026-12-03)

An unattuned weapon that requires attunement swings the first entry of its
`damage_parts` without its magic. The corpus gives a few such weapons magical
base dice: the
Sun Blade ships `1d8` Radiant, so unattuned it still deals Radiant damage
where a mundane Longsword deals Slashing. `Weapon.base_weapon` now names the
mundane weapon (`longsword`), but `_wielded` does not read its damage type from
there yet (amended 2026-12-23).
(`packages/dnd5e-srd-data/src/dnd5e_srd_data/canonical/items/sun-blade.json`)

## Versatile grip on a weapon with extra damage parts (2026-12-03)

A two-handed swing of a Versatile weapon rolls `versatile_damage` instead of
every entry of `damage_parts`, so a host-defined Versatile weapon whose
`damage_parts` carry a second part (1d8 Slashing plus 1d6 Fire, say) loses
that part when held in two hands. The schema has one `versatile_damage` part
and no rule for which parts it replaces. No corpus weapon has more than one
damage part.
(`packages/dnd5e-engine/src/dnd5e_engine/activities/attack.py::_roll_base_weapon_damage`)

## Feature-choice pools (2026-09-24, C20)

The Champion's level-7 Fighting Style `ItemChoice` pool
(`subclasses/champion.json`) copies Foundry's full list. Besides the four SRD
5.2 styles it names Blind Fighting, Dueling, Interception, Protection, Thrown
Weapon Fighting and Unarmed Fighting, whose UUIDs resolve to nothing in the
corpus. Those six are not SRD 5.2 content and must not be implemented;
`FightingStyle` accepts only the four. The translator could drop unresolvable
pool entries.
(`packages/dnd5e-srd-data/src/dnd5e_srd_data/canonical/subclasses/champion.json`)

- **Metamagic is marked as never replaced (2026-12-23).** All three steps of
  the Sorcerer's Metamagic choice ship `replacement: false`, though its text
  says "Whenever you gain a Sorcerer level, you can replace one of your
  Metamagic options with one you don't know." Nothing in the engine reads the
  flag; a host that offers swaps from it offers none.
  (`packages/dnd5e-srd-data/src/dnd5e_srd_data/canonical/classes/sorcerer.json`)
- **The Barbarian's Weapon Mastery pool names every weapon (2026-12-23).** Its
  three `Trait` choices ship the pool `weapon:*`, as Foundry does, where the
  feature says "Simple or Martial Melee weapons". `derive_sheet` checks the
  kinds itself; a host that builds a menu from the pool offers Longbows.
  (`packages/dnd5e-srd-data/src/dnd5e_srd_data/canonical/classes/barbarian.json`)
- **Two Epic Boons ship no level prerequisite (2026-12-23).** Boon of Fate and
  Boon of Irresistible Offense have empty `prerequisites`; the other five name
  level 19. `derive_sheet` takes the floor from the category.
  (`packages/dnd5e-srd-data/src/dnd5e_srd_data/canonical/feats/boon-of-fate.json`,
  `packages/dnd5e-srd-data/src/dnd5e_srd_data/canonical/feats/boon-of-irresistible-offense.json`)

## Class scale-value defects (2026-09-25)

- **A Barbarian 16 has 6 Rages; SRD 5.2 gives 5.** The SRD 5.2 Barbarian
  Features table lists 5 Rages from level 12 through 16 and 6 from level 17,
  but the Rages `ScaleValue` in `classes/barbarian.json` steps to 6 at level
  16 (`"16": 6`), so the Rage use cap lets a Barbarian 16 rage once too often.
  This predates C20. The fix belongs in the translator, as a correction like
  `_WEAPON_BASE_DAMAGE_CORRECTIONS`.
  (`packages/dnd5e-srd-data/src/dnd5e_srd_data/canonical/classes/barbarian.json`,
  `packages/dnd5e-srd-data/tools/translators/foundry.py`)

## Conjuration and monster data (2026-09-25, C21a)

- **26 conjuration actors and 7 magic-item actors are quarantined
  (2026-09-25, C21a).** 24 conjuration and companion stat blocks and the 7
  items fail on `'custom' is not a valid CreatureType`, and 2 stat blocks on
  all-zero ability scores, so none ships. Spiritual Weapon's upstream attack
  lives on one of them; the engine carries that attack in a registry instead
  (`CONSTRUCTS`). Shipping them needs Foundry's `custom` type mapped, and
  belongs with the spells that need them.
  (`packages/dnd5e-srd-data/tools/translators/foundry.py`)
- **The Priest's Spiritual Weapon is a data slip, and the Cultist Fanatic's
  has no uses cap (2026-09-25, C21a).** `actors24/humanoid/priest.yml` points
  the Priest's 1/Day Spellcasting at Spiritual Weapon's uuid, while the
  entry's own text, like the SRD 5.2 Priest, says "1/Day Each: *Spirit
  Guardians*"; the engine follows the uuid. The SRD 5.2 caster is the Cultist
  Fanatic ("Spiritual Weapon (2/Day)", a Bonus Action), whose corpus entry
  carries no uses cap. Monster casts of Spiritual Weapon wait on this row (see
  "No monster casts a construct or summon spell" under Conjurations and
  shape-shifting).
  (`packages/dnd5e-srd-data/tools/translators/foundry.py`)
- **A monster attack's range inherited from its item is not resolved
  (2026-09-25, C21a).** An activity with `range.override: false` takes its
  item's range in Foundry, but canonical stores the activity's own
  (`units: "self"`), so the Ape's Rock (SRD 5.2: range 25/50 ft.) reads as a
  5-foot melee reach, for the monster AI and a commanded stat-block swing
  alike. It is the same inheritance regen as the activation row under
  "Shipped prose quality".
  (`packages/dnd5e-srd-data/tools/translators/foundry.py`)
- **Two monster Armor Classes disagree with SRD 5.2 (2026-09-25, C21a).**
  `elk` ships Foundry's flat natural armor 11 against the SRD's 10 (flat
  values are kept as shipped), and `flying-snake` derives 12 against 14 (a
  recorded divergence in `tests/oracle/known_oracle_divergence.json`).
  (`packages/dnd5e-srd-data/tools/translators/foundry.py::_monster_ac`)
- **Five Beast attacks differ from SRD 5.2 (2026-09-26, C21a; amended
  2026-12-22).** Foundry data
  that Wild Shape and Polymorph now put in a creature's hands: Giant Frog Bite
  1d6 + 1 (SRD "5 (1d6 + 2) Piercing", though its Strength of 12 and printed +3
  to hit give + 1), Giant Crab Claw and Giant Octopus
  Tentacles Slashing (SRD Bludgeoning), Swarm of Insects Bites Piercing (SRD
  "6 (2d4 + 1) Poison"), and Swarm of Venomous Snakes Bites with no Poison
  rider (SRD "plus 10 (3d6) Poison damage"). Canonical content flows only
  through the translator, so the fix is a correction there or a recorded
  divergence per monster.
  (`packages/dnd5e-srd-data/tools/translators/foundry.py`)
- **Poisoned Darts' trap triggers differ from the item's own text
  (2026-12-21).** The description says a creature must succeed on the save
  "or be struck by 1d3 darts", each dealing 1d6, 2d6, 4d6 or 7d6 Poison
  damage by level. Only the level 5–10 trigger (`(1d3) * 2d6`) rolls the 1d3;
  the other three ship one dart's damage (`1d6`, `4d6`, `7d6`). All four ship
  `on_save: "half"`, though the text gives a successful save no damage.
  (`packages/dnd5e-srd-data/src/dnd5e_srd_data/canonical/items/poisoned-darts.json`)
- **Two items are empty leftovers (2026-12-23).** `sup-ring-of-resistance` is
  called "Ring" and `sup-basic-scroll` "Scroll". Both are Common, with no
  description, price, weight or activity, and come from Foundry's supplemental
  folder, so a host's item list shows two entries that do nothing.
  (`packages/dnd5e-srd-data/src/dnd5e_srd_data/canonical/items/sup-ring-of-resistance.json`,
  `packages/dnd5e-srd-data/src/dnd5e_srd_data/canonical/items/sup-basic-scroll.json`)
- **The Wand of Wonder ships without its effects table's text (2026-12-21).**
  Its description embeds the table by reference (`@Embed[…]`) and the dataset
  has no such table, so an effect's rules can't be read from the data: nothing
  says, for one, how the Stream of Gems' `1d4 * 10` damage falls on several
  creatures in its Line, and the engine deals each of them the whole amount.
  (`packages/dnd5e-srd-data/src/dnd5e_srd_data/canonical/items/wand-of-wonder.json`)
- **The Rod of Alertness' Detect Evil and Good points at a spell the dataset
  does not hold (2026-12-21).** Its first `cast` activity carries a uuid of the
  2014 spell pack (`Compendium.dnd5e.spells.Item.Mzh95utKDPIrjiH8`); its other
  three point at the 2024 pack the dataset is built from. A `use_item` that
  selects it is refused `unknown_content` with nothing spent. The fix is a
  translator correction to the 2024 spell's uuid.
  (`packages/dnd5e-srd-data/src/dnd5e_srd_data/canonical/items/rod-of-alertness.json`)
- **A monster action's effect riders ship no effect definitions (2026-10-06,
  C27).** 245 action and legendary-action activities across 176 SRD
  monsters reference effects
  (`activities[].effects`), but `Monster` carries no `passive_effects` for
  them to resolve against and the engine passes none, so none applies: the
  Giant Spider's Web never Restrains and the Vampire's Grave Strike never
  Grapples. The translator would have to carry each action's effects, and
  each of the 40 Grappled riders (39 monsters) its escape DC, which
  `escape_grapple` reads from `ActiveCondition.save_dc` (amended 2026-10-06,
  C28).
  (`packages/dnd5e-srd-data/src/dnd5e_srd_data/schema/monster.py::MonsterAction`,
  `packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_resolve_monster_attack_activities`)
- **Three monster recharges disagree between the pinned Foundry pack and the
  SRD 5.2 creature text (2026-10-04, C26a).** The Ghost's Possession ships no
  recharge (open5e's SRD 5.2 text: Recharge 6), the Minotaur of Baphomet's Gore
  recharges on a 6 (5–6), and the Succubus's Charm on 5–6 (no recharge). None
  is an area action, so C26a's correction table left them; each needs checking
  against the SRD 5.2 document before it gets a correction row.
  (`packages/dnd5e-srd-data/tools/translators/foundry.py::_MONSTER_ACTION_CORRECTIONS`)

## Rules text not in the bundled data (2026-12-22)

The engine enforces four SRD 5.2 rules whose text appears in no canonical JSON
file: the dataset ships content records (spells, items, monsters, classes, ...)
and conditions, not the rules chapters. The code and tests that quote these rules
can't be checked against the bundled data, only against the pinned open5e
snapshot, which is not distributed (`make refresh-upstream`). A maintainer who
wants them checkable adds the sections below to the dataset.

| Rule | What relies on it | Section file in the snapshot |
|---|---|---|
| Spells Cast from Items | the DC, spell attack and healing modifier of a spell an item casts, +0 for a user with no spellcasting ability | `07_equipment_rules.md` |
| Ready: a readied spell is cast "as normal" | `ready` refuses an unresolvable or unknown spell when it is readied, not when it is released | `09_rules_glossary.md` |
| Area of Effect: blocked lines from the point of origin | the cells `AreaTargeted` and `preview_area` leave out | `09_rules_glossary.md` |
| Damage at 0 Hit Points counts as a Death Saving Throw failure | a volley costs a dying character one failure per dart | `02_playing_the_game.md` |

(`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_item_spell_modifier`,
`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_cast_or_item_request`,
`packages/dnd5e-engine/src/dnd5e_engine/areas.py`,
`packages/dnd5e-engine/src/dnd5e_engine/orchestrator.py::_apply_zero_hp_to_character`,
`packages/dnd5e-srd-data/tools/translators/foundry.py`)

---

# Test & fidelity

- **Real-Foundry parity fixtures.** Engine activity-resolution tests run against
  author-derived expected event streams, not byte-for-byte Foundry ground truth.
  Capturing ~12 parity fixtures (concentration cascades, multi-target ordering,
  forward/delayed activity composition) behind a Foundry license would replace
  the author-derived expectations. The fixture schema is already capture-ready
  (`{scenario_id, inputs, expected_events}`), so the swap is drop-in.
