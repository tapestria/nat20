"""What an event says beside its amount: Sneak Attack among the dice, the target's own
Resistance, the Hit Points a creature really regained, and what gave a roll Advantage."""

from __future__ import annotations

from typing import Any

import pytest

from dnd5e_engine import CombatHandle
from dnd5e_engine.events import AttackRolled, DamageApplied, HealingApplied, SaveRolled
from dnd5e_engine.orchestrator import _LiveCombat
from dnd5e_engine.spatial import cell_id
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
            ["vulnerability", "resistance"],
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
