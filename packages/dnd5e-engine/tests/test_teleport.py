"""Teleporting within a fight. SRD 5.2 Teleportation: "you disappear and
reappear elsewhere instantly, without moving through the intervening space.
This transportation doesn't expend movement unless a rule tells you otherwise,
and teleportation never provokes Opportunity Attacks."
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from dnd5e_engine import CombatHandle, GridScene
from dnd5e_engine.events import (
    AttackRolled,
    CastFailed,
    CombatantMoved,
    ConditionRemoved,
    DamageApplied,
)
from dnd5e_engine.orchestrator import (
    _get_live,
    _LiveCombat,
    _update_combatant,
    start_combat,
)
from dnd5e_engine.spatial import cell_id
from dnd5e_engine.specs import EncounterMemberSpec, PartyMemberSpec, WallSegment
from tests.c20_support import act, combatant, events, foe, pc, wizard

WIZ, ALLY = "char:wiz", "char:ally"


def _start(
    *party: PartyMemberSpec, encounter: list[EncounterMemberSpec] | None = None, **scene: Any
) -> tuple[CombatHandle, _LiveCombat]:
    result = asyncio.run(
        start_combat(
            session_id="teleport",
            party=list(party),
            encounter=encounter or [foe()],
            grid_scene=GridScene(**({"width": 20, "height": 5} | scene)),
            rng_seed=1,
        )
    )
    return result.handle, _get_live(result.handle)


def _wizard(**fields: Any) -> PartyMemberSpec:
    base: dict[str, Any] = {
        "initiative": 20,
        "zone_id": cell_id(0, 0),
        "character_level": 7,
        "spells_known": ["misty-step", "dimension-door"],
        "spell_slots": {2: 1, 4: 1},
    }
    return wizard(**(base | fields))


def _cast(handle: CombatHandle, spell_id: str, cell: str | None, **intent: Any) -> None:
    act(handle, WIZ, intent_type="cast_spell", spell_id=spell_id, target_zone_id=cell, **intent)


def _moves(live: _LiveCombat) -> list[tuple[str, str, str, int, bool]]:
    return [
        (e.actor_id, e.from_zone, e.to_zone, e.distance_ft, e.forced)
        for e in events(live, CombatantMoved)
    ]


def _nothing_spent(live: _LiveCombat) -> bool:
    caster = combatant(live, WIZ)
    return (
        live.spell_slots_by_entity[WIZ] == {2: 1, 4: 1}
        and caster.action_available
        and caster.bonus_action_available
    )


def test_misty_step_takes_its_caster_to_the_cell_and_provokes_nothing() -> None:
    """Misty Step: "you teleport up to 30 feet to an unoccupied space you can
    see." The foe next to the caster has its Reaction and makes no attack."""
    handle, live = _start(_wizard())
    _cast(handle, "misty-step", cell_id(6, 3))
    assert _moves(live) == [(WIZ, cell_id(0, 0), cell_id(6, 3), 30, False)]
    assert live.actor_zone[WIZ] == cell_id(6, 3)
    assert events(live, AttackRolled) == []
    caster = combatant(live, WIZ)
    assert live.spell_slots_by_entity[WIZ][2] == 0
    assert (caster.bonus_action_available, caster.action_available) == (False, True)
    assert caster.movement_remaining == 30
    assert combatant(live, "mon:foe").reaction_available


@pytest.mark.parametrize(
    ("cell", "scene", "reason"),
    [
        (cell_id(7, 0), {}, "out_of_range"),  # 35 feet
        (cell_id(1, 0), {}, "target_invalid"),  # the foe stands there
        (cell_id(0, 0), {}, "target_invalid"),  # and here the caster does
        (cell_id(4, 0), {"blocked_cells": [cell_id(4, 0)]}, "target_invalid"),
        (cell_id(0, 5), {}, "target_invalid"),  # off the map
        ("a corner", {}, "target_invalid"),
        (  # not a space the caster can see
            cell_id(4, 0),
            {"wall_segments": [WallSegment(x1=3, y1=0, x2=3, y2=5)]},
            "out_of_range",
        ),
    ],
)
def test_misty_step_to_a_space_it_cannot_reach_spends_nothing(
    cell: str, scene: dict[str, Any], reason: str
) -> None:
    handle, live = _start(_wizard(), **scene)
    _cast(handle, "misty-step", cell)
    assert [e.reason for e in events(live, CastFailed)] == [reason]
    assert _nothing_spent(live)
    assert live.actor_zone[WIZ] == cell_id(0, 0)


def test_misty_step_without_a_cell_moves_nobody() -> None:
    """A host that tells the story itself names no cell, as before."""
    handle, live = _start(_wizard())
    _cast(handle, "misty-step", None)
    assert events(live, CastFailed) == _moves(live) == []
    assert live.spell_slots_by_entity[WIZ][2] == 0


