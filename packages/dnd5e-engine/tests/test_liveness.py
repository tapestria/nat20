"""Who is dead: ``Combatant.is_alive`` and ``dead_ids`` say the same thing.

``is_alive`` is the one stored fact and ``dead_ids`` is read from it, on every
path that kills (damage to 0 for a monster, massive damage and a third failed
death save for a character) and every path that does not (dying, healed,
revived by a natural 20, knocked out, a summon that disappears).

SRD 5.2 Frightened: "You can't willingly move closer to the source of fear."
SRD 5.2 Hunter's Mark: "If the target drops to 0 Hit Points before this spell
ends, you can take a Bonus Action to move the mark to a new creature you can
see within range."
"""

from __future__ import annotations

import random
from collections.abc import Callable

import pytest

from dnd5e_engine import ActiveEffect, get_live
from dnd5e_engine.events import (
    ActorMoved,
    CastFailed,
    DamageApplied,
    Death,
    EffectApplied,
    EffectExpired,
    HealingApplied,
    MoveFailed,
)
from dnd5e_engine.orchestrator import (
    CombatHandle,
    IntentRejectedError,
    _current_actor,
    _emit,
    _fear_source_in_sight,
    _LiveCombat,
    _sneak_ally_adjacent_map,
)
from dnd5e_engine.spatial import cell_id
from dnd5e_engine.specs import EncounterMemberSpec
from dnd5e_engine.testing import rng_factory
from tests.c21_support import act, combatant, events, foe, monster_turn, pc, start, summoner

HERO = "char:hero"
FOE = "mon:foe"


class _D20Shows1(random.Random):
    def randint(self, a: int, b: int) -> int:
        return 1 if (a, b) == (1, 20) else super().randint(a, b)


class _D20Shows20(random.Random):
    def randint(self, a: int, b: int) -> int:
        return 20 if (a, b) == (1, 20) else super().randint(a, b)


def _hit(live: _LiveCombat, target_id: str, amount: int) -> None:
    _emit(
        live,
        DamageApplied(target_id=target_id, amount=amount, damage_type="force", is_overkill=False),
        dealer_id=FOE if target_id != FOE else HERO,
    )


def _dead(handle: CombatHandle, live: _LiveCombat) -> set[str]:
    """The dead, once every place that names them agrees."""
    view = get_live(handle)
    dead = {c.entity_id for c in view.initiative if not c.is_alive}
    assert view.dead_ids == dead
    assert live.dead_ids == dead
    assert {d.target_id for d in view.deaths} == dead
    assert all(view.tracked_hp[i] == combatant(live, i).hp_current == 0 for i in dead)
    return dead


def _round_until(handle: CombatHandle, live: _LiveCombat, done: Callable[[], bool]) -> None:
    for _ in range(12):
        if done():
            return
        actor = _current_actor(live).entity_id
        if actor.startswith("char:"):
            act(handle, actor, intent_type="pass")
        else:
            monster_turn(handle)
    raise AssertionError("never happened")


# ── the paths that kill ──────────────────────────────────────────────────────


def test_a_monster_dropped_to_0_by_a_weapon_is_dead_everywhere() -> None:
    handle, live = start([pc()], seed=1, encounter=[foe(hp_current=1, hp_max=1)])
    assert _dead(handle, live) == set()
    with rng_factory(_D20Shows20):
        act(handle, HERO, intent_type="attack", weapon_id="longsword", target_id=FOE)
    assert [d.reason for d in events(live, Death)] == ["damage"]
    assert _dead(handle, live) == {FOE}


def test_an_earlier_snapshot_keeps_the_creature_alive() -> None:
    handle, live = start([pc()], seed=1)
    before = get_live(handle)
    _hit(live, FOE, 500)
    assert before.dead_ids == set()
    assert all(c.is_alive for c in before.initiative)
    assert _dead(handle, live) == {FOE}


def test_a_party_side_npc_dies_at_0_as_a_monster_does() -> None:
    ally = EncounterMemberSpec(
        entity_id="npc:ally",
        entity_type="NPC",
        name="Ally",
        initiative=10,
        hp_current=5,
        hp_max=5,
        side="party",
        zone_id=cell_id(0, 1),
    )
    handle, live = start([pc()], seed=1, encounter=[ally, foe()])
    _hit(live, "npc:ally", 5)
    assert _dead(handle, live) == {"npc:ally"}


