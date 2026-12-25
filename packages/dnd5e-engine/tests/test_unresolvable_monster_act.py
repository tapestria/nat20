"""A creature's own act the engine can't evaluate is refused, not raised.

The contract is a submitted intent's (``test_unresolvable_cast.py``): the act is
refused before anything is spent on it, with one ``CastFailed``. Nobody
submitted it, so the event names it in ``action_slug``, and what the creature
was doing goes on: its turn with its next choice, the walk that provoked it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from typing import Any

import pytest
from dnd5e_srd_data import BundledAssetLoader, Spell
from dnd5e_srd_data.schema.monster import Monster

from dnd5e_engine import CombatHandle, IntentRejectedError
from dnd5e_engine.events import (
    ActorMoved,
    AttackRolled,
    CastFailed,
    IntentSubmitted,
    LegendaryActionUsed,
    SpellCast,
    TurnEnded,
)
from dnd5e_engine.lib_loader import set_lib_loader_for_tests
from dnd5e_engine.orchestrator import (
    _LiveCombat,
    advance_monster_turn,
)
from dnd5e_engine.spatial import cell_id
from dnd5e_engine.types.effects import ActiveEffect, ActiveEffectChange, ActiveEffectDuration
from tests.c21_support import act, combatant, events, foe, monster_turn, pc, start

HERO, FOE = "char:hero", "mon:foe"
_BAD = "1d6 + @no.such.token"


class _Broken(BundledAssetLoader):
    """The bundled data, with the damage of some of a monster's actions, or of a spell,
    unreadable."""

    def __init__(self, slug: str, *actions: str) -> None:
        super().__init__()
        self._slug, self._actions = slug, actions

    def get_monster(self, slug: str) -> Monster | None:
        monster = super().get_monster(slug)
        if monster is None or slug != self._slug:
            return monster
        doc = monster.model_dump(mode="json")
        for action in [*doc["actions"], *doc["legendary_actions"]]:
            if action["slug"] in self._actions:
                for activity in action["activities"]:
                    for part in activity.get("damage", {}).get("parts", []):
                        part["custom"] = {"enabled": True, "formula": _BAD}
        return Monster.model_validate(doc)

    def get_spell(self, slug: str) -> Spell | None:
        spell = super().get_spell(slug)
        if spell is None or slug not in self._actions:
            return spell
        doc = spell.model_dump(mode="json")
        for activity in doc["activities"]:
            for part in activity["damage"]["parts"]:
                part["custom"] = {"enabled": True, "formula": _BAD}
        return Spell.model_validate(doc)


@pytest.fixture(autouse=True)
def _reset_loader() -> Iterator[None]:
    set_lib_loader_for_tests(BundledAssetLoader())
    yield
    set_lib_loader_for_tests(None)


def _versus(slug: str, *broken: str, **kwargs: Any) -> tuple[CombatHandle, _LiveCombat]:
    set_lib_loader_for_tests(_Broken(slug, *broken))
    return start(
        [pc(hp_current=500, hp_max=500)],
        seed=1,
        encounter=[foe(monster_template_slug=slug)],
        **kwargs,
    )


def _refusal(action_slug: str, spell_id: str = "") -> CastFailed:
    return CastFailed(
        actor_id=FOE, spell_id=spell_id, reason="unsupported_activity", action_slug=action_slug
    )


def _turn(handle: CombatHandle, live: _LiveCombat) -> list[Any]:
    """The hero passes; the events of the monster's turn, to its end."""
    act(handle, HERO, intent_type="pass")
    first = len(live.event_log)
    monster_turn(handle)
    turn = live.event_log[first:]
    return turn[: next(i for i, e in enumerate(turn) if isinstance(e, TurnEnded)) + 1]


# ── a monster's turn ────────────────────────────────────────────────────────


def test_a_refused_spell_costs_no_use_and_the_monster_attacks_instead() -> None:
    """The Night Hag's Phantasmal Killer (2/Day)."""
    handle, live = _versus("night-hag", "phantasmal-killer")
    before = dict(live.monster_action_uses_by_entity[FOE]["spellcasting"].uses_remaining)

    turn = _turn(handle, live)

    assert turn[0] == _refusal("spellcasting", "phantasmal-killer")
    assert [e for e in turn if isinstance(e, CastFailed)] == turn[:1]
    assert live.monster_action_uses_by_entity[FOE]["spellcasting"].uses_remaining == before
    assert events(live, SpellCast) == []
    assert [type(e) for e in turn[1:3]] == [IntentSubmitted, AttackRolled]
    assert turn[1].intent_type == "attack"
    assert live.current_actor_id == HERO


def test_a_refused_recharge_action_is_not_spent() -> None:
    handle, live = _versus("adult-red-dragon", "fire-breath")

    turn = _turn(handle, live)

    assert _refusal("fire-breath") in turn
    assert not live.monster_action_uses_by_entity[FOE]["fire-breath"].recharge_spent
    assert any(isinstance(e, (AttackRolled, SpellCast)) for e in turn)


