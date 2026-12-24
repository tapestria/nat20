"""An area placed at, or aimed through, a cell the intent names. SRD 5.2 Areas
of Effect: "An area of effect has a point of origin, a location from which the
effect's energy erupts." Fireball: "a point you choose within range".
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from dnd5e_engine import CombatHandle, GridScene, PlayerIntent, preview_area
from dnd5e_engine.events import (
    AreaTargeted,
    CastFailed,
    ConditionApplied,
    DamageApplied,
    EffectApplied,
    SaveRolled,
)
from dnd5e_engine.orchestrator import _get_live, _LiveCombat, start_combat
from dnd5e_engine.specs import EncounterMemberSpec, WallSegment
from tests.c20_support import act, combatant, events, foe, pc, wizard

WIZ = "char:wiz"


def _foes(*cells: str) -> list[EncounterMemberSpec]:
    return [foe(entity_id=f"mon:{cell}", zone_id=cell) for cell in cells]


def _start(*foes_at: str, at: str = "0,5", **scene: Any) -> tuple[CombatHandle, _LiveCombat]:
    """A wizard at ``at`` with every level of slots, and foes who fail most saves."""
    caster = wizard(
        initiative=20,
        zone_id=at,
        character_level=9,
        spell_slots=dict.fromkeys(range(1, 6), 1),
        spells_known=[
            "fireball",
            "burning-hands",
            "web",
            "fog-cloud",
            "lightning-bolt",
            "entangle",
            "slow",
            "silence",
            "stinking-cloud",
        ],
    )
    result = asyncio.run(
        start_combat(
            session_id="cell",
            party=[caster],
            encounter=_foes(*foes_at),
            grid_scene=GridScene(**({"width": 40, "height": 20} | scene)),
            rng_seed=1,
        )
    )
    return result.handle, _get_live(result.handle)


def _cast(handle: CombatHandle, live: _LiveCombat, spell_id: str, **intent: Any) -> AreaTargeted:
    """Cast it: the area it reports, which ``preview_area`` announced."""
    fields = {"intent_type": "cast_spell", "spell_id": spell_id, **intent}
    preview = preview_area(handle, WIZ, PlayerIntent(**fields))
    act(handle, WIZ, **fields)
    assert events(live, CastFailed) == []
    [area] = events(live, AreaTargeted)
    assert preview is not None
    assert (preview.origin, preview.direction, list(preview.affected_ids)) == (
        area.origin,
        area.direction,
        area.affected_ids,
    )
    assert [e.target_id for e in events(live, SaveRolled)] == area.affected_ids
    return area


def test_a_fireball_lands_on_the_cell_between_two_foes() -> None:
    """Both stand 20 feet from the point, 40 from each other: no Fireball centred
    on one of them reaches the other."""
    handle, live = _start("8,5", "16,5", "17,5")
    area = _cast(handle, live, "fireball", target_zone_id="12,5")
    assert area.origin == "12,5"
    assert area.affected_ids == ["mon:16,5", "mon:8,5"]


def test_a_fireball_can_land_where_nobody_stands() -> None:
    handle, live = _start("8,5")
    assert _cast(handle, live, "fireball", target_zone_id="20,5").affected_ids == []


@pytest.mark.parametrize(
    ("spell_id", "cell", "scene", "reason"),
    [
        ("fireball", "31,5", {}, "out_of_range"),  # 155 feet
        ("fireball", "5,20", {}, "out_of_range"),  # off the map
        ("fireball", "9,5", {"blocked_cells": ["9,5"]}, "target_invalid"),
        # SRD 5.2: "To target something with a spell, a caster must have a clear
        # path to it, so it can't be behind Total Cover."
        ("fireball", "9,5", {"wall_segments": [WallSegment(x1=3, y1=0, x2=3, y2=20)]}, None),
        ("fireball", "9,5", {"cover_cells": {"5,5": "total"}}, None),
        # An area the engine doesn't resolve has a range all the same.
        ("fog-cloud", "25,5", {}, "out_of_range"),
        # A Cone starts at its caster, who names no direction with their own cell.
        ("burning-hands", "0,5", {}, "target_invalid"),
    ],
)
def test_a_point_out_of_reach_is_refused_before_anything_is_spent(
    spell_id: str, cell: str, scene: dict[str, Any], reason: str | None
) -> None:
    handle, live = _start("8,5", **scene)
    act(handle, WIZ, intent_type="cast_spell", spell_id=spell_id, target_zone_id=cell)
    assert [e.reason for e in events(live, CastFailed)] == [reason or "out_of_range"]
    assert live.spell_slots_by_entity[WIZ] == dict.fromkeys(range(1, 6), 1)
    assert combatant(live, WIZ).action_available


@pytest.mark.parametrize("aim", ["cell", "creature"])
@pytest.mark.parametrize(
    ("spell_id", "aimed", "direction"),
    [
        ("burning-hands", "3,6", (1, 0)),
        ("burning-hands", "1,6", (1, 1)),
        # At 45 degrees, but only the straight cones are wide enough to reach it.
        ("burning-hands", "3,8", (1, 0)),
        ("burning-hands", "1,4", (1, -1)),
        ("lightning-bolt", "9,5", (1, 0)),
        ("lightning-bolt", "4,9", (1, 1)),
    ],
)
def test_a_cone_or_line_is_aimed_so_that_it_covers_the_cell(
    aim: str, spell_id: str, aimed: str, direction: tuple[int, int]
) -> None:
    handle, live = _start(aimed)
    named = {"target_zone_id": aimed} if aim == "cell" else {"target_id": f"mon:{aimed}"}
    area = _cast(handle, live, spell_id, **named)
    assert (area.origin, area.direction) == ("0,5", direction)
    assert area.affected_ids == [f"mon:{aimed}"]


@pytest.mark.parametrize("aim", ["cell", "creature"])
def test_a_cube_within_range_is_placed_at_its_point(aim: str) -> None:
    """Web: "a mass of sticky webbing at a point within range", a 20-foot Cube. It
    was cast from the caster's own space, and the foe it named, 60 feet away,
    was never in it."""
    handle, live = _start("12,5", "13,6", "10,3", "14,5")
    named = {"target_zone_id": "12,5"} if aim == "cell" else {"target_id": "mon:12,5"}
    area = _cast(handle, live, "web", **named)
    assert (area.shape, area.size_ft, area.origin, area.direction) == ("cube", 20, "12,5", None)
    assert area.affected_ids == ["mon:10,3", "mon:12,5", "mon:13,6"]


def test_web_restrains_and_burns_nobody() -> None:
    """Web: "it must succeed on a Dexterity saving throw or have the Restrained
    condition". Only webs "exposed to fire" deal damage."""
    handle, live = _start("12,5", "13,6", "10,3", "14,5")
    _cast(handle, live, "web", target_zone_id="12,5")
    failed = [e.target_id for e in events(live, SaveRolled) if not e.succeeded]
    assert failed
    caught = events(live, ConditionApplied)
    assert [(e.target_id, e.condition) for e in caught] == [(i, "restrained") for i in failed]
    assert events(live, DamageApplied) == []


