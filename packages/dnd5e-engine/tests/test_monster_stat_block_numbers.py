"""A template monster rolls at its stat block's numbers.

SRD 5.2 prints each action's to-hit, damage modifier and save DC; the engine
derives them from the stat block's ability scores and Proficiency Bonus. Every
row below quotes the printed text."""

from __future__ import annotations

import random
from collections.abc import Iterator
from typing import Any

import pytest
from dnd5e_srd_data import BundledAssetLoader

from dnd5e_engine.events import AttackRolled, DamageApplied, SaveRolled
from dnd5e_engine.lib_loader import set_lib_loader_for_tests
from dnd5e_engine.orchestrator import _LiveCombat
from dnd5e_engine.testing import rng_factory
from tests.c21_support import act, combatant, events, foe, monster_turn, pc, start


@pytest.fixture(autouse=True)
def _bundled_loader() -> Iterator[None]:
    set_lib_loader_for_tests(BundledAssetLoader())
    yield
    set_lib_loader_for_tests(None)


class _AlwaysHits(random.Random):
    """Every d20 is a 19 (a hit, never a Critical Hit) and every other die a 1."""

    def randint(self, a: int, b: int) -> int:
        return 19 if (a, b) == (1, 20) else 1


def _first_turn(slug: str | None, **fields: Any) -> _LiveCombat:
    """The combat after ``slug``'s first turn against one sturdy hero."""
    hero = pc(hp_current=500, hp_max=500)
    with rng_factory(_AlwaysHits):
        handle, live = start(
            [hero],
            seed=1,
            encounter=[foe(monster_template_slug=slug, **fields)],
        )
    act(handle, "char:hero", intent_type="pass")
    monster_turn(handle)
    return live


@pytest.mark.parametrize(
    ("slug", "to_hit", "damage"),
    [
        # Mace. "+4, reach 5 ft. 5 (1d6 + 2)"
        ("tough", 4, 1 + 2),
        # Greatclub. "+6 ... 13 (2d8 + 4)"
        ("ogre", 6, 2 + 4),
        # Scimitar, a Finesse weapon at Str 8, Dex 15. "+4 ... 5 (1d6 + 2)"
        ("goblin-warrior", 4, 1 + 2),
        # Shortsword, Finesse at Str 10, Dex 16. "+5 ... 6 (1d6 + 3)"
        ("skeleton", 5, 1 + 3),
    ],
)
def test_an_attack_rolls_at_its_printed_numbers(slug: str, to_hit: int, damage: int) -> None:
    live = _first_turn(slug)
    rolled = events(live, AttackRolled)[0]
    assert (rolled.modifier, rolled.roll_total) == (to_hit, 19 + to_hit)
    assert events(live, DamageApplied)[0].amount == damage


def test_a_save_action_uses_its_printed_dc() -> None:
    # Adult Red Dragon, Fire Breath. "Dexterity Saving Throw: DC 21"
    live = _first_turn("adult-red-dragon")
    save = events(live, SaveRolled)[0]
    assert (save.ability, save.dc) == ("dex", 21)


def test_a_grapple_escape_dc_is_the_printed_one() -> None:
    # Crocodile, Bite. "the target has the Grappled condition (escape DC 12)"
    live = _first_turn("crocodile")
    [grappled] = [c for c in combatant(live).conditions if c.condition == "grappled"]
    assert grappled.save_dc == 12


@pytest.mark.parametrize("pinned", [0, 9])
def test_a_pinned_attack_bonus_replaces_the_to_hit_alone(pinned: int) -> None:
    """A host that sets ``attack_bonus`` gets exactly that to-hit, +0 included;
    the damage modifier still comes from the stat block."""
    live = _first_turn("ogre", attack_bonus=pinned)
    assert events(live, AttackRolled)[0].modifier == pinned
    assert events(live, DamageApplied)[0].amount == 2 + 4


@pytest.mark.parametrize(
    ("slug", "action", "to_hit", "damage"),
    [
        ("ogre", "greatclub", 6, 2 + 4),
        # Tough, Heavy Crossbow. "Ranged Attack Roll: +3 ... 6 (1d10 + 1)"
        ("tough", "heavy-crossbow", 3, 1 + 1),
    ],
)
def test_a_commanded_action_rolls_the_same_numbers(
    slug: str, action: str, to_hit: int, damage: int
) -> None:
    hero = pc(hp_current=500, hp_max=500)
    with rng_factory(_AlwaysHits):
        handle, live = start([hero], seed=1, encounter=[foe(monster_template_slug=slug)])
    act(handle, "char:hero", intent_type="pass")
    act(
        handle,
        "mon:foe",
        intent_type="attack",
        stat_block_action_id=action,
        target_id="char:hero",
    )
    assert events(live, AttackRolled)[0].modifier == to_hit
    assert events(live, DamageApplied)[0].amount == damage


def test_a_foe_without_a_stat_block_keeps_the_specs_numbers() -> None:
    live = _first_turn(None, attack_bonus=5, damage_dice="1d8+3")
    assert events(live, AttackRolled)[0].modifier == 5
    assert events(live, DamageApplied)[0].amount == 1 + 3
