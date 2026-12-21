"""The Homunculus's Bite resolves: its damage is a flat formula with no die."""

from __future__ import annotations

import random

import pytest

from dnd5e_engine import get_live
from dnd5e_engine.events import AttackRolled, DamageApplied
from dnd5e_engine.spatial import cell_id
from dnd5e_engine.testing import rng_factory
from tests.c21_support import act, events, foe, monster_turn, pc, start

FOE = "mon:foe"


class _D20Shows15(random.Random):
    def randint(self, a: int, b: int) -> int:
        return 15 if (a, b) == (1, 20) else super().randint(a, b)


class _D20Shows20(random.Random):
    def randint(self, a: int, b: int) -> int:
        return 20 if (a, b) == (1, 20) else super().randint(a, b)


def _homunculus() -> object:
    return foe(monster_template_slug="homunculus", hp_current=4, hp_max=4, ac=13)


@pytest.mark.parametrize(("dice", "is_crit"), [(_D20Shows15, False), (_D20Shows20, True)])
def test_a_bite_that_hits_deals_1_piercing(dice: type[random.Random], is_crit: bool) -> None:
    """A Critical Hit has no die to double. The hit used to raise
    ``ValueError: Unparseable dice expression: ''`` out of the monster's turn."""
    with rng_factory(dice):
        handle, live = start([pc()], seed=1, encounter=[_homunculus()])
    act(handle, "char:hero", intent_type="pass")
    monster_turn(handle)
    assert [e.is_crit for e in events(live, AttackRolled)] == [is_crit]
    assert [(e.amount, e.damage_type) for e in events(live, DamageApplied)] == [(1, "piercing")]


def test_its_opportunity_attack_resolves_too() -> None:
    """Leaving its reach used to raise mid-move, partway down the path."""
    with rng_factory(_D20Shows15):
        handle, live = start([pc()], seed=1, encounter=[_homunculus()])
    act(handle, "char:hero", intent_type="move", target_zone_id=cell_id(0, 4))
    assert [(e.attacker_id, e.is_opportunity_attack) for e in events(live, AttackRolled)] == [
        (FOE, True)
    ]
    assert [e.amount for e in events(live, DamageApplied)] == [1]
    assert get_live(handle).actor_zone["char:hero"] == cell_id(0, 4)
