"""What an event says beside its amount: Sneak Attack among the dice, the target's own
Resistance, the Hit Points a creature really regained, and what gave a roll Advantage."""

from __future__ import annotations

from typing import Any

import pytest

from dnd5e_engine import CombatHandle, adjudicate
from dnd5e_engine.events import (
    AttackRolled,
    CheckRolled,
    DamageApplied,
    HealingApplied,
    SaveRolled,
)
from dnd5e_engine.orchestrator import _LiveCombat
from dnd5e_engine.spatial import cell_id
from dnd5e_engine.specs import Adjudication
from dnd5e_engine.types.effects import ActiveEffect, ActiveEffectChange
from tests.c20_support import act, events, foe, monster_turn, pc, start, wizard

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


@pytest.mark.parametrize(
    ("against", "adjustments"),
    [
        ({}, []),
        ({"damage_vulnerabilities": ["fire"]}, ["vulnerability"]),
        ({"damage_resistances": ["fire"]}, ["resistance"]),
        ({"damage_immunities": ["fire"]}, ["immunity"]),
        (
            {"damage_vulnerabilities": ["fire"], "damage_resistances": ["fire"]},
            ["resistance", "vulnerability"],
        ),
        ({"damage_resistances": ["cold"]}, []),
    ],
)
def test_damage_says_what_of_the_target_changed_it(
    against: dict[str, Any], adjustments: list[str]
) -> None:
    caster = wizard(spells_known=["fireball"], spell_slots={3: 1})
    handle, live = start([caster], seed=1, encounter=[foe(zone_id=cell_id(9, 9), **against)])
    act(handle, "char:wiz", intent_type="cast_spell", spell_id="fireball", target_id=FOE)
    [hit] = events(live, DamageApplied)
    assert hit.adjustments == adjustments
    assert (hit.amount == 0) == ("immunity" in adjustments)


@pytest.mark.parametrize(("seed", "rolled", "taken"), [(7, 10, 4), (8, 6, 0), (13, 12, 6)])
def test_a_penalty_comes_before_resistance_and_resistance_before_vulnerability(
    seed: int, rolled: int, taken: int
) -> None:
    # SRD 5.2 Order of Application: "adjustments such as bonuses, penalties, or multipliers
    # are applied first; Resistance is applied second; and Vulnerability is applied third."
    aura = ActiveEffect(
        id="effect:aura",
        name="Aura",
        origin="test",
        target_id=HERO,
        changes=[ActiveEffectChange(key="damage.bonus", mode="add", value=-5)],
    )
    tough = foe(damage_resistances=["slashing"], damage_vulnerabilities=["slashing"])
    handle, live = start([pc(HERO)], seed=seed, encounter=[tough], active_effects=(aura,))
    act(handle, HERO, intent_type="attack", weapon_id="greatsword", target_id=FOE)
    [hit] = events(live, DamageApplied)
    assert hit.roll is not None
    assert hit.roll.total == rolled - 5
    assert hit.amount == taken


def test_an_items_check_names_what_gave_it_disadvantage() -> None:
    handle, live = start([pc(HERO)], seed=1)
    adjudicate(
        handle,
        Adjudication(target_id=HERO, kind="condition", condition="poisoned", reason="bad ale"),
    )
    act(handle, HERO, intent_type="use_item", item_id="rope", activity_id="rYGOWDRcT5jBKvzq")
    [check] = events(live, CheckRolled)
    assert (check.advantage, check.causes) == ("disadvantage", ["Poisoned"])


def test_a_roll_names_what_gave_it_advantage_or_disadvantage() -> None:
    caster = wizard(spells_known=["fireball"], spell_slots={3: 1})
    handle, live = start([pc(HERO, zone_id=cell_id(9, 9)), caster], seed=1)
    act(handle, HERO, intent_type="dodge")
    act(
        handle,
        "char:wiz",
        intent_type="cast_spell",
        spell_id="fireball",
        target_id=HERO,
        target_zone_id=cell_id(9, 9),
    )
    saves = {save.target_id: save for save in events(live, SaveRolled)}
    assert (saves[HERO].advantage, saves[HERO].causes) == ("advantage", ["Dodge"])
    assert all(not save.causes for who, save in saves.items() if who != HERO)

    handle, live = start([pc(HERO)], seed=1)
    act(handle, HERO, intent_type="dodge")
    monster_turn(handle, target_id=HERO)
    [attack] = events(live, AttackRolled)
    assert (attack.advantage, attack.causes) == ("disadvantage", ["Dodge"])


def test_two_causes_that_cancel_out_are_both_named() -> None:
    shot = {"intent_type": "attack", "weapon_id": "light-crossbow", "target_id": FOE}
    close = "ranged attack next to an enemy"
    handle, live = start([pc(HERO)], seed=1)
    act(handle, HERO, **shot)
    attack = events(live, AttackRolled)[0]
    assert (attack.advantage, attack.causes) == ("disadvantage", [close])

    ally = pc(ALLY, initiative=25, zone_id=cell_id(1, 1))
    handle, live = start([ally, pc(HERO)], seed=1)
    act(handle, ALLY, intent_type="help", target_id=FOE)
    act(handle, HERO, **shot)
    attack = events(live, AttackRolled)[0]
    assert (attack.advantage, attack.causes) == ("normal", [close, "Help"])
