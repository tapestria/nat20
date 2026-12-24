"""The creature that imposed each condition, read from the live view.

SRD 5.2 Frightened: "Can't Approach. You can't willingly move closer to the
source of fear." The engine refuses such a move, so a host that previews legal
moves needs the same source: ``get_live(handle).condition_sources_by_entity``
names it for every condition whose imposing creature is known.
"""

from __future__ import annotations

from typing import Any

import pytest

from dnd5e_engine import ActiveEffect, CombatHandle, get_live
from dnd5e_engine.events import (
    ActorMoved,
    CombatantLeft,
    ConcentrationDropped,
    ConditionApplied,
    DamageApplied,
    MoveFailed,
)
from dnd5e_engine.orchestrator import _emit, _LiveCombat
from dnd5e_engine.spatial import cell_id
from dnd5e_engine.specs import EncounterMemberSpec, GridScene, PartyMemberSpec
from tests.c21_support import (
    act,
    anchor_effect,
    events,
    foe,
    pc,
    seat_summon,
    start,
    summoner,
)

WIZARD = "char:wiz"


def _fear_wizard(**fields: Any) -> PartyMemberSpec:
    """A Wizard 5 with INT 18 (spell save DC 15) at 0,0 who knows Fear."""
    base: dict[str, Any] = {
        "class_slug": "wizard",
        "character_level": 5,
        "intelligence": 18,
        "spells_known": ["fear"],
        "spell_slots": {3: 1},
    }
    return pc(WIZARD, **(base | fields))


def _craven(**fields: Any) -> EncounterMemberSpec:
    """``mon:foe`` at 3,0 (15 ft from 0,0) with no ability modifiers: it acts
    right after the wizard."""
    return foe(**({"initiative": 10, "zone_id": cell_id(3, 0)} | fields))


def _frightened_by(
    source_id: str, *, target_id: str = "char:hero", name: str = "Dread"
) -> ActiveEffect:
    """A seeded effect, with no concentration behind it, by which ``source_id``
    Frightens ``target_id``."""
    slug = name.lower()
    return ActiveEffect(
        id=f"effect:{slug}",
        name=name,
        origin=f"cast:{slug}:{source_id}",
        target_id=target_id,
        statuses={"frightened"},
    )


def _cast_fear() -> tuple[CombatHandle, _LiveCombat]:
    """The wizard's Fear catches ``mon:foe`` in its 30-foot Cone."""
    handle, live = start([_fear_wizard()], seed=1, encounter=[_craven()])
    act(handle, WIZARD, intent_type="cast_spell", spell_id="fear", target_id="mon:foe")
    assert [(e.target_id, e.condition) for e in events(live, ConditionApplied)] == [
        ("mon:foe", "frightened")
    ]
    return handle, live


def _kill(live: _LiveCombat, entity_id: str, amount: int) -> None:
    _emit(
        live,
        DamageApplied(
            target_id=entity_id, amount=amount, damage_type="piercing", is_overkill=False
        ),
    )


def test_the_view_names_the_wizard_whose_fear_caught_a_creature() -> None:
    handle, _ = _cast_fear()
    view = get_live(handle)
    assert view.condition_sources_by_entity == {"mon:foe": {"frightened": WIZARD}}
    # The entry's own marker is unchanged: it still names no creature.
    (entry,) = next(c for c in view.initiative if c.entity_id == "mon:foe").conditions
    assert entry.source_entity_id == "implied:effect"


def test_the_named_source_is_the_one_the_move_check_refuses() -> None:
    """From 3,0 a step to 2,0 nears the source at 0,0 and is refused; a step to
    3,1 keeps the distance and is not."""
    handle, live = start(
        [pc(zone_id=cell_id(3, 0))],
        seed=1,
        encounter=[foe(zone_id=cell_id(0, 0))],
        active_effects=[_frightened_by("mon:foe")],
    )
    view = get_live(handle)
    source = view.condition_sources_by_entity["char:hero"]["frightened"]
    assert (source, view.actor_zone[source]) == ("mon:foe", cell_id(0, 0))
    act(handle, "char:hero", intent_type="move", target_zone_id=cell_id(2, 0))
    assert [e.reason for e in events(live, MoveFailed)] == ["frightened"]
    act(handle, "char:hero", intent_type="move", target_zone_id=cell_id(3, 1))
    assert len(events(live, MoveFailed)) == len(events(live, ActorMoved)) == 1


