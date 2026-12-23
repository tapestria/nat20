"""The event contract of a submitted intent, for every ``IntentType``.

An accepted intent emits exactly one ``IntentSubmitted`` for its actor, before
any other event of the call; a refused one emits none. Every ``use_feature``
activity is held to the same contract by
``test_feature_activity_conformance.py``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any, get_args

import pytest
from dnd5e_srd_data.loader import BundledAssetLoader

from dnd5e_engine import CombatHandle, PlayerIntent
from dnd5e_engine.events import (
    ActorMoved,
    AttackFailed,
    AttackRolled,
    CastFailed,
    CheckRolled,
    CombatEvent,
    ConditionApplied,
    ConditionRemoved,
    DashTaken,
    IntentSubmitted,
    IntentType,
    MoveFailed,
    SpellCast,
)
from dnd5e_engine.lib_loader import set_lib_loader_for_tests
from dnd5e_engine.orchestrator import (
    IntentRejectedError,
    _emit,
    _get_live,
    _LiveCombat,
    _update_combatant,
    drain_pending_events,
    start_combat,
    submit_player_intent,
)
from dnd5e_engine.spatial import cell_id
from dnd5e_engine.specs import GridScene
from dnd5e_engine.types.conditions import ActiveCondition
from tests.c20_support import act, foe, monster_turn, pc, start

HERO = "char:hero"
FOE = "mon:foe"
SECOND_FOE = "mon:second"

Setup = Callable[[CombatHandle, _LiveCombat], None]


@pytest.fixture(autouse=True)
def _bundled_loader() -> Iterator[None]:
    set_lib_loader_for_tests(BundledAssetLoader())
    yield
    set_lib_loader_for_tests(None)


def _prone(handle: CombatHandle, live: _LiveCombat) -> None:
    _emit(live, ConditionApplied(target_id=HERO, condition="prone"))


def _grappled(handle: CombatHandle, live: _LiveCombat) -> None:
    """Grappled by the foe, against the escape DC a Grapple stores."""
    grapple = ActiveCondition(
        condition="grappled",
        source_entity_id="implied:grapple",
        scope="combat",
        save_dc=12,
    )
    _update_combatant(live, HERO, conditions=[grapple])


def _mark_and_kill_the_foe(handle: CombatHandle, live: _LiveCombat) -> None:
    """Hunter's Mark on the foe, which then drops to 0 Hit Points."""
    _submit(handle, intent_type="cast_spell", spell_id="hunters-mark", target_id=FOE)
    _update_combatant(live, FOE, hp_current=0, is_alive=False)
    # A new turn's Bonus Action: the cast spent this one's.
    _update_combatant(live, HERO, bonus_action_available=True)


@dataclass(frozen=True)
class Case:
    """An intent, the hero and scene it needs, and the events that must follow
    its ``IntentSubmitted``."""

    intent: dict[str, Any]
    hero: dict[str, Any] = field(default_factory=dict)
    scene: dict[str, Any] = field(default_factory=dict)
    setup: Setup | None = None
    then: tuple[type, ...] = ()
    reports: IntentType | None = None


ROGUE_2 = {"class_slug": "rogue", "character_level": 2}
COVER = {"cover_cells": {cell_id(0, 0): "three_quarters"}}

