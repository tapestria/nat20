"""Ground at different heights: ``GridScene.elevation_ft`` and ``GridScene.stairs``.

The map of most tests, seen from the side: ground at 0 ft, a walk 10 ft up over
columns 4 and 5, and one way up in row 2, over a step at 5 ft. ::

    column  0  1  2  3  4  5  6  7 ...
    row 2   0  0  0  5 10 10  0  0
    others  0  0  0  0 10 10  0  0
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from pydantic import ValidationError

from dnd5e_engine import CombatHandle, WallSegment
from dnd5e_engine.events import (
    ActorMoved,
    AttackFailed,
    AttackRolled,
    CastFailed,
    CombatantMoved,
    DamageApplied,
    IntentSubmitted,
    MoveFailed,
    TurnEnded,
)
from dnd5e_engine.orchestrator import _LiveCombat, advance_monster_turn
from dnd5e_engine.spatial import GridTopology
from dnd5e_engine.specs import EncounterMemberSpec, GridScene, PartyMemberSpec
from tests.c21_support import act, events, foe, monster_turn, pc, start

HERO, WOLF = "char:hero", "mon:wolf"
WIDTH, HEIGHT = 12, 7
WALK = {f"{column},{row}": 10 for column in (4, 5) for row in range(HEIGHT)}
STAIRS = [("2,2", "3,2"), ("3,2", "4,2")]


def _walk(**more: Any) -> GridScene:
    base: dict[str, Any] = {"elevation_ft": WALK | {"3,2": 5}, "stairs": STAIRS}
    return GridScene(width=WIDTH, height=HEIGHT, **(base | more))


def _platform(feet: int) -> GridScene:
    """A block of 3 by 3 squares, ``feet`` high, with no way up."""
    cells = {f"{column},{row}": feet for column in range(20, 23) for row in range(3)}
    return GridScene(width=30, height=6, elevation_ft=cells)


# ── steps ───────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("a", "b", "feet"),
    [
        ("3,5", "4,5", None),  # at the ledge
        ("4,5", "3,5", None),  # and down from it
        ("2,2", "3,2", 5),  # onto the step
        ("3,2", "4,2", 5),  # and up
        ("4,2", "3,2", 5),  # and down
        ("3,1", "3,2", None),  # onto the step from its side
        ("2,1", "3,2", None),  # past its corner
        ("3,2", "4,3", None),  # off its end past the ledge beside it
        ("4,1", "5,2", 5),  # along the walk
        ("2,5", "3,6", 5),  # along its foot
    ],
)
def test_a_step_between_two_heights_needs_a_stair(a: str, b: str, feet: int | None) -> None:
    assert GridTopology(_walk()).edge_distance(a, b) == feet


def test_a_wide_stair_is_crossed_diagonally() -> None:
    wide = _walk(
        elevation_ft=WALK | {"3,2": 5, "3,3": 5}, stairs=[*STAIRS, ("2,3", "3,3"), ("3,3", "4,3")]
    )
    assert GridTopology(wide).edge_distance("2,2", "3,3") == 5
    assert GridTopology(wide).edge_distance("3,3", "4,2") == 5


def test_nobody_steps_diagonally_past_the_corner_of_higher_or_lower_ground() -> None:
    for feet in (5, -5):
        ground = GridTopology(GridScene(width=3, height=3, elevation_ft={"1,0": feet}))
        assert ground.edge_distance("0,0", "1,1") is None


def test_the_way_up_leads_over_the_stair() -> None:
    way = GridTopology(_walk()).shortest_path("1,5", "4,5")
    assert [cell for cell in way if cell in ("2,2", "3,2", "4,2")] == ["2,2", "3,2", "4,2"]
    assert len(way) == 9


def test_a_move_goes_by_the_stair_and_pays_for_the_way() -> None:
    handle, live = start([pc(zone_id="3,3")], seed=1, encounter=[_far_foe()], grid_scene=_walk())
    act(handle, HERO, intent_type="move", target_zone_id="4,3")
    # 2,3, then 2,2, 3,2 and 4,2, then 4,3.
    [moved] = events(live, ActorMoved)
    assert (moved.to_zone, moved.distance_ft) == ("4,3", 25)


def test_a_move_over_a_ledge_with_no_stair_is_refused() -> None:
    scene = _walk(elevation_ft=WALK, stairs=[])
    handle, live = start([pc(zone_id="3,3")], seed=1, encounter=[_far_foe()], grid_scene=scene)
    act(handle, HERO, intent_type="move", target_zone_id="4,3")
    assert [e.reason for e in events(live, MoveFailed)] == ["unreachable"]
    assert live.actor_zone[HERO] == "3,3"


# ── distance, reach and range ───────────────────────────────────────────────


def test_height_counts_as_a_third_direction() -> None:
    ground = GridTopology(_walk())
    assert ground.distance_ft("3,5", "4,5") == 10
    assert ground.distance_ft("0,5", "4,5") == 20
    assert ground.distance_ft("3,1", "3,2") == 5
    assert ground.distance_ft("4,0", "5,6") == 30
    assert not ground.within_range("3,5", "4,5", 5)
    assert ground.within_range("3,5", "4,5", 10)


def test_a_grid_of_another_scale_counts_height_in_its_own_cells() -> None:
    ground = GridTopology(
        GridScene(
            width=3,
            height=1,
            cell_size_ft=10,
            elevation_ft={"1,0": 10, "2,0": 30},
            stairs=[("0,0", "1,0")],
        )
    )
    assert ground.edge_distance("0,0", "1,0") == 10
    assert (ground.distance_ft("0,0", "1,0"), ground.distance_ft("1,0", "2,0")) == (10, 20)


@pytest.mark.parametrize(
    ("weapon", "hits_up"), [("longsword", False), ("glaive", True), ("longbow", True)]
)
def test_reach_counts_the_height(weapon: str, hits_up: bool) -> None:
    hero = pc(zone_id="3,5", equipment=[weapon])
    foes = [foe(zone_id="4,5")]
    handle, live = start([hero], seed=1, encounter=foes, grid_scene=_walk())
    act(handle, HERO, intent_type="attack", weapon_id=weapon, target_id="mon:foe")
    assert bool(events(live, AttackRolled)) is hits_up
    assert [e.reason for e in events(live, AttackFailed)] == [] if hits_up else ["out_of_range"]


def test_who_walks_by_at_the_foot_of_a_high_wall_provokes_nobody_on_it() -> None:
    for feet, provoked in ((5, 1), (10, 0)):
        scene = GridScene(width=8, height=4, elevation_ft={f"{c},0": feet for c in range(8)})
        foes = [foe(zone_id="2,0", monster_template_slug="grimlock")]
        handle, live = start([pc(zone_id="2,1", ac=1)], seed=1, encounter=foes, grid_scene=scene)
        act(handle, HERO, intent_type="move", target_zone_id="6,1")
        assert len(events(live, AttackRolled)) == provoked


# ── sight ───────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("a", "b", "seen"),
    [
        ("0,5", "4,5", True),  # up to the edge of the walk
        ("3,5", "4,5", True),  # straight up the wall
        ("5,5", "9,5", True),  # down from the edge
        ("4,5", "6,5", True),  # past the edge, down to its foot's neighbour
        ("4,5", "9,5", True),
        ("0,5", "9,5", False),  # ground to ground, through the walk
        ("4,0", "4,6", True),  # along the walk
    ],
)
def test_higher_ground_hides_what_is_behind_it(a: str, b: str, seen: bool) -> None:
    ground = GridTopology(_walk())
    assert ground.has_line_of_sight(a, b) is seen
    assert ground.has_line_of_sight(b, a) is seen


def test_an_edge_hides_who_stands_back_from_it_from_who_stands_at_its_foot() -> None:
    plateau = {f"{column},0": 10 for column in range(4, 10)}
    ground = GridTopology(GridScene(width=10, height=1, elevation_ft=plateau))
    assert [ground.has_line_of_sight("3,0", f"{c},0") for c in (4, 5, 6, 7)] == [
        True,
        True,
        False,
        False,
    ]
    # Farther off, the line rises less steeply past the edge.
    assert [ground.has_line_of_sight("0,0", f"{c},0") for c in (7, 8, 9)] == [True, True, False]


def test_one_looks_over_a_rise_of_5_feet_and_out_of_no_deep_pit() -> None:
    rise = GridTopology(GridScene(width=9, height=1, elevation_ft={"4,0": 5}))
    assert rise.has_line_of_sight("0,0", "8,0")
    pit = GridTopology(GridScene(width=9, height=1, elevation_ft={"4,0": -10}))
    assert pit.has_line_of_sight("3,0", "4,0")
    assert not pit.has_line_of_sight("0,0", "4,0")
    assert pit.has_line_of_sight("0,0", "8,0")


def test_sight_over_uneven_ground_is_mutual() -> None:
    ground = GridTopology(
        GridScene(width=9, height=9, elevation_ft={"3,2": 10, "4,4": 15, "5,3": 10, "6,6": -10})
    )
    cells = [f"{column},{row}" for column in range(9) for row in range(9)]
    for a in cells:
        for b in cells:
            assert ground.has_line_of_sight(a, b) == ground.has_line_of_sight(b, a), (a, b)


def test_an_arrow_flies_up_to_the_edge_and_not_behind_it() -> None:
    scene = _walk(elevation_ft={f"{c},{r}": 10 for c in range(4, 12) for r in range(7)}, stairs=[])
    for column, failed in ((4, []), (6, ["out_of_range"])):
        handle, live = start(
            [pc(zone_id="3,5", equipment=["longbow"])],
            seed=1,
            encounter=[foe(zone_id=f"{column},5")],
            grid_scene=scene,
        )
        act(handle, HERO, intent_type="attack", weapon_id="longbow", target_id="mon:foe")
        assert [e.reason for e in events(live, AttackFailed)] == failed


@pytest.mark.parametrize(
    ("ally_at", "ally_ground", "cover"),
    [
        ("5,2", 0, "none"),  # far below the arrow
        ("5,2", 15, "none"),  # its head just below
        ("5,2", 20, "half"),  # on their level
        ("8,2", 0, "none"),  # below, right in front of the target
    ],
)
def test_who_stands_far_below_the_line_covers_nobody(
    ally_at: str, ally_ground: int, cover: str
) -> None:
    """Two walls 20 ft up, and a creature in the gap between them."""
    walls = {f"{column},2": 20 for column in (1, 9)}
    scene = GridScene(width=12, height=5, elevation_ft=walls | {ally_at: ally_ground})
    handle, live = start(
        [pc(zone_id="1,2", equipment=["longbow"])],
        seed=1,
        encounter=[foe(zone_id="9,2"), foe(entity_id="mon:other", zone_id=ally_at)],
        grid_scene=scene,
    )
    act(handle, HERO, intent_type="attack", weapon_id="longbow", target_id="mon:foe")
    assert [e.target_cover for e in events(live, AttackRolled)] == [cover]


def test_who_stands_close_before_the_target_covers_it_from_a_low_wall() -> None:
    """From 10 ft up, 8 squares away, an arrow comes in flat enough."""
    scene = GridScene(width=12, height=5, elevation_ft={"1,2": 10})
    for at, cover in (("8,2", "half"), ("4,2", "none")):
        handle, live = start(
            [pc(zone_id="1,2", equipment=["longbow"])],
            seed=1,
            encounter=[foe(zone_id="9,2"), foe(entity_id="mon:other", zone_id=at)],
            grid_scene=scene,
        )
        act(handle, HERO, intent_type="attack", weapon_id="longbow", target_id="mon:foe")
        assert [e.target_cover for e in events(live, AttackRolled)] == [cover]


# ── areas ───────────────────────────────────────────────────────────────────


def test_a_sphere_reaches_as_far_up_as_to_the_side() -> None:
    ground = GridTopology(_walk())
    foot = set(ground.cells_in_template("3,5", "sphere", 5))
    assert foot == {f"{column},{row}" for column in (2, 3) for row in (4, 5, 6)}
    assert "4,5" in ground.cells_in_template("3,5", "sphere", 10)


def test_no_area_reaches_farther_up_than_its_size_but_a_cylinder() -> None:
    tower = {f"{column},{row}": 20 for column in range(3, 7) for row in range(5)}
    ground = GridTopology(GridScene(width=8, height=5, elevation_ft=tower))
    for shape in ("cone", "line", "cube"):
        for size, reached in ((15, False), (20, True)):
            cells = ground.cells_in_template("2,2", shape, size, direction=(1, 0))  # type: ignore[arg-type]
            assert ("3,2" in cells) is reached, (shape, size)
    assert "3,2" in ground.cells_in_template("2,2", "cylinder", 5)


# ── pushes ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("pusher", "pushed", "path"),
    [
        ("2,5", "3,5", []),  # against the wall
        ("5,5", "4,5", []),  # off the walk
        ("1,5", "2,5", ["3,5"]),  # as far as its foot
        ("5,2", "4,2", ["3,2", "2,2"]),  # down the stair
    ],
)
def test_a_push_stops_at_an_edge(pusher: str, pushed: str, path: list[str]) -> None:
    assert GridTopology(_walk()).push_path(pusher, pushed, 10) == path


def test_a_creature_pushed_toward_a_drop_stays_up() -> None:
    caster = pc(
        zone_id="5,3",
        class_slug="wizard",
        intelligence=30,
        spells_known=["thunderwave"],
        spell_slots={1: 1},
    )
    for scene, moved in ((_walk(), []), (GridScene(width=WIDTH, height=HEIGHT), ["2,3"])):
        handle, live = start([caster], seed=1, encounter=[foe(zone_id="4,3")], grid_scene=scene)
        act(
            handle,
            HERO,
            intent_type="cast_spell",
            spell_id="thunderwave",
            slot_level=1,
            direction=(-1, 0),
        )
        assert events(live, DamageApplied)
        assert [e.to_zone for e in events(live, CombatantMoved)] == moved


def test_a_companion_arrives_within_5_feet_height_included() -> None:
    """SRD 5.2 Dimension Door: "it teleports to a space within 5 feet of your
    destination space"."""
    ledge = {f"{column},{row}": 10 for column in range(8, 12) for row in range(3)}
    scene = GridScene(width=12, height=6, elevation_ft=ledge)
    wizard = pc(class_slug="wizard", spells_known=["dimension-door"], spell_slots={4: 1})
    friend = pc("char:friend", zone_id="1,0", initiative=5)
    handle, live = start([wizard, friend], seed=1, encounter=[_far_foe("0,5")], grid_scene=scene)
    act(
        handle,
        HERO,
        intent_type="cast_spell",
        spell_id="dimension-door",
        slot_level=4,
        target_zone_id="9,3",
        target_id="char:friend",
    )
    assert live.actor_zone[HERO] == "9,3"
    # The three cells of row 2 come first on level ground; here they lie 10 ft higher.
    assert live.actor_zone["char:friend"] == "8,3"


