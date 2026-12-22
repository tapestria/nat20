"""``DamageApplied.roll``: the dice, flat bonus and total behind each damage event,
on every path that deals damage, and the evaluator that records them."""

from __future__ import annotations

import random
from collections.abc import Iterator
from typing import Any

import pytest
from dnd5e_srd_data.loader import BundledAssetLoader
from dnd5e_srd_data.schema.common import DamagePart

from dnd5e_engine.activities.dice import (
    RolledDice,
    roll_damage_part,
    roll_expr,
    rolled_damage_part,
    rolled_expr,
)
from dnd5e_engine.events import AttackRolled, DamageApplied, DamageRoll, DiceGroup, SaveRolled
from dnd5e_engine.lib_loader import set_lib_loader_for_tests
from dnd5e_engine.orchestrator import _LiveCombat
from tests.c20_support import act, events, foe, monster_turn, pc, start, wizard

HERO = "char:hero"
FOE = "mon:foe"
WIZ = "char:wiz"


@pytest.fixture(autouse=True)
def _bundled_loader() -> Iterator[None]:
    set_lib_loader_for_tests(BundledAssetLoader())
    yield
    set_lib_loader_for_tests(None)


def _adds_up(roll: DamageRoll) -> bool:
    """The sum a host prints, worked out from the documented fields alone."""
    return roll.total == roll.flat_bonus + sum(
        group.multiplier * sum(max(face, group.minimum) for face in group.faces)
        for group in roll.dice
        if group.role == "damage"
    )


def _rolls(live: _LiveCombat) -> list[DamageRoll]:
    """Every damage event's roll, each present and adding up."""
    rolls = [event.roll for event in events(live, DamageApplied)]
    assert rolls
    assert all(roll is not None and _adds_up(roll) for roll in rolls)
    return [roll for roll in rolls if roll is not None]


def _faces(rng: random.Random, number: int, size: int) -> tuple[int, ...]:
    return tuple(rng.randint(1, size) for _ in range(number))


def _after_d20(seed: int, d20s: int = 1) -> random.Random:
    rng = random.Random(seed)
    _faces(rng, d20s, 20)
    return rng


def _seed_where(wanted: Any) -> int:
    """The first seed whose opening d20 is as ``wanted`` asks."""
    return next(s for s in range(1, 500) if wanted(random.Random(s).randint(1, 20)))


HIT = _seed_where(lambda face: 5 <= face <= 19)
CRIT = _seed_where(lambda face: face == 20)
MISS = _seed_where(lambda face: face == 1)


# ── the evaluator ────────────────────────────────────────────────────────────


def test_an_expression_reports_its_groups_and_its_flat_rest() -> None:
    by_hand = random.Random(3)
    groups = (
        DiceGroup(die_size=6, faces=_faces(by_hand, 2, 6)),
        DiceGroup(die_size=4, faces=_faces(by_hand, 1, 4), multiplier=-1),
    )
    rolled = rolled_expr("2d6 + 5 - 1d4 - 2", random.Random(3))
    assert (rolled.dice, rolled.flat_bonus) == (groups, 3)


def test_a_counted_roll_reports_the_count_then_each_roll() -> None:
    """``(1d3) * 2d6`` rolls the 1d3, then 2d6 that many times: the count adds
    nothing, and each 2d6 is a group of its own."""
    counts = set()
    for seed in range(12):
        by_hand = random.Random(seed)
        [count] = _faces(by_hand, 1, 3)
        rolled = rolled_expr("(1d3) * 2d6", random.Random(seed))
        assert rolled.dice == (
            DiceGroup(die_size=3, faces=(count,), role="count"),
            *(DiceGroup(die_size=6, faces=_faces(by_hand, 2, 6)) for _ in range(count)),
        )
        counts.add(count)
    assert counts == {1, 2, 3}


@pytest.mark.parametrize("expr", ["1d4 * 10", "10 * 1d4"])
def test_dice_times_a_number_reports_the_multiplier(expr: str) -> None:
    [face] = _faces(random.Random(5), 1, 4)
    rolled = rolled_expr(expr, random.Random(5))
    assert rolled == RolledDice((DiceGroup(die_size=4, faces=(face,), multiplier=10),))
    assert rolled.total == face * 10


def test_a_die_floor_keeps_the_faces_drawn() -> None:
    """Great Weapon Fighting's 3 is ``minimum``; the faces stay as rolled."""
    part = DamagePart(dice="4d6", damage_type="slashing")
    faces = _faces(random.Random(22), 4, 6)
    assert min(faces) < 3
    rolled = rolled_damage_part(part, random.Random(22), die_floor=3)
    assert rolled.dice == (DiceGroup(die_size=6, faces=faces, minimum=3),)
    assert rolled.total == sum(max(face, 3) for face in faces)


