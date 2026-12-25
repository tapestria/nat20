# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.12.0]

Lockstep release with `dnd5e-engine` 0.12.0 and `nat20-bridge` 0.12.0.

### Added

- `Spell.ending`: how a creature gets free of a spell before its duration is over, read from the
  spell's own text. It holds the repeated save and when it comes (`save`), the check that an action
  allows (`check`, with its DC where the text prints one), whether damage ends it, from anybody or only
  from the caster's side (`ends_on_damage`, `"any"` or `"casters_side"`), whether somebody within 5 feet can end it (`by_others`), and whether the spell goes on without the
  creature (`spell_goes_on`). 37 spells carry it. `None` where the text gives no such way out, or one
  the field can't say.

### Changed

- A `BundledAssetLoader` reads each entry from disk once and hands out the same object every time.
  Treat an entry as read-only, and change a copy of it: `entry.model_copy(deep=True)`.

### Fixed

- Phantasmal Killer's save names its ability, Wisdom.
- Hypnotic Pattern and Resilient Sphere need Concentration, as in the SRD.

## [0.11.0]

Lockstep release with `dnd5e-engine` 0.11.0 and `nat20-bridge` 0.11.0. The data is the same as in
0.10.0.

## [0.10.0]

Lockstep release with `dnd5e-engine` 0.10.0 and `nat20-bridge` 0.10.0.

### Added

- `Weapon.base_weapon`: the kind of weapon each weapon is, as the slug of a
  mundane one (`scimitar` for a Scimitar of Speed, its own slug for a Scimitar),
  from upstream's `baseItem`. `None` where upstream names none, as for a Flame
  Tongue.
- `Feat.advancement`: the choices a feat gives, in the shape `Feature.advancement`
  has. Grappler, the Epic Boons and Ability Score Improvement carry their ability
  score increase, with the abilities it can raise and an Epic Boon's maximum of 30.
- A `rules` category with the text of the rules themselves: `Rule`, read with
  `AssetLoader.get_rule(slug)`. It has the Rules Glossary (`grappling`, `falling`,
  `long-rest`) and the sections of the chapters on play, named after the chapter
  (`combat-cover`, `exploration-travel-pace`, `equipment-mastery-properties`). The
  glossary's conditions stay in `conditions`. Where upstream's text strays from the SRD
  5.2, the entry has the SRD's wording. A loader of your own that is typed as an
  `AssetLoader` needs the method too.
- `Condition.endings`: the rules that end a condition, each with its text and the slug
  of the `Rule` it is from. Grappled has "Ending a Grapple", with the escape. Exhaustion,
  Invisible and Unconscious have theirs. For the others the SRD has no such rule.
- `Spell.classes`: the classes whose SRD 5.2 spell list has the spell, as slugs.
- The Couatl's Divine Aid and the Gnoll Warrior's Rampage, which upstream leaves out.
- `MonsterAction.outcome` (`ActionOutcome`): what an attack's hit, or a failed save
  against an action, does beyond damage, read from the action's own text. Its
  `conditions` carry the limits the text sets: the largest size, what the target
  also has meanwhile, how long, the repeated save, the second failure, how many
  creatures a grapple can hold. `save` is the save a hit forces and whom it spares.
  `text` keeps every sentence about a hit or a failed save that no field states: a
  charge, a push, swallowing, a web. `then_text` is the same about the second failure, and with
  `hp_at_most` the text stands in for the damage. What follows "Success:" is not kept. 129 attack and save actions of 111 monsters
  have typed conditions; 43 more name one in `text` alone.
- `MonsterAction.only_against` (`ActionTarget`): an action only a creature with a
  certain condition, or with 0 Hit Points, can be the target of, such as the Behir's Swallow
  ("one Large or smaller creature Grappled by the behir"). 19 actions.
  Both fields are `None`, and left out of the JSON, for every other action. An action that deals
  damage without an attack roll or a save, such as the Giant Toad's Swallow, has its whole text in
  `outcome.text`.
- `ActionCondition.escape_dc`: the printed DC to escape a grapple, where it isn't 10 plus the
  monster's Strength (Athletics) modifier: the Aboleth's.
- `Monster.initiative_bonus`: what a stat block adds to its Initiative roll, 12 in "Initiative
  +12 (22)". `None` in a stat block of your own that doesn't say.
