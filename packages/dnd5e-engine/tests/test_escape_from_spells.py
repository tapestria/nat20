"""The action a spell's text gives against it: the held creature's own, through
``escape_grapple``, or that of somebody beside it, through ``help``."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from dnd5e_srd_data import BundledAssetLoader

from dnd5e_engine import CombatHandle, IntentRejectedError, get_live
from dnd5e_engine.events import (
    CheckRolled,
    ConditionRemoved,
    DamageApplied,
    EffectExpired,
    IntentSubmitted,
    SaveRolled,
)
from dnd5e_engine.lib_loader import set_lib_loader_for_tests
from dnd5e_engine.orchestrator import _LiveCombat
from dnd5e_engine.spatial import cell_id
from dnd5e_engine.testing import emit, rng_factory
from dnd5e_engine.views import WayOut
from tests.c21_support import act, combatant, events, foe, monster_turn, pc, start
from tests.test_spells_repeat_their_save import Dice

WIZ, FOE, BROM, NIA = "char:wiz", "mon:foe", "char:brom", "char:nia"
SRD = BundledAssetLoader()
ATHLETICS = ("str", "athletics", 18)


@pytest.fixture(autouse=True)
def _bundled_loader() -> Iterator[None]:
    set_lib_loader_for_tests(SRD)
    yield
    set_lib_loader_for_tests(None)


def _cast(
    spell: str,
    target: str = FOE,
    *,
    foe_at: tuple[int, int] = (6, 0),
    slug: str | None = None,
    heroes: tuple[Any, ...] = (),
) -> tuple[CombatHandle, _LiveCombat, Dice]:
    """A Wizard 17 with a spell save DC of 18 at 0,0 casts ``spell`` at ``target``, who
    rolls a 1 on its save. The foe stands 30 feet away."""
    level = SRD.get_spell(spell).level  # type: ignore[union-attr]
    dice = Dice()
    wizard = pc(
        WIZ,
        class_slug="wizard",
        character_level=17,
        intelligence=18,
        hp_current=400,
        hp_max=400,
        spells_known=[spell],
        spell_slots={level: 2},
    )
    enemy = foe(ac=11, zone_id=cell_id(*foe_at), monster_template_slug=slug)
    with rng_factory(lambda _: dice):
        handle, live = start([wizard, *heroes], seed=1, encounter=[enemy])
    act(
        handle,
        WIZ,
        intent_type="cast_spell",
        spell_id=spell,
        slot_level=level,
        target_id=target,
    )
    return handle, live, dice


def _escapes(live: _LiveCombat) -> list[tuple[str, str | None]]:
    return [
        (e.actor_id, e.spell_id)
        for e in events(live, IntentSubmitted)
        if e.intent_type == "escape_grapple"
    ]


def _names(live: _LiveCombat, entity_id: str) -> set[str]:
    return {e.name for e in live.active_effects.get(entity_id, [])}


# ── a hero ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("spell", ["black-tentacles", "entangle", "web"])
def test_a_restrained_hero_gets_free_with_an_action(spell: str) -> None:
    """SRD 5.2 Entangle: "A Restrained target can take an action to make a Strength
    (Athletics) check against your spell save DC. On a success, it frees itself from the
    grasping plants and is no longer Restrained by them"."""
    brom = pc(BROM, zone_id=cell_id(5, 5), initiative=15, strength=10)
    handle, live, dice = _cast(spell, BROM, heroes=(brom,))
    assert "restrained" in live.active_conditions[BROM]
    [way] = get_live(handle).ways_out_by_entity[BROM]
    assert way == WayOut(spell, *ATHLETICS, by_itself=True, by_others=False)

    dice.face = 17
    act(handle, BROM, intent_type="escape_grapple")
    assert "restrained" in live.active_conditions[BROM]
    monster_turn(handle)
    act(handle, WIZ, intent_type="pass")

    dice.face = 18
    act(handle, BROM, intent_type="escape_grapple")
    assert _escapes(live) == [(BROM, spell)] * 2
    checks = events(live, CheckRolled)
    assert [(c.ability, c.skill, c.dc, c.succeeded) for c in checks] == [
        ("str", "athletics", 18, False),
        ("str", "athletics", 18, True),
    ]
    assert "restrained" not in live.active_conditions[BROM]
    assert [e.condition for e in events(live, ConditionRemoved)] == ["restrained"]
    assert [e.reason for e in events(live, EffectExpired) if e.target_id == BROM] == ["freed"]
    assert BROM not in get_live(handle).ways_out_by_entity
    # The plants, the webs and the tentacles are still there.
    assert combatant(live, WIZ).concentration_effect_id == f"effect:{spell}"


