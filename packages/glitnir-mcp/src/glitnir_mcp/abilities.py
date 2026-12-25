"""Which abilities a class needs most, to suggest where scores go."""

from __future__ import annotations

import re
from collections.abc import Iterable

from dnd5e_engine.rules.character import ABILITY_NAME_BY_CODE

from glitnir_mcp import srd

# Where the abilities stand after the class's own: our order, not the SRD's.
_THEN = ("constitution", "dexterity", "wisdom", "strength", "intelligence", "charisma")


def primary_abilities(class_slug: str) -> list[str]:
    """The class's primary abilities, in the order its text names them."""
    said = re.search(r"Primary Ability\n(.+)", srd.text_of("classes", class_slug))
    if said is None:
        return []
    found = re.findall("|".join(ABILITY_NAME_BY_CODE.values()), said[1].lower())
    # "Strength or Dexterity": the first. "Dexterity and Wisdom": both.
    return found[:1] if " or " in said[1] else found


def priority(class_slug: str) -> list[str]:
    return list(dict.fromkeys([*primary_abilities(class_slug), *_THEN]))


def placed_for(class_slug: str, scores: Iterable[int]) -> dict[str, int]:
    """The scores on the abilities, the highest where the class needs them most."""
    placed = dict(zip(priority(class_slug), sorted(scores, reverse=True), strict=True))
    return {code: placed[name] for code, name in ABILITY_NAME_BY_CODE.items()}


__all__ = ["placed_for", "primary_abilities", "priority"]
