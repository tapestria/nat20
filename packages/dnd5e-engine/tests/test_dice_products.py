"""A product in a dice expression, and the two SRD items that carry one.

Dice on both sides: the left side counts separate rolls of the right side.
SRD 5.2 Poisoned Darts: "struck by 1d3 darts, taking 3 (1d6) Poison damage per
dart", 7 (2d6) per dart at levels 5-10, shipped as ``(1d3) * 2d6``. Any other
product multiplies the two totals: the Wand of Wonder's Stream of Gems ships
``1d4 * 10``.
"""

from __future__ import annotations

import random

import pytest
from dnd5e_srd_data.schema.common import DamagePart

from dnd5e_engine.activities.dice import roll_damage_part, roll_expr
from dnd5e_engine.events import DamageApplied, SaveRolled
from tests.c20_support import act, events, pc, start

_HERO = "char:hero"
_FOE = "mon:foe"
_DARTS = "poisoned-darts"
_DARTS_5_TO_10 = "MSTCr3QSYGyolvAe"
_WAND = "wand-of-wonder"
_STREAM_OF_GEMS = "R4TuLg6r7fTmIMF9"


def _dice(rng: random.Random, number: int, size: int) -> int:
    return sum(rng.randint(1, size) for _ in range(number))


# ── the evaluator ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("seed", range(20))
def test_dice_times_dice_rolls_the_right_side_once_per_count(seed: int) -> None:
    """The count draws first, then each 2d6 in turn, and nothing else."""
    rng, by_hand = random.Random(seed), random.Random(seed)
    total = roll_expr("(1d3) * 2d6", rng)
    assert total == sum(_dice(by_hand, 2, 6) for _ in range(_dice(by_hand, 1, 3)))
    assert rng.getstate() == by_hand.getstate()


@pytest.mark.parametrize("expr", ["1d4 * 10", "10 * 1d4", "(1d4) * (12 - 2)"])
def test_dice_times_a_number_multiplies_one_roll(expr: str) -> None:
    rng, by_hand = random.Random(3), random.Random(3)
    assert roll_expr(expr, rng) == _dice(by_hand, 1, 4) * 10
    assert rng.getstate() == by_hand.getstate()


@pytest.mark.parametrize(
    ("expr", "total"), [("5 * 3", 15), ("2 + 3 * 4", 14), ("(2 + 3) * 4 - 1", 19), ("2 * -3", -6)]
)
def test_a_product_of_numbers_binds_tighter_than_a_sum(expr: str, total: int) -> None:
    assert roll_expr(expr, random.Random(0)) == total


def test_a_count_below_one_rolls_nothing() -> None:
    rng, by_hand = random.Random(0), random.Random(0)
    assert roll_expr("(1d3 - 3) * 2d6", rng) == 0
    by_hand.randint(1, 3)
    assert rng.getstate() == by_hand.getstate()


@pytest.mark.parametrize("seed", range(10))
def test_a_critical_hit_doubles_the_damage_dice_not_the_count(seed: int) -> None:
    by_hand = random.Random(seed)
    expected = sum(_dice(by_hand, 4, 6) for _ in range(_dice(by_hand, 1, 3)))
    assert roll_expr("(1d3) * 2d6", random.Random(seed), crit=True) == expected


def test_a_critical_hit_doubles_the_dice_of_a_plain_multiplication() -> None:
    assert roll_expr("1d4 * 10", random.Random(5), crit=True) == _dice(random.Random(5), 2, 4) * 10


@pytest.mark.parametrize("seed", range(10))
def test_a_die_floor_raises_the_damage_dice_not_the_count(seed: int) -> None:
    by_hand = random.Random(seed)
    count = by_hand.randint(1, 3)
    expected = sum(max(by_hand.randint(1, 6), 3) for _ in range(2 * count))
    part = DamagePart(dice="(1d3) * 2d6", damage_type="poison")
    assert roll_damage_part(part, random.Random(seed), die_floor=3) == expected


@pytest.mark.parametrize("op", ["/", "//", "%", ">"])
def test_any_other_operator_still_raises(op: str) -> None:
    with pytest.raises(ValueError, match="Unsupported binary op"):
        roll_expr(f"1d6 {op} 2", random.Random(0))


# ── the items ────────────────────────────────────────────────────────────────


def _use(seed: int, item_id: str, activity_id: str):
    handle, live = start([pc(attuned_items=(item_id,))], seed=seed)
    act(
        handle,
        _HERO,
        intent_type="use_item",
        item_id=item_id,
        activity_id=activity_id,
        target_id=_FOE,
    )
    return live


def test_poisoned_darts_deal_2d6_for_each_of_1d3_darts() -> None:
    """2 (one dart, two 1s) to 36 (three darts, all 6s) on a failed save. A
    total above one dart's 12 that is no multiple of 2 or 3 can only come from
    darts rolled apart."""
    full: list[int] = []
    for seed in range(150):
        live = _use(seed, _DARTS, _DARTS_5_TO_10)
        (save,) = events(live, SaveRolled)
        assert save.dc == 13
        (hit,) = events(live, DamageApplied)
        assert (hit.target_id, hit.damage_type) == (_FOE, "poison")
        if not save.succeeded:
            full.append(hit.amount)
    assert all(2 <= amount <= 36 for amount in full)
    assert min(full) < 7
    assert max(full) > 24  # more than two darts' maximum
    assert any(amount > 12 and amount % 2 and amount % 3 for amount in full)


def test_stream_of_gems_deals_ten_times_1d4_for_one_charge() -> None:
    amounts = set()
    for seed in range(40):
        live = _use(seed, _WAND, _STREAM_OF_GEMS)
        (hit,) = events(live, DamageApplied)
        assert (hit.target_id, hit.damage_type) == (_FOE, "bludgeoning")
        assert live.custom_counters_by_entity[_HERO][f"item_use:{_WAND}"] == {"spent": 1}
        amounts.add(hit.amount)
    assert amounts == {10, 20, 30, 40}


@pytest.mark.parametrize(
    ("item_id", "activity_id"), [(_DARTS, _DARTS_5_TO_10), (_WAND, _STREAM_OF_GEMS)]
)
def test_the_same_seed_gives_the_same_events(item_id: str, activity_id: str) -> None:
    first, second = (_use(11, item_id, activity_id).event_log for _ in range(2))
    assert [e.model_dump(exclude={"timestamp"}) for e in first] == [
        e.model_dump(exclude={"timestamp"}) for e in second
    ]