def test_entangle_spares_its_caster_alone() -> None:
    """Entangle: "Each creature (other than you) in the area when you cast the spell"."""
    handle, live = _start("1,5", "3,6")
    area = _cast(handle, live, "entangle", target_zone_id="1,5")
    assert area.affected_ids == ["mon:1,5"]
    handle, live = _start("1,5", "3,6")
    assert WIZ in _cast(handle, live, "fireball", target_zone_id="1,5").affected_ids


#: Between the caster on 0,5 and row 2, not between row 2 and 8,5.
_ALCOVE = {"wall_segments": [WallSegment(x1=1, y1=4, x2=7, y2=4)]}


def test_a_creature_in_the_area_needs_no_path_from_the_caster() -> None:
    """Fireball: "a point you choose within range". Only that point needs a clear path."""
    handle, live = _start("8,2", **_ALCOVE)
    act(handle, WIZ, intent_type="cast_spell", spell_id="fireball", target_id="mon:8,2")
    assert [e.reason for e in events(live, CastFailed)] == ["out_of_range"]
    handle, live = _start("8,2", **_ALCOVE)
    area = _cast(handle, live, "fireball", target_zone_id="9,5", target_id="mon:8,2")
    assert area.affected_ids == ["mon:8,2"]


def test_a_counted_area_at_a_cell_takes_only_who_is_in_it() -> None:
    """Slow: "up to six creatures of your choice in a 40-foot Cube within range"."""
    named = {"intent_type": "cast_spell", "spell_id": "slow", "target_zone_id": "9,5"}
    handle, live = _start("8,2", "30,5", **_ALCOVE)
    act(handle, WIZ, **named, target_id="mon:8,2", target_ids=("mon:8,2", "mon:30,5"))
    assert [e.reason for e in events(live, CastFailed)] == ["target_invalid"]
    act(handle, WIZ, **named, target_id="mon:8,2", target_ids=("mon:8,2",))
    assert [e.target_id for e in events(live, SaveRolled)] == ["mon:8,2"]


