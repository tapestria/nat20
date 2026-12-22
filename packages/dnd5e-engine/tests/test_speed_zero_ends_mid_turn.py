"""Speed 0 ending during a creature's own turn gives its movement back.

The bundled SRD 5.2 condition text ties Speed 0 to the condition. Unconscious,
Grappled, Restrained, Paralyzed and Petrified each say, "While you have the ...
condition": "Your Speed is 0 and can't increase." Unconscious adds: "When this
condition ends, you remain Prone." Prone: "spend an amount of movement equal to
half your Speed (round down) to right yourself".

So a creature freed on its own turn has its Speed for the rest of that turn,
less the movement it already spent.
"""

from __future__ import annotations

import random
from typing import Any

import pytest

from dnd5e_engine import ActiveEffect, CombatHandle
from dnd5e_engine.events import (
    ActorMoved,
    ConditionApplied,
    ConditionRemoved,
    DeathSaveRolled,
    EffectExpired,
    HealingApplied,
    MoveFailed,
)
from dnd5e_engine.orchestrator import IntentRejectedError, _emit, _LiveCombat, _update_combatant
from dnd5e_engine.spatial import cell_id
from dnd5e_engine.testing import rng_factory
from tests.c21_support import act, combatant, events, foe, monster_turn, pc, start

_HERO = "char:hero"
_FAR = cell_id(9, 9)


def _d20_shows(face: int) -> type[random.Random]:
    class _Rigged(random.Random):
        def randint(self, a: int, b: int) -> int:
            return face if (a, b) == (1, 20) else super().randint(a, b)

    return _Rigged


def _start(*effects: ActiveEffect, d20: int = 10, **hero: Any) -> tuple[CombatHandle, _LiveCombat]:
    """The hero's turn opens the combat; the foe is out of everyone's reach."""
    with rng_factory(_d20_shows(d20)):
        return start(
            [pc(**hero)], seed=1, encounter=[foe(zone_id=_FAR)], active_effects=list(effects)
        )


def _status(condition: str, origin: str = "cast:test:mon:foe") -> ActiveEffect:
    return ActiveEffect(
        id=f"effect:{condition}",
        name=condition.title(),
        origin=origin,
        target_id=_HERO,
        statuses=[condition],
    )


def _expire(live: _LiveCombat, effect: ActiveEffect) -> None:
    _emit(
        live,
        EffectExpired(
            effect_id=effect.id, target_id=_HERO, origin=effect.origin, reason="duration"
        ),
    )


def _movement(live: _LiveCombat, entity_id: str = _HERO) -> int:
    return combatant(live, entity_id).movement_remaining


def test_a_natural_20_death_save_lets_the_character_stand_up_and_move() -> None:
    handle, live = _start(d20=20, hp_current=0)
    [save] = events(live, DeathSaveRolled)
    assert save.outcome == "crit_success"
    hero = combatant(live)
    assert (hero.hp_current, hero.movement_remaining) == (1, 30)
    assert [c.condition for c in hero.conditions] == ["prone"]

    act(handle, _HERO, intent_type="stand_up")
    assert combatant(live).conditions == []
    assert _movement(live) == 15
    act(handle, _HERO, intent_type="move", target_zone_id=cell_id(3, 0))
    assert [e.distance_ft for e in events(live, ActorMoved)] == [15]
    assert _movement(live) == 0
    act(handle, _HERO, intent_type="move", target_zone_id=cell_id(4, 0))
    assert [e.reason for e in events(live, MoveFailed)] == ["insufficient_movement"]


@pytest.mark.parametrize("d20", [1, 9, 10])
def test_any_other_death_save_leaves_the_character_without_movement(d20: int) -> None:
    _, live = _start(d20=d20, hp_current=0)
    assert len(events(live, DeathSaveRolled)) == 1
    assert _movement(live) == 0


def test_the_woken_character_gets_its_effective_speed_not_its_base_speed() -> None:
    """SRD 5.2 Exhaustion: Speed is reduced by 5 feet times the level."""
    _, live = _start(_status("exhaustion"), d20=20, hp_current=0)
    assert combatant(live).hp_current == 1
    assert _movement(live) == 25


def test_a_natural_20_does_not_lift_another_effects_speed_0() -> None:
    grip = _status("restrained")
    handle, live = _start(grip, d20=20, hp_current=0)
    assert combatant(live).hp_current == 1
    assert _movement(live) == 0
    with pytest.raises(IntentRejectedError) as refused:
        act(handle, _HERO, intent_type="stand_up")
    assert refused.value.reason == "speed_zero"
    _expire(live, grip)
    assert _movement(live) == 30


def test_healing_above_0_on_its_own_turn_gives_the_movement_back() -> None:
    handle, live = _start(hp_current=0)
    assert _movement(live) == 0
    _emit(live, HealingApplied(target_id=_HERO, amount=5))
    assert _movement(live) == 30
    act(handle, _HERO, intent_type="stand_up")
    assert _movement(live) == 15


def test_regeneration_gives_a_knocked_out_troll_its_movement_back() -> None:
    with rng_factory(_d20_shows(10)):
        handle, live = start(
            [pc()],
            seed=1,
            encounter=[foe(monster_template_slug="troll", hp_current=1, hp_max=94)],
        )
    act(
        handle,
        _HERO,
        intent_type="attack",
        weapon_id="longsword",
        target_id="mon:foe",
        knock_out=True,
    )
    assert live.knocked_out_ids == {"mon:foe"}
    assert _movement(live, "mon:foe") == 0
    seen: list[int] = []
    live.event_listeners.append(
        lambda e: (
            seen.append(_movement(live, "mon:foe")) if isinstance(e, ConditionApplied) else None
        )
    )
    monster_turn(handle)
    assert seen == [combatant(live, "mon:foe").base_speed]