def test_massive_damage_kills_a_character_outright() -> None:
    handle, live = start([pc()], seed=1)
    _hit(live, HERO, 80)
    assert [d.reason for d in events(live, Death)] == ["instant_kill"]
    assert _dead(handle, live) == {HERO}


def test_damage_at_0_hit_points_kills_on_the_third_failure() -> None:
    handle, live = start([pc()], seed=1)
    _hit(live, HERO, 40)
    for _ in range(2):
        _hit(live, HERO, 1)
        assert _dead(handle, live) == set()
    _hit(live, HERO, 1)
    assert [d.reason for d in events(live, Death)] == ["death_saves"]
    assert _dead(handle, live) == {HERO}
    assert combatant(live).death_saves["failures"] == 3


def test_failed_death_saves_kill_a_character() -> None:
    with rng_factory(_D20Shows1):
        handle, live = start(
            [pc(), pc("char:two", initiative=19, zone_id=cell_id(9, 9))],
            seed=1,
            encounter=[foe(zone_id=cell_id(5, 5))],
        )
    _hit(live, "char:two", 40)
    assert _dead(handle, live) == set()
    _round_until(handle, live, lambda: bool(events(live, Death)))
    assert _dead(handle, live) == {"char:two"}


# ── the paths that do not ────────────────────────────────────────────────────


def test_a_dying_character_is_alive_and_a_heal_brings_it_back_up() -> None:
    handle, live = start([pc()], seed=1)
    _hit(live, HERO, 40)
    assert _dead(handle, live) == set()
    _emit(live, HealingApplied(target_id=HERO, amount=5))
    assert _dead(handle, live) == set()
    assert combatant(live).hp_current == 5
    # Down a second time and killed: the revive left nothing stale behind.
    _hit(live, HERO, 5)
    assert _dead(handle, live) == set()
    _hit(live, HERO, 40)
    assert _dead(handle, live) == {HERO}


def test_a_natural_20_death_save_leaves_the_character_alive() -> None:
    with rng_factory(_D20Shows20):
        handle, live = start(
            [pc(), pc("char:two", initiative=19, zone_id=cell_id(9, 9))],
            seed=1,
            encounter=[foe(zone_id=cell_id(5, 5))],
        )
    _hit(live, "char:two", 40)
    act(handle, HERO, intent_type="pass")
    assert combatant(live, "char:two").hp_current == 1
    assert _dead(handle, live) == set()


@pytest.mark.parametrize(("target", "amount"), [(FOE, 500), (HERO, 80)])
def test_healing_does_not_bring_the_dead_back(target: str, amount: int) -> None:
    handle, live = start([pc()], seed=1)
    _hit(live, target, amount)
    _emit(live, HealingApplied(target_id=target, amount=10))
    assert _dead(handle, live) == {target}


def test_a_creature_is_recorded_dead_once() -> None:
    handle, live = start([pc()], seed=1)
    _hit(live, FOE, 500)
    _hit(live, FOE, 500)
    _emit(live, Death(target_id=FOE, reason="damage"))
    assert len(live.deaths_recorded) == 1
    assert _dead(handle, live) == {FOE}


def test_a_knocked_out_monster_is_alive() -> None:
    with rng_factory(_D20Shows20):
        handle, live = start([pc()], seed=1, encounter=[foe(hp_current=1)])
        act(
            handle,
            HERO,
            intent_type="attack",
            weapon_id="longsword",
            target_id=FOE,
            knock_out=True,
        )
    assert live.knocked_out_ids == {FOE}
    assert _dead(handle, live) == set()


def test_a_summon_that_disappears_at_0_is_gone_not_dead() -> None:
    """Summon Dragon: "The creature disappears when it drops to 0 Hit Points"."""
    handle, live = start([summoner()], seed=1)
    act(handle, "char:summoner", intent_type="cast_spell", spell_id="summon-dragon", slot_level=5)
    [spirit] = live.summons
    _hit(live, spirit, 500)
    assert spirit not in {c.entity_id for c in get_live(handle).initiative}
    assert _dead(handle, live) == set()


