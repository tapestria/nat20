# dnd5e-srd-data

The dataset of [Glitnir](https://github.com/tapestria/nat20) (formerly Nat20): the D&D 5e SRD 5.2
(CC-BY-4.0) as typed Python models, shipped inside the package. No network, no database.
The [dnd5e-engine](https://pypi.org/project/dnd5e-engine/) rules engine resolves combat
against it, and it works on its own as a typed SRD lookup.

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

Part of [Glitnir](https://github.com/tapestria/nat20), the rules engine behind
[Tapestria](https://tapestria.quest), an AI-run tabletop RPG set in a persistent
dark-fantasy world that every player shares.