def test_a_companion_with_no_space_within_5_feet_height_included_stays() -> None:
    """The same spell, into a pit one cell wide."""
    scene = GridScene(width=12, height=6, elevation_ft={"9,3": -10})
    wizard = pc(class_slug="wizard", spells_known=["dimension-door"], spell_slots={4: 1})
    friend = pc("char:friend", zone_id="1,0", initiative=5)
    handle, live = start([wizard, friend], seed=1, encounter=[_far_foe("0,5")], grid_scene=scene)
    cast: dict[str, Any] = {"spell_id": "dimension-door", "slot_level": 4, "target_zone_id": "9,3"}
    act(handle, HERO, intent_type="cast_spell", target_id="char:friend", **cast)
    assert [e.reason for e in events(live, CastFailed)] == ["target_invalid"]
    act(handle, HERO, intent_type="cast_spell", **cast)
    assert live.actor_zone[HERO] == "9,3"


# ── creatures the engine plays ──────────────────────────────────────────────


def _far_foe(at: str = "11,0") -> EncounterMemberSpec:
    return foe(zone_id=at)


def _wolf_against(hero_at: str, wolf_at: str, scene: GridScene) -> tuple[CombatHandle, _LiveCombat]:
    wolf = foe(entity_id=WOLF, monster_template_slug="wolf", zone_id=wolf_at, base_speed=40)
    return start([pc(zone_id=hero_at)], seed=1, encounter=[wolf], grid_scene=scene)


