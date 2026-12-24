"""Which classes have each spell: the SRD 5.2's class spell lists on ``Spell.classes``."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from dnd5e_srd_data import BundledAssetLoader

_ORACLE: dict[str, list[str]] = json.loads(
    (Path(__file__).parent / "oracle" / "srd_spell_list_oracle.json").read_text("utf-8")
)
_LOADER = BundledAssetLoader()
_CLASSES = {
    slug: spell.classes
    for slug in _LOADER.list_slugs("spells")
    if (spell := _LOADER.get_spell(slug)) is not None
}


def test_the_lists_are_those_of_a_second_transcription_of_the_srd() -> None:
    assert _CLASSES == _ORACLE


def test_every_spell_is_on_the_list_of_a_class_that_casts() -> None:
    assert all(_CLASSES.values())
    counts = Counter(name for classes in _CLASSES.values() for name in classes)
    assert counts == {
        "bard": 130,
        "cleric": 109,
        "druid": 124,
        "paladin": 38,
        "ranger": 48,
        "sorcerer": 140,
        "warlock": 72,
        "wizard": 218,
    }
    assert set(counts) <= set(_LOADER.list_slugs("classes"))
