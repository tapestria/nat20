"""SRD 5.2 Prone: "you can spend an amount of movement equal to half your Speed
(round down) to right yourself and thereby end the condition. If your Speed is
0, you can't right yourself." A creature the engine plays does so."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from dnd5e_srd_data.loader import BundledAssetLoader

from dnd5e_engine import CombatHandle
from dnd5e_engine.events import (
    AttackRolled,
    ConditionApplied,
    ConditionRemoved,
    DashTaken,
    IntentSubmitted,
)
from dnd5e_engine.lib_loader import set_lib_loader_for_tests
from dnd5e_engine.orchestrator import _emit, _LiveCombat
from dnd5e_engine.spatial import cell_id
from tests.c20_support import act, combatant, foe, monster_turn, pc, start

FOE = "mon:foe"


@pytest.fixture(autouse=True)
def _bundled_loader() -> Iterator[None]:
    set_lib_loader_for_tests(BundledAssetLoader())
    yield
    set_lib_loader_for_tests(None)


def _boar_turn(*conditions: str, col: int = 1) -> tuple[CombatHandle, _LiveCombat, list[object]]:
    """A Boar (Speed 40 feet, no ranged attack) with ``conditions`` takes its turn."""
    boar = foe(name="Boar", monster_template_slug="boar", zone_id=cell_id(col, 0))
    handle, live = start([pc(hp_current=200, hp_max=200)], seed=1, encounter=[boar])
    act(handle, "char:hero", intent_type="pass")
    for condition in conditions:
        _emit(live, ConditionApplied(target_id=FOE, condition=condition))
    first = len(live.event_log)
    monster_turn(handle)
    return handle, live, live.event_log[first:]


def test_a_prone_monster_stands_and_attacks_without_disadvantage() -> None:
    _, _, new = _boar_turn("prone")
    stood = next(i for i, e in enumerate(new) if isinstance(e, ConditionRemoved))
    submitted = next(i for i, e in enumerate(new) if isinstance(e, IntentSubmitted))
    [attack] = [e for e in new if isinstance(e, AttackRolled)]
    assert stood < submitted
    assert attack.advantage == "normal"


@pytest.mark.parametrize(("conditions", "dashes"), [((), False), (("prone",), True)])
def test_standing_costs_half_its_speed(conditions: tuple[str, ...], dashes: bool) -> None:
    """The target is 25 feet of walking away: within the Boar's 40 feet, but not
    the 20 that standing up leaves, so it Dashes."""
    _, _, new = _boar_turn(*conditions, col=6)
    assert any(isinstance(e, DashTaken) for e in new) is dashes
    assert any(isinstance(e, AttackRolled) for e in new) is not dashes


@pytest.mark.parametrize("held_by", ["restrained", "stunned"])
def test_a_monster_that_cannot_stand_stays_down(held_by: str) -> None:
    """Restrained is Speed 0; Stunned is Incapacitated."""
    _, live, new = _boar_turn("prone", held_by)
    assert "prone" in [c.condition for c in combatant(live, FOE).conditions]
    assert not [e for e in new if isinstance(e, ConditionRemoved)]