- `RangeBlock.long` and `RangeBlock.reach`: the long range of a stat block's attack ("range 80/320
  ft."), and its reach beside a range where upstream gives one. `None`, and left out of the JSON,
  for everything else.
- `ice-knife`, with its classes, and the monsters `giant-centipede` and `giant-wasp`. They are in the
  SRD 5.2, though upstream doesn't tag them so.
- The monster `werewolf`. Upstream writes its creature type in a way that the translator refused.
- `self-restoration`, the Monk's feature of level 10, granted by `monk`. Upstream has no document of
  it, so its text is from the transcription of the SRD that the tests use, and its
  `provenance.source` is `"srd"`, a new value.
- `Monster.form_speeds`: the Speeds that a lycanthrope has in one form only, as the SRD prints them
  ("40 ft. (wolf form only)"). `None`, and left out of the JSON, for every other monster.
- `provenance.srd_version` can be `"5.2.1"`. It is for the fifteen magic items that only that version
  has, which said `"5.2"`.

### Changed

- The engine is now called Doomring, the 5e rules engine for Python. It was Nat20, and
  its docs briefly said Glitnir, which is now the name of the toolkit built on it. The
  repository is `tapestria/doomring` and the docs are at <https://doomring.tapestria.quest/>.
  Package and import names are unchanged.

### Removed

- `arcane-vigor`, which isn't in the SRD 5.2, though upstream tags it so. `get_spell` returns
  `None` for it.
- Upstream's own words beside the rules' text: in `chat_flavor`, `hint`, `special`,
  `condition`, `condition_text` and the description of a passive effect. These fields are
  now empty unless their text is the SRD's.
- Effect changes that write upstream's own notes on a character sheet, as Oil of Sharpness had.
- Pointers to a creature and to Fighting Style feats that aren't in the SRD, from Pact of the
  Chain's and the Champion's choices.

### Fixed

- The rules' text is the SRD's, in every category, which `tests/test_srd_text.py` checks against
  transcriptions of the SRD. The names of effects and activities ("Blanked") are still
  upstream's labels. About 550 entries had other text: notes on upstream's
  app, "DM" and the names of books and their chapters, the Fiend patron's and the Fiendish
  Legacies' names of demon lords and planes, passages and sentences from the full books,
  and slips of the keyboard. Fifteen magic items, such as the Cloak of Invisibility, are only in
  the SRD 5.2.1, which is under the same licence.
- Stat blocks have the words and numbers that the SRD prints, checked act by act. About 100 had
  another: the Behir's Lightning Breath rolls d10s, the Mimic's acid is 1d8, the Balor's Fire Aura
  is a 5-foot Emanation and its Death Throes deal half damage on a success, the Troll regenerates
  15 Hit Points, the Priest casts Spirit Guardians, and the Boar's and the Couatl's text no longer
  has another monster's numbers. Seventeen attacks have their damage type or another one: without
  one, the engine dealt none of it, as with the Frost Giant's axe. The Mummy Lord's Dreadful Glare
  deals 6d6 + 4, and its Glare can't be used again "until the start of its next turn".
- The Badger, Giant Badger, Giant Eagle, Giant Elk, Giant Fire Beetle, Giant Owl, Giant Vulture and
  Polar Bear have their Resistances, the Elk AC 10 and the Flying Snake AC 14, the Ancient Gold
  Dragon and the Ogre Zombie their saving throws, and the Giant Frog and the Shambling Mound their
  Stealth. The Swarm of Venomous Snakes has its Resistances.
- Fifteen stat blocks have the Immunities to conditions that upstream leaves out: Archmage, Cloaker,
  Cockatrice, Death Dog, Deva, Ettin, Gibbering Mouther, Gorgon, Gray Ooze, Knight, Planetar,
  Rakshasa, Shrieker Fungus, Swarm of Venomous Snakes and Violet Fungus.
- `Monster.spellcasting_ability` is a hag's own, not that of her coven's spells: Wisdom for the
  Green Hag and Constitution for the Sea Hag. The Mummy Lord's, which was `None`, is Wisdom.
- Nine actions have what the SRD prints beside their name and upstream leaves out: "Phantasms
  (Recharge after a Short or Long Rest)", "Longbow (Humanoid or Hybrid Form Only)".
- A stray ">" in the Bandit's Light Crossbow, and a second apostrophe after the name in the texts of the
  Unicorn and four lycanthropes.
