"""Sneak Attack in played fights. SRD 5.2: "Once per turn, you can deal an extra 1d6 damage
to one creature you hit with an attack roll if you have Advantage on the roll and the attack
uses a Finesse or a Ranged weapon." And: "You don't need Advantage on the attack roll if at
least one of your allies is within 5 feet of the target, the ally doesn't have the
Incapacitated condition, and you don't have Disadvantage on the attack roll."
"""

from __future__ import annotations

from typing import Any

from dnd5e_engine import CombatHandle
from dnd5e_engine.events import AttackRolled, DamageApplied
from dnd5e_engine.orchestrator import _LiveCombat
from dnd5e_engine.spatial import cell_id
from dnd5e_engine.specs import PartyMemberSpec
from tests.c20_support import act, events, pc, start

ROGUE, FOE = "char:hero", "mon:foe"


def _rogue(**fields: Any) -> PartyMemberSpec:
    base: dict[str, Any] = {
        "class_slug": "rogue",
        "character_level": 5,
        "strength": 16,
        "dexterity": 18,
        "equipment": ("dagger", "shortbow"),
    }
    return pc(ROGUE, **(base | fields))


def _strike(handle: CombatHandle, weapon: str = "dagger", target: str = FOE, **rest: Any) -> None:
    act(handle, ROGUE, intent_type="attack", weapon_id=weapon, target_id=target, **rest)


def _swings(live: _LiveCombat) -> list[tuple[str, str, bool]]:
    """Each of the rogue's attacks that hit: its target, the mode of its roll, and whether
    Sneak Attack is in its damage."""
    swings: list[tuple[str, str, bool]] = []
    for event in live.event_log:
        if isinstance(event, AttackRolled) and event.attacker_id == ROGUE:
            assert event.is_hit
            swings.append((event.target_id, event.advantage, False))
        elif isinstance(event, DamageApplied) and event.sneak_attack:
            swings[-1] = (*swings[-1][:2], True)
    return swings


# ── once per turn ────────────────────────────────────────────────────────────


def test_with_vex_it_is_once_per_turn_and_again_on_another_creatures_turn() -> None:
    fencer = _rogue(
        character_level=10,
        classes={"rogue": 5, "fighter": 5},
        equipment=("shortsword", "shortsword"),
    )
    handle, live = start([fencer], seed=2)
    _strike(handle, "shortsword")
    # Vex: "Advantage on your next attack roll against that creature".
    _strike(handle, "shortsword")
    assert _swings(live) == [(FOE, "normal", False), (FOE, "advantage", True)]
    _strike(handle, "shortsword", use_bonus_action=True)
    assert _swings(live)[2:] == [(FOE, "advantage", False)]

    # The foe's own turn is another turn, so an opportunity attack deals it again.
    act(handle, ROGUE, intent_type="pass")
    act(handle, FOE, intent_type="move", target_zone_id=cell_id(3, 0))
    assert _swings(live)[3:] == [(FOE, "advantage", True)]
    assert events(live, AttackRolled)[-1].is_opportunity_attack