def test_a_multiattack_goes_on_without_the_action_refused() -> None:
    """The Brown Bear's Multiattack is one Bite and one Claw."""
    handle, live = _versus("brown-bear", "bite")

    turn = _turn(handle, live)

    assert [e for e in turn if isinstance(e, CastFailed)] == [_refusal("bite")]
    assert len([e for e in turn if isinstance(e, AttackRolled)]) == 1


def test_a_monster_with_nothing_left_passes_and_the_combat_goes_on() -> None:
    handle, live = _versus("brown-bear", "bite", "claw")

    turn = _turn(handle, live)

    assert [e for e in turn if isinstance(e, CastFailed)] == [_refusal("bite"), _refusal("claw")]
    assert [e.intent_type for e in turn if isinstance(e, IntentSubmitted)] == ["pass"]
    assert not any(isinstance(e, (AttackRolled, ActorMoved)) for e in turn)
    assert live.current_actor_id == HERO


def _malformed(target_id: str, key: str) -> ActiveEffect:
    return ActiveEffect(
        id="malformed",
        name="Malformed",
        origin="host",
        target_id=target_id,
        duration=ActiveEffectDuration(),
        changes=[ActiveEffectChange(key=key, mode="add", value="one d six")],
    )


@pytest.mark.parametrize("key", ["attack.roll.bonus", "damage.bonus"])
def test_a_bonus_the_engine_cannot_read_refuses_the_attack(key: str) -> None:
    """A foe with no stat block, whose attack is built from ``damage_dice``."""
    brawler = foe(damage_dice="1d6", damage_type="slashing")
    handle, live = start([pc()], seed=1, encounter=[brawler], active_effects=[_malformed(FOE, key)])

    turn = _turn(handle, live)

    assert turn[0] == _refusal("synth:legacy-swing")
    assert [e.intent_type for e in turn if isinstance(e, IntentSubmitted)] == ["pass"]


# ── a Legendary Action ──────────────────────────────────────────────────────


def test_a_refused_legendary_action_gives_way_to_the_next() -> None:
    handle, live = _versus("lich", "disrupt-life")
    act(handle, HERO, intent_type="pass")
    left = combatant(live, FOE).legendary_actions_remaining

    asyncio.run(advance_monster_turn(handle, legendary=True))

    refused = live.event_log.index(_refusal("disrupt-life"))
    (used,) = events(live, LegendaryActionUsed)
    assert live.event_log.index(used) > refused
    assert used.action_slug != "disrupt-life"
    assert combatant(live, FOE).legendary_actions_remaining == left - 1


def test_no_legendary_action_left_is_rejected_and_no_use_is_spent() -> None:
    """Of the Unicorn's two, one makes a Radiant Horn attack and one heals."""
    handle, live = _versus("unicorn", "radiant-horn")
    act(handle, HERO, intent_type="pass")
    left = combatant(live, FOE).legendary_actions_remaining

    with pytest.raises(IntentRejectedError, match="no usable legendary action"):
        asyncio.run(advance_monster_turn(handle, legendary=True))

    assert events(live, CastFailed) == [_refusal("radiant-horn")]
    assert events(live, LegendaryActionUsed) == []
    assert combatant(live, FOE).legendary_actions_remaining == left


# ── an opportunity attack ───────────────────────────────────────────────────


def _walk_away(handle: CombatHandle) -> None:
    act(handle, HERO, intent_type="move", target_zone_id=cell_id(0, 6))


def test_a_refused_opportunity_attack_keeps_the_reaction_and_the_walk_goes_on() -> None:
    handle, live = _versus("wolf", "bite")
    dice = live.rng.getstate()

    _walk_away(handle)

    assert events(live, CastFailed) == [_refusal("bite")]
    assert combatant(live, FOE).reaction_available
    assert not any(e.intent_type == "reaction" for e in events(live, IntentSubmitted))
    assert live.actor_zone[HERO] == cell_id(0, 6)
    assert live.rng.getstate() == dice


def test_a_characters_opportunity_attack_is_refused_by_its_weapon() -> None:
    """The fleeing foe provokes; the hero's Longsword can't be evaluated."""
    runner = foe(hp_current=10, behavior_profile="defensive")
    handle, live = start(
        [pc(equipment=("longsword",))],
        seed=1,
        encounter=[runner],
        active_effects=[_malformed(HERO, "system.bonuses.mwak.damage")],
    )

    _turn(handle, live)

    refusal = CastFailed(
        actor_id=HERO, spell_id="", reason="unsupported_activity", action_slug="longsword"
    )
    assert events(live, CastFailed) == [refusal]
    assert combatant(live).reaction_available
    assert live.actor_zone[FOE] != cell_id(1, 0)
