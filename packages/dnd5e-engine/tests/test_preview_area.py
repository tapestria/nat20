"""``preview_area``: whom an intent's area would affect, asked before it is
submitted, against what the submission's ``AreaTargeted`` then reports.

SRD 5.2 Areas of Effect: "If all straight lines extending from the point of
origin to a location in the area of effect are blocked, that location isn't
included in the area of effect. To block a line, an obstruction must provide
Total Cover."
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path
from typing import Any

import dnd5e_srd_data
import pytest
from dnd5e_srd_data.loader import MemoryAssetLoader

from dnd5e_engine import (
    AreaPreview,
    CombatHandle,
    GridScene,
    PartyMemberSpec,
    PlayerIntent,
    preview_area,
)
from dnd5e_engine.areas import area_activity, area_template
from dnd5e_engine.events import AreaTargeted, CastFailed, SaveRolled
from dnd5e_engine.lib_loader import get_lib_loader, set_lib_loader_for_tests
from dnd5e_engine.orchestrator import (
    IntentRejectedError,
    UnknownHandleError,
    _get_live,
    _LiveCombat,
    end_combat,
    start_combat,
    submit_player_intent,
)
from dnd5e_engine.spatial import cell_id
from dnd5e_engine.specs import EncounterMemberSpec
from tests.c20_support import events, foe, pc, wizard
from tests.c21_support import anchor_effect, seat_summon, summoner

WIZ = "char:wiz"
ALLY = "char:ally"
SPELLS = Path(dnd5e_srd_data.__file__).parent / "canonical/spells"


def _caster(col: int, row: int, *spells: str, **fields: Any) -> PartyMemberSpec:
    base: dict[str, Any] = {
        "initiative": 20,
        "zone_id": cell_id(col, row),
        "character_level": 20,
        "spells_known": list(spells),
        "spell_slots": dict.fromkeys(range(1, 10), 1),
    }
    return wizard(**(base | fields))


def _ally(col: int, row: int) -> PartyMemberSpec:
    return pc(ALLY, initiative=10, zone_id=cell_id(col, row))


def _goblin(name: str, col: int, row: int) -> EncounterMemberSpec:
    return foe(entity_id=f"mon:{name}", name=name, zone_id=cell_id(col, row))


def _start(
    party: list[PartyMemberSpec],
    encounter: list[EncounterMemberSpec],
    *,
    active_effects: tuple[Any, ...] = (),
    **scene: Any,
) -> tuple[CombatHandle, _LiveCombat]:
    result = asyncio.run(
        start_combat(
            session_id="preview",
            party=party,
            encounter=encounter,
            grid_scene=GridScene(**({"width": 20, "height": 20} | scene)),
            rng_seed=1,
            active_effects=list(active_effects),
        )
    )
    return result.handle, _get_live(result.handle)


def _cast(spell_id: str, **fields: Any) -> PlayerIntent:
    return PlayerIntent(intent_type="cast_spell", spell_id=spell_id, **fields)


def _snapshot(live: _LiveCombat) -> tuple[Any, ...]:
    return repr(live), live.rng.getstate(), len(live.event_log), live.event_queue.qsize()


def _preview(handle: CombatHandle, actor_id: str, intent: PlayerIntent) -> AreaPreview | None:
    """The preview, having checked that asking left the combat as it was."""
    live = _get_live(handle)
    before = _snapshot(live)
    preview = preview_area(handle, actor_id, intent)
    assert _snapshot(live) == before
    return preview


def _previewed_then_submitted(
    handle: CombatHandle, actor_id: str, intent: PlayerIntent
) -> AreaPreview:
    """The preview, having submitted the intent and checked that the area it
    reports is the one previewed."""
    preview = _preview(handle, actor_id, intent)
    assert preview is not None
    asyncio.run(submit_player_intent(handle, actor_id, intent))
    [area] = events(_get_live(handle), AreaTargeted)
    assert (area.shape, area.size_ft, area.origin, area.direction) == (
        preview.shape,
        preview.size_ft,
        preview.origin,
        preview.direction,
    )
    assert area.affected_ids == list(preview.affected_ids)
    assert area.excluded_ids == list(preview.spared_ids)
    return preview


def test_a_fireball_shows_everyone_it_hits_its_caster_and_ally_included() -> None:
    """Fireball: "Each creature in a 20-foot-radius Sphere centered on that
    point" — a harmful area with no choice spares nobody."""
    handle, live = _start(
        [_caster(2, 5, "fireball"), _ally(6, 6)],
        [_goblin("near", 5, 5), _goblin("far", 15, 5)],
    )
    preview = _previewed_then_submitted(
        handle, WIZ, _cast("fireball", target_id="mon:near", slot_level=3)
    )
    assert (preview.shape, preview.size_ft) == ("sphere", 20)
    assert (preview.origin, preview.direction) == (cell_id(5, 5), None)
    assert preview.affected_ids == (WIZ, ALLY, "mon:near")
    assert preview.spared_ids == ()
    assert {cell_id(5, 5), cell_id(2, 5), cell_id(6, 6)} <= set(preview.cells)
    assert cell_id(15, 5) not in preview.cells
    assert [e.target_id for e in events(live, SaveRolled)] == list(preview.affected_ids)


