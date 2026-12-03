"""An item that requires attunement gives its magic only to an attuned wielder.

SRD 5.2 Magic Items, Attunement: "Without becoming attuned to an item that
requires Attunement, you gain only its nonmagical benefits unless its
description states otherwise. For example, a magic Shield that requires
Attunement provides the benefits of a normal Shield if you aren't attuned to
it, but none of its magical properties."

A weapon's magic is its ``magical_bonus`` (to the attack roll and to damage),
the extra damage parts and riders on its own attack, and the abilities a
wielder activates through ``use_item``. Unattuned, the weapon is the mundane
weapon it is made from.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

import pytest
from dnd5e_srd_data.loader import BundledAssetLoader, MemoryAssetLoader, OverlayAssetLoader
from dnd5e_srd_data.schema.common import DamagePartBlock

from dnd5e_engine.events import AttackRolled, CastFailed, DamageApplied, SaveRolled
from dnd5e_engine.lib_loader import set_lib_loader_for_tests
from dnd5e_engine.specs import PartyMemberSpec
from tests.c20_support import act, events, pc, start

SRD = BundledAssetLoader()
SEED = 3


def _storm_spear(*, requires_attunement: bool) -> Any:
    """A Spear +1 whose attack adds 1d6 Lightning damage."""
    spear = SRD.get_weapon("spear")
    assert spear is not None
    attack = spear.activities[0]
    lightning = DamagePartBlock(number=1, denomination=6, types=["lightning"])
    charged = attack.model_copy(
        update={"damage": attack.damage.model_copy(update={"parts": [lightning]})}
    )
    return spear.model_copy(
        update={
            "slug": "storm-spear",
            "magical": True,
            "magical_bonus": 1,
            "requires_attunement": requires_attunement,
            "activities": [charged],
        }
    )


def _swing(hero: PartyMemberSpec, weapon_id: str) -> tuple[AttackRolled, Counter[str]]:
    handle, live = start([hero], seed=SEED)
    act(handle, "char:hero", intent_type="attack", weapon_id=weapon_id, target_id="mon:foe")
    [roll] = events(live, AttackRolled)
    assert roll.is_hit
    damage: Counter[str] = Counter()
    for event in events(live, DamageApplied):
        damage[event.damage_type] += event.amount
    return roll, damage


@pytest.fixture
def mundane() -> tuple[AttackRolled, Counter[str]]:
    return _swing(pc(), "spear")


def test_an_unattuned_wielder_swings_the_mundane_weapon(
    mundane: tuple[AttackRolled, Counter[str]],
) -> None:
    set_lib_loader_for_tests(
        OverlayAssetLoader(
            base=SRD, overlay=MemoryAssetLoader(items=[_storm_spear(requires_attunement=True)])
        )
    )
    roll, damage = _swing(pc(equipment=("storm-spear",)), "storm-spear")
    assert roll.roll_total == mundane[0].roll_total
    assert damage == mundane[1]
    assert "lightning" not in damage


def test_an_attuned_wielder_gets_the_bonus_and_the_extra_damage(
    mundane: tuple[AttackRolled, Counter[str]],
) -> None:
    set_lib_loader_for_tests(
        OverlayAssetLoader(
            base=SRD, overlay=MemoryAssetLoader(items=[_storm_spear(requires_attunement=True)])
        )
    )
    hero = pc(equipment=("storm-spear",), attuned_items=("storm-spear",))
    roll, damage = _swing(hero, "storm-spear")
    assert roll.roll_total == mundane[0].roll_total + 1
    assert damage["piercing"] == mundane[1]["piercing"] + 1
    assert damage["lightning"] >= 1


def test_a_magic_weapon_without_attunement_keeps_its_magic(
    mundane: tuple[AttackRolled, Counter[str]],
) -> None:
    set_lib_loader_for_tests(
        OverlayAssetLoader(
            base=SRD, overlay=MemoryAssetLoader(items=[_storm_spear(requires_attunement=False)])
        )
    )
    roll, damage = _swing(pc(equipment=("storm-spear",)), "storm-spear")
    assert roll.roll_total == mundane[0].roll_total + 1
    assert damage["piercing"] == mundane[1]["piercing"] + 1
    assert damage["lightning"] >= 1


def test_an_unattuned_sun_blade_is_a_mundane_longsword() -> None:
    """SRD 5.2 Sun Blade: "You gain a +2 bonus to attack and damage rolls made
    with this weapon" once attuned; unattuned, it swings as a Longsword. (The
    dataset gives its blade Radiant dice, so only the totals are compared.)"""
    hero = pc(equipment=("sun-blade",))
    longsword, longsword_damage = _swing(pc(), "longsword")
    roll, damage = _swing(hero, "sun-blade")
    assert roll.roll_total == longsword.roll_total
    attuned, attuned_damage = _swing(
        pc(equipment=("sun-blade",), attuned_items=("sun-blade",)), "sun-blade"
    )
    assert attuned.roll_total == longsword.roll_total + 2
    assert sum(attuned_damage.values()) == sum(damage.values()) + 2
    assert sum(damage.values()) == sum(longsword_damage.values())


def test_an_unattuned_mace_of_disruption_forces_no_save() -> None:
    """The Mace of Disruption's save rides its hit; unattuned, the hit is a Mace's."""
    handle, live = start([pc(equipment=("mace-of-disruption",))], seed=SEED)
    act(
        handle,
        "char:hero",
        intent_type="attack",
        weapon_id="mace-of-disruption",
        target_id="mon:foe",
    )
    assert [e.target_id for e in events(live, AttackRolled)] == ["mon:foe"]
    assert events(live, SaveRolled) == []
    assert {e.damage_type for e in events(live, DamageApplied)} <= {"bludgeoning"}


def test_an_unattuned_wielder_cannot_activate_the_weapon() -> None:
    """SRD 5.2 Trident of Fish Command: "While you carry the trident, you can
    expend 1 charge to cast Dominate Beast" is one of its magical properties,
    so an unattuned wielder cannot use it, and no charge is spent."""
    handle, live = start([pc(equipment=("trident-of-fish-command",))], seed=SEED)
    act(
        handle,
        "char:hero",
        intent_type="use_item",
        item_id="trident-of-fish-command",
        target_id="mon:foe",
    )
    assert [e.reason for e in events(live, CastFailed)] == ["not_attuned"]
    assert events(live, SaveRolled) == []
    assert "item_use:trident-of-fish-command" not in live.custom_counters_by_entity.get(
        "char:hero", {}
    )


def test_an_attuned_wielder_activates_the_weapon() -> None:
    hero = pc(equipment=("trident-of-fish-command",), attuned_items=("trident-of-fish-command",))
    handle, live = start([hero], seed=SEED)
    act(
        handle,
        "char:hero",
        intent_type="use_item",
        item_id="trident-of-fish-command",
        target_id="mon:foe",
    )
    assert events(live, CastFailed) == []
    assert [(e.target_id, e.dc) for e in events(live, SaveRolled)] == [("mon:foe", 15)]


def test_a_potion_needs_no_attunement() -> None:
    handle, live = start([pc(hp_current=5, hp_max=40)], seed=SEED)
    act(
        handle,
        "char:hero",
        intent_type="use_item",
        item_id="potion-of-healing",
        target_id="char:hero",
    )
    assert events(live, CastFailed) == []