def test_escaping_a_grapple_with_an_action_left_gives_the_movement_back() -> None:
    """Action Surge keeps the turn open past the escape's Action."""
    with rng_factory(_d20_shows(10)):
        handle, live = start(
            [
                pc("char:brute", strength=18, zone_id=cell_id(1, 0)),
                pc(initiative=10, class_slug="fighter", character_level=2),
            ],
            seed=1,
            encounter=[foe(zone_id=_FAR)],
        )
    act(handle, "char:brute", intent_type="grapple", target_id=_HERO)
    assert "grappled" in {c.condition for c in combatant(live).conditions}
    assert _movement(live) == 0
    _update_combatant(live, _HERO, strength=30)  # the escape check now succeeds
    act(handle, _HERO, intent_type="use_feature", feature_id="action-surge")
    act(handle, _HERO, intent_type="escape_grapple")
    assert combatant(live).conditions == []
    assert live.current_actor_id == _HERO
    act(handle, _HERO, intent_type="move", target_zone_id=cell_id(0, 6))
    assert [e.distance_ft for e in events(live, ActorMoved)] == [30]


@pytest.mark.parametrize(
    "condition", ["grappled", "restrained", "paralyzed", "petrified", "unconscious"]
)
def test_a_speed_0_effect_that_ends_mid_turn_gives_the_movement_back(condition: str) -> None:
    effect = _status(condition)
    _, live = _start(effect)
    assert _movement(live) == 0
    _expire(live, effect)
    assert _movement(live) == 30


def test_movement_already_spent_is_not_given_back() -> None:
    handle, live = _start()
    act(handle, _HERO, intent_type="move", target_zone_id=cell_id(2, 0))
    assert _movement(live) == 20
    for _ in range(2):
        _emit(live, ConditionApplied(target_id=_HERO, condition="paralyzed"))
        assert _movement(live) == 0
        _emit(live, ConditionRemoved(target_id=_HERO, condition="paralyzed"))
        assert _movement(live) == 20


@pytest.mark.parametrize("condition", ["grappled", "poisoned"])
def test_a_condition_gained_after_a_dash_keeps_the_dashs_movement(condition: str) -> None:
    """A Dash adds the creature's Speed to its movement. Speed 0 withholds
    what is left of both, and a condition that leaves Speed alone takes none."""
    handle, live = _start()
    act(handle, _HERO, intent_type="dash")
    act(handle, _HERO, intent_type="move", target_zone_id=cell_id(2, 0))
    assert _movement(live) == 50
    _emit(live, ConditionApplied(target_id=_HERO, condition=condition))
    assert _movement(live) == (0 if condition == "grappled" else 50)
    _emit(live, ConditionRemoved(target_id=_HERO, condition=condition))
    assert _movement(live) == 50


def test_a_slowed_dasher_loses_the_slows_10_feet_not_the_dash() -> None:
    """A Club's Slow mastery lands on the foe as it Dashes out of reach: Speed
    20, and the Dash's movement still counts."""
    handle, live = start(
        [pc(attack_bonus=30, opportunity_attack_weapon_id="club")],
        seed=1,
        encounter=[foe(initiative=30)],
    )
    act(handle, "mon:foe", intent_type="dash")
    act(handle, "mon:foe", intent_type="move", target_zone_id=cell_id(9, 0))
    assert live.slow_marks == {"mon:foe": {_HERO}}
    assert sum(e.distance_ft for e in events(live, ActorMoved)) == 40


def test_a_dash_at_speed_0_adds_no_movement_once_freed() -> None:
    handle, live = _start()
    _emit(live, ConditionApplied(target_id=_HERO, condition="grappled"))
    act(handle, _HERO, intent_type="dash")
    _emit(live, ConditionRemoved(target_id=_HERO, condition="grappled"))
    assert _movement(live) == 30


def test_a_dashs_movement_does_not_outlast_its_turn() -> None:
    handle, live = _start()
    act(handle, _HERO, intent_type="dash")
    act(handle, _HERO, intent_type="pass")
    monster_turn(handle)
    assert live.current_actor_id == _HERO
    assert _movement(live) == 30
    _emit(live, ConditionApplied(target_id=_HERO, condition="exhaustion"))
    assert _movement(live) == 25


def test_a_condition_without_speed_0_ending_adds_no_movement() -> None:
    handle, live = _start()
    act(handle, _HERO, intent_type="move", target_zone_id=cell_id(2, 0))
    _emit(live, ConditionApplied(target_id=_HERO, condition="poisoned"))
    _emit(live, ConditionRemoved(target_id=_HERO, condition="poisoned"))
    assert _movement(live) == 20


def test_movement_withheld_on_one_turn_does_not_reach_another_creature() -> None:
    """The hero spends its turn Restrained; the effect ending on the foe's
    turn gives nothing to either, and the hero's next turn opens normally."""
    grip = _status("restrained")
    handle, live = _start(grip)
    act(handle, _HERO, intent_type="pass")
    before = _movement(live, "mon:foe")
    _expire(live, grip)
    assert (_movement(live), _movement(live, "mon:foe")) == (0, before)
    monster_turn(handle)
    assert _movement(live) == 30
