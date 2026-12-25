"""Seating monsters: a bundled stat block as a combat-ready ``EncounterMemberSpec``."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from dnd5e_engine import EncounterMemberSpec

if TYPE_CHECKING:
    from dnd5e_engine.specs import Side
    from dnd5e_srd_data.schema.monster import Monster

_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]+")
_WHITESPACE_RE = re.compile(r"\s+")
_MAX_NAME_LEN = 80


def sanitize_name(name: str, max_len: int = _MAX_NAME_LEN) -> str:
    """Neutralize prompt-injection vectors in combatant names.

    Homebrew monster/forge names flow verbatim into ``narrate()`` and end up
    in narration text handed to the host's LLM; a name carrying newlines,
    control characters, or an unbounded length is a prompt-injection /
    resource-exhaustion vector. Strip control characters, collapse all
    whitespace (including newlines) to single spaces, and cap length.
    """
    stripped = _CONTROL_CHARS_RE.sub(" ", name)
    collapsed = _WHITESPACE_RE.sub(" ", stripped).strip()
    return collapsed[:max_len]


def monster_member(
    monster: Monster,
    *,
    number: int,
    zone_id: str,
    side: Side = "encounter",
    is_surprised: bool = False,
) -> EncounterMemberSpec:
    """The ``number``-th monster of a fight, at full Hit Points, with its own
    speed and an Initiative the engine rolls. The grid has no altitude, so a
    creature that flies faster than it walks moves at its Fly Speed."""
    return EncounterMemberSpec(
        entity_id=f"mon:{monster.slug}-{number}",
        entity_type="Monster",
        name=sanitize_name(f"{monster.name} {number}"),
        side=side,
        initiative=None,
        is_surprised=is_surprised,
        hp_current=monster.hp,
        hp_max=monster.hp,
        ac=monster.ac or 10,
        dexterity=monster.ability_scores.dex,
        zone_id=zone_id,
        monster_template_slug=monster.slug,
        creature_type=str(monster.creature_type),
        damage_resistances=list(monster.damage_resistances),
        # An SRD 5.2 stat block's Resistance holds against magic weapons and spells too.
        physical_resistances_nonmagical_only=False,
        damage_immunities=list(monster.damage_immunities),
        damage_vulnerabilities=list(monster.damage_vulnerabilities),
        condition_immunities=list(monster.condition_immunities),
        base_speed=max(monster.movement.walk or 0, monster.movement.fly or 0),
    )


__all__ = ["monster_member", "sanitize_name"]
