"""What a damage or healing event says beside its amount: Sneak Attack among the
dice, and the Hit Points a creature really regained."""

from __future__ import annotations

from typing import Any

import pytest

from dnd5e_engine import CombatHandle
from dnd5e_engine.events import AttackRolled, DamageApplied, HealingApplied
from dnd5e_engine.orchestrator import _LiveCombat
from dnd5e_engine.spatial import cell_id
from tests.c20_support import act, events, foe, pc, start

HERO, ALLY, FOE = "char:hero", "char:ally", "mon:foe"


def _rogue_beside_an_ally(seed: int, **fields: Any) -> tuple[CombatHandle, _LiveCombat]:
    rogue = pc(
        HERO,
        initiative=20,
        class_slug="rogue",
        character_level=5,
        zone_id=cell_id(5, 5),
        **fields,
    )
    return start(
        [rogue, pc(ALLY, initiative=10, zone_id=cell_id(6, 6))],
        seed=seed,
        encounter=[foe(zone_id=cell_id(5, 6), hp_current=200, hp_max=200)],
    )


@pytest.mark.parametrize(("weapon", "sneaks"), [("shortsword", True), ("club", False)])
def test_a_hit_says_whether_sneak_attack_is_in_it(weapon: str, sneaks: bool) -> None:
    for seed in range(1, 40):
        handle, live = _rogue_beside_an_ally(seed)
        act(handle, HERO, intent_type="attack", weapon_id=weapon, target_id=FOE)
        rolls = events(live, AttackRolled)
        if rolls[0].attacker_id == HERO and rolls[0].is_hit:
            first = next(e for e in events(live, DamageApplied) if e.target_id == FOE)
            assert first.sneak_attack is sneaks
            return
    pytest.fail("no hit in 40 fights")


@pytest.mark.parametrize("missing", [0, 1, 50])
def test_healing_says_how_many_hit_points_came_back(missing: int) -> None:
    hero = pc(
        HERO,
        initiative=20,
        hp_current=60 - missing,
        hp_max=60,
        class_slug="fighter",
        character_level=5,
    )
    handle, live = start([hero], seed=3, encounter=[foe(zone_id=cell_id(9, 9))])
    act(handle, HERO, intent_type="use_feature", feature_id="second-wind")
    healing = events(live, HealingApplied)[0]
    assert healing.amount > 1
    assert healing.regained == min(missing, healing.amount)
