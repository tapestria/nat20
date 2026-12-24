"""Saves a creature doesn't make or that no longer matter: one that chooses to
fail, one an Evoker sculpts a spell around, and one whose webs are behind it."""

from __future__ import annotations

from typing import Any

import pytest

from dnd5e_engine import CombatHandle, preview_area
from dnd5e_engine.events import (
    AreaTargeted,
    CastFailed,
    DamageApplied,
    EffectExpired,
    SaveRolled,
)
from dnd5e_engine.orchestrator import PlayerIntent, _LiveCombat
from dnd5e_engine.spatial import cell_id
from tests.c20_support import act, combatant, events, foe, pc, start, wizard

WIZ, ALLY, SECOND = "char:wiz", "char:ally", "char:second"


def _evoker(**fields: Any) -> Any:
    base: dict[str, Any] = {
        "initiative": 20,
        "zone_id": cell_id(0, 0),
        "subclass_slug": "evoker",
        "character_level": 7,
        "spells_known": ["fireball", "hold-person", "sleet-storm", "web"],
        "spell_slots": {2: 2, 3: 3, 4: 1},
    }
    return wizard(**(base | fields))


def _fight(caster: Any, *, seed: int = 1, foe_cell: str | None = None) -> Any:
    return start(
        [
            caster,
            pc(ALLY, initiative=10, hp_current=60, hp_max=60, zone_id=cell_id(5, 5)),
            pc(SECOND, initiative=9, hp_current=60, hp_max=60, zone_id=cell_id(6, 5)),
        ],
        seed=seed,
        encounter=[foe(zone_id=foe_cell or cell_id(5, 6))],
    )


def _fireball(handle: CombatHandle, *spared: str, **intent: Any) -> None:
    act(
        handle,
        WIZ,
        **{
            "intent_type": "cast_spell",
            "spell_id": "fireball",
            "slot_level": 3,
            "target_zone_id": cell_id(5, 5),
            "excluded_target_ids": spared,
        }
        | intent,
    )


def _hurt(live: _LiveCombat) -> list[str]:
    return sorted(e.target_id for e in events(live, DamageApplied))


def test_a_willing_creature_fails_its_save_without_rolling() -> None:
    """SRD 5.2 Saving Throws: "If you don't want to resist the effect, you can
    choose to fail the save without rolling." """
    for seed in range(1, 8):
        handle, live = _fight(_evoker(), seed=seed)
        act(
            handle,
            WIZ,
            intent_type="cast_spell",
            spell_id="hold-person",
            slot_level=2,
            target_id=ALLY,
            willing_target_ids=(ALLY,),
        )
        first = events(live, SaveRolled)[0]
        assert (first.target_id, first.succeeded, first.dice) == (ALLY, False, [])
        assert first.natural is None


def test_only_the_willing_one_fails_without_rolling() -> None:
    handle, live = _fight(_evoker())
    _fireball(handle, willing_target_ids=(ALLY,), excluded_target_ids=None)
    rolled = {e.target_id: e.natural for e in events(live, SaveRolled)}
    assert rolled[ALLY] is None
    assert rolled[SECOND] is not None
    assert rolled["mon:foe"] is not None


def test_an_evoker_sculpts_a_fireball_around_its_friends() -> None:
    """SRD 5.2 Sculpt Spells: the chosen creatures "automatically succeed on their
    saving throws against the spell, and they take no damage"."""
    handle, live = _fight(_evoker())
    shown = preview_area(
        handle,
        WIZ,
        PlayerIntent(
            intent_type="cast_spell",
            spell_id="fireball",
            slot_level=3,
            target_zone_id=cell_id(5, 5),
            excluded_target_ids=(ALLY, SECOND),
        ),
    )
    assert shown is not None
    assert shown.affected_ids == ("mon:foe",)
    _fireball(handle, ALLY, SECOND)
    assert _hurt(live) == ["mon:foe"]
    assert events(live, AreaTargeted)[0].excluded_ids == [ALLY, SECOND]


