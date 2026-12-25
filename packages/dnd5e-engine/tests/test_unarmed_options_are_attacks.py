"""Grapple and Shove are Unarmed Strikes: each takes one attack of the Attack action."""

from __future__ import annotations

import pytest

from dnd5e_engine import IntentRejectedError
from dnd5e_engine.events import AttackRolled, TurnEnded
from tests.c21_support import act, combatant, events, pc, start

HERO, FOE = "char:hero", "mon:foe"


@pytest.mark.parametrize("option", ["grapple", "shove"])
@pytest.mark.parametrize("first", [True, False])
def test_an_option_leaves_the_other_attack(option: str, first: bool) -> None:
    """SRD 5.2 Extra Attack: "You can attack twice instead of once whenever you take the
    Attack action"."""
    handle, live = start([pc(class_slug="fighter", character_level=5)], seed=1)
    strike = {"intent_type": "attack", "weapon_id": "longsword", "target_id": FOE}
    turn = [{"intent_type": option, "target_id": FOE}, strike]
    for intent in turn if first else reversed(turn):
        assert events(live, TurnEnded) == []
        act(handle, HERO, **intent)
    assert len(events(live, AttackRolled)) == 1
    assert combatant(live, HERO).attacks_remaining == 0
    for spent in ("grapple", "shove"):
        with pytest.raises(IntentRejectedError, match="no attack remaining"):
            act(handle, HERO, intent_type=spent, target_id=FOE)


@pytest.mark.parametrize("option", ["grapple", "shove"])
def test_the_only_attack_ends_the_turn(option: str) -> None:
    handle, live = start([pc()], seed=1)
    act(handle, HERO, intent_type=option, target_id=FOE)
    assert len(events(live, TurnEnded)) == 1


def test_a_monk_strikes_after_a_shove() -> None:
    """SRD 5.2 Martial Arts: "You can make an Unarmed Strike as a Bonus Action"."""
    handle, live = start([pc(class_slug="monk", character_level=1)], seed=1)
    act(handle, HERO, intent_type="shove", target_id=FOE)
    act(
        handle,
        HERO,
        intent_type="attack",
        weapon_id="unarmed-strike",
        target_id=FOE,
        use_bonus_action=True,
    )
    assert len(events(live, AttackRolled)) == 1
