# Character-sheet contract

`derive_sheet(spec, *, loader)` turns a `CharacterBuildSpec` into a `DerivedSheet`:
every number SRD 5.2 derives from a character's choices. `build_party_member`
calls it and fills each `PartyMemberSpec` value your `CombatInstance` leaves
unset. This page lists what a host stores so the engine can re-derive a sheet at
any time, and the rules the derivation applies.

## What to persist

| Field | Store | Why it matters |
|---|---|---|
| `species_slug` | the species | speed, senses, resistances, species features and choices |
| `classes` | `{class_slug: level}` **in the order the classes were first taken** | the first key alone gets its Hit Die maximum at level 1 and its initial-class proficiencies |
| `subclass_slug` | once the class reaches its subclass level (3) | earlier is rejected |
| `background_slug` | the background | its two skill proficiencies; its Origin feat; the options for the `background:` adjustment |
| `ability_scores` | the scores **before** the increases listed in `selected_choices` | a host that stores final scores lists no `background:` / `asi:` tokens. Leave out the level 20 capstones either way: a Barbarian's Primal Champion and a Monk's Body and Mind are added from the class level |
| `ability_score_method` | optional: `standard_array` or `point_buy` | the base scores are checked against it |
| `selected_choices` | one token per choice (below) | skills, Expertise, adjustments, ASIs, feats, feature picks |
| `equipment` | carried items, one entry per copy (two Shortswords are two entries, which the Light property's extra attack needs); armor and Shields listed here are **worn** | one suit of armor and one Shield at most |
| `attuned_items` | up to the attunement limit (three, or four with the Thief's Use Magic Device) — items from `equipment` that require attunement | a magic bonus needs attunement when the item requires it |
| `hp_mode`, `hp_rolls` | `fixed` (default), or `rolled` with the recorded Hit Die results per class | the first class records `level - 1` results, every other class `level` |
| `ac_calc_mode` | leave unset for the best eligible mode; set it to force one | Unarmored Defense, Draconic Resilience, Mage Armor |

## Choice tokens

| Token | Meaning |
|---|---|
| `skill:athletics` | a chosen skill proficiency (long-form skill slug) |
| `expertise:stealth` | an Expertise pick; the character must be proficient |
| `mastery:longsword` | a kind of weapon chosen for Weapon Mastery, as the slug of a mundane weapon; up to `DerivedSheet.weapon_mastery_count` of them |
| `background:strength+2,constitution+1` | the background's +2/+1 or +1/+1/+1 |
| `asi:fighter:4:strength+2` | the Ability Score Improvement feat at Fighter level 4 (+2, or +1/+1) |
| `feat:fighter:6:grappler:strength+1` | another feat taken at an Ability Score Improvement level, with the ability score it raises when it raises one (Grappler, the Epic Boons); leave the last part out for any other feat, or while it isn't chosen |
| `magic-initiate:cleric:wis:guidance,sacred-flame:guiding-bolt` | one Magic Initiate's choices: its spell list (`cleric`, `druid` or `wizard`), its spellcasting ability (`int`, `wis` or `cha`), two cantrips and a level 1 spell |
| `defense` | a pick from a feature-choice pool: Fighting Style, Eldritch Invocation, Metamagic, Divine or Primal Order, a species choice |

Abilities are long names or three-letter codes. Increases stop at 20, an Epic
Boon's at 30 and the level 20 capstones' at 25.

A feat is taken once unless it is repeatable (Ability Score Improvement, Magic
Initiate, Skilled), counting the background's Origin feat: a Criminal Human
can't pick Alert from Versatile. Give one `magic-initiate:` token per Magic
Initiate the build takes, each with a different list and different spells; a
Magic Initiate without one has no spells chosen yet.

Weapon Mastery works in a fight only for a class that has the feature, and only
with the kinds of weapons the build chose; a magic weapon counts as the kind it
is made from. A build with no `mastery:` token may use the mastery of every
weapon it could have chosen: the choice can change after any Long Rest, so the
engine doesn't guess it, and a character saved before the token existed loses
nothing it is owed. Name the kinds to hold a character to its number. A
`PartyMemberSpec` you build yourself works the same way through
`weapon_masteries` (`None` when nothing was chosen, `()` for none at all).

## Explicit values win

`CombatInstance.hp_max`, `hp_current`, `ac`, `attack_bonus` and `base_speed`
all default to `None`, which means "derive it" — pass any other value to pin
it, and that pin survives a `CombatInstance(**inst.model_dump())` round-trip.
An omitted `attack_bonus` lets the engine compute each weapon's to-hit bonus
from the governing ability and weapon proficiency. An empty or omitted
`spell_slots` / `pact_slots` on `CombatInstance` likewise means "derive the
multiclass slot table"; pass a non-empty map to pin one.

## What reaches combat

`build_party_member` also forwards the build's `feats` and `classes` to
`PartyMemberSpec`. The four SRD 5.2 Fighting Style feats therefore apply in
combat (Defense is already in the derived `ac`, and only while Light, Medium
or Heavy armor is worn), and so do Alert (its Proficiency Bonus on an
Initiative the engine rolls — add it yourself to one you roll), Savage
Attacker and Grappler's Advantage. `CombatInstance.initiative` is seated as
given (`0` by default); pass `None` to have the engine roll it, with the
derived Dexterity and Alert.
Each class's features and scale values are read at that class's own level.

Magic Initiate's spells join `spells_known`, and `spell_abilities` and
`slotless_casts` carry the rest: the engine casts each spell with the ability
its token chose, and casts the level 1 spell once at its own level without a
slot before it spends one. That use is tallied in `custom_counters` under
`slotless_cast:<spell>`: carry it from one combat to the next with the
feature counters, and restore it after a Long Rest with
`recover_slotless_casts(counters, "lr")`.

## What `derive_sheet` does not apply

Magic items' own passive effects (pass them as `active_effects`), languages,
tool proficiencies, which spell list a spell is on (check it with the dataset's
`Spell.classes`, or that an Acolyte's Magic Initiate uses the Cleric list and a Sage's the
Wizard list),
multiclass ability prerequisites, how many picks a choice allows, and penalties
for armor worn without training (`armor_training` is reported so a host can
apply them). Feature-choice picks other than the Fighting Styles (Eldritch
Invocations, Metamagic, Blessed Warrior, …) are recorded on
`DerivedSheet.features` / `feats`, but their effects are not applied and they
never reach the in-combat feature gate. A variant crafting template such as
`shield-1-2-or-3` derives AC from the dataset's placeholder base value, not
the real item. See `BACKLOG.md` for each.

## Errors

`derive_sheet` and `build_party_member` raise `BuildRefusedError`, a `ValueError`,
with the reason for:
unknown slugs, a subclass below its level, malformed or repeated tokens,
adjustments outside their options or budget, unreached or reused ASI levels,
unmet feat prerequisites (Grappler's "Strength or Dexterity 13+" against the
highest score the build can have had when it took the feat), an ability increase
a feat doesn't grant, a feat taken twice that isn't repeatable, an Epic
Boon taken at an Ability Score Improvement below character level 19, Magic
Initiate choices that don't fit the feat (more tokens than Magic Initiates, a
repeated list or spell, a cantrip or a level 1 spell that isn't one), picks
outside every reached pool, Expertise without proficiency, Weapon Mastery kinds
the build's features don't cover or more of them than they give, rolls that
don't fit `hp_mode`, two suits of armor or two Shields, an `ac_calc_mode` the
worn equipment rules out, and attunement over the limit (three, or four with
the Thief's Use Magic Device) or to items that don't need it.

Any other error, a plain `ValueError` included, is a fault in the rules data or the
engine, not in the character. A data file that can't be read is one, and so is a
background whose feat your loader doesn't have.