def _rounds(handle: CombatHandle, count: int) -> None:
    for _ in range(count):
        act(handle, HERO, intent_type="pass")
        monster_turn(handle)


def test_a_wolf_at_the_foot_of_a_wall_comes_up_the_stair() -> None:
    handle, live = _wolf_against("4,5", "3,6", _walk())
    _rounds(handle, 2)
    steps = [e.to_zone for e in events(live, ActorMoved)]
    assert [cell for cell in steps if cell in ("2,2", "3,2", "4,2")] == ["2,2", "3,2", "4,2"]
    assert {e.attacker_id for e in events(live, AttackRolled)} == {WOLF}
    assert GridTopology(_walk()).elevation_ft(live.actor_zone[WOLF]) == 10


def test_an_archer_on_the_ground_shoots_up_from_where_it_stands() -> None:
    archer = foe(entity_id="mon:scout", monster_template_slug="scout", zone_id="0,5")
    handle, live = start([pc(zone_id="4,5")], seed=1, encounter=[archer], grid_scene=_walk())
    _rounds(handle, 1)
    assert events(live, AttackRolled)
    assert not events(live, ActorMoved)


def test_a_wolf_bites_over_a_low_edge_it_has_to_run_to() -> None:
    """With no way up, or a long one, it goes where it can bite from below."""
    handle, live = _wolf_against("20,1", "0,1", _platform(5))
    _rounds(handle, 3)
    assert [e.attacker_id for e in events(live, AttackRolled)] == [WOLF]
    assert GridTopology(_platform(5)).elevation_ft(live.actor_zone[WOLF]) == 0