- Arcane Hand says what each of its four effects does. Upstream has pointers there.
- Multiattacks and other actions that named another action only by its id, or not at all, name
  it: those of the Ancient Bronze, Gold, Green, Red and Silver Dragons, the Cloud Giant, the
  Dryad and the Treant.
- Spider's Sting, Crawler Mucus, Plane Shift and Wish no longer name persons and places
  that the SRD 5.2 leaves out.
- A monster's attack has the range its stat block prints, or its reach if that isn't 5 feet
  (a melee attack without a `range` reaches 5). Upstream keeps them on the attack's item, and
  they were lost: the Medusa's Poison Ray and the Frost Giant's Great
  Bow (range 150 feet) and every dragon's Rend (reach 10 or 15 feet) had none.
  `range` holds the reach of a melee attack, and the normal range of a ranged one or of
  one that is both. An attack that is only melee says so in `attack.type`. Twenty distances that upstream
  gets wrong or leaves out are the SRD 5.2's, such as the Kraken's Tentacle (30 feet) and
  the Bandit Captain's Pistol (30 feet).
- The Ghost's Possession has its Recharge 6, and the Sphinx of Valor's Roar its 3/Day. The Gore of
  the Minotaur of Baphomet recharges on 5-6, and the Succubus's Charm doesn't.
- The Kraken's Swallow, the Roper's Reel and the Seahorse's Bubble Dash are Actions; the Solar's
  Divine Aid and the Unicorn's Blessing are Bonus Actions.
- Web's saving throw gives the Restrained condition on a failure. Upstream puts the
  2d4 Fire damage of burning webs on it, and no effect.

## [0.9.0]

Lockstep release with `dnd5e-engine` 0.9.0 and `nat20-bridge` 0.9.0.

### Added

- `Feature.variants`, a list of `FeatureVariant` (also exported from the package
  root): each owner's own `description`, `source_slug`, `foundry_id` and
  `source_url` for a feature slug that several upstream documents share. It is
  filled for `epic-boon`, `evasion`, `expertise`, `extra-attack`,
  `fighting-style`, `spellcasting` and `weapon-mastery`, and left out of the JSON
  for every other feature. Slugs, `description` and `granted_features` are
  unchanged.

### Fixed

- Every monster attack and save resolves to the to-hit, damage and DC its SRD 5.2
  stat block prints, checked action by action against the printed text
  (`tests/oracle/srd_monster_action_oracle.json`). The one exception is the Giant
  Frog's Bite, whose printed damage disagrees with its own Strength. The records
  that changed:
  - A Finesse weapon's attack names the ability it uses, the higher of Strength and
    Dexterity. It named none, so a reader fell back to Strength and gave the Goblin
    Warrior's Scimitar (Str 8, Dex 15) +1 where it prints +4. The weapon property
    itself is not in a monster action. 22 monsters.
  - The Iron Golem's Fiery Bolt and the Stone Golem's Force Bolt use Constitution.
  - The Djinni's Storm Bolt and the Specter's and Wraith's Life Drain add no
    second ability modifier (`include_base` is `false`; the dice are in `parts`).
  - The Awakened Tree's Slam is 2d8 and the Axe Beak's Beak 1d6 Slashing.
  - The Tarrasque's Thunderous Bellow, the Rust Monster's Antennae and the bites of
    the Werebear, Wereboar, Wererat and Weretiger name Constitution for their DC,
    which named no ability.
  - The Adult Gold Dragon's Weakening Breath is DC 21, the Ancient White Dragon's
    Freezing Burst DC 20, the Bugbear Stalker's Quick Grapple DC 13 and the
    Constitution save of the Purple Worm's Swallow DC 21.
- The Homunculus's Bite carries its damage, a flat 1 Piercing. Upstream ships it
  as an enabled custom formula on the weapon's base damage, which the translator
  dropped, leaving a part with a damage type and nothing to roll. It is the only
  monster action whose base damage is an enabled custom formula, and no other
  record changes. Six more monster attacks have a blank first part because
  upstream leaves their base damage empty (Barbed Devil and Efreeti Hurl Flame,
  Cat Scratch, Rat and Weasel Bite, Roper Tentacle). Those parts have no damage
  type, deal nothing, and their damage, if any, is in the next part; they are
  unchanged.