@pytest.mark.parametrize(
    ("caster", "intent"),
    [
        ({"subclass_slug": None}, {}),  # no Sculpt Spells
        ({"character_level": 5}, {}),  # it comes at Wizard 6
        ({}, {"excluded_target_ids": (WIZ,)}),  # "other creatures"
        ({}, {"excluded_target_ids": ("char:nobody",)}),
        ({}, {"spell_id": "sleet-storm"}),  # Conjuration
    ],
)
def test_nobody_else_is_spared(caster: dict[str, Any], intent: dict[str, Any]) -> None:
    handle, live = _fight(_evoker(**caster))
    _fireball(handle, *intent.pop("excluded_target_ids", (ALLY,)), **intent)
    assert [e.reason for e in events(live, CastFailed)] == ["target_invalid"]
    assert _hurt(live) == []
    assert live.spell_slots_by_entity[WIZ][3] == 3


def test_a_higher_slot_spares_more() -> None:
    """ "a number of them equal to 1 plus the spell's level" """
    crowd = [
        foe(entity_id=f"mon:{n}", name=f"F{n}", zone_id=cell_id(4 + n % 3, 4 + n // 3))
        for n in range(6)
    ]
    five = tuple(f"mon:{n}" for n in range(5))
    for level, refused in ((3, True), (4, False)):
        handle, live = start([_evoker()], seed=1, encounter=crowd)
        _fireball(handle, *five, slot_level=level)
        assert bool(events(live, CastFailed)) is refused
        assert _hurt(live) == ([] if refused else ["mon:5"])


def _webbed(destination: str) -> _LiveCombat:
    """The ally, caught in webs at (3,3) to (6,6), steps through the mist."""
    party = [
        _evoker(),
        wizard(ALLY, initiative=10, zone_id=cell_id(5, 5), spells_known=["misty-step"]),
    ]
    handle, live = start(party, seed=1, encounter=[foe(zone_id=cell_id(9, 9))])
    act(
        handle,
        WIZ,
        intent_type="cast_spell",
        spell_id="web",
        slot_level=2,
        target_zone_id=cell_id(5, 5),
        willing_target_ids=(ALLY,),
    )
    assert "restrained" in {c.condition for c in combatant(live, ALLY).conditions}
    act(
        handle,
        ALLY,
        intent_type="cast_spell",
        spell_id="misty-step",
        slot_level=2,
        target_zone_id=destination,
    )
    assert live.actor_zone[ALLY] == destination
    return live


def test_a_teleport_out_of_the_webs_ends_restrained() -> None:
    """SRD 5.2 Web: "the Restrained condition while in the webs or until it breaks
    free" """
    live = _webbed(cell_id(9, 5))
    assert "restrained" not in {c.condition for c in combatant(live, ALLY).conditions}
    assert [e.reason for e in events(live, EffectExpired)] == ["moved"]
    assert combatant(live, WIZ).concentration_effect_id is not None


def test_a_teleport_within_the_webs_leaves_it_restrained() -> None:
    live = _webbed(cell_id(5, 4))
    assert "restrained" in {c.condition for c in combatant(live, ALLY).conditions}


def test_a_penalty_to_damage_never_heals() -> None:
    """SRD 5.2 Damage Rolls: "If there's a penalty to the damage, it's possible to
    deal 0 damage but not negative damage." """
    for seed in range(1, 12):
        handle, live = start([pc(strength=1)], seed=seed, encounter=[foe(hp_current=5, hp_max=10)])
        act(handle, "char:hero", intent_type="attack", weapon_id="club", target_id="mon:foe")
        assert all(e.amount >= 0 for e in events(live, DamageApplied))
        assert combatant(live, "mon:foe").hp_current <= 5


@pytest.mark.parametrize(
    ("item", "web"), [("wand-of-web", None), ("staff-of-the-magi", "MWT8UKRWGxp5caKv")]
)
def test_a_teleport_out_of_an_items_webs_ends_restrained(item: str, web: str | None) -> None:
    party = [
        _evoker(attuned_items=(item,)),
        wizard(ALLY, initiative=10, zone_id=cell_id(5, 5), spells_known=["misty-step"]),
    ]
    handle, live = start(party, seed=1, encounter=[foe(zone_id=cell_id(9, 9))])
    act(
        handle,
        WIZ,
        intent_type="use_item",
        item_id=item,
        activity_id=web,
        target_zone_id=cell_id(5, 5),
        willing_target_ids=(ALLY,),
    )
    assert "restrained" in {c.condition for c in combatant(live, ALLY).conditions}
    act(
        handle,
        ALLY,
        intent_type="cast_spell",
        spell_id="misty-step",
        slot_level=2,
        target_zone_id=cell_id(9, 5),
    )
    assert "restrained" not in {c.condition for c in combatant(live, ALLY).conditions}
