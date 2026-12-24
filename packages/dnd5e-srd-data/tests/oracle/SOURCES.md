# SRD Oracle Sources

Per-field source of truth for the assertion oracle in
`tests/test_canonical_against_oracle.py`.

All categories read from `raw_sources/five_e_bits/src/2024/en/` EXCEPT
spells (no 2024 file; see Decision D1 below).

## Monsters: `2024/en/5e-SRD-Monsters.json`
- `hp`, `ac` (first armor_class entry), ability scores, `cr`,
  `proficiency_bonus`, `saving_throws` (from proficiencies),
  `skills` (from proficiencies), `passive_perception` (from senses),
  `languages` (comma-split), damage lists, condition immunities.

## Items: `2024/en/5e-SRD-Equipment.json` + `2024/en/5e-SRD-Magic-Items.json`
- Equipment: weapon damage + versatile dice, properties, range,
  cost (denom-corrected), weight, armor base AC + dex bonus.
- Magic items: rarity + `requires_attunement` (parsed from desc).

## Spells: `2014/en/5e-SRD-Spells.json` (D1: no 2024 file)
- `level`, `school` (Foundry 3-letter code), `components` (V/S/M),
  `ritual`, `concentration`, `casting_time` (parsed → (n, unit)),
  `range` (parsed → Foundry-shaped dict), `duration` (parsed),
  `material`. The `classes` field is NOT emitted: 2024 SRD packs ship
  no spell→class tags. The lists have an oracle of their own, below. Spell `damage`/`dc`
  live in Foundry's `activities` tree (separate activity oracle).

## Species: `2024/en/5e-SRD-Species.json`
- Foundry's per-lineage leaf slugs (elf-high/elf-wood/elf-drow,
  gnome-rock/gnome-forest, the three tiefling legacies) share one
  2024 5e-bits base entry; the rest map 1:1.
- `name`, `size`, `speed`, `traits` (provenance-only). The 2024 SRD
  dropped species ability-score bonuses and language grants (both moved
  to background), so neither is oracled.

## Backgrounds: `2024/en/5e-SRD-Backgrounds.json`
- `ability_options` (the three improvable abilities), `feat` (index),
  `skill_proficiencies` + `tool_proficiencies` (split from the
  `proficiencies` array's `skill-`/`tool-` indexes). 5e-bits ships
  only the four 2024 SRD backgrounds; the oracle check asserts only on
  slugs present in both canonical and the oracle.

## Feats: `2024/en/5e-SRD-Feats.json`
- `name`, `category` (derived from 5e-bits `type`: origin / general /
  fighting-style → fighting_style / epic-boon → epic_boon). 5e-bits
  ships all 17 2024 SRD feats keyed by `index` (matches canonical).

## Classes: `2024/en/5e-SRD-Classes.json`
- `hit_die`, `saving_throws`, `subclass_slugs`.

## Subclasses: `2024/en/5e-SRD-Subclasses.json`
- `class_slug` parent reference.

Slug is `index` (kebab-case) in both files — matches our canonical slug.

## Monster actions: open5e `srd-2024/CreatureAction.json` + `Creature.json`
- `srd_monster_action_oracle.json`: per monster and action slug, the printed
  `to_hit` ("Attack Roll: +4") and the first damage roll after it (`dice`,
  `damage_bonus`; a flat "1 Piercing damage" has `dice: null`), and every DC of
  an action that calls for a save (`save_dcs`). `feet`, from
  `srd-2024/CreatureActionAttack.json`, is the reach, range and long range of an
  attack. Asserted by `tests/test_monster_action_oracle.py`.
- `srd_monster_initiative_oracle.json`: per monster, what the stat block adds to
  its Initiative roll (`initiative_bonus`). Asserted by the same tests.

## Spell lists: open5e `srd-2024/Spell.json`
- `srd_spell_list_oracle.json`: per spell slug, the class slugs of `classes`.
  Asserted by `tests/test_canonical_spell_lists.py`. It is a second
  transcription of the SRD's lists beside the one the dataset is made from
  (Foundry's `content24/chapter-7/spells.yml`).
- The two differ in Freedom of Movement, which Foundry's Bard page lacks and the
  dataset takes from here, and in Arcane Vigor, which open5e and the SRD lack and
  the dataset leaves out.

## Rules: a second transcription of the SRD 5.2
- `srd_rules_text.md`: the chapters that the dataset's `rules` are from, out of
  https://github.com/springbov/dndsrd5.2_markdown at commit
  `6a3547c1d625fb125fbbcb8ded563f5beff197a8` (`src/01`, `02`, `06` to `10`, in part).
  It is SRD text, CC-BY-4.0. Two slips of that transcription are put right: the
  order of words in the first sentence of "Healing", and "profciency".
- Asserted by `tests/test_canonical_rules.py`: a rule has no run of five words that
  this text lacks. Foundry's journals mix in text that isn't in the SRD, and
  `tools/translators/rules.py` corrects it.

## Every other category: the text of the SRD
`tests/test_srd_text.py` holds the text of every entry against three files, all CC-BY-4.0:
the one above and
- `srd_entries_text.md`: the other chapters of the same transcription (`src/02`, `03_Classes`,
  `04` to `07`, `09` to `13`). It writes "DM" in a few places, and has bits of markup
  such as `Cover|XPHB|Total Cover`; both are put right.
- `srd_dropped_text.md`: the passages that this transcription dropped, each only where an
  entry of the dataset needs it. They are from open5e's `srd-2024`, else from
  https://github.com/downfallx/dnd-5e-srd-markdown at commit
  `1b4b99dcb786cdd1a2fb26f8acec1551191f1ca4`, a transcription of the SRD 5.2.1. Its last
  section has fifteen magic items that are in the SRD 5.2.1 and in no transcription of
  the SRD 5.2.

A text passes if each run of five words, and each shorter piece as a whole, is in one of
them. What the test leaves out of the comparison stands in `tools/translators/srd_words.py`
and at the top of the test: markup, cross-references, and values that an entry of its own
has where the SRD has a table.


That finds words too many. What is missing or has another number is found by
`tests/test_stat_block_headers.py`, for the numbers at the head of a stat block, and by
`packages/glitnir-mcp/tests/test_entries_against_the_srd.py`, which compares each act of a monster
and each entry that the server shows with its whole passage in these files. The differences that
someone has looked at are in `known_differences.json` beside it.