def test_dimension_door_needs_no_sight_and_takes_a_willing_creature_along() -> None:
    """Dimension Door: "It can be a place you can see, one you can visualize ..."
    "You can also teleport one willing creature. The creature must be within 5
    feet of you when you teleport, and it teleports to a space within 5 feet of
    your destination space." Neither takes damage."""
    wall = [WallSegment(x1=3, y1=0, x2=3, y2=5)]
    handle, live = _start(
        _wizard(), pc(ALLY, initiative=5, zone_id=cell_id(0, 1)), wall_segments=wall
    )
    _cast(handle, "dimension-door", cell_id(19, 4), target_id=ALLY)
    first, second = _moves(live)
    assert first == (WIZ, cell_id(0, 0), cell_id(19, 4), 95, False)
    assert second[0] == ALLY
    assert live.topology.distance_ft(live.actor_zone[ALLY], cell_id(19, 4)) == 5
    assert events(live, DamageApplied) == events(live, AttackRolled) == []


@pytest.mark.parametrize(
    ("cell", "passenger"),
    [
        (cell_id(1, 0), None),  # the foe stands there
        (cell_id(9, 0), "mon:foe"),  # nobody's willing passenger
        (cell_id(9, 0), "char:far"),
    ],
)
def test_dimension_door_into_an_occupied_space_or_with_the_wrong_company_is_refused(
    cell: str, passenger: str | None
) -> None:
    handle, live = _start(_wizard(), pc("char:far", initiative=5, zone_id=cell_id(2, 0)))
    _cast(handle, "dimension-door", cell, target_id=passenger)
    assert [e.reason for e in events(live, CastFailed)] == ["target_invalid"]
    assert _nothing_spent(live)
    assert _moves(live) == []


@pytest.mark.parametrize("why", ["dead", "no room"])
def test_dimension_door_leaves_nobody_behind_unasked(why: str) -> None:
    """A companion who can't come, or for whom there is no space "within 5 feet of your
    destination space", stops the cast and not just the companion."""
    walled = [cell_id(10, 0), cell_id(10, 1), cell_id(9, 1), cell_id(8, 1), cell_id(8, 0)]
    handle, live = _start(
        _wizard(),
        pc(ALLY, initiative=5, zone_id=cell_id(0, 1)),
        blocked_cells=walled if why == "no room" else [],
    )
    if why == "dead":
        _update_combatant(live, ALLY, is_alive=False)
    _cast(handle, "dimension-door", cell_id(9, 0), target_id=ALLY)
    assert [e.reason for e in events(live, CastFailed)] == ["target_invalid"]
    assert _nothing_spent(live)
    assert _moves(live) == []


def test_a_cape_of_the_mountebank_casts_dimension_door() -> None:
    handle, live = _start(pc(attuned_items=("cape-of-the-mountebank",)))
    act(
        handle,
        "char:hero",
        intent_type="use_item",
        item_id="cape-of-the-mountebank",
        target_zone_id=cell_id(12, 2),
    )
    assert _moves(live) == [("char:hero", cell_id(0, 0), cell_id(12, 2), 60, False)]


def test_a_teleport_out_of_reach_ends_a_grapple() -> None:
    """SRD 5.2 Ending a Grapple: "The condition also ends if ... the distance
    between the Grappled target and the grappler exceeds the grapple's range"."""
    handle, live = _start(
        _wizard(hp_current=200, hp_max=200, strength=1, dexterity=1),
        encounter=[foe(initiative=30)],
    )
    act(handle, "mon:foe", intent_type="grapple", target_id=WIZ)
    assert live.active_conditions[WIZ] == {"grappled"}
    _cast(handle, "misty-step", cell_id(0, 1))
    assert events(live, ConditionRemoved) == []  # still next to the grappler
    _cast(handle, "dimension-door", cell_id(9, 0))
    assert [(e.target_id, e.condition) for e in events(live, ConditionRemoved)] == [
        (WIZ, "grappled")
    ]


def test_a_grapple_between_two_who_teleport_together_holds() -> None:
    handle, live = _start(
        _wizard(strength=1, dexterity=1),
        pc(ALLY, initiative=30, zone_id=cell_id(0, 1), strength=20),
    )
    act(handle, ALLY, intent_type="grapple", target_id=WIZ)
    assert live.active_conditions[WIZ] == {"grappled"}
    _cast(handle, "dimension-door", cell_id(9, 0), target_id=ALLY)
    assert [move[0] for move in _moves(live)] == [WIZ, ALLY]
    assert live.active_conditions[WIZ] == {"grappled"}