def test_a_wolf_that_cannot_get_there_ends_its_turn() -> None:
    handle, live = _wolf_against("20,1", "18,1", _platform(10))
    _rounds(handle, 2)
    assert not events(live, AttackRolled)
    assert [e.actor_id for e in events(live, TurnEnded)] == [HERO, WOLF] * 2
    assert [e.intent_type for e in events(live, IntentSubmitted) if e.actor_id == WOLF] == [
        "pass",
        "pass",
    ]


WEAK, STRONG = "char:weak", "char:strong"


def _weak_and_strong(weak_at: str, strong_at: str) -> list[PartyMemberSpec]:
    return [
        pc(WEAK, zone_id=weak_at, hp_current=10, hp_max=10),
        pc(STRONG, zone_id=strong_at, initiative=19),
    ]


def _attacked(live: _LiveCombat) -> set[str]:
    return {e.target_id for e in events(live, AttackRolled)}


@pytest.mark.parametrize(
    "monster",
    [
        {"monster_template_slug": "wolf"},
        {"attack_bonus": 4, "damage_dice": "1d6", "damage_type": "piercing"},
    ],
)
def test_a_foe_turns_from_who_is_out_of_every_ways_reach_to_who_is_not(
    monster: dict[str, Any],
) -> None:
    """The weaker of two stands on a rock with no way up, the other beside the foe."""
    foes = [foe(entity_id=WOLF, zone_id="18,1", **monster)]
    heroes = _weak_and_strong("20,1", "17,1")
    handle, live = start(heroes, seed=1, encounter=foes, grid_scene=_platform(10))
    for hero in heroes:
        act(handle, hero.entity_id, intent_type="pass")
    monster_turn(handle)
    assert _attacked(live) == {STRONG}