ACCEPTED: dict[str, Case] = {
    "attack": Case(
        {"intent_type": "attack", "weapon_id": "longsword", "target_id": FOE},
        then=(AttackRolled,),
    ),
    "cast_spell": Case(
        {"intent_type": "cast_spell", "spell_id": "fire-bolt", "target_id": FOE},
        hero={"class_slug": "wizard", "intelligence": 16, "spells_known": ["fire-bolt"]},
        then=(SpellCast, AttackRolled),
    ),
    "use_item": Case(
        {"intent_type": "use_item", "item_id": "potion-of-healing", "target_id": HERO}
    ),
    "move": Case(
        {"intent_type": "move", "target_zone_id": cell_id(0, 2)},
        then=(ActorMoved,),
    ),
    "dash": Case({"intent_type": "dash"}, then=(DashTaken,)),
    "dash-bonus-action": Case(
        {"intent_type": "dash", "use_bonus_action": True}, hero=ROGUE_2, then=(DashTaken,)
    ),
    "dodge": Case({"intent_type": "dodge"}),
    "disengage": Case({"intent_type": "disengage"}),
    "disengage-bonus-action": Case(
        {"intent_type": "disengage", "use_bonus_action": True}, hero=ROGUE_2
    ),
    "hide": Case({"intent_type": "hide"}, scene=COVER, then=(CheckRolled,)),
    "hide-bonus-action": Case(
        {"intent_type": "hide", "use_bonus_action": True},
        hero=ROGUE_2,
        scene=COVER,
        then=(CheckRolled,),
    ),
    "help": Case({"intent_type": "help", "target_id": FOE}),
    "ready": Case(
        {"intent_type": "ready", "spell_id": "shield", "reaction_trigger": "hit_by_attack"},
        hero={"class_slug": "wizard", "spells_known": ["shield"], "spell_slots": {1: 2}},
    ),
    "reaction": Case({"intent_type": "reaction"}),
    "move_mark": Case(
        {"intent_type": "move_mark", "target_id": SECOND_FOE},
        hero={
            "class_slug": "ranger",
            "spells_known": ["hunters-mark"],
            "spell_slots": {1: 2},
        },
        setup=_mark_and_kill_the_foe,
    ),
    "use_feature": Case(
        {"intent_type": "use_feature", "feature_id": "second-wind"},
        hero={"class_slug": "fighter", "character_level": 1},
    ),
    "use_feature-cunning-action-dash": Case(
        {
            "intent_type": "use_feature",
            "feature_id": "cunning-action",
            "activity_id": "NtS3iThuWWwm8O62",
        },
        hero=ROGUE_2,
        then=(DashTaken,),
        reports="dash",
    ),
    "pass": Case({"intent_type": "pass"}),
    "drop_concentration": Case({"intent_type": "drop_concentration"}),
    "grapple": Case({"intent_type": "grapple", "target_id": FOE}),
    "shove": Case({"intent_type": "shove", "target_id": FOE}),
    "stand_up": Case({"intent_type": "stand_up"}, setup=_prone, then=(ConditionRemoved,)),
    "escape_grapple": Case({"intent_type": "escape_grapple"}, setup=_grappled, then=(CheckRolled,)),
}


def _submit(handle: CombatHandle, **intent: Any) -> None:
    asyncio.run(submit_player_intent(handle, actor_id=HERO, intent=PlayerIntent(**intent)))


def _start(
    hero: dict[str, Any] | None = None, scene: dict[str, Any] | None = None, **foe_fields: Any
) -> tuple[CombatHandle, _LiveCombat]:
    """The hero at 0,0 (acting first), a foe 5 feet away and a second one 10
    feet from the hero."""
    second = foe(entity_id=SECOND_FOE, name="Second", zone_id=cell_id(2, 0))
    result = asyncio.run(
        start_combat(
            session_id="intent-contract",
            party=[pc(**(hero or {}))],
            encounter=[foe(**foe_fields), second],
            grid_scene=GridScene(width=20, height=10, **(scene or {})),
            rng_seed=1,
        )
    )
    return result.handle, _get_live(result.handle)


def _drained(handle: CombatHandle, **intent: Any) -> list[CombatEvent]:
    """What a host drains after submitting ``intent``."""
    drain_pending_events(handle)
    _submit(handle, **intent)
    return drain_pending_events(handle)


def test_every_intent_type_has_a_case() -> None:
    """A new ``IntentType`` must join the table, so none escapes the contract."""
    assert {case.intent["intent_type"] for case in ACCEPTED.values()} == set(get_args(IntentType))


@pytest.mark.parametrize("case", ACCEPTED.values(), ids=ACCEPTED.keys())
def test_an_accepted_intent_is_submitted_once_and_first(case: Case) -> None:
    handle, live = _start(case.hero, case.scene)
    if case.setup is not None:
        case.setup(handle, live)
    new = _drained(handle, **case.intent)
    [submitted] = [e for e in new if isinstance(e, IntentSubmitted) and e.actor_id == HERO]
    assert new[0] is submitted
    assert submitted.intent_type == (case.reports or case.intent["intent_type"])
    assert not any(isinstance(e, (AttackFailed, CastFailed, MoveFailed)) for e in new)
    assert tuple(type(e) for e in new[1 : 1 + len(case.then)]) == case.then


