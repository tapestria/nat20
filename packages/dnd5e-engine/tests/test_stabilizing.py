"""Making a dying character Stable: the cantrip, the kit and the Help action."""

from __future__ import annotations

from typing import Any

import pytest

from dnd5e_engine import CombatHandle, IntentRejectedError
from dnd5e_engine.death_saves import DeathSaveState
from dnd5e_engine.events import CastFailed, CheckRolled, DeathSaveRolled, Stabilized
from dnd5e_engine.orchestrator import _LiveCombat
from dnd5e_engine.spatial import cell_id
from dnd5e_engine.specs import GridScene
from tests.c21_support import act, combatant, events, foe, monster_turn, pc, start

HERO, FRIEND, FOE = "char:hero", "char:friend", "mon:foe"


def _start(*, seed: int = 1, cell: int = 1, **hero: Any) -> tuple[CombatHandle, _LiveCombat]:
    """The hero acts first; their friend, ``cell`` cells away, is dying."""
    party = [
        pc(spells_known=["spare-the-dying"], equipment=["healers-kit"], **hero),
        pc(FRIEND, initiative=10, hp_current=0, zone_id=cell_id(cell, 0)),
    ]
    return start(
        party,
        seed=seed,
        encounter=[foe(zone_id=cell_id(0, 1))],
        grid_scene=GridScene(width=40, height=10),
    )


def _saves(live: _LiveCombat) -> DeathSaveState:
    return DeathSaveState.from_dict(combatant(live, FRIEND).death_saves)


@pytest.mark.parametrize(
    "intent",
    [
        {"intent_type": "cast_spell", "spell_id": "spare-the-dying"},
        {"intent_type": "use_item", "item_id": "healers-kit"},
    ],
)
def test_who_is_made_stable_makes_no_more_death_saves(intent: dict[str, Any]) -> None:
    """SRD 5.2 Spare the Dying: "The creature becomes Stable"; Healer's Kit: "stabilize
    ... without needing to make a Wisdom (Medicine) check"."""
    handle, live = _start()
    act(handle, HERO, target_id=FRIEND, **intent)
    assert [e.target_id for e in events(live, Stabilized)] == [FRIEND]
    assert _saves(live) == DeathSaveState(0, 0, is_stable=True)
    assert events(live, CheckRolled) == []
    act(handle, FRIEND, intent_type="pass")
    monster_turn(handle)
    assert events(live, DeathSaveRolled) == []


@pytest.mark.parametrize("target", [HERO, FOE, None])
@pytest.mark.parametrize(
    "intent",
    [
        {"intent_type": "cast_spell", "spell_id": "spare-the-dying"},
        {"intent_type": "use_item", "item_id": "healers-kit"},
    ],
)
def test_only_the_dying_are_stabilized(intent: dict[str, Any], target: str | None) -> None:
    handle, live = _start()
    act(handle, HERO, target_id=target, **intent)
    assert [e.reason for e in events(live, CastFailed)] == ["target_invalid"]
    assert combatant(live, HERO).action_available
    assert live.custom_counters_by_entity.get(HERO, {}) == {}


@pytest.mark.parametrize(("level", "cells"), [(1, 3), (5, 6), (11, 12), (17, 24)])
def test_the_cantrip_reaches_farther_with_the_level(level: int, cells: int) -> None:
    """SRD 5.2: "The range doubles when you reach levels 5 (30 feet), 11 (60 feet), and
    17 (120 feet)"."""
    for cell, failed in ((cells, []), (cells + 1, ["out_of_range"])):
        handle, live = _start(cell=cell, class_slug="cleric", character_level=level)
        act(handle, HERO, intent_type="cast_spell", spell_id="spare-the-dying", target_id=FRIEND)
        assert [e.reason for e in events(live, CastFailed)] == failed


def test_the_kit_needs_a_hand_on_the_dying() -> None:
    handle, live = _start(cell=2)
    act(handle, HERO, intent_type="use_item", item_id="healers-kit", target_id=FRIEND)
    assert [e.reason for e in events(live, CastFailed)] == ["out_of_range"]


def test_help_stabilizes_on_a_medicine_check() -> None:
    """SRD 5.2 Stabilizing a Character: "a successful DC 10 Wisdom (Medicine) check"."""
    seen = set()
    for seed in range(1, 12):
        handle, live = _start(seed=seed)
        act(handle, HERO, intent_type="help", target_id=FRIEND)
        [check] = events(live, CheckRolled)
        assert (check.ability, check.skill, check.dc) == ("wis", "medicine", 10)
        assert _saves(live).is_stable == check.succeeded == (check.roll_total >= 10)
        assert live.help_grants == {}
        seen.add(check.succeeded)
    assert seen == {True, False}


def test_help_for_the_dying_needs_somebody_near() -> None:
    handle, _ = _start(cell=2)
    with pytest.raises(IntentRejectedError):
        act(handle, HERO, intent_type="help", target_id=FRIEND)


def test_damage_to_the_stable_starts_the_dying_again() -> None:
    """SRD 5.2: the number of successes and failures "is reset to zero when you ...
    become Stable", so a blow afterwards is the first failure."""
    state = DeathSaveState(successes=3, failures=2, is_stable=True)
    assert state.apply_damage_while_unconscious(is_critical=False) == "ongoing"
    assert state == DeathSaveState(successes=0, failures=1, is_stable=False)
