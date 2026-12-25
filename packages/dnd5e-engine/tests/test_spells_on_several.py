"""A spell on several creatures reaches every one its caster names, and no more
than its text allows."""

from __future__ import annotations

from typing import Any

import pytest

from dnd5e_engine.events import (
    CastFailed,
    EffectApplied,
    HealingApplied,
    SaveRolled,
    TempHpApplied,
)
from dnd5e_engine.orchestrator import _LiveCombat
from dnd5e_engine.spatial import cell_id
from dnd5e_engine.specs import GridScene
from tests.c21_support import act, events, foe, pc, start

HERO = "char:hero"
FRIENDS = [HERO, "char:ann", "char:ben", "char:cat"]
FOES = ["mon:foe", "mon:two", "mon:three", "mon:four"]
SLOTS = {level: 3 for level in range(1, 10)}


def _cast(
    spell: str,
    targets: list[str],
    *,
    foes: tuple[int, ...] = (6, 7, 8, 9),
    hp_max: int = 40,
    **intent: Any,
) -> _LiveCombat:
    """The hero, three hurt friends beside them, and four foes at ``foes`` of the row."""
    party = [
        pc(
            one,
            zone_id=cell_id(x % 2, x // 2),
            hp_current=10,
            hp_max=hp_max,
            initiative=20 - x,
            **(
                {
                    "class_slug": "cleric",
                    "character_level": 17,
                    "wisdom": 18,
                    "spells_known": [spell],
                    "spell_slots": dict(SLOTS),
                }
                if one == HERO
                else {}
            ),
        )
        for x, one in enumerate(FRIENDS)
    ]
    encounter = [
        foe(entity_id=one, name=one, zone_id=cell_id(x, 0))
        for x, one in zip(foes, FOES, strict=True)
    ]
    handle, live = start(
        party, seed=1, encounter=encounter, grid_scene=GridScene(width=60, height=10)
    )
    act(handle, HERO, intent_type="cast_spell", spell_id=spell, target_ids=targets, **intent)
    return live


def _refused(live: _LiveCombat) -> list[str]:
    failed = events(live, CastFailed)
    if failed:
        assert live.spell_slots_by_entity[HERO] == SLOTS, "a refusal spent the slot"
    return [e.reason for e in failed]


@pytest.mark.parametrize(
    ("spell", "level", "most"),
    [
        ("aid", None, 3),
        ("mass-healing-word", None, 4),
        ("heroism", 3, 3),
        ("fly", 5, 3),
        ("freedom-of-movement", 6, 3),
        ("jump", 2, 2),
        ("water-breathing", None, 4),
        ("water-walk", None, 4),
        ("beacon-of-hope", None, 4),
    ],
)
def test_every_friend_named_is_affected(spell: str, level: int | None, most: int) -> None:
    named = FRIENDS[:most]
    live = _cast(spell, named, slot_level=level)
    assert _refused(live) == []
    reached = {e.effect.target_id for e in events(live, EffectApplied)}
    reached |= {e.target_id for e in events(live, HealingApplied)}
    assert reached | {e.target_id for e in events(live, TempHpApplied)} == set(named)


@pytest.mark.parametrize("spell", ["mass-suggestion", "divine-word", "compulsion", "seeming"])
def test_every_foe_named_makes_the_save(spell: str) -> None:
    live = _cast(spell, FOES, foes=(2, 3, 4, 5))
    assert _refused(live) == []
    assert [e.target_id for e in events(live, SaveRolled)] == FOES


@pytest.mark.parametrize(
    ("spell", "level", "names"),
    [
        ("aid", None, FRIENDS),
        ("heroism", 2, FRIENDS[:3]),
        ("jump", None, FRIENDS[:2]),
        ("regenerate", None, FRIENDS[:2]),
        # Each is blessed once.
        ("aid", None, [HERO, HERO]),
    ],
)
def test_more_than_the_spell_affects_are_refused(
    spell: str, level: int | None, names: list[str]
) -> None:
    if spell == "regenerate":  # A blank count is one creature unless the text says any number.
        live = _cast(spell, names, slot_level=level)
        assert {e.target_id for e in events(live, HealingApplied)} <= {names[0]}
        return
    assert _refused(_cast(spell, names, slot_level=level)) == ["target_invalid"]


def test_a_spell_of_touch_reaches_each_one_it_is_on() -> None:
    """SRD 5.2 Fly: "You touch a willing creature." """
    live = _cast("fly", [HERO, FOES[0]], slot_level=4)
    assert _refused(live) == ["out_of_range"]


@pytest.mark.parametrize(
    ("cells", "refused"), [((20, 21, 25, 26), False), ((20, 21, 25, 27), True)]
)
def test_chain_lightning_leaps_thirty_feet_from_its_first_target(
    cells: tuple[int, ...], refused: bool
) -> None:
    live = _cast("chain-lightning", FOES, foes=cells)
    if refused:
        assert _refused(live) == ["out_of_range"]
    else:
        assert [e.target_id for e in events(live, SaveRolled)] == FOES


def test_mass_heal_shares_its_hit_points_out() -> None:
    """SRD 5.2: "You restore up to 700 Hit Points, divided as you choose"."""
    live = _cast("mass-heal", FRIENDS, hp_max=310)
    assert [e.amount for e in events(live, HealingApplied)] == [300, 300, 100, 0]


def test_an_area_reaches_the_named_whom_its_caster_does_not() -> None:
    """SRD 5.2 Fireball: "a point you choose within range" (150 feet). The first one named is
    that point; the others only have to be in the 20-foot radius."""
    live = _cast("fireball", FOES, foes=(29, 30, 32, 33), target_id=FOES[0])
    assert _refused(live) == []
    assert {e.target_id for e in events(live, SaveRolled)} == set(FOES)


def test_an_area_whose_point_is_out_of_range_is_refused() -> None:
    live = _cast("fireball", FOES[2:], foes=(29, 30, 32, 33), target_id=FOES[2])
    assert _refused(live) == ["out_of_range"]