def test_an_escape_is_refused_when_nothing_holds_the_hero() -> None:
    brom = pc(BROM, zone_id=cell_id(5, 5), initiative=15)
    handle, live, _ = _cast("hold-monster", heroes=(brom,))
    with pytest.raises(IntentRejectedError, match="nothing to escape"):
        act(handle, BROM, intent_type="escape_grapple")
    assert combatant(live, BROM).action_available


def test_a_spell_without_an_action_against_it_gives_none() -> None:
    """SRD 5.2 Slow repeats its save and says nothing of an action."""
    brom = pc(BROM, zone_id=cell_id(5, 5), initiative=15)
    handle, _, _ = _cast("slow", BROM, heroes=(brom,))
    assert get_live(handle).ways_out_by_entity == {}
    with pytest.raises(IntentRejectedError, match="nothing to escape"):
        act(handle, BROM, intent_type="escape_grapple")


def test_a_grapple_comes_before_a_spell() -> None:
    brom = pc(BROM, zone_id=cell_id(5, 5), initiative=10)
    nia = pc(NIA, zone_id=cell_id(5, 4), initiative=15)
    handle, live, dice = _cast("web", BROM, heroes=(brom, nia))
    act(handle, NIA, intent_type="grapple", target_id=BROM)
    ways = get_live(handle).ways_out_by_entity[BROM]
    assert [(w.spell_id, w.dc) for w in ways] == [(None, 10), ("web", 18)]
    dice.face = 20
    act(handle, BROM, intent_type="escape_grapple")
    assert live.active_conditions[BROM] == {"restrained"}
    assert _escapes(live) == [(BROM, None)]


def test_a_dancer_repeats_its_save_with_an_action() -> None:
    """SRD 5.2 Irresistible Dance: "On each of its turns, the target can take an action to
    collect itself and repeat the save, ending the spell on itself on a success"."""
    brom = pc(BROM, zone_id=cell_id(5, 5), initiative=15)
    handle, live, dice = _cast("irresistible-dance", BROM, heroes=(brom,))
    [way] = get_live(handle).ways_out_by_entity[BROM]
    assert way == WayOut("irresistible-dance", "wis", None, 18, by_itself=True, by_others=False)
    dice.face = 20
    act(handle, BROM, intent_type="escape_grapple")
    [save] = [e for e in events(live, SaveRolled) if e.cause == "repeat"]
    assert (save.ability, save.dc, save.succeeded) == ("wis", 18, True)
    assert "charmed" not in live.active_conditions[BROM]
    assert combatant(live, WIZ).concentration_effect_id is None


def test_maze_asks_for_its_check_later_and_not_at_the_cast() -> None:
    """SRD 5.2 Maze: "The target can take a Study action to try to escape. When it does so,
    it makes a DC 20 Intelligence (Investigation) check. If it succeeds, it escapes, and
    the spell ends"."""
    brom = pc(BROM, zone_id=cell_id(5, 5), initiative=15, intelligence=10)
    handle, live, dice = _cast("maze", BROM, heroes=(brom,))
    assert events(live, CheckRolled) == []
    assert "Banished" in _names(live, BROM)
    dice.face = 20
    act(handle, BROM, intent_type="escape_grapple")
    [check] = events(live, CheckRolled)
    assert (check.ability, check.skill, check.dc) == ("int", "investigation", 20)
    assert "Banished" not in _names(live, BROM)
    assert combatant(live, WIZ).concentration_effect_id is None


# ── a creature the engine plays ─────────────────────────────────────────────


@pytest.mark.parametrize("spell", ["black-tentacles", "entangle", "web"])
def test_a_held_foe_that_reaches_nobody_tries_to_get_free(spell: str) -> None:
    handle, live, dice = _cast(spell, slug="brown-bear")
    monster_turn(handle)
    assert _escapes(live) == [(FOE, spell)]
    assert "restrained" in live.active_conditions[FOE]

    act(handle, WIZ, intent_type="pass")
    dice.face = 20
    before = live.actor_zone[FOE]
    monster_turn(handle)
    assert _escapes(live) == [(FOE, spell)] * 2
    assert "restrained" not in live.active_conditions[FOE]
    # Free, it uses its movement.
    assert live.actor_zone[FOE] != before


def test_a_held_foe_next_to_somebody_fights() -> None:
    handle, live, _ = _cast("entangle", slug="brown-bear", foe_at=(1, 0))
    monster_turn(handle)
    assert _escapes(live) == []
    assert events(live, IntentSubmitted)[-1].intent_type == "attack"


