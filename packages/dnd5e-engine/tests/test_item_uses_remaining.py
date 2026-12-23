"""``@item.uses.value``: the uses an item has left, read by its own formulas.

SRD 5.2 Staff of Power, Retributive Strike: "you take Force damage equal to 16
times the number of charges in the staff. Each other creature in the area makes
a DC 17 Dexterity saving throw. On a failed save, a creature takes Force damage
equal to 4 times the number of charges in the staff. On a successful save, a
creature takes half as much damage." The Staff of the Magi says the same with 6
times. The strike expends no charge.

SRD 5.2 Ring of Elemental Command (water): "Tsunami (5 charges)" of its 5. The
spell's later damage is "5d10 Bludgeoning damage": the charges before this
cast's own are deducted.
"""

from __future__ import annotations

import random
from collections.abc import Iterator
from typing import Any

import pytest
from dnd5e_srd_data.loader import BundledAssetLoader, MemoryAssetLoader

from dnd5e_engine.activities.context import ActivityResolutionContext
from dnd5e_engine.activities.formula import resolve_roll_data
from dnd5e_engine.events import AreaTargeted, AttackRolled, CastFailed, DamageApplied, SaveRolled
from dnd5e_engine.lib_loader import set_lib_loader_for_tests
from dnd5e_engine.orchestrator import _LiveCombat
from dnd5e_engine.spatial import cell_id
from tests.c20_support import act, combatant, events, foe, monster_turn, pc, start

_SRD = BundledAssetLoader()
_HERO, _FOE, _ALLY = "char:hero", "mon:foe", "char:ally"
_POWER, _MAGI, _RING = "staff-of-power", "staff-of-the-magi", "ring-of-elemental-command"
_STRIKE_SELF = {_POWER: "udI31yfOHiwPCiSF", _MAGI: "NVRhuyVOreCm0o7T"}
_STRIKE_OTHERS = {_POWER: "3CrTUVjWDAG17HYK", _MAGI: "214FXhkTH9yenAGw"}
_TSUNAMI = "J9591oTJtg4nJxEA"


@pytest.fixture(autouse=True)
def _bundled_loader() -> Iterator[None]:
    set_lib_loader_for_tests(_SRD)
    yield
    set_lib_loader_for_tests(None)


def _start(item_id: str, *, spent: int = 0, seed: int = 1) -> tuple[Any, _LiveCombat]:
    """A hero nothing kills, attuned to ``item_id``, with an ally at its side."""
    hero = pc(attuned_items=(item_id,), hp_current=5000, hp_max=5000)
    ally = pc(_ALLY, initiative=2, zone_id=cell_id(0, 1), hp_current=5000, hp_max=5000)
    handle, live = start([hero, ally], seed=seed, encounter=[foe(hp_current=5000, hp_max=5000)])
    if spent:
        live.custom_counters_by_entity[_HERO] = {f"item_use:{item_id}": {"spent": spent}}
    return handle, live


def _use(handle: Any, item_id: str, activity_id: str, target_id: str | None = _FOE) -> None:
    act(
        handle,
        _HERO,
        intent_type="use_item",
        item_id=item_id,
        activity_id=activity_id,
        target_id=target_id,
    )


@pytest.mark.parametrize("target_id", [None, _FOE, _HERO])
@pytest.mark.parametrize(
    ("item_id", "spent", "damage"),
    [(_POWER, 0, 16 * 20), (_POWER, 13, 16 * 7), (_MAGI, 0, 16 * 50), (_MAGI, 49, 16 * 1)],
)
def test_a_retributive_strike_deals_its_wielder_16_per_charge(
    item_id: str, spent: int, damage: int, target_id: str | None
) -> None:
    """ "You take Force damage", whomever the intent names."""
    handle, live = _start(item_id, spent=spent)
    _use(handle, item_id, _STRIKE_SELF[item_id], target_id)
    assert [(e.target_id, e.amount, e.damage_type) for e in events(live, DamageApplied)] == [
        (_HERO, damage, "force")
    ]


@pytest.mark.parametrize(
    ("item_id", "spent", "full"),
    [(_POWER, 0, 4 * 20), (_POWER, 13, 4 * 7), (_MAGI, 0, 6 * 50), (_MAGI, 49, 6 * 1)],
)
def test_a_retributive_strike_catches_each_other_creature(
    item_id: str, spent: int, full: int
) -> None:
    outcomes: set[bool] = set()
    for seed in range(1, 9):
        handle, live = _start(item_id, spent=spent, seed=seed)
        _use(handle, item_id, _STRIKE_OTHERS[item_id])
        [area] = events(live, AreaTargeted)
        assert (area.shape, area.size_ft) == ("emanation", 30)
        assert set(area.affected_ids) == {_FOE, _ALLY}
        saved = {e.target_id: e.succeeded for e in events(live, SaveRolled)}
        assert {e.dc for e in events(live, SaveRolled)} == {17}
        assert {e.target_id: e.amount for e in events(live, DamageApplied)} == {
            who: full // 2 if success else full for who, success in saved.items()
        }
        outcomes |= set(saved.values())
    assert outcomes == {True, False}