@pytest.mark.parametrize("crit", [False, True])
@pytest.mark.parametrize(
    "expr",
    [
        "7",
        "2d6+3",
        "-(1d6 - 2) * 3",
        "(1d3 - 3) * 2d6",
        "((1d2) * 1d4 + 1) * -2",
        "(1d2) * (1d2) * 1d8",
    ],
)
def test_the_breakdown_draws_what_the_plain_roll_draws(expr: str, crit: bool) -> None:
    for seed in range(20):
        plain, detailed = random.Random(seed), random.Random(seed)
        rolled = rolled_expr(expr, detailed, crit=crit)
        assert roll_expr(expr, plain, crit=crit) == rolled.total
        assert plain.getstate() == detailed.getstate()
        assert _adds_up(rolled.as_damage_roll())
    part = DamagePart(dice=expr, damage_type="fire")
    assert (
        roll_damage_part(part, random.Random(1), crit=crit)
        == rolled_damage_part(part, random.Random(1), crit=crit).total
    )


# ── weapon attacks ───────────────────────────────────────────────────────────


def _swing(seed: int, weapon_id: str = "greatsword", **fields: Any) -> _LiveCombat:
    encounter = fields.pop("encounter", None)
    hero = pc(**({"strength": 16, "attack_bonus": 5} | fields))
    handle, live = start([hero], seed=seed, encounter=encounter)
    act(handle, HERO, intent_type="attack", weapon_id=weapon_id, target_id=FOE)
    return live


def test_a_weapon_hit_reports_its_dice_and_modifier() -> None:
    [roll] = _rolls(_swing(HIT))
    faces = _faces(_after_d20(HIT), 2, 6)
    assert roll == DamageRoll(
        dice=(DiceGroup(die_size=6, faces=faces),), flat_bonus=3, total=sum(faces) + 3
    )


def test_a_critical_hit_reports_all_four_dice() -> None:
    live = _swing(CRIT)
    [roll] = _rolls(live)
    assert events(live, AttackRolled)[0].is_crit
    assert roll.dice == (DiceGroup(die_size=6, faces=_faces(_after_d20(CRIT), 4, 6)),)
    assert roll.flat_bonus == 3


@pytest.mark.parametrize("seed", [HIT, CRIT])
def test_sneak_attack_dice_are_a_group_of_the_weapons_type(seed: int) -> None:
    """An ally beside the foe: the Rapier's d8, then a Rogue 3's 2d6 Sneak
    Attack, both Piercing, both doubled on a Critical Hit."""
    party = [
        pc(class_slug="rogue", character_level=3, dexterity=16, attack_bonus=5),
        pc("char:ally", initiative=5, zone_id="2,0"),
    ]
    handle, live = start(party, seed=seed)
    act(handle, HERO, intent_type="attack", weapon_id="rapier", target_id=FOE)
    [roll] = _rolls(live)
    by_hand, times = _after_d20(seed), 2 if seed == CRIT else 1
    assert roll.dice == (
        DiceGroup(die_size=8, faces=_faces(by_hand, times, 8)),
        DiceGroup(die_size=6, faces=_faces(by_hand, 2 * times, 6)),
    )
    assert roll.flat_bonus == 3


def test_savage_attacker_reports_both_rolls_in_draw_order() -> None:
    """The roll it does not keep is there as ``"dropped"`` and adds nothing. A tie
    keeps the first."""
    kept_first = set()
    for seed in range(1, 60):
        if not 5 <= random.Random(seed).randint(1, 20) <= 19:
            continue
        by_hand = _after_d20(seed)
        first, second = _faces(by_hand, 2, 6), _faces(by_hand, 2, 6)
        [roll] = _rolls(_swing(seed, feats=("savage-attacker",)))
        keeps_first = sum(first) >= sum(second)
        assert [(group.faces, group.role) for group in roll.dice] == [
            (first, "damage" if keeps_first else "dropped"),
            (second, "dropped" if keeps_first else "damage"),
        ]
        assert roll.total == max(sum(first), sum(second)) + 3
        kept_first.add(keeps_first)
    assert kept_first == {True, False}


def test_great_weapon_fighting_reports_the_minimum() -> None:
    [roll] = _rolls(_swing(HIT, fighting_style="great-weapon-fighting"))
    assert roll.dice == (DiceGroup(die_size=6, faces=_faces(_after_d20(HIT), 2, 6), minimum=3),)


