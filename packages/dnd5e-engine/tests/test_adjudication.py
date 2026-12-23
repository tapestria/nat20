"""``adjudicate``: what the host decides in a running combat, and what follows."""

from __future__ import annotations

import pytest

from dnd5e_engine import (
    Adjudication,
    EncounterMemberSpec,
    GridScene,
    IntentRejectedError,
    PartyMemberSpec,
    PlayerIntent,
    adjudicate,
    drain_pending_events,
    get_live,
    start_combat,
    submit_player_intent,
)
from tests.e2e.harness import cell, run_async

HERO = PartyMemberSpec(
    entity_id="char:hero",
    name="Hero",
    initiative=20,
    hp_current=20,
    hp_max=30,
    zone_id=cell(0, 0),
)


def _foe(template: str, hp: int) -> EncounterMemberSpec:
    return EncounterMemberSpec(
        entity_id="mon:foe",
        entity_type="Monster",
        name="Foe",
        monster_template_slug=template,
        initiative=1,
        hp_current=hp,
        hp_max=hp,
        zone_id=cell(5, 0),
    )


def _start(template: str = "ogre", hp: int = 40):
    start = run_async(
        start_combat(
            session_id=f"adjudication-{template}-{hp}",
            party=[HERO],
            encounter=[_foe(template, hp)],
            grid_scene=GridScene(width=10, height=10),
            rng_seed=3,
        )
    )
    drain_pending_events(start.handle)
    return start.handle


def _rule(handle, kind: str, target: str = "mon:foe", **fields):
    adjudicate(handle, Adjudication(target_id=target, kind=kind, reason="A beam falls.", **fields))
    return drain_pending_events(handle)


def test_an_adjudication_is_named_before_what_it_does():
    handle = _start()
    events = _rule(handle, "damage", amount=9, damage_type="bludgeoning")
    assert [e.type for e in events] == ["adjudicated", "damage_applied"]
    assert events[0].reason == "A beam falls."
    assert events[1].source_id == "adjudication"
    assert get_live(handle).tracked_hp["mon:foe"] == 31


def test_damage_meets_the_creatures_own_defenses_and_can_kill():
    immune = _start("skeleton", 13)
    _rule(immune, "damage", amount=50, damage_type="poison")
    assert get_live(immune).tracked_hp["mon:foe"] == 13
    events = _rule(immune, "damage", amount=50, damage_type="fire")
    assert "death" in [e.type for e in events]
    assert "mon:foe" in get_live(immune).dead_ids


def test_healing_stops_at_the_maximum():
    handle = _start()
    _rule(handle, "healing", "char:hero", amount=99)
    assert get_live(handle).tracked_hp["char:hero"] == 30


def test_a_condition_starts_binds_and_ends():
    handle = _start()
    _rule(handle, "condition", "char:hero", condition="stunned")
    with pytest.raises(IntentRejectedError) as exc:
        run_async(submit_player_intent(handle, "char:hero", PlayerIntent(intent_type="dodge")))
    assert exc.value.reason == "actor_incapacitated"
    _rule(handle, "end_condition", "char:hero", condition="stunned")
    run_async(submit_player_intent(handle, "char:hero", PlayerIntent(intent_type="dodge")))


@pytest.mark.parametrize(
    ("template", "fields"),
    [
        ("skeleton", {"kind": "condition", "condition": "poisoned"}),
        ("ogre", {"kind": "end_condition", "condition": "prone"}),
        ("ogre", {"kind": "healing", "amount": 5, "target": "mon:nobody"}),
    ],
)
def test_an_adjudication_that_cannot_be_changes_nothing(template, fields):
    handle = _start(template)
    with pytest.raises(IntentRejectedError) as exc:
        _rule(handle, **fields)
    assert exc.value.reason == "target_invalid"
    assert drain_pending_events(handle) == []


def test_an_adjudication_names_what_it_changes():
    with pytest.raises(ValueError, match="needs a damage_type"):
        Adjudication(target_id="mon:foe", kind="damage", amount=3, reason="x")
    with pytest.raises(ValueError, match="needs a condition"):
        Adjudication(target_id="mon:foe", kind="condition", reason="x")
