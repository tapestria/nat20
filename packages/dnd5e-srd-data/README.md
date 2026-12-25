# dnd5e-srd-data

The dataset of [Doomring](https://github.com/tapestria/doomring), the 5e rules engine for
Python (formerly Nat20): the SRD 5.2 and 5.2.1 (CC-BY-4.0) as typed Python models, shipped inside the
package, for tools compatible with fifth edition. No network, no database. The
[dnd5e-engine](https://pypi.org/project/dnd5e-engine/) rules engine resolves combat against
it, and it works on its own as a typed SRD lookup.

```bash
pip install dnd5e-srd-data
```

## Usage

```python
from dnd5e_srd_data import BundledAssetLoader

loader = BundledAssetLoader()
aboleth = loader.get_monster("aboleth")
print(aboleth.hp)  # 135
```

A loader reads each entry from disk once and hands out the same object every time. Treat an entry as
read-only, and change a copy of it: `entry.model_copy(deep=True)`.

The categories are monsters, spells, items, species, classes, subclasses, backgrounds, feats,
features, conditions, traits and rules. `rules` holds the Rules Glossary and the chapters on play
as text:

```python
print(loader.get_condition("grappled").endings[0].text)  # Ending a Grapple. A Grappled ...
print(loader.get_rule("combat-cover").description)
print(loader.get_spell("fireball").classes)  # ['sorcerer', 'wizard']
```

## Features shared by several classes

Features are keyed by one slug, so `get_feature("spellcasting")` is a single document
even though seven classes grant it, each with its own wording. Its `description` is one
class's text (the class named by `source_slug`). `variants` holds every class's copy,
with `source_slug`, `description`, `foundry_id` and `source_url`. To show a character
the right text:

```python
feature = loader.get_feature("spellcasting")
text = next(
    (v.description for v in feature.variants if v.source_slug == "paladin"),
    feature.description,
)
```

`variants` is empty, and absent from the JSON, for a feature with one source. Homebrew
entries may omit it.

## Which SRD

The rules are those of the SRD 5.2. Fifteen magic items, such as the Cloak of Invisibility, are only in
the SRD 5.2.1, and `provenance.srd_version` of each says so. So are a few lines of other entries, where
that version corrects or completes the text.

## License

Dataset content is CC-BY-4.0. See `NOTICE` for attribution chain.
Schema and tooling code is MIT-aligned and lives in the same package
for distribution convenience.

## Regenerating canonical data

```bash
make refresh-upstream    # pulls vendored Foundry + open5e snapshots
make regen               # translates + audits + writes canonical/*.json
```

The pinned upstream sources are recorded in `raw_sources/PINS.json` and
`raw_sources/README.md`; the raw snapshots are regenerated locally, not distributed.

---

[Glitnir](https://glitnir.tapestria.quest/), the game master toolkit for AI chat apps, is built on
Doomring. Both are free to use
and come from [Tapestria](https://tapestria.quest), a persistent AI RPG by a solo developer.