def test_resistance_changes_the_amount_not_the_roll() -> None:
    plain = _swing(HIT)
    resisted = _swing(HIT, encounter=[foe(damage_resistances=["slashing"])])
    immune = _swing(HIT, encounter=[foe(damage_immunities=["slashing"])])
    [roll] = _rolls(plain)
    assert _rolls(resisted) == _rolls(immune) == [roll]
    assert [e.amount for e in events(plain, DamageApplied)] == [roll.total]
    assert [e.amount for e in events(resisted, DamageApplied)] == [roll.total // 2]
    assert [e.amount for e in events(immune, DamageApplied)] == [0]


def test_graze_reports_a_flat_bonus_and_no_dice() -> None:
    live = _swing(MISS)
    [graze] = events(live, DamageApplied)
    assert graze.source_id == "mastery:graze"
    assert graze.roll == DamageRoll(flat_bonus=3, total=3)


def test_each_damage_type_of_a_monsters_attack_has_its_own_dice() -> None:
    """The Imp's Sting: 1d6 Piercing, then 2d6 Poison."""
    imp = foe(monster_template_slug="imp", initiative=30)
    handle, live = start([pc(ac=1, hp_current=200, hp_max=200)], seed=HIT, encounter=[imp])
    monster_turn(handle)
    _rolls(live)
    by_type = {e.damage_type: e.roll for e in events(live, DamageApplied)}
    assert set(by_type) == {"piercing", "poison"}
    piercing, poison = by_type["piercing"], by_type["poison"]
    assert piercing is not None
    assert poison is not None
    assert [(g.die_size, len(g.faces)) for g in piercing.dice] == [(6, 1)]
    assert [(g.die_size, len(g.faces)) for g in poison.dice] == [(6, 2)]
    by_hand = _after_d20(HIT)
    assert piercing.dice[0].faces == _faces(by_hand, 1, 6)
    assert poison.dice[0].faces == _faces(by_hand, 2, 6)


# ── spells and items ─────────────────────────────────────────────────────────


def _cast(spell_id: str, seed: int, slot_level: int, **intent: Any) -> _LiveCombat:
    caster = wizard(
        initiative=30, spells_known=[spell_id], spell_slots={slot_level: 1}, zone_id="0,5"
    )
    foes = [foe(), foe(entity_id="mon:two", name="Two", zone_id="1,1")]
    handle, live = start([caster], seed=seed, encounter=foes)
    act(
        handle,
        WIZ,
        intent_type="cast_spell",
        spell_id=spell_id,
        slot_level=slot_level,
        **({"target_id": FOE} | intent),
    )
    return live


def test_a_save_spell_repeats_its_one_roll_and_halves_only_the_amount() -> None:
    """Fireball's 8d6 is rolled once for everyone in it; a successful save halves
    what is dealt, not what is reported as rolled."""
    outcomes = set()
    for seed in range(1, 30):
        live = _cast("fireball", seed, 3)
        rolls = _rolls(live)
        assert len(rolls) == 2
        assert rolls[0] == rolls[1]
        assert [(g.die_size, len(g.faces)) for g in rolls[0].dice] == [(6, 8)]
        saved = {e.target_id: e.succeeded for e in events(live, SaveRolled)}
        for hit in events(live, DamageApplied):
            total = rolls[0].total
            assert hit.amount == (total // 2 if saved[hit.target_id] else total)
        outcomes |= set(saved.values())
    assert outcomes == {True, False}


def test_an_upcast_spells_extra_dice_are_in_the_roll() -> None:
    [first, _] = _rolls(_cast("fireball", 1, 5))
    assert [(g.die_size, len(g.faces)) for g in first.dice] == [(6, 10)]


def test_every_dart_of_a_volley_repeats_the_shared_roll() -> None:
    """Magic Missile's darts share one 1d4 + 1."""
    live = _cast("magic-missile", 1, 1, target_id=None, target_ids=[FOE, FOE, "mon:two"])
    [face] = _faces(random.Random(1), 1, 4)
    shared = DamageRoll(dice=(DiceGroup(die_size=4, faces=(face,)),), flat_bonus=1, total=face + 1)
    assert _rolls(live) == [shared] * 3


def _use(seed: int, item_id: str, activity_id: str) -> _LiveCombat:
    handle, live = start([pc(attuned_items=(item_id,))], seed=seed)
    act(
        handle,
        HERO,
        intent_type="use_item",
        item_id=item_id,
        activity_id=activity_id,
        target_id=FOE,
    )
    return live


def test_poisoned_darts_report_how_many_struck_and_each_darts_dice() -> None:
    [roll] = _rolls(_use(1, "poisoned-darts", "MSTCr3QSYGyolvAe"))
    count, *darts = roll.dice
    assert (count.role, count.die_size, len(count.faces)) == ("count", 3, 1)
    assert [(g.role, g.die_size, len(g.faces)) for g in darts] == [("damage", 6, 2)] * count.faces[
        0
    ]


def test_stream_of_gems_reports_ten_times_one_die() -> None:
    [roll] = _rolls(_use(1, "wand-of-wonder", "R4TuLg6r7fTmIMF9"))
    [group] = roll.dice
    assert (group.die_size, len(group.faces), group.multiplier) == (4, 1, 10)


# ── the event ────────────────────────────────────────────────────────────────


def test_an_event_without_a_roll_stays_valid() -> None:
    bare = {"target_id": FOE, "amount": 7, "damage_type": "fire", "is_overkill": False}
    assert DamageApplied(**bare).roll is None
    assert DamageApplied.model_validate(bare).roll is None


def test_a_roll_survives_json() -> None:
    [event] = events(_swing(HIT), DamageApplied)
    assert event.roll is not None
    assert DamageApplied.model_validate_json(event.model_dump_json()) == event