def test_a_wall_keeps_the_creature_behind_it_out() -> None:
    wall = {"x1": 7, "y1": 0, "x2": 7, "y2": 20}
    fireball = _cast("fireball", target_id="mon:near", slot_level=3)
    party = [_caster(0, 5, "fireball"), _ally(7, 5)]
    encounter = [_goblin("near", 5, 5), _goblin("walled", 8, 6)]
    handle, _ = _start(party, encounter)
    unwalled = _preview(handle, WIZ, fireball)
    assert unwalled is not None
    assert unwalled.affected_ids == (ALLY, "mon:near", "mon:walled")
    handle, _ = _start(party, encounter, wall_segments=[wall])
    preview = _previewed_then_submitted(handle, WIZ, fireball)
    assert preview.affected_ids == ("mon:near",)
    # Outside the area, not spared by it.
    assert preview.spared_ids == ()
    assert cell_id(7, 5) in unwalled.cells
    assert set(preview.cells) == {c for c in unwalled.cells if int(c.split(",")[0]) < 7}


@pytest.mark.parametrize(
    ("degree", "caught"), [("half", True), ("three_quarters", True), ("total", False)]
)
def test_only_total_cover_keeps_a_creature_out(degree: str, caught: bool) -> None:
    handle, _ = _start(
        [_caster(0, 5, "fireball")],
        [_goblin("near", 5, 5), _goblin("covered", 7, 5)],
        cover_cells={cell_id(6, 5): degree},
    )
    preview = _previewed_then_submitted(
        handle, WIZ, _cast("fireball", target_id="mon:near", slot_level=3)
    )
    assert ("mon:covered" in preview.affected_ids) is caught
    assert (cell_id(7, 5) in preview.cells) is caught


def test_a_harmful_area_of_choice_spares_the_allies_in_it() -> None:
    """Sleep: "Each creature of your choice in a 5-foot-radius Sphere"."""
    handle, _ = _start(
        [_caster(5, 6, "sleep"), _ally(6, 5)], [_goblin("a", 5, 5), _goblin("b", 4, 5)]
    )
    preview = _previewed_then_submitted(
        handle, WIZ, _cast("sleep", target_id="mon:a", slot_level=1)
    )
    assert preview.affected_ids == ("mon:a", "mon:b")
    assert preview.spared_ids == (WIZ, ALLY)


def test_an_exclusion_replaces_whom_the_area_spares() -> None:
    handle, _ = _start(
        [_caster(5, 6, "sleep"), _ally(6, 5)], [_goblin("a", 5, 5), _goblin("b", 4, 5)]
    )
    intent = _cast("sleep", target_id="mon:a", slot_level=1, excluded_target_ids=("mon:b", WIZ))
    preview = _previewed_then_submitted(handle, WIZ, intent)
    assert preview.affected_ids == (ALLY, "mon:a")
    assert preview.spared_ids == (WIZ, "mon:b")


def test_a_beneficial_area_affects_the_casters_side() -> None:
    """Mass Cure Wounds: "up to six creatures of your choice in a
    30-foot-radius Sphere"."""
    cleric = _caster(5, 6, "mass-cure-wounds", class_slug="cleric", wisdom=16)
    handle, _ = _start([cleric, _ally(6, 5)], [_goblin("a", 5, 5)])
    preview = _previewed_then_submitted(
        handle, WIZ, _cast("mass-cure-wounds", target_id=ALLY, slot_level=5)
    )
    assert preview.affected_ids == (WIZ, ALLY)
    assert preview.spared_ids == ("mon:a",)