- The Wand of Fear's *Fear* activity carries the 60-foot Cone of its description
  ("Fear (60-foot Cone)") as a `target.override` with a `cone` template of size
  60, the shape the Cloak of Arachnida's *Web* already ships. Upstream states the
  Cone in the text alone. No other record changes.
- The Pit Fiend's Bite names the Constitution saving throw of its description
  ("Constitution Saving Throw: DC 21"). Upstream leaves the save's ability empty,
  so an engine had nothing to roll. No other record changes.
- The Air Elemental's Whirlwind adds the 2 of its description ("24 (4d10 + 2)
  Thunder damage"). Upstream adds `@mod`, which reads the ability the save's DC is
  built from, and that DC is a flat 13. No other record changes.

### Migration

Dumping one of the seven features that carry `variants` yields that new key; every
other feature dumps as before. The records of
the 39 monsters whose attacks and saves are corrected above change values, as do
those of the Homunculus, the Pit Fiend, the Air Elemental and the Wand of Fear. A
host that stores its own copy of the canonical files, or hashes them, refreshes
those and the seven features. Upgrade `dnd5e-engine` with this package: an earlier engine ignores
the Wand of Fear's larger Cone.

## [0.8.6]

Lockstep patch release with `dnd5e-engine` 0.8.6 and `nat20-bridge` 0.8.6. The
canonical corpus is byte-identical to 0.8.5.

## [0.8.5]

Lockstep patch release with `dnd5e-engine` 0.8.5 and `nat20-bridge` 0.8.5. The
canonical corpus is byte-identical to 0.8.4.

## [0.8.4]

Lockstep patch release with `dnd5e-engine` 0.8.4 and `nat20-bridge` 0.8.4. The
canonical corpus is byte-identical to 0.8.3.

## [0.8.3]

Lockstep patch release with `dnd5e-engine` 0.8.3 and `nat20-bridge` 0.8.3. The
canonical corpus is byte-identical to 0.8.2.

## [0.8.2]

Lockstep patch release with `dnd5e-engine` 0.8.2 and `nat20-bridge` 0.8.2. The
canonical corpus is byte-identical to 0.8.1.

## [0.8.1]

Lockstep patch release with `dnd5e-engine` 0.8.1 and `nat20-bridge` 0.8.1. The
canonical corpus is byte-identical to 0.8.0.

### Added

- `OverlayAssetLoader` (also exported from the package root) layers a
  `MemoryAssetLoader` of homebrew content over any base loader, with canonical
  entries always winning. `replace_overlay` swaps the homebrew layer in place so
  a host can change it between combats without reinstalling the loader.
- `Provenance.source` accepts `"homebrew"` alongside `"foundry"`.

## [0.8.0]

Lockstep release with `dnd5e-engine` 0.8.0 and `nat20-bridge` 0.8.0. No
dataset change: the canonical corpus is byte-identical to 0.7.0.
`dnd5e-engine` 0.8.0 requires this release (`dnd5e-srd-data>=0.8.0`).

## [0.7.0]

Lockstep release with `dnd5e-engine` 0.7.0 and `nat20-bridge` 0.7.0.

C26a corrects who an area affects and the monster area actions against their
SRD 5.2 text; C28 adds `Feat.repeatable` and resolves each background's feat
to its canonical slug, a value change for a consumer that matched the Foundry
compendium id (`phbftAlert000000`). `dnd5e-engine` 0.7.0 requires this release
(`dnd5e-srd-data>=0.7.0`).

### Added

- **`Feat.repeatable`** (C28) — SRD 5.2: "A feat can be taken only once unless
  its description states otherwise in a "Repeatable" subsection." True for
  Ability Score Improvement, Magic Initiate and Skilled (Foundry's
  `system.prerequisites.repeatable`).

### Changed

- **`Background.starting_feat_slug` names the canonical feat** (C28): `alert`
  (Criminal), `magic-initiate` (Acolyte, Sage), `savage-attacker` (Soldier),
  where it held the Foundry compendium id (`phbftAlert000000`).

### Fixed