@pytest.mark.parametrize("cell", ["8,5", None])
@pytest.mark.parametrize("spell_id", ["silence", "stinking-cloud"])
def test_a_cloud_within_range_is_not_on_its_caster(spell_id: str, cell: str | None) -> None:
    """Silence: "a 20-foot-radius Sphere centered on a point you choose within range"."""
    handle, live = _start("8,5")
    act(handle, WIZ, intent_type="cast_spell", spell_id=spell_id, target_zone_id=cell)
    assert events(live, CastFailed) == events(live, SaveRolled) == []
    landed = [e for e in events(live, EffectApplied) if e.effect.statuses]
    assert landed == events(live, ConditionApplied) == []
    assert combatant(live, WIZ).concentration_effect_id is not None


def test_a_cube_within_range_still_starts_at_its_caster_when_given_a_direction() -> None:
    handle, live = _start("4,5", "5,5")
    area = _cast(handle, live, "web", direction=(1, 0))
    assert (area.origin, area.affected_ids) == ("0,5", ["mon:4,5"])


def test_a_range_in_miles_still_needs_a_clear_path() -> None:
    """Meteor Swarm: "Range: 1 mile"."""
    for walls, reasons in (([], []), ([WallSegment(x1=3, y1=0, x2=3, y2=20)], ["out_of_range"])):
        caster = wizard(
            initiative=20,
            zone_id="0,5",
            character_level=17,
            spell_slots={9: 1},
            spells_known=["meteor-swarm"],
        )
        result = asyncio.run(
            start_combat(
                session_id="mile",
                party=[caster],
                encounter=_foes("30,5"),
                grid_scene=GridScene(width=40, height=20, wall_segments=walls),
                rng_seed=1,
            )
        )
        act(
            result.handle,
            WIZ,
            intent_type="cast_spell",
            spell_id="meteor-swarm",
            target_zone_id="39,5",
        )
        assert [e.reason for e in events(_get_live(result.handle), CastFailed)] == reasons


def test_a_necklace_of_fireballs_bead_goes_to_a_cell_within_its_60_feet() -> None:
    """Necklace of Fireballs: "throw it up to 60 feet away"."""
    hero = pc(zone_id="0,5", equipment=("necklace-of-fireballs",))
    for cell, reasons in (("12,5", []), ("13,5", ["out_of_range"])):
        result = asyncio.run(
            start_combat(
                session_id="bead",
                party=[hero],
                encounter=_foes("9,5"),
                grid_scene=GridScene(width=40, height=20),
                rng_seed=1,
            )
        )
        live = _get_live(result.handle)
        act(
            result.handle,
            "char:hero",
            intent_type="use_item",
            item_id="necklace-of-fireballs",
            target_zone_id=cell,
        )
        assert [e.reason for e in events(live, CastFailed)] == reasons
        assert [e.origin for e in events(live, AreaTargeted)] == ([] if reasons else [cell])