@pytest.mark.parametrize(
    ("spell_id", "slot_level", "spirit_affected"),
    [("sleep", 1, False), ("mass-cure-wounds", 5, True), ("fireball", 3, True)],
)
def test_a_summoned_ally_counts_as_the_casters_side(
    spell_id: str, slot_level: int, spirit_affected: bool
) -> None:
    """Summon Dragon: "The creature is an ally to you and your allies." """
    owner = "char:summoner"
    handle, live = _start(
        [
            summoner(
                zone_id=cell_id(5, 5),
                spells_known=["summon-dragon", spell_id],
                spell_slots={slot_level: 1},
            )
        ],
        [_goblin("a", 6, 6)],
        active_effects=(anchor_effect(owner),),
    )
    seat_summon(live, owner, zone_id=cell_id(5, 6), hp=50)
    [spirit] = live.summons
    preview = _previewed_then_submitted(
        handle, owner, _cast(spell_id, target_id="mon:a", slot_level=slot_level)
    )
    assert (spirit in preview.affected_ids) is spirit_affected
    assert (spirit in preview.spared_ids) is not spirit_affected


def test_a_cone_follows_the_direction() -> None:
    """Burning Hands: "Each creature in a 15-foot Cone" from its caster, whose
    own space "isn't included in the area of effect"."""
    handle, _ = _start(
        [_caster(5, 5, "burning-hands")], [_goblin("east", 7, 5), _goblin("west", 3, 5)]
    )
    preview = _previewed_then_submitted(
        handle, WIZ, _cast("burning-hands", direction=(-1, 0), slot_level=1)
    )
    assert (preview.origin, preview.direction) == (cell_id(5, 5), (-1, 0))
    assert preview.affected_ids == ("mon:west",)
    assert cell_id(5, 5) not in preview.cells


def test_a_feature_and_an_item_place_theirs() -> None:
    dragonborn = pc(species_slug="dragonborn", class_slug="fighter", character_level=5)
    breath = PlayerIntent(
        intent_type="use_feature",
        feature_id="breath-weapon",
        activity_id="dxCRYmNSSGp6L2yh",
        direction=(1, 0),
    )
    handle, _ = _start([dragonborn], [_goblin("a", 2, 0)])
    preview = _previewed_then_submitted(handle, "char:hero", breath)
    assert (preview.shape, preview.affected_ids) == ("cone", ("mon:a",))

    wand = "wand-of-fireballs"
    handle, _ = _start(
        [_caster(0, 5, equipment=(wand,), attuned_items=(wand,))], [_goblin("a", 8, 5)]
    )
    preview = _previewed_then_submitted(
        handle, WIZ, PlayerIntent(intent_type="use_item", item_id=wand, target_id="mon:a")
    )
    assert (preview.shape, preview.affected_ids) == ("sphere", ("mon:a",))


@pytest.mark.parametrize(
    "intent",
    [
        pytest.param(PlayerIntent(intent_type="dodge"), id="no area kind"),
        pytest.param(
            PlayerIntent(intent_type="attack", weapon_id="dagger", target_id="mon:a"), id="attack"
        ),
        pytest.param(_cast("hold-person", target_id="mon:a", slot_level=2), id="single target"),
        pytest.param(_cast("no-such-spell", target_id="mon:a"), id="unknown spell"),
        pytest.param(_cast("slow", target_ids=("mon:a",), slot_level=3), id="named creatures"),
        pytest.param(_cast("wind-wall", target_id="mon:a", slot_level=3), id="wall"),
        pytest.param(_cast("burning-hands", slot_level=1), id="unaimed cone"),
        pytest.param(_cast("fireball", target_id="mon:far", slot_level=3), id="out of range"),
        pytest.param(
            _cast("fireball", target_id="mon:a", slot_level=3, excluded_target_ids=(WIZ,)),
            id="exclusion where there is no choice",
        ),
        pytest.param(
            _cast("delayed-blast-fireball", target_id="mon:a", slot_level=7), id="formula"
        ),
        pytest.param(
            PlayerIntent(intent_type="use_feature", feature_id="breath-weapon", direction=(1, 0)),
            id="feature not granted",
        ),
    ],
)
def test_an_intent_that_places_no_area_previews_none(intent: PlayerIntent) -> None:
    handle, live = _start([_caster(0, 0)], [_goblin("a", 1, 0), _goblin("far", 35, 0)], width=40)
    assert _preview(handle, WIZ, intent) is None
    asyncio.run(submit_player_intent(handle, WIZ, intent))
    assert events(live, AreaTargeted) == []


