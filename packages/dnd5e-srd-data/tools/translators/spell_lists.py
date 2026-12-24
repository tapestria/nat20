"""The class spell lists of the SRD 5.2: spell uuid → the classes that have the spell.

Upstream keeps them as journal pages (``type: spells``) in the spells chapter.
"""

from __future__ import annotations

from pathlib import Path

import yaml

#: Classes that upstream's page leaves out, by spell. Freedom of Movement is a Bard spell too
#: in open5e's transcription of the SRD 5.2 (``srd-2024/Spell.json`` at the pinned commit),
#: which agrees with upstream on every other spell that both have.
_LEFT_OUT = {"Compendium.dnd5e.spells24.Item.phbsplFreedomofM": "bard"}
#: Arcane Vigor is on upstream's lists, but not in the SRD (``srd_gate.NOT_IN_THE_SRD``).
_NOT_ADMITTED = "Compendium.dnd5e.spells24.Item.phbsplArcaneVigo"


def class_spell_lists(yaml_path: Path) -> dict[str, list[str]]:
    lists: dict[str, set[str]] = {}
    for page in yaml.safe_load(yaml_path.read_text(encoding="utf-8"))["pages"]:
        if page["type"] == "spells" and page["system"]["type"] == "class":
            for uuid in page["system"]["spells"]:
                lists.setdefault(uuid, set()).add(page["system"]["identifier"])
    for uuid, name in _LEFT_OUT.items():
        if name in lists[uuid]:
            raise RuntimeError(f"upstream now lists {uuid} for the {name}: drop the correction")
        lists[uuid].add(name)
    return {uuid: sorted(names) for uuid, names in lists.items() if uuid != _NOT_ADMITTED}