def test_a_dash_is_the_same_two_events_however_it_is_paid() -> None:
    """Cunning Action's Dash through ``use_feature`` and through
    ``use_bonus_action`` emit the same events; the Action's Dash differs only in
    ``budget_consumed``."""
    by_feature = _drained(_start(ROGUE_2)[0], **ACCEPTED["use_feature-cunning-action-dash"].intent)
    by_flag = _drained(_start(ROGUE_2)[0], intent_type="dash", use_bonus_action=True)
    by_action = _drained(_start(ROGUE_2)[0], intent_type="dash")
    assert by_feature == by_flag
    assert by_feature == [
        IntentSubmitted(actor_id=HERO, intent_type="dash"),
        DashTaken(actor_id=HERO, doubled_movement_remaining=60, budget_consumed="bonus_action"),
    ]
    assert by_action == [
        IntentSubmitted(actor_id=HERO, intent_type="dash"),
        DashTaken(actor_id=HERO, doubled_movement_remaining=60, budget_consumed="action"),
    ]


def test_a_move_is_submitted_before_the_opportunity_attack_it_provokes() -> None:
    """The reactor's own ``IntentSubmitted`` follows the mover's: one each."""
    handle, _ = _start(hp_current=500, attack_bonus=5, damage_dice="1d4")
    new = _drained(handle, intent_type="move", target_zone_id=cell_id(0, 4))
    submitted = [(e.actor_id, e.intent_type) for e in new if isinstance(e, IntentSubmitted)]
    assert submitted == [(HERO, "move"), (FOE, "reaction")]
    assert new[0] == IntentSubmitted(actor_id=HERO, intent_type="move")
    assert any(isinstance(e, AttackRolled) and e.is_opportunity_attack for e in new)


@pytest.mark.parametrize(
    ("intent", "failure"),
    [
        ({"intent_type": "move", "target_zone_id": cell_id(19, 9)}, MoveFailed),
        ({"intent_type": "move", "target_zone_id": cell_id(1, 0)}, MoveFailed),
        ({"intent_type": "move_mark", "target_id": FOE}, CastFailed),
        ({"intent_type": "use_feature", "feature_id": "rage"}, CastFailed),
        ({"intent_type": "attack", "weapon_id": "dagger", "target_id": "mon:far"}, AttackFailed),
    ],
    ids=["move-too-far", "move-occupied", "move_mark", "use_feature", "attack-out-of-range"],
)
def test_an_intent_refused_with_an_event_emits_only_that_event(
    intent: dict[str, Any], failure: type
) -> None:
    result = asyncio.run(
        start_combat(
            session_id="intent-contract-refused",
            party=[pc()],
            encounter=[foe(), foe(entity_id="mon:far", name="Far", zone_id=cell_id(19, 0))],
            grid_scene=GridScene(width=20, height=10),
            rng_seed=1,
        )
    )
    assert [type(e) for e in _drained(result.handle, **intent)] == [failure]


@pytest.mark.parametrize(
    "intent",
    [
        {"intent_type": "dash", "use_bonus_action": True},
        {"intent_type": "disengage", "use_bonus_action": True},
        {"intent_type": "hide"},
        {"intent_type": "stand_up"},
        {"intent_type": "escape_grapple"},
        {"intent_type": "help", "target_id": "mon:nobody"},
    ],
    ids=lambda intent: intent["intent_type"],
)
def test_an_intent_refused_by_raising_emits_nothing(intent: dict[str, Any]) -> None:
    handle, _ = _start()
    drain_pending_events(handle)
    with pytest.raises(IntentRejectedError):
        _submit(handle, **intent)
    assert drain_pending_events(handle) == []


WIZARD = {
    "class_slug": "wizard",
    "spells_known": ["magic-missile", "detect-magic", "fire-bolt", "guiding-bolt"],
    "spell_slots": {1: 1},
}