def _assert_unknown_content(intent: PlayerIntent) -> None:
    """``intent`` previews nothing, and its submission is refused for content
    the dataset does not hold."""
    attuned = (intent.item_id,) if intent.item_id else ()
    handle, live = _start([_caster(0, 5, attuned_items=attuned)], [_goblin("a", 5, 5)])
    assert _preview(handle, WIZ, intent) is None
    asyncio.run(submit_player_intent(handle, WIZ, intent))
    assert [e.reason for e in events(live, CastFailed)] == ["unknown_content"]


@pytest.mark.parametrize(
    "intent",
    [
        pytest.param(_cast("no-such-spell", target_id="mon:a"), id="spell"),
        pytest.param(
            PlayerIntent(intent_type="use_item", item_id="no-such-item", target_id="mon:a"),
            id="item",
        ),
    ],
)
def test_unknown_content_previews_none(intent: PlayerIntent) -> None:
    _assert_unknown_content(intent)


def test_an_area_beside_a_spell_the_dataset_lacks_previews_none() -> None:
    """A host's Fireball that also casts a spell its loader does not hold: the
    engine refuses the whole cast, so the Sphere it could place is not shown."""
    loader = get_lib_loader()
    fireball, wand = loader.get_spell("fireball"), loader.get_item("wand-of-fireballs")
    assert fireball is not None
    assert wand is not None
    [cast] = [a for a in wand.activities if a.kind == "cast"]
    missing = cast.model_copy(
        update={"spell": cast.spell.model_copy(update={"uuid": "no-such-uuid"})}
    )
    broken = fireball.model_copy(update={"activities": [*fireball.activities, missing]})
    set_lib_loader_for_tests(MemoryAssetLoader(spells=[broken]))
    try:
        _assert_unknown_content(_cast("fireball", target_id="mon:a", slot_level=3))
    finally:
        set_lib_loader_for_tests(None)


def test_a_formula_that_reads_the_items_charges_previews_its_area() -> None:
    """Staff of Power, Retributive Strike: "Each other creature in the area"."""
    staff = "staff-of-power"
    handle, _ = _start([_caster(5, 5, attuned_items=(staff,)), _ally(6, 6)], [_goblin("a", 7, 5)])
    strike = PlayerIntent(intent_type="use_item", item_id=staff, activity_id="3CrTUVjWDAG17HYK")
    preview = _previewed_then_submitted(handle, WIZ, strike)
    assert (preview.shape, preview.size_ft) == ("emanation", 30)
    assert preview.affected_ids == (ALLY, "mon:a")


def test_it_answers_off_turn_and_with_nothing_left_to_pay() -> None:
    """The preview is about the area, not about whether the actor may act."""
    handle, live = _start(
        [_caster(0, 5, "fireball", initiative=5, spell_slots={}), _ally(9, 9)], [_goblin("a", 5, 5)]
    )
    assert live.current_actor_id == ALLY
    preview = _preview(handle, WIZ, _cast("fireball", target_id="mon:a", slot_level=3))
    assert preview is not None
    assert preview.affected_ids == (ALLY, "mon:a")


def test_an_unknown_actor_or_combat_and_an_ended_one_are_errors() -> None:
    handle, _ = _start([_caster(0, 5)], [_goblin("a", 5, 5)])
    intent = _cast("fireball", target_id="mon:a", slot_level=3)
    with pytest.raises(IntentRejectedError) as unknown:
        preview_area(handle, "char:nobody", intent)
    assert unknown.value.reason == "actor_not_in_initiative"
    with pytest.raises(UnknownHandleError):
        preview_area(replace(handle, handle_id="combat:none:0"), WIZ, intent)
    asyncio.run(end_combat(handle))
    with pytest.raises(IntentRejectedError) as ended:
        preview_area(handle, WIZ, intent)
    assert ended.value.reason == "combat_ended"


