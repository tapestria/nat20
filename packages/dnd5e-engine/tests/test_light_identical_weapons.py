"""The Light property's extra attack with a second copy of the same weapon.

SRD 5.2 Light: "That extra attack must be made with a different Light weapon,
and you don't add your ability modifier to the extra attack's damage unless
that modifier is negative." Two Shortswords are two weapons: the character has
to hold the second one (``equipment`` lists the slug twice).
"""

from __future__ import annotations

from typing import Any

import pytest
from dnd5e_srd_data import BundledAssetLoader

from dnd5e_engine import CombatHandle, CombatInstance, build_party_member, make_build_spec
from dnd5e_engine.events import AttackFailed, AttackRolled, DamageApplied
from dnd5e_engine.orchestrator import _LiveCombat
from dnd5e_engine.spatial import cell_id
from tests.c20_support import act, combatant, events, foe, pc, start

# Every swing of a turn below hits AC 1 under this seed.
_SEED = 3


def _hero(*equipment: str, **fields: Any) -> tuple[CombatHandle, _LiveCombat]:
    return start([pc(equipment=equipment, **({"strength": 16} | fields))], seed=_SEED)


def _swing(handle: CombatHandle, weapon_id: str, **intent: Any) -> None:
    act(
        handle,
        "char:hero",
        intent_type="attack",
        weapon_id=weapon_id,
        target_id="mon:foe",
        **intent,
    )


def _refusals(live: _LiveCombat) -> list[str]:
    return [e.reason for e in events(live, AttackFailed)]


def test_built_fighter_with_two_shortswords_makes_the_extra_attack() -> None:
    build = make_build_spec(
        species_slug="human",
        class_slug="fighter",
        level=1,
        ability_scores={"str": 16, "dex": 12, "con": 14, "int": 10, "wis": 12, "cha": 8},
        equipment=("shortsword", "shortsword"),
    )
    instance = CombatInstance(
        entity_id="char:hero", name="Hero", initiative=20, zone_id=cell_id(0, 0)
    )
    member = build_party_member(build, instance, loader=BundledAssetLoader())
    handle, live = start([member], seed=_SEED, encounter=[foe()])

    _swing(handle, "shortsword")
    assert combatant(live).bonus_action_available is True
    _swing(handle, "shortsword")

    assert _refusals(live) == []
    assert len(events(live, AttackRolled)) == 2
    assert combatant(live).offhand_attack_spent is True
    assert combatant(live).bonus_action_available is False


@pytest.mark.parametrize(
    "equipment",
    [("shortsword",), (), ("shortsword", "longsword", "shield"), ("shortsword", "dagger")],
)
def test_one_copy_is_not_a_different_weapon(equipment: tuple[str, ...]) -> None:
    """A single Shortsword, whatever else is carried, and a character whose
    host lists no equipment: refused with nothing spent and the turn kept."""
    handle, live = _hero(*equipment)
    _swing(handle, "shortsword")
    _swing(handle, "shortsword")

    assert _refusals(live) == ["no_action_economy"]
    assert len(events(live, AttackRolled)) == 1
    assert combatant(live).bonus_action_available is True
    assert combatant(live).offhand_attack_spent is False
    assert live.current_actor_id == "char:hero"


def test_two_copies_of_a_weapon_without_light_get_no_extra_attack() -> None:
    """A Fighter 5 keeps the turn on Extra Attack; the third Longsword swing
    has no Light window to use."""
    handle, live = _hero("longsword", "longsword", class_slug="fighter", character_level=5)
    for _ in range(3):
        _swing(handle, "longsword")
    assert _refusals(live) == ["no_action_economy"]
    assert len(events(live, AttackRolled)) == 2
    assert combatant(live).bonus_action_available is True


def test_the_second_copy_needs_the_bonus_action() -> None:
    handle, live = _hero("shortsword", "shortsword")
    _swing(handle, "shortsword")
    live.initiative[:] = [
        c.model_copy(update={"bonus_action_available": False}) if c.entity_id == "char:hero" else c
        for c in live.initiative
    ]
    _swing(handle, "shortsword")
    assert _refusals(live) == ["no_action_economy"]
    assert len(events(live, AttackRolled)) == 1


@pytest.mark.parametrize("weapon_id", ["shortsword", "scimitar"])
def test_the_extra_attack_is_once_per_turn(weapon_id: str) -> None:
    """Three copies held: still one extra attack, with Nick (Scimitar) or
    without (Shortsword)."""
    handle, live = _hero(weapon_id, weapon_id, weapon_id)
    for _ in range(3):
        _swing(handle, weapon_id)
    assert _refusals(live) == ["no_action_economy"]
    assert len(events(live, AttackRolled)) == 2


@pytest.mark.parametrize(
    ("strength", "fields", "modifiers"),
    [
        (16, {}, (3, 0)),
        (6, {}, (-2, -2)),
        (16, {"fighting_style": "two-weapon-fighting"}, (3, 3)),
    ],
)
def test_extra_attack_damage_modifier(
    strength: int, fields: dict[str, Any], modifiers: tuple[int, int]
) -> None:
    """The extra attack's damage leaves out a positive modifier, keeps a
    negative one, and adds a positive one with the Two-Weapon Fighting feat.
    Same seed, so the dice match the STR 10 / DEX 10 run's: only the modifier
    differs. ``attack_bonus`` pins the to-hit."""

    def damage(score: int, **extra: Any) -> list[int]:
        handle, live = _hero(
            "shortsword",
            "shortsword",
            strength=score,
            dexterity=min(score, 10),
            attack_bonus=5,
            **extra,
        )
        _swing(handle, "shortsword")
        _swing(handle, "shortsword")
        return [e.amount for e in events(live, DamageApplied)]

    dice = damage(10)
    assert len(dice) == 2
    assert min(dice) > 2  # no swing is floored at 0 by the negative modifier
    assert damage(strength, **fields) == [
        die + mod for die, mod in zip(dice, modifiers, strict=True)
    ]


def test_nick_makes_the_second_copy_part_of_the_attack_action() -> None:
    """SRD 5.2 Nick: "When you make the extra attack of the Light property, you
    can make it as part of the Attack action instead of as a Bonus Action." """
    handle, live = _hero("scimitar", "scimitar")
    _swing(handle, "scimitar")
    _swing(handle, "scimitar")
    assert _refusals(live) == []
    assert len(events(live, AttackRolled)) == 2
    assert combatant(live).offhand_attack_spent is True
    assert combatant(live).bonus_action_available is True


def test_nick_still_needs_a_second_copy() -> None:
    handle, live = _hero("scimitar")
    _swing(handle, "scimitar")
    _swing(handle, "scimitar")
    assert _refusals(live) == ["no_action_economy"]
    assert len(events(live, AttackRolled)) == 1


def test_extra_attack_swings_come_before_the_light_extra_attack() -> None:
    """A Fighter 5 with two Shortswords: the second swing is the Attack
    action's own, the third is the Bonus Action's."""
    handle, live = _hero("shortsword", "shortsword", class_slug="fighter", character_level=5)
    _swing(handle, "shortsword")
    _swing(handle, "shortsword")
    assert combatant(live).attacks_remaining == 0
    assert combatant(live).bonus_action_available is True
    _swing(handle, "shortsword")
    assert _refusals(live) == []
    assert combatant(live).bonus_action_available is False