# ── what a slain monster no longer does ──────────────────────────────────────


def _frightened_of(source: str) -> ActiveEffect:
    return ActiveEffect(
        id="effect:fear",
        name="Fear",
        origin=f"cast:fear:{source}",
        target_id=HERO,
        statuses={"frightened"},
    )


@pytest.mark.parametrize("slain", [False, True])
def test_a_slain_source_of_fear_no_longer_bars_the_approach(slain: bool) -> None:
    handle, live = start(
        [pc()],
        seed=1,
        encounter=[foe(zone_id=cell_id(5, 0))],
        active_effects=(_frightened_of(FOE),),
    )
    if slain:
        _hit(live, FOE, 500)
    act(handle, HERO, intent_type="move", target_zone_id=cell_id(1, 0))
    if slain:
        assert events(live, MoveFailed) == []
        assert [e.to_zone for e in events(live, ActorMoved)] == [cell_id(1, 0)]
    else:
        assert [e.reason for e in events(live, MoveFailed)] == ["frightened"]


def test_fear_of_a_slain_source_still_asks_for_line_of_sight() -> None:
    """ "You have Disadvantage on ability checks and attack rolls while the
    source of fear is within line of sight": killing a source the creature
    could not see gives it no Disadvantage it did not have."""
    _, live = start([pc()], seed=1, active_effects=(_frightened_of(FOE),))
    assert _fear_source_in_sight(live, combatant(live))
    _hit(live, FOE, 500)
    assert _fear_source_in_sight(live, combatant(live))
    blinded = ActiveEffect(
        id="effect:blind", name="Blind", origin="test", target_id=HERO, statuses={"blinded"}
    )
    _emit(live, EffectApplied(effect=blinded))
    assert not _fear_source_in_sight(live, combatant(live))


def test_a_slain_ally_gives_no_sneak_attack() -> None:
    """Sneak Attack needs a living ally beside the target, not its body."""
    ally = foe(entity_id="mon:ally", side="party", initiative=10, zone_id=cell_id(1, 1))
    _, live = start([pc()], seed=1, encounter=[ally, foe()])
    target = [combatant(live, FOE)]
    assert _sneak_ally_adjacent_map(live, combatant(live), target) == {FOE: True}
    _hit(live, "mon:ally", 500)
    assert _sneak_ally_adjacent_map(live, combatant(live), target) == {}


# ── Hunter's Mark: moving the mark ───────────────────────────────────────────


def _marked(first_hp: int = 500) -> tuple[CombatHandle, _LiveCombat]:
    """A ranger, its Bonus Action back, with its mark on ``mon:foe``."""
    ranger = pc(class_slug="ranger", spells_known=["hunters-mark"], spell_slots={1: 1})
    second = foe(entity_id="mon:next", zone_id=cell_id(3, 0))
    handle, live = start([ranger], seed=1, encounter=[foe(hp_current=first_hp), second])
    act(handle, HERO, intent_type="cast_spell", spell_id="hunters-mark", target_id=FOE)
    _round_until(handle, live, lambda: _current_actor(live).entity_id == HERO)
    combatant(live).bonus_action_available = True
    return handle, live


def test_the_mark_moves_once_the_marked_monster_is_slain() -> None:
    handle, live = _marked()
    _hit(live, FOE, 500)
    act(handle, HERO, intent_type="move_mark", target_id="mon:next")
    assert events(live, CastFailed) == []
    assert [(e.target_id, e.reason) for e in events(live, EffectExpired)] == [(FOE, "moved")]
    assert events(live, EffectApplied)[-1].effect.target_id == "mon:next"
    assert not combatant(live).bonus_action_available


def test_the_mark_stays_while_the_marked_monster_stands() -> None:
    handle, live = _marked()
    act(handle, HERO, intent_type="move_mark", target_id="mon:next")
    assert [e.reason for e in events(live, CastFailed)] == ["target_invalid"]
    assert events(live, EffectExpired) == []


def test_the_mark_does_not_move_onto_a_slain_monster() -> None:
    handle, live = _marked()
    _hit(live, FOE, 500)
    _hit(live, "mon:next", 500)
    act(handle, HERO, intent_type="move_mark", target_id="mon:next")
    assert [e.reason for e in events(live, CastFailed)] == ["target_invalid"]