def test_of_two_within_its_ways_a_foe_goes_for_the_weaker() -> None:
    heroes = _weak_and_strong("17,3", "17,1")
    wolf = foe(entity_id=WOLF, monster_template_slug="wolf", zone_id="18,1", base_speed=40)
    handle, live = start(heroes, seed=1, encounter=[wolf], grid_scene=_platform(10))
    for hero in heroes:
        act(handle, hero.entity_id, intent_type="pass")
    monster_turn(handle)
    assert _attacked(live) == {WEAK}


def test_a_foe_waits_for_the_one_it_was_sent_against() -> None:
    heroes = _weak_and_strong("20,1", "17,1")
    wolf = foe(entity_id=WOLF, monster_template_slug="wolf", zone_id="18,1")
    handle, live = start(heroes, seed=1, encounter=[wolf], grid_scene=_platform(10))
    for hero in heroes:
        act(handle, hero.entity_id, intent_type="pass")
    asyncio.run(advance_monster_turn(handle, target_id=WEAK))
    assert not _attacked(live)


def test_who_holds_the_only_stair_is_fought_there() -> None:
    heroes = _weak_and_strong("5,5", "3,2")
    wolf = foe(entity_id=WOLF, monster_template_slug="wolf", zone_id="0,2", base_speed=40)
    handle, live = start(heroes, seed=1, encounter=[wolf], grid_scene=_walk())
    for hero in heroes:
        act(handle, hero.entity_id, intent_type="pass")
    monster_turn(handle)
    assert _attacked(live) == {STRONG}


