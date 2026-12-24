"""The dataset has only text of the SRD, because only that is under CC-BY-4.0."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

import dnd5e_srd_data
from dnd5e_srd_data import BundledAssetLoader
from tools.translators.srd_text import srd_document
from tools.translators.srd_words import ORACLE_TEXTS, not_in_the_srd, plain

_CANONICAL = Path(dnd5e_srd_data.__file__).parent / "canonical"
_ENTRIES = {
    f"{path.parent.name}/{path.stem}": json.loads(path.read_text("utf-8"))
    for path in sorted(_CANONICAL.glob("*/*.json"))
    if path.parent.name != "rules"  # Which tests/test_canonical_rules.py is about.
}
_LOADER = BundledAssetLoader()

#: Every field that a sentence can stand in.
_PROSE = {
    "alignment",
    "attunement_constraint",
    "chat_flavor",
    "condition",
    "condition_text",
    "description",
    "form_speeds",
    "hint",
    "languages",
    "qualifier",
    "requirement",
    "special",
    "text",
    "then_text",
}

#: What an entry of its own has in it where the SRD has one entry for several, with a table.
_FROM_A_TABLE = re.compile(
    r"\b(?:to|than) \d+(?=\.)|\b\d+d4 \+ \d+|\ban? (?:Air|Earth|Fire|Water) Elemental\b"
    r"|\b(?:Necrotic|Psychic|Radiant)(?= damage\.)|\b2d(?:6|12) \+ 3\b|^Potion, \w+$",
    re.MULTILINE,
)
#: A trait stands for that of many monsters, each of which the SRD names in its own.
_THE_MONSTER = re.compile(r"\b(?:the |this |whole )?monster(?:'s)?\b", re.IGNORECASE)

_ITS_NAME = re.compile(r"\[\[lookup @name[^\]]*\]\]\{monster\}")
#: Monsters whose text calls them by another name than a part of their own.
_CALLED = {
    "animated-rug-of-smothering": "rug",
    "archmage": "mage",  # In its Misty Step alone.
    "giant-hyena": "hyena",
    "will-o-wisp": "wisp",
}

#: Words of the labels that upstream's app gives effects and activities, and no SRD text has.
_LABELS = frozenset(
    [
        "abjured",
        "addled",
        "arguing",
        "banished",
        "befuddled",
        "bestial",
        "blanked",
        "breather",
        "calmed",
        "cannot",
        "capsize",
        "captured",
        "chilled",
        "comprehension",
        "confused",
        "courageous",
        "crit",
        "dazed",
        "decr",
        "dimensionally",
        "disengaged",
        "dispelling",
        "distracted",
        "dominated",
        "enchant",
        "ensnared",
        "entangled",
        "exercised",
        "expanded",
        "flyer",
        "gauntlet",
        "glib",
        "hamstrung",
        "hasted",
        "hexed",
        "hills",
        "hopeful",
        "hypnotized",
        "illuminated",
        "instill",
        "intelligent",
        "intercept",
        "intimidated",
        "invest",
        "levitating",
        "lingering",
        "lvl",
        "manacled",
        "manifested",
        "masteries",
        "minded",
        "mocked",
        "modification",
        "nd",
        "obedient",
        "oiled",
        "rd",
        "reflexive",
        "reform",
        "regenerating",
        "reheat",
        "relentlessly",
        "resistant",
        "retaliate",
        "seared",
        "segmented",
        "sequestered",
        "shocked",
        "silenced",
        "snare",
        "st",
        "staggered",
        "staked",
        "stength",
        "storms",
        "sundered",
        "sustained",
        "sway",
        "swimmer",
        "tactial",
        "taxed",
        "temp",
        "toppled",
        "traversal",
        "tripped",
        "unburdened",
        "unrestricted",
        "upgraded",
        "veiled",
        "vs",
        "withered",
    ]
)


def _strings(node: Any, key: str = "") -> Iterator[tuple[str, str]]:
    if isinstance(node, dict):
        for name, value in node.items():
            yield from _strings(value, name)
    elif isinstance(node, list):
        for value in node:
            yield from _strings(value, key)
    elif isinstance(node, str):
        yield key, node


def _strange(entry: str, text: str) -> list[str]:
    """What the SRD lacks, with the name for the monster that the SRD's text has."""
    category, slug = entry.split("/")
    if category == "traits":
        text = _THE_MONSTER.sub("\n", text)
    full = _ENTRIES.get(entry, {}).get("name", "").lower()
    words = full.split()
    names = {full, *words, " ".join(words[-2:]), _CALLED.get(slug, full)}
    if category != "monsters" or not _ITS_NAME.search(text):
        names = {""}
    return min(
        (
            not_in_the_srd(_FROM_A_TABLE.sub("\n", plain(_ITS_NAME.sub(name, text))))
            for name in sorted(names)
        ),
        key=len,
    )