- **Who an area affects follows the SRD 5.2 text** (C26a). Sleep, Slow, Mass
  Cure Wounds and the Mace of Terror's Wave of Terror carry
  `target.affects.choice: true` ("each creature of your choice", "up to six
  creatures of your choice", "Choose up to six creatures"), and Slow and Mass
  Cure Wounds `target.affects.count: "6"`.
- **Monster area actions follow their SRD 5.2 stat blocks** (C26a):
  - "Recharge 5–6" on the adult blue, adult copper, ancient copper, ancient
    gold, ancient green and young red dragons' breaths and the Centaur
    Trooper's Trampling Charge (they had no recharge, so a dragon never
    breathed) and on the Tarrasque's Thunderous Bellow (it had 6);
  - the adult gold, ancient gold and gold wyrmling Fire Breath and the magma
    mephit's are Cones, not Lines; the adult copper's Acid Breath is a 60-foot
    Line (was 20); the adult gold's Cone is 60 feet, the ancient gold's and the
    ancient green's 90 feet (were 15);
  - the four green dragons' and the iron golem's Poison Breath affect each
    creature (`affects.type: "creature"`), not only enemies.
- **A recharge with no formula recharges on a 6**, Foundry's own default; it
  used to translate as no recharge at all.

## [0.6.0]

Lockstep release with `dnd5e-engine` 0.6.0 and `nat20-bridge` 0.6.0.

Core-mechanics C22 — the dataset now carries the mechanics the engine used to
keep only in Python — and C18 — `Monster.spellcasting_ability`, the field
that lets stat-block monster spellcasting derive an honest save DC from the
monster's own ability score instead of a flat approximation, plus the typed
legendary pool sizes (`legendary_resistance_uses`, `legendary_action_uses`). Every change is
additive; old canonical JSON without the new keys still validates. C21a
derives the Armor Class of the 133 monsters that shipped none (below).

### Added

- **`canonical/conditions/`** (15 files) — the SRD 5.2 rules-glossary
  conditions as typed data: `schema/condition.py::Condition` with
  `effects: list[ConditionEffect]` (`ConditionEffectKind`, 29 kinds) and
  `implies`. `AssetLoader.get_condition(slug)` / `list_conditions()`;
  `Category` gains `"conditions"`. Mechanics are authored in
  `tools/translators/conditions.py` with the SRD sentence per row (Foundry
  ships no structured condition mechanics).
- **`canonical/traits/`** — de-duplicated SRD monster traits
  (`schema/monster.py::MonsterTrait`, `AssetLoader.get_trait`, `Category`
  `"traits"`), sourced from the SRD actors' embedded trait items.
- **`MonsterAction.mechanic: MonsterTraitMechanic | None`** on
  `special_abilities` entries (14 typed traits: Magic Resistance ×34,
  Legendary Resistance ×32, Amphibious ×31, Pack Tactics ×17, …).