def test_asking_first_does_not_change_the_dice() -> None:
    logs = []
    for asks in (0, 3):
        handle, live = _start(
            [_caster(0, 5, "fireball"), _ally(6, 6)], [_goblin("a", 5, 5), _goblin("b", 6, 5)]
        )
        intent = _cast("fireball", target_id="mon:a", slot_level=3)
        for _ in range(asks):
            preview_area(handle, WIZ, intent)
        asyncio.run(submit_player_intent(handle, WIZ, intent))
        logs.append([e.model_dump() for e in live.event_log])
    assert logs[0] == logs[1]


# Refused for a formula the engine can't evaluate; a count of one, whose named
# target is the creature it affects ("a creature you can see"); Symbol's glyph,
# whose harm waits for whoever triggers it; Ice Knife, whose attack has one target and
# whose explosion the engine leaves to the host (``later_activities``); Spike Growth,
# whose thorns hurt only who moves through them later.
PLACES_NONE = {
    "delayed-blast-fireball",
    "ice-knife",
    "phantasmal-force",
    "spike-growth",
    "symbol",
}


def _area_spells() -> list[str]:
    loader = get_lib_loader()
    found = []
    for path in sorted(SPELLS.glob("*.json")):
        spell = loader.get_spell(path.stem)
        activity = area_activity(spell.activities) if spell is not None else None
        if activity is not None and area_template(activity) is not None:
            found.append(path.stem)
    return found


@pytest.mark.parametrize("spell_id", _area_spells())
def test_every_area_spell_previews_what_it_then_does(spell_id: str) -> None:
    """Each spell of the dataset with a template the engine places, beside a
    wall and in mixed company: the preview is the area the cast reports, and
    there is none exactly when the cast reports none."""
    spell = get_lib_loader().get_spell(spell_id)
    assert spell is not None
    handle, live = _start(
        [_caster(5, 5, spell_id), _ally(6, 6)],
        [_goblin("a", 6, 5), _goblin("b", 7, 5), _goblin("c", 6, 4)],
        wall_segments=[{"x1": 7, "y1": 4, "x2": 7, "y2": 5}],
    )
    intent = _cast(spell_id, target_id="mon:a", slot_level=spell.level or None)
    if _preview(handle, WIZ, intent) is not None:
        _previewed_then_submitted(handle, WIZ, intent)
        return
    asyncio.run(submit_player_intent(handle, WIZ, intent))
    assert events(live, AreaTargeted) == []
    assert spell_id in PLACES_NONE


def _item_activities() -> list[tuple[str, str]]:
    loader = get_lib_loader()
    return [
        (path.stem, activity.id)
        for path in sorted((SPELLS.parent / "items").glob("*.json"))
        if (item := loader.get_item(path.stem)) is not None
        for activity in item.activities
    ]


def test_every_item_activity_previews_what_its_use_then_does() -> None:
    """Each activity of each item of the dataset: a preview is the area the use
    reports, and a use that reports one was previewed."""
    placed = set()
    for item_id, activity_id in _item_activities():
        handle, live = _start(
            [_caster(5, 5, attuned_items=(item_id,)), _ally(6, 6)],
            [_goblin("a", 6, 5), _goblin("b", 7, 5), _goblin("c", 6, 4)],
            wall_segments=[{"x1": 7, "y1": 4, "x2": 7, "y2": 5}],
        )
        intent = PlayerIntent(
            intent_type="use_item",
            item_id=item_id,
            activity_id=activity_id,
            target_id="mon:a",
            direction=(1, 0),
        )
        preview = _preview(handle, WIZ, intent)
        asyncio.run(submit_player_intent(handle, WIZ, intent))
        areas = events(live, AreaTargeted)
        if preview is None:
            assert areas == [], (item_id, activity_id)
            continue
        [area] = areas
        assert (
            preview.shape,
            preview.size_ft,
            preview.origin,
            preview.direction,
            preview.affected_ids,
            preview.spared_ids,
        ) == (
            area.shape,
            area.size_ft,
            area.origin,
            area.direction,
            tuple(area.affected_ids),
            tuple(area.excluded_ids),
        ), (item_id, activity_id)
        placed.add(item_id)
    assert {"cloak-of-arachnida", "staff-of-power", "wand-of-fear", "wand-of-fireballs"} <= placed