def test_a_foe_in_a_maze_looks_for_the_way_out() -> None:
    handle, live, _ = _cast("maze", slug="brown-bear", foe_at=(1, 0))
    monster_turn(handle)
    assert _escapes(live) == [(FOE, "maze")]


def test_a_dancing_foe_that_can_harm_nobody_collects_itself() -> None:
    """Charmed by the only hero there is, it has nobody to attack."""
    handle, live, _ = _cast("irresistible-dance", slug="brown-bear")
    monster_turn(handle)
    assert _escapes(live) == [(FOE, "irresistible-dance")]
    assert [e.cause for e in events(live, SaveRolled)] == ["activity", "repeat"]


# ── somebody beside it ──────────────────────────────────────────────────────


@pytest.mark.parametrize("spell", ["eyebite", "hypnotic-pattern"])
def test_help_wakes_an_ally(spell: str) -> None:
    """SRD 5.2 Hypnotic Pattern: "The spell ends for an affected creature if it takes any
    damage or if someone else uses an action to shake the creature out of its stupor"."""
    brom = pc(BROM, zone_id=cell_id(5, 5), initiative=10)
    nia = pc(NIA, zone_id=cell_id(4, 4), initiative=15)
    handle, live, _ = _cast(spell, BROM, heroes=(brom, nia))
    # The pattern's Cube catches Nia too; here it is Brom's alone.
    if NIA in get_live(handle).ways_out_by_entity:
        emit(live, DamageApplied(target_id=NIA, amount=1, damage_type="fire", is_overkill=False))
    [way] = get_live(handle).ways_out_by_entity[BROM]
    assert way == WayOut(spell, None, None, None, by_itself=False, by_others=True)
    act(handle, NIA, intent_type="help", target_id=BROM)
    assert events(live, CheckRolled) == []
    assert not live.active_conditions[BROM] & {"incapacitated", "unconscious", "charmed"}
    freed = events(live, EffectExpired)[-1]
    assert (freed.target_id, freed.reason) == (BROM, "freed")
    assert live.help_grants == {}


def test_help_on_a_sleeping_foe_does_not_wake_it() -> None:
    nia = pc(NIA, zone_id=cell_id(5, 0), initiative=15)
    handle, live, _ = _cast("sleep", heroes=(nia,))
    if NIA in get_live(handle).ways_out_by_entity:
        emit(live, DamageApplied(target_id=NIA, amount=1, damage_type="fire", is_overkill=False))
    act(handle, NIA, intent_type="help", target_id=FOE)
    assert "incapacitated" in live.active_conditions[FOE]
    assert live.help_grants == {FOE: [NIA]}


def test_an_ally_makes_the_check_against_ensnaring_vines() -> None:
    """SRD 5.2 Ensnaring Strike: "The target or a creature within reach of it can take an
    action to make a Strength (Athletics) check against your spell save DC. On a success,
    the spell ends"."""
    ranger = pc(
        WIZ,
        class_slug="ranger",
        character_level=5,
        wisdom=18,
        spells_known=["ensnaring-strike"],
        spell_slots={1: 2},
        zone_id=cell_id(4, 0),
    )
    brom = pc(BROM, zone_id=cell_id(5, 0), initiative=15, hp_max=200, hp_current=200)
    nia = pc(NIA, zone_id=cell_id(5, 1), initiative=10, strength=20)
    dice = Dice()
    with rng_factory(lambda _: dice):
        handle, live = start([ranger, brom, nia], seed=1, encounter=[foe(zone_id=cell_id(9, 9))])
    dice.next = [19]
    act(handle, WIZ, intent_type="attack", weapon_id="longsword", target_id=BROM)
    act(
        handle,
        WIZ,
        intent_type="cast_spell",
        spell_id="ensnaring-strike",
        slot_level=1,
        target_id=BROM,
    )
    [way] = get_live(handle).ways_out_by_entity[BROM]
    assert (way.spell_id, way.by_itself, way.by_others) == ("ensnaring-strike", True, True)
    if live.current_actor_id == WIZ:
        act(handle, WIZ, intent_type="pass")
    act(handle, BROM, intent_type="pass")
    dice.face = 10
    act(handle, NIA, intent_type="help", target_id=BROM)
    [check] = events(live, CheckRolled)
    assert (check.actor_id, check.roll_total, check.succeeded) == (NIA, 15, True)
    assert BROM not in get_live(handle).ways_out_by_entity
    assert "restrained" not in live.active_conditions[BROM]