@pytest.mark.parametrize(
    ("intent", "reason"),
    [
        ({"intent_type": "attack", "target_id": FOE}, "no_attack"),
        ({"intent_type": "attack", "weapon_id": "no-such", "target_id": FOE}, "no_attack"),
        ({"intent_type": "attack", "weapon_id": "flame-tongue", "target_id": FOE}, "no_attack"),
        ({"intent_type": "cast_spell", "target_id": FOE}, "unknown_content"),
        ({"intent_type": "use_item"}, "unknown_content"),
        (
            {"intent_type": "use_item", "item_id": "potion-of-healing", "activity_id": "no-such"},
            "unknown_content",
        ),
        (
            {"intent_type": "cast_spell", "spell_id": "magic-missile", "slot_level": 2},
            "no_slot",
        ),
        (
            {"intent_type": "cast_spell", "spell_id": "magic-missile", "slot_level": 0},
            "no_slot",
        ),
        ({"intent_type": "cast_spell", "spell_id": "fire-bolt", "slot_level": 1}, "no_slot"),
        (
            {"intent_type": "cast_spell", "spell_id": "detect-magic", "as_ritual": True},
            "ritual_in_combat",
        ),
        (
            {"intent_type": "cast_spell", "spell_id": "magic-missile", "target_ids": [FOE] * 4},
            "target_invalid",
        ),
        (
            {"intent_type": "cast_spell", "spell_id": "magic-missile", "target_ids": ["mon:no"]},
            "target_invalid",
        ),
    ],
)
def test_an_intent_that_could_not_resolve_costs_nothing(
    intent: dict[str, Any], reason: str
) -> None:
    """One failure event, and the hero still has its Action, its slot and its
    turn."""
    handle, live = _start(WIZARD)
    hero = next(c for c in live.initiative if c.entity_id == HERO)
    [failure] = _drained(handle, **intent)
    assert isinstance(failure, (AttackFailed, CastFailed))
    assert failure.reason == reason
    assert next(c for c in live.initiative if c.entity_id == HERO) == hero
    assert live.current_actor_id == HERO
    assert live.spell_slots_by_entity[HERO] == {1: 1}


def test_an_accepted_cast_that_fails_is_submitted_then_failed() -> None:
    """Accepted is not successful: SRD 5.2 Counterspell wastes the action of the
    spell it stops, so ``CastFailed`` follows ``IntentSubmitted``."""
    abjurer = pc(
        entity_id="char:abjurer",
        class_slug="wizard",
        intelligence=30,
        initiative=30,
        spells_known=["counterspell"],
        spell_slots={3: 1},
        zone_id=cell_id(0, 1),
    )
    caster = pc(**WIZARD, constitution=1)
    handle, _ = start([abjurer, caster], seed=1)
    act(
        handle,
        "char:abjurer",
        intent_type="ready",
        spell_id="counterspell",
        slot_level=3,
        reaction_trigger="cast_spell",
    )
    new = _drained(handle, intent_type="cast_spell", spell_id="magic-missile", target_id=FOE)
    own = [e for e in new if getattr(e, "actor_id", None) == HERO]
    assert [type(e) for e in own[:2]] == [IntentSubmitted, CastFailed]
    assert own[1].reason == "countered"


def test_a_monster_turn_is_submitted_once_after_its_movement() -> None:
    """A monster's ``IntentSubmitted`` names what its turn came to, so it
    follows the Dash and the walk that decided it."""
    # The cell beside the hero is 60 ft from the foe: within one Dash.
    handle, _ = _start({"zone_id": cell_id(14, 0)}, attack_bonus=5, damage_dice="1d4")
    _submit(handle, intent_type="pass")
    drain_pending_events(handle)
    monster_turn(handle)
    own = [e for e in drain_pending_events(handle) if getattr(e, "actor_id", None) == FOE]
    assert own[0] == DashTaken(
        actor_id=FOE, doubled_movement_remaining=60, budget_consumed="action"
    )
    kinds = [type(e) for e in own if isinstance(e, (ActorMoved, IntentSubmitted))]
    assert kinds == [ActorMoved] * (len(kinds) - 1) + [IntentSubmitted]
    assert len(kinds) > 1