def test_a_strike_counts_the_charges_an_earlier_spell_spent() -> None:
    """A Fireball from the staff (5 charges) leaves 15 of its 20."""
    staff = _SRD.get_item(_POWER)
    fireball = _SRD.get_spell("fireball")
    assert staff is not None
    assert fireball is not None
    [cast] = [
        a for a in staff.activities if a.kind == "cast" and a.spell.uuid == fireball.foundry_uuid
    ]
    handle, live = _start(_POWER)
    _use(handle, _POWER, cast.id)
    act(handle, _ALLY, intent_type="pass")
    monster_turn(handle)
    mark = len(live.event_log)
    _use(handle, _POWER, _STRIKE_SELF[_POWER])
    [hit] = [e for e in live.event_log[mark:] if isinstance(e, DamageApplied)]
    assert (hit.target_id, hit.amount) == (_HERO, 16 * 15)


@pytest.mark.parametrize("item_id", [_POWER, _MAGI])
def test_a_swing_of_the_staff_does_not_break_it(item_id: str) -> None:
    """ "You can take a Magic action to break the staff": an attack rolls to
    hit and deals the staff's own damage. The one save is the Quarterstaff's
    Topple ("a Constitution saving throw"), not the strike's Dexterity save."""
    handle, live = _start(item_id)
    act(handle, _HERO, intent_type="attack", weapon_id=item_id, target_id=_FOE)
    assert [e.is_hit for e in events(live, AttackRolled)] == [True]
    assert [(e.target_id, e.damage_type) for e in events(live, DamageApplied)] == [
        (_FOE, "bludgeoning")
    ]
    assert [e.ability for e in events(live, SaveRolled)] == ["con"]


def test_an_empty_staff_deals_nothing() -> None:
    for activity_id in (_STRIKE_SELF[_POWER], _STRIKE_OTHERS[_POWER]):
        handle, live = _start(_POWER, spent=20)
        _use(handle, _POWER, activity_id)
        assert not events(live, CastFailed)
        assert sum(e.amount for e in events(live, DamageApplied)) == 0


def test_the_rings_tsunami_rolls_5d10_after_its_first_wave() -> None:
    """The ring's 5 charges, read before the cast deducts them."""
    waves: list[int] = []
    for seed in range(1, 41):
        handle, live = _start(_RING, seed=seed)
        _use(handle, _RING, _TSUNAMI)
        assert not events(live, CastFailed)
        assert live.custom_counters_by_entity[_HERO][f"item_use:{_RING}"] == {"spent": 5}
        first, second = events(live, SaveRolled)
        assert first.ability == second.ability == "str"
        if not second.succeeded:
            waves.append(events(live, DamageApplied)[1].amount)
    assert len(waves) > 10
    assert all(5 <= wave <= 50 for wave in waves)
    # The mean of 5d10 is 27.5; 4d10's is 22 and 6d10's 33.
    assert 24 < sum(waves) / len(waves) < 31


def test_a_ring_with_a_charge_gone_cannot_cast_tsunami() -> None:
    handle, live = _start(_RING, spent=1)
    _use(handle, _RING, _TSUNAMI)
    assert [e.reason for e in events(live, CastFailed)] == ["no_charges_remaining"]
    assert combatant(live).action_available


@pytest.mark.parametrize("spell_id", ["tsunami", "delayed-blast-fireball"])
def test_a_spell_cast_with_a_slot_has_no_item_to_read(spell_id: str) -> None:
    handle, live = start(
        [pc(class_slug="wizard", character_level=17, spell_slots={7: 1, 8: 1})], seed=1
    )
    act(handle, _HERO, intent_type="cast_spell", spell_id=spell_id, target_id=_FOE)
    assert [e.reason for e in events(live, CastFailed)] == ["unsupported_activity"]
    assert live.spell_slots_by_entity[_HERO] == {7: 1, 8: 1}
    assert combatant(live).action_available


def test_an_item_with_no_cap_leaves_the_token_unsupported() -> None:
    staff = _SRD.get_item(_POWER)
    assert staff is not None
    set_lib_loader_for_tests(MemoryAssetLoader(items=[staff.model_copy(update={"uses": None})]))
    handle, live = _start(_POWER)
    _use(handle, _POWER, _STRIKE_SELF[_POWER])
    assert [e.reason for e in events(live, CastFailed)] == ["unsupported_activity"]


def test_the_token_resolves_only_with_an_item_in_the_context() -> None:
    _, live = _start(_POWER)

    def ctx(remaining: int | None) -> ActivityResolutionContext:
        return ActivityResolutionContext(
            rng=random.Random(0),
            caster=combatant(live),
            targets=[],
            event_emitter=lambda _event: None,
            caster_abilities={},
            item_uses_remaining=remaining,
        )

    assert resolve_roll_data("16 * @item.uses.value", ctx(7)) == "16 * 7"
    assert resolve_roll_data("(@item.uses.value)d10", ctx(5)) == "5d10"
    with pytest.raises(ValueError, match="Unhandled roll-data token"):
        resolve_roll_data("@item.uses.value", ctx(None))


def test_each_copy_of_a_potion_is_its_own_drink() -> None:
    # Two carried: two drinks, and the third is refused.
    potion = "potion-of-healing"
    hero = pc(equipment=(potion, potion), hp_current=10, hp_max=5000)
    handle, live = start([hero], seed=1, encounter=[foe(hp_current=5000, hp_max=5000)])
    for _ in range(3):
        act(handle, _HERO, intent_type="use_item", item_id=potion, use_bonus_action=True)
        act(handle, _HERO, intent_type="pass")
        monster_turn(handle)
    assert live.custom_counters_by_entity[_HERO][f"item_use:{potion}"] == {"spent": 2}
    assert [e.reason for e in events(live, CastFailed)] == ["no_charges_remaining"]