def test_no_entry_has_text_that_the_srd_has_not() -> None:
    strange = [
        (entry, field, run)
        for entry, document in _ENTRIES.items()
        for field, text in _strings(document)
        if field in _PROSE and text
        for run in _strange(entry, text)
    ]
    assert strange == []


def test_no_effect_writes_words_that_the_srd_has_not_on_a_character_sheet() -> None:
    strange = [
        (entry, change["key"], run)
        for entry, document in _ENTRIES.items()
        for effect in document.get("passive_effects") or []
        for change in effect["changes"]
        if not change["key"].endswith("name")
        and re.search(r"[A-Za-z]{2} [A-Za-z]{2}", change["value"])
        for run in _strange(entry, change["value"])
    ]
    assert strange == []


def test_a_name_has_only_words_of_the_srd_or_of_a_known_label() -> None:
    srd = set(re.findall(r"[a-z]+", " ".join(p.read_text("utf-8") for p in ORACLE_TEXTS).lower()))
    strange = {
        (entry, text)
        for entry, document in _ENTRIES.items()
        for field, text in _strings(document)
        if field in {"name", "title"}
        and not set(re.findall(r"[a-z]+", text.lower())) <= srd | _LABELS
    }
    assert strange == set()


def test_no_choice_points_to_what_the_srd_left_out() -> None:
    pointers = "\n".join(text for _, text in _strings(_ENTRIES) if text.startswith("Compendium."))
    assert "phbfstArchery000" in pointers
    assert not re.search(
        r"Slaad|phbfst(?!Archery|Defense|GreatWeapo|TwoWeapon|BlessedWar|DruidicWar)", pointers
    )


def test_the_items_that_only_the_srd_5_2_1_has_are_these() -> None:
    """They are under CC-BY-4.0 like the rest, but not in the SRD 5.2."""
    _, _, section = ORACLE_TEXTS[2].read_text("utf-8").partition("only the SRD 5.2.1 has")
    slugs = {
        re.sub(r"\W+", "-", name.lower()) for name in re.findall(r"^#### (.+)$", section, re.M)
    }
    assert len(slugs) == 15
    ours = {
        entry
        for entry, document in _ENTRIES.items()
        if document["provenance"]["srd_version"] == ["5.2.1"]
    }
    assert ours == {f"items/{slug}" for slug in slugs}


def test_ice_knife_is_in_although_upstream_did_not_tag_it() -> None:
    spell = _LOADER.get_spell("ice-knife")
    assert spell is not None
    assert (spell.level, spell.classes) == (1, ["druid", "sorcerer", "wizard"])
    assert spell.provenance.license_tag == "CC-BY-4.0"


@pytest.mark.parametrize(
    ("slug", "kind", "cr"),
    [
        ("giant-centipede", "beast", 0.25),
        ("giant-wasp", "beast", 0.5),
        ("werewolf", "monstrosity", 3),
    ],
)
def test_a_monster_is_in_although_upstream_tags_or_types_it_wrongly(
    slug: str, kind: str, cr: float
) -> None:
    monster = _LOADER.get_monster(slug)
    assert monster is not None
    assert (monster.creature_type, monster.cr) == (kind, cr)
    assert monster.provenance.license_tag == "CC-BY-4.0"


def test_a_monk_of_level_10_gets_self_restoration() -> None:
    """Upstream grants it and has no document of it, so its text is from a transcription."""
    monk, feature = _LOADER.get_class("monk"), _LOADER.get_feature("self-restoration")
    assert monk is not None and feature is not None
    assert [g.level for g in monk.granted_features if g.slug == feature.slug] == [10]
    assert (feature.source_slug, feature.provenance.source) == ("monk", "srd")
    for words in ("Charmed, Frightened, or Poisoned", "doesn't give you levels of Exhaustion"):
        assert words in feature.description


def test_arcane_vigor_is_out_although_upstream_tagged_it() -> None:
    assert _LOADER.get_spell("arcane-vigor") is None
    assert "arcanevigor" not in re.sub(r"[^a-z]", "", json.dumps(_ENTRIES).lower())


def test_a_correction_that_no_longer_fits_stops_the_regen() -> None:
    ghost = Path("/packs/_source/actors24/undead/ghost.yml")
    with pytest.raises(RuntimeError, match=r"upstream changed actors24/undead/ghost"):
        srd_document(ghost, {"name": "Ghost", "description": "Something else."})


@pytest.mark.parametrize(
    ("upstream", "srd"),
    [
        ("<p>Ask the DM.</p>", "<p>Ask the GM.</p>"),
        ('<p>A</p><section class="secret"><p>Foundry Note</p><p>x</p></section>', "<p>A</p>"),
        ('<section class="secret"><p>A curse.</p></section>', None),
        ("It has 2 (currently [[lookup @a.b]]) charges.", "It has 2 charges."),
    ],
)
def test_what_upstream_says_everywhere_is_put_in_the_srds_words(
    upstream: str, srd: str | None
) -> None:
    document = srd_document(Path("/packs/_source/items24/a.yml"), {"text": upstream})
    assert document == {"text": upstream if srd is None else srd}