@pytest.mark.parametrize(
    ("scene", "start_cell", "goal", "source", "paid"),
    [
        # Round the rough ground at 3,0 leads over 3,1, nearer to the source.
        (GridScene(width=8, height=8, difficult_terrain_cells=["3,0"]), "2,0", "4,0", "3,4", 15),
        # Along column 1 nothing comes nearer. Column 0 costs less, but coming back from it does.
        (
            GridScene(width=8, height=5, difficult_terrain_cells=["1,1", "1,2", "1,3"]),
            "1,0",
            "1,4",
            "5,2",
            35,
        ),
    ],
)
def test_a_frightened_creature_takes_the_way_that_never_nears_the_source(
    scene: GridScene, start_cell: str, goal: str, source: str, paid: int
) -> None:
    """The cheapest way comes nearer to the source, a dearer one doesn't. Without
    the Speed for the dearer one, the move is refused."""
    for speed, reasons in ((paid, []), (paid - 5, ["frightened"])):
        handle, live = start(
            [pc(zone_id=start_cell, base_speed=speed)],
            seed=1,
            encounter=[foe(zone_id=source)],
            grid_scene=scene,
            active_effects=[_frightened_by("mon:foe")],
        )
        act(handle, "char:hero", intent_type="move", target_zone_id=goal)
        assert [e.reason for e in events(live, MoveFailed)] == reasons
        assert [e.distance_ft for e in events(live, ActorMoved)] == ([] if reasons else [paid])
        assert live.actor_zone["char:hero"] == (start_cell if reasons else goal)


def test_fear_ends_with_its_dead_caster_and_so_does_the_entry() -> None:
    """SRD 5.2 Concentration: "Your Concentration ends if you have the
    Incapacitated condition or you die." Fear's condition goes with it."""
    handle, live = _cast_fear()
    _kill(live, WIZARD, 200)
    view = get_live(handle)
    assert WIZARD in view.dead_ids
    assert [e.target_id for e in events(live, ConcentrationDropped)] == [WIZARD]
    assert view.active_conditions.get("mon:foe", set()) == set()
    assert view.condition_sources_by_entity == {}


@pytest.mark.parametrize("source", ["mon:dread", "char:dread"])
def test_a_dead_source_is_still_named(source: str) -> None:
    """The condition outlives a source that was not concentrating on it. The
    view still says who imposed it, and ``dead_ids`` and the ``is_alive`` of its
    own ``initiative`` row both say it is dead, a monster as a character: the
    approach is open, so a host reading either previews what the engine does."""
    party = [pc(zone_id=cell_id(3, 0))]
    encounter = [foe(zone_id=cell_id(9, 9))]
    if source.startswith("char:"):
        party.append(pc(source, initiative=5))
    else:
        encounter.append(foe(entity_id=source, hp_current=40, hp_max=40, zone_id=cell_id(0, 0)))
    handle, live = start(
        party, seed=1, encounter=encounter, active_effects=[_frightened_by(source)]
    )
    _kill(live, source, 200)
    view = get_live(handle)
    assert view.condition_sources_by_entity == {"char:hero": {"frightened": source}}
    assert source in view.dead_ids
    row = next(c for c in view.initiative if c.entity_id == source)
    act(handle, "char:hero", intent_type="move", target_zone_id=cell_id(2, 0))
    assert not row.is_alive
    assert events(live, MoveFailed) == []


def test_a_source_that_left_is_still_named_but_is_in_no_roster() -> None:
    spirit = "summon:char:summoner:draconic-spirit:1"
    handle, live = start(
        [summoner(initiative=5), pc(zone_id=cell_id(3, 0))],
        seed=1,
        encounter=[foe(zone_id=cell_id(9, 9))],
        active_effects=[anchor_effect("char:summoner"), _frightened_by(spirit)],
    )
    assert seat_summon(live, "char:summoner", zone_id=cell_id(1, 0)) == spirit
    assert get_live(handle).actor_zone[spirit] == cell_id(1, 0)
    _kill(live, spirit, 50)
    assert [e.entity_id for e in events(live, CombatantLeft)] == [spirit]
    view = get_live(handle)
    assert view.condition_sources_by_entity == {"char:hero": {"frightened": spirit}}
    assert spirit not in {c.entity_id for c in view.initiative}
    assert spirit not in view.actor_zone
    act(handle, "char:hero", intent_type="move", target_zone_id=cell_id(2, 0))
    assert events(live, MoveFailed) == []


def test_a_grapple_names_the_grappler() -> None:
    handle, live = start([pc(strength=30)], seed=1, encounter=[foe()])
    act(handle, "char:hero", intent_type="grapple", target_id="mon:foe")
    assert [e.condition for e in events(live, ConditionApplied)] == ["grappled"]
    assert get_live(handle).condition_sources_by_entity == {"mon:foe": {"grappled": "char:hero"}}


def test_a_condition_with_no_known_creature_is_absent() -> None:
    """An effect whose origin names no creature, or a condition no effect
    carries, adds nothing here; the conditions themselves are there."""
    unsourced = _frightened_by("x").model_copy(update={"origin": None})
    handle, live = start([pc()], seed=1, active_effects=[unsourced])
    _emit(live, ConditionApplied(target_id="char:hero", condition="prone"))
    view = get_live(handle)
    assert view.active_conditions["char:hero"] == {"frightened", "prone"}
    assert view.condition_sources_by_entity == {}


def test_the_mapping_is_a_snapshot() -> None:
    handle, _ = _cast_fear()
    before = get_live(handle)
    before.condition_sources_by_entity["mon:foe"].clear()
    assert get_live(handle).condition_sources_by_entity == {"mon:foe": {"frightened": WIZARD}}
