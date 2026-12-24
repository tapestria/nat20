"""The numbers at the head of each stat block are those that the SRD prints."""

from __future__ import annotations

import re
from typing import Any

from dnd5e_srd_data import BundledAssetLoader
from dnd5e_srd_data.schema.monster import SkillProficiencies
from tools.translators.srd_words import ORACLE_TEXTS

_LOADER = BundledAssetLoader()
_BLOCK = re.compile(
    r"^## (?P<name>.+)\n\n\*.+\*\n\n(?P<head>- \*\*Armor Class(?:.|\n)*?)(?=\n#)", re.M
)
_DAMAGE = {
    *("acid", "bludgeoning", "cold", "fire", "force", "lightning", "necrotic", "piercing"),
    *("poison", "psychic", "radiant", "slashing", "thunder"),
}
_CONDITIONS = {
    *("blinded", "charmed", "deafened", "exhaustion", "frightened", "grappled", "incapacitated"),
    *("invisible", "paralyzed", "petrified", "poisoned", "prone", "restrained", "stunned"),
    "unconscious",
}
_SKILLS = tuple(SkillProficiencies.model_fields)
_LISTS = {
    "Resistances": "damage_resistances",
    "Vulnerabilities": "damage_vulnerabilities",
    "Immunities": "damage_immunities",
}

#: The dataset has what the transcription of the SRD 5.2.1 has for all but the first two.
_OTHERWISE = {
    # "Climb 30 ft. (bear form only)", which stands in ``form_speeds``.
    "werebear": {"climb: None, printed 30"},
    # "Piercing damage from weapons wielded by creatures under the effect of a Bless spell",
    # which the field can't say (BACKLOG.md).
    "rakshasa": {"damage_vulnerabilities: set(), printed {'piercing'}"},
    "clay-golem": {"walk: 30, printed 20"},
    "horned-devil": {"damage_resistances: {'cold'}, printed set()"},
    "mastiff": {"wis save: 3, printed 1"},
    "panther": {"stealth: 7, printed 6"},
    "swarm-of-insects": {"fly: 20, printed None"},
    "swarm-of-rats": {"dex save: 2, printed 0"},
}


def _slug(name: str) -> str:
    return re.sub(r"\W+", "-", name.replace("'", "").replace("’", "").lower()).strip("-")


def _line(head: str, name: str) -> str:
    found = re.search(rf"^- \*\*{name}:?\*\*:? *(.*)$", head, re.M)
    return found[1] if found else ""


def _printed(head: str) -> dict[str, Any]:
    speeds = dict.fromkeys(("walk", "burrow", "climb", "fly", "swim"))
    for kind, feet in re.findall(r"(Burrow |Climb |Fly |Swim |)(\d+) ft", _line(head, "Speed")):
        speeds[kind.strip().lower() or "walk"] = int(feet)
    rows = re.findall(r"^\| (\w{3}) \| *(\d+) *\| *(\S+) *\| *(\S+) *\|", head, re.M)
    printed: dict[str, Any] = {
        "ac": int(re.findall(r"\d+", _line(head, "Armor Class"))[0]),
        "hp": _line(head, "Hit Points").replace(" ", ""),
        **dict.fromkeys(_SKILLS),
        **{
            name.strip().lower().replace(" ", "_"): int(bonus)
            for name, bonus in re.findall(r"([A-Z][A-Za-z ]+?) ([+-]\d+)", _line(head, "Skills"))
        },
        **speeds,
    }
    for ability, score, _, save in rows:
        printed[ability.lower()] = int(score)
        printed[f"{ability.lower()} save"] = int(save.replace("−", "-"))
    for name, field in _LISTS.items():
        printed[field] = {
            word for word in re.findall(r"[a-z]+", _line(head, name).lower()) if word in _DAMAGE
        }
    immune = set(re.findall(r"[a-z]+", _line(head, "Immunities").lower()))
    printed["condition_immunities"] = immune & _CONDITIONS
    return printed


def _ours(slug: str) -> dict[str, Any] | None:
    monster = _LOADER.get_monster(slug)
    if monster is None:
        return None
    document = monster.model_dump()
    ours: dict[str, Any] = {
        "ac": monster.ac,
        "hp": f"{monster.hp}({monster.hp_dice})".replace(" ", ""),
        **document["skills"],
        **{kind: document["movement"][kind] for kind in ("walk", "burrow", "climb", "fly", "swim")},
        **{field: set(document[field]) for field in (*_LISTS.values(), "condition_immunities")},
    }
    for ability, score in document["ability_scores"].items():
        save = document["saving_throws"][ability]
        ours[ability] = score
        ours[f"{ability} save"] = (score - 10) // 2 if save is None else save
    return ours


def test_a_speed_of_one_form_is_the_srds() -> None:
    """The transcription of the SRD 5.2 lost some of these numbers, that of the 5.2.1 has them."""
    _, names, rest = ORACLE_TEXTS[2].read_text("utf-8").partition("The Speeds of the ")
    names, *speeds = rest.split("\n\n")[:5]
    monsters = map(_LOADER.get_monster, _LOADER.list_slugs("monsters"))
    ours = {
        m.name: f"{m.movement.walk} ft., {m.form_speeds}" for m in monsters if m and m.form_speeds
    }
    assert ours == dict(zip(re.findall(r"Were\w+", names), speeds, strict=True))


def test_every_stat_block_has_the_numbers_that_the_srd_prints() -> None:
    checked = 0
    different: dict[str, set[str]] = {}
    for block in _BLOCK.finditer(ORACLE_TEXTS[1].read_text("utf-8")):
        slug = _slug(block["name"])
        ours = _ours(slug)
        if ours is None:
            continue
        checked += 1
        printed = _printed(block["head"])
        if rows := {
            f"{field}: {ours[field]!r}, printed {printed[field]!r}"
            for field in printed
            if ours[field] != printed[field] and (ours[field] or printed[field])
        }:
            different[slug] = rows
    assert different == _OTHERWISE
    assert checked > 320