- **`SaveBlock.ignore_cover`** — `true` only on Sacred Flame ("The target
  gains no benefit from Half Cover or Three-Quarters Cover for this save").
- **`Weapon.magical` / `Armor.magical`** — Foundry's `mgc` item property,
  previously dropped by the translator; independent of `magical_bonus`.
- **`ActivationBlock.reaction_conditions: list[ReactionCondition]`** —
  typed reaction triggers (`ReactionTriggerKind`: hit_by_attack,
  targeted_by_spell, sees_spell_cast, takes_damage, creature_falls) derived
  from Foundry's free-text `activation.condition`; populated for Shield,
  Counterspell, Hellish Rebuke and Feather Fall (and the monsters that embed
  them), empty everywhere else. Also populated for six non-spell reactions
  whose trigger text matches the shapes: Superior Hunter's Defense,
  Retaliation, Stone's Endurance, Storm's Thunder, Mummy Lord's Whirlwind of
  Sand, Gloves of Missile Snaring.
- **`Monster.spellcasting_ability: Ability | None`** — set only for monsters
  with at least one `cast`-kind activity (`actions`/`legendary_actions`/
  `special_abilities`), e.g. Mage → `int`, adult+ dragons → `cha`, Stone
  Golem → `con`. Sourced primarily from each cast activity's own
  `spell.ability` (the most common non-empty value among them), falling
  back to the top-level `system.attributes.spellcasting` only when every
  cast activity's ability is empty; valid abilities are `{int, wis, cha,
  con}` (`str`/`dex` are never valid — they are Foundry dropdown
  placeholders left on non-casters, e.g. Zombie's `str`). Every
  non-spellcasting monster is `None`. One residual: Mummy Lord's
  spellcasting ability is stated only in trait prose, not in any structured
  field, so it resolves to `None` (tracked in `BACKLOG.md`).
- **`Monster.legendary_resistance_uses` / `Monster.legendary_action_uses:
  PositiveInt | None`** — the SRD 5.2 Legendary Resistance (N/Day) and
  Legendary Action Uses pool sizes, from Foundry's
  `system.resources.legres.max` / `legact.max` (0 → `None`). Legendary
  Resistance: 3 for 18 bearers (the adult dragons, Ancient Gold Dragon,
  Aboleth, Balor, Mummy Lord, both sphinxes, Unicorn, Vampire), 4 for 13
  (the other eight ancient dragons, Kraken, Lich, Pit Fiend, Solar), 6 for
  the Tarrasque; legendary actions: 3 for all 30 legendary-action monsters.
  Regen adds exactly these two keys to each of the 341 monster files.

### Changed

- The translator now labels bare sibling-item tokens corpus-wide (139
  monster/trait files); the five multiattacks that referenced sibling
  attacks by opaque Foundry key (bandit-captain, doppelganger, chain-devil,
  scout, ettin) — which could not be joined to a typed sibling before — are
  the motivating fix, and now carry the sibling name as a `{Label}` on the
  `[[/item .<id>]]` token.
- **C19 — `unarmored-defense` is the Barbarian's feature (`unarmoredBarb`);
  the Monk's ships as `unarmored-defense-monk`.** Foundry gives both
  classes' Unarmored Defense the same identifier, and the translator used
  to collapse them onto one canonical file, which the Monk's copy won
  alphabetically — so the Barbarian's granted `unarmored-defense` resolved
  to the Monk's DEX+WIS formula instead of its own DEX+CON one. A one-entry
  class-scoping table in `tools/translators/foundry.py` now gives the
  Monk's copy its own slug.
  (`packages/dnd5e-srd-data/src/dnd5e_srd_data/canonical/features/unarmored-defense-monk.json`)

### Fixed

- **C20 — the Unarmed Strike deals its SRD 5.2 base damage.** SRD 5.2: "On a
  hit, the target takes Bludgeoning damage equal to 1 plus your Strength
  modifier." Foundry ships that damage only as a `custom.formula`
  (`@mod + @prof`, which is not the SRD rule) that the translator drops, so
  `items/unarmed-strike.json` had `damage_parts: []` and every unarmed hit
  dealt 0. A one-entry, SRD-grounded correction table in
  `tools/translators/foundry.py` (`_WEAPON_BASE_DAMAGE_CORRECTIONS`) now fills
  an empty part list with a flat 1 Bludgeoning; the engine adds the Strength
  modifier. Regen changes only that file.
  (`packages/dnd5e-srd-data/src/dnd5e_srd_data/canonical/items/unarmed-strike.json`)
- **C21a — every monster ships its Armor Class.** 133 of 341 monsters had
  `ac: null`: Foundry computes their AC (`attributes.ac.calc: "default"`), and
  the translator kept only flat values. `tools/translators/foundry.py` now
  derives it: 10 + the Dexterity modifier, or the equipped body armor's
  formula (light: base + DEX; medium: base + DEX up to the armor's cap; heavy:
  base), plus one equipped Shield (a creature wields only one). An actor
  effect that overrides the AC calculation is honoured first, so the Mage's
  Mage Armor (13 + DEX) gives it the SRD's 15. Every AC that shipped before is
  unchanged, and the regen changes only the `ac` field of those 133 files.
  Checked against the SRD 5.2 stat blocks, Flying Snake derives 12 against the
  SRD's 14, recorded in `tests/oracle/known_oracle_divergence.json`; `elk`'s
  flat 11 (SRD: 10) predates this change (BACKLOG). The engine reads
  `Monster.ac` for Wild Shape and Polymorph forms, so `dnd5e-engine` 0.6.0
  requires `dnd5e-srd-data>=0.6.0`.
  (`packages/dnd5e-srd-data/src/dnd5e_srd_data/canonical/monsters/`)
- **C23 — the translator applies the last AC-calculation override.** Foundry
  applies an actor's changes in priority order, so of several enabled
  overrides the last applied wins; the translator took the first. No
  shipped monster has two, so no canonical file changes.
  (`packages/dnd5e-srd-data/tools/translators/foundry.py::_with_actor_ac_calc`)

## [0.5.0]

Lockstep release with `dnd5e-engine` 0.5.0 and `nat20-bridge` 0.5.0.

No schema or canonical-content changes.

## [0.4.0]

Lockstep release with `dnd5e-engine` 0.4.0 and `nat20-bridge` 0.4.0.

No schema or canonical-content changes.

## [0.3.2]

Lockstep release with `dnd5e-engine` 0.3.2 and `nat20-bridge` 0.3.2.

No schema or canonical-content changes.

### Fixed

- `__version__` derives from installed package metadata (0.3.0 shipped reporting
  `0.2.0`).

### Added

- **Oracle coverage floors** (`tests/test_oracle_coverage_floor.py`). The
  fidelity suite compares canonical entries only against slugs the oracle
  contains, silently skipping the rest — so it reported green while the monster
  oracle covered **3 of 341 monsters**. Coverage is now a tested property with a
  per-category floor pinned at today's ratio, to be ratcheted upward.
- **Corpus prose integrity gate** (`tests/test_corpus_prose_integrity.py`).
  Fails on unsubstituted template placeholders in shipped descriptions. It found
  `monsters/ancient-gold-dragon` shipping `"makes {count} [[/item]] attacks"`;
  registered as an upstream defect in `tests/oracle/known_prose_defects.json`
  rather than hand-edited (the corpus is translator output).

### Changed

- Coverage floor raised 90 → 96 (actual 96.2%).

## [0.3.0]

Lockstep release with `dnd5e-engine` 0.3.0 (the release workflow publishes both
packages together). All schema changes below are additive — every new field is
nullable/defaulted, no existing field moved or changed value, and canonical
output stays byte-deterministic (`make check-regen-clean`). See
`docs/migration/v0.2-to-v0.3.md` for the full, host-facing migration guide.

### Added
- **Item charge pools** — `Item.uses: ItemUses | None` (Foundry `system.uses`: `max`,
  `spent`, `auto_destroy`, `recovery[]`). Regen populated 225 of 546 canonical items;
  the rest carry `"uses": null`. `RecoveryPeriod` gains `"dawn"` and `"dusk"`.
- **Spell uuid join key** — `Spell.foundry_uuid` (full `Compendium.dnd5e.<pack>.Item.<_id>`)
  on all 339 canonical spells, plus `AssetLoader.get_spell_by_uuid` (lazy index on
  `BundledAssetLoader`). Enables `CastActivity` uuid→Spell delegation in the engine.

### Changed
- `AssetLoader` protocol gained a required member (`get_spell_by_uuid`) — third-party
  implementers must add it. Both bundled implementations already carry it.

## [0.2.0]

Lockstep release with `dnd5e-engine` 0.2.0 (the release workflow publishes both
packages together). All schema changes below are additive — every new field is
nullable/defaulted, no existing field moved or changed value, and canonical
output stays byte-deterministic (`make check-regen-clean`).

### Added

- **`Feature.uses`** schema field (`FeatureUses`, `RecoveryRule` models) —
  carries a feature's Foundry top-level `system.uses` cap (Second Wind's capped,
  rest-recharged pool), threaded by the translator. Regenerating the canonical
  corpus added a nullable `"uses"` key to all 260 `canonical/features/*.json`
  files (47 populated, 213 `null`).
- **`Feature.advancement`** schema field — carries a feature's own
  `system.advancement[]` (ScaleValue tables owned by a granted feature, e.g.
  Channel Divinity). Regeneration added an `"advancement"` key to every
  `canonical/features/*.json` (non-empty only where the source YAML carries it).
- **`applied_effects`** field on the relevant activity schema — models Foundry's
  legacy flat `appliedEffects` id list for round-trip fidelity.

### Changed

- **SRD-correct spell damage types** — a translator override corrects damage
  types for spells whose upstream source left them typeless/mislabeled, so
  canonical spell JSON now reflects the SRD 5.2 text. Affected `canonical/spells/*.json`
  regenerated deterministically.
## [0.1.2]

Lockstep version bump; no content change.

## [0.1.1]

No content changes — version bump only, to release in lockstep with
`dnd5e-engine` 0.1.1 (the release workflow publishes both packages).

## [0.1.0]

First public release.

### Added

- Canonical D&D 5e SRD asset dataset (SRD 5.1 and 5.2), distributed under
  CC-BY-4.0 with full provenance attribution (see `NOTICE`).
- Canonical JSON shipped inside the package for `importlib.resources` lookup.
- `py.typed` marker — the package ships inline type information.