def test_a_dying_character_frees_the_mark() -> None:
    """The mark moves when its target "drops to 0 Hit Points": a character
    there is dying, not dead."""
    ranger = pc(class_slug="ranger", spells_known=["hunters-mark"], spell_slots={1: 1})
    rival = pc("char:rival", initiative=2, zone_id=cell_id(0, 1))
    handle, live = start([ranger, rival], seed=1)
    act(handle, HERO, intent_type="cast_spell", spell_id="hunters-mark", target_id="char:rival")
    _hit(live, "char:rival", combatant(live, "char:rival").hp_current)
    assert _dead(handle, live) == set()
    _round_until(handle, live, lambda: _current_actor(live).entity_id == HERO)
    combatant(live).bonus_action_available = True
    act(handle, HERO, intent_type="move_mark", target_id=FOE)
    assert events(live, CastFailed) == []
    assert events(live, EffectApplied)[-1].effect.target_id == FOE


# ── what a dead creature can still submit ────────────────────────────────────


def _refused(handle: CombatHandle, actor_id: str, **intent: object) -> str:
    with pytest.raises(IntentRejectedError) as refusal:
        act(handle, actor_id, **intent)
    return refusal.value.reason


_EVERY_KIND_OF_INTENT: list[dict[str, object]] = [
    {"intent_type": "attack", "weapon_id": "longsword", "target_id": FOE},
    {"intent_type": "move", "target_zone_id": cell_id(0, 1)},
    {"intent_type": "dash"},
    {"intent_type": "dodge"},
    {"intent_type": "drop_concentration"},
    {"intent_type": "use_feature", "feature_id": "second-wind"},
]


def test_a_character_killed_outright_cannot_act_on_its_turn() -> None:
    """The bundled text sets the two apart: Relentless Endurance works when a
    creature is "reduced to 0 Hit Points but not killed outright". One killed
    outright never fell Unconscious and holds no condition. A foe's blow deals
    its 10 maximum Hit Points and 10 more; its turn takes ``pass`` alone, and
    a refusal emits nothing."""
    with rng_factory(_D20Shows20):
        handle, live = start(
            [pc(hp_current=10, hp_max=10, initiative=5), pc("char:two", zone_id=cell_id(9, 9))],
            seed=1,
            encounter=[foe(initiative=10, damage_dice="20d6", attack_bonus=5)],
        )
        act(handle, "char:two", intent_type="pass")
        monster_turn(handle)
    assert [d.reason for d in events(live, Death)] == ["instant_kill"]
    assert _dead(handle, live) == {HERO}
    assert combatant(live).conditions == []
    assert _current_actor(live).entity_id == HERO
    before = len(live.event_log)
    for intent in _EVERY_KIND_OF_INTENT:
        assert _refused(handle, HERO, **intent) == "actor_dead"
    assert len(live.event_log) == before
    act(handle, HERO, intent_type="pass")
    assert _current_actor(live).entity_id == "char:two"


def test_a_character_dead_by_death_saves_is_refused_as_dead() -> None:
    """It is still Unconscious too, but death is the reason, for every intent
    but ``pass``."""
    handle, live = start([pc()], seed=1)
    _hit(live, HERO, 40)
    assert _refused(handle, HERO, **_EVERY_KIND_OF_INTENT[0]) == "actor_incapacitated"
    for _ in range(3):
        _hit(live, HERO, 1)
    assert _dead(handle, live) == {HERO}
    for intent in _EVERY_KIND_OF_INTENT:
        assert _refused(handle, HERO, **intent) == "actor_dead"


def test_a_slain_ally_takes_no_command() -> None:
    ally = foe(entity_id="mon:ally", side="party", initiative=30, zone_id=cell_id(1, 1))
    handle, live = start([pc()], seed=1, encounter=[ally, foe()])
    _hit(live, "mon:ally", 500)
    assert _refused(handle, "mon:ally", **_EVERY_KIND_OF_INTENT[1]) == "actor_dead"
    act(handle, "mon:ally", intent_type="pass")
    assert _current_actor(live).entity_id == HERO