def test_a_foe_that_can_throw_comes_within_range_of_who_it_cannot_climb_to() -> None:
    rock = {f"{column},{row}": 10 for column in range(3) for row in range(3)}
    scene = GridScene(width=50, height=6, elevation_ft=rock)
    ogre = foe(entity_id="mon:ogre", monster_template_slug="ogre", zone_id="49,1", base_speed=40)
    handle, live = start([pc(zone_id="2,1")], seed=1, encounter=[ogre], grid_scene=scene)
    _rounds(handle, 6)
    assert _attacked(live) == {HERO}


def test_a_foe_comes_near_while_others_hold_every_place_to_bite_from() -> None:
    """A pillar 5 ft high with no way up, one wolf on each square around it."""
    scene = GridScene(width=30, height=9, elevation_ft={"4,4": 5})
    ring = [
        f"{column},{row}" for column in (3, 4, 5) for row in (3, 4, 5) if (column, row) != (4, 4)
    ]
    wolves = [
        foe(entity_id=f"mon:wolf-{n}", monster_template_slug="wolf", zone_id=at, base_speed=40)
        for n, at in enumerate([*ring, "28,4"])
    ]
    hero = pc(zone_id="4,4", hp_current=900, hp_max=900)
    handle, live = start([hero], seed=1, encounter=wolves, grid_scene=scene)
    act(handle, HERO, intent_type="pass")
    for _ in wolves:
        monster_turn(handle)
    assert GridTopology(scene).distance_ft("28,4", live.actor_zone["mon:wolf-8"]) == 40


# ── scenes ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("fields", "says"),
    [
        ({"elevation_ft": {"1,1": 7}}, "not a multiple of the cell size of 5 ft"),
        ({"elevation_ft": {"1,1": 5}, "cell_size_ft": 10}, "not a multiple of the cell size"),
        ({"elevation_ft": {"12,0": 5}}, "'12,0' is not a cell of this grid"),
        ({"elevation_ft": {"-1,0": 5}}, "'-1,0' is not a cell of this grid"),
        ({"elevation_ft": {"01,1": 5}}, "'01,1' is not a cell of this grid"),
        ({"elevation_ft": {"door": 5}}, "'door' is not a cell of this grid"),
        ({"elevation_ft": {"1,1": 5}, "stairs": [("1,1", "1,7")]}, "'1,7' is not a cell"),
        ({"elevation_ft": {"1,1": 5}, "stairs": [("0,0", "1,1")]}, "not side by side"),
        ({"elevation_ft": {"1,1": 5}, "stairs": [("1,1", "3,1")]}, "not side by side"),
        ({"elevation_ft": {"1,1": 10}, "stairs": [("0,1", "1,1")]}, "10 ft apart in height"),
        ({"stairs": [("0,1", "1,1")]}, "0 ft apart in height"),
    ],
)
def test_a_scene_whose_heights_make_no_sense_is_refused(fields: dict[str, Any], says: str) -> None:
    with pytest.raises(ValidationError, match=says):
        GridScene(**({"width": WIDTH, "height": HEIGHT} | fields))


def test_a_scene_with_heights_survives_json() -> None:
    scene = _walk()
    assert GridScene.model_validate_json(scene.model_dump_json()) == scene


def test_ground_that_forgot_answers_the_same() -> None:
    def answers(cells: list[str]) -> list[Any]:
        pairs = [(a, b) for a in cells for b in cells]
        return [
            (ground.distance_ft(*two), ground.has_line_of_sight(*two), ground.edge_distance(*two))
            for two in pairs
        ]

    ground = GridTopology(_walk(blocked_cells=["7,3"]))
    cells = [f"{column},{row}" for column in range(-1, WIDTH + 1) for row in range(HEIGHT)]
    before = answers(cells)
    assert answers(cells) == before
    ground.forget()
    assert answers(cells) == before


def test_ground_at_0_ft_everywhere_plays_as_ground_without_heights() -> None:
    walls = [WallSegment(x1=6, y1=0, x2=6, y2=4)]
    logs = []
    for heights in ({}, dict.fromkeys(WALK, 0)):
        scene = GridScene(width=WIDTH, height=HEIGHT, wall_segments=walls, elevation_ft=heights)
        handle, live = _wolf_against("4,1", "9,1", scene)
        _rounds(handle, 3)
        logs.append([e.model_dump() for e in live.event_log])
    assert logs[0] == logs[1]
