"""``freeze_combat`` and ``thaw_combat``: a combat goes on from bytes as if it had never stopped."""

from __future__ import annotations

import asyncio
import json

import pytest

from dnd5e_engine import (
    CombatHandle,
    IntentRejectedError,
    PlayerIntent,
    ReactionOffer,
    drain_pending_events,
    end_combat,
    freeze_combat,
    get_live,
    release_combat,
    submit_player_intent,
    thaw_combat,
)
from dnd5e_engine.testing import registry, reset_registry
from scripts.fight_check import FIGHTS, play, takes_reaction
from tests.c21_support import foe, monster_turn, pc, start, wizard

HERO, FOE = "char:hero", "mon:foe"


def _thawed_anew(handle: CombatHandle) -> CombatHandle:
    frozen = freeze_combat(handle)
    release_combat(handle)
    return thaw_combat(frozen, choose_reaction=takes_reaction)


# Every kind of act, and what leaves state of its own behind.
KINDS = {
    *("attack", "cast_spell", "use_item", "use_feature", "move", "dash", "dodge", "disengage"),
    *("help", "ready", "grapple", "shove", "stand_up", "escape_grapple", "drop_concentration"),
    *("pass", "adjudicated", "reaction_triggered", "legendary_action_used", "recharge_rolled"),
    *("combatant_joined", "knocked_out", "death_save_rolled", "polymorph", "spiritual-weapon"),
}
# Between them these have all of it. After a change to the rules others may be needed too.
FIGHTS_FIRST = (4, 17, 16, 24, 8, 36, 48, 1, 45)


def test_a_fight_frozen_after_every_act_plays_the_same() -> None:
    left = set(KINDS)
    for number in dict.fromkeys((*FIGHTS_FIRST, *range(FIGHTS))):
        if not left:
            break
        played = asyncio.run(play(number))
        assert asyncio.run(play(number, between=_thawed_anew)) == played, number
        for told in played["events"]:
            event = json.loads(told) if told.startswith("{") else {}
            left -= {event.get("type"), event.get("intent_type")}
            if event.get("type") == "spell_cast":
                left.discard(event["spell_id"])
    assert not left


def test_the_same_bytes_thaw_any_number_of_times() -> None:
    handle, _ = start([pc(HERO)], seed=1)
    drain_pending_events(handle)
    before, frozen = get_live(handle), freeze_combat(handle)
    told = []
    for one in (handle, thaw_combat(frozen), thaw_combat(frozen)):
        assert get_live(one) == before
        blow = PlayerIntent(intent_type="attack", weapon_id="longsword", target_id=FOE)
        asyncio.run(submit_player_intent(one, HERO, blow))
        monster_turn(one)
        told.append(drain_pending_events(one))
    assert told[0] == told[1] == told[2]
    assert get_live(thaw_combat(frozen)) == before


def test_a_thawed_combat_asks_the_new_choice() -> None:
    """Shield, against a blow that hits."""
    hero = wizard("char:wiz", spells_known=["shield"], spell_slots={1: 3}, ac=10)
    handle, _ = start([hero], seed=1, encounter=[foe(attack_bonus=8)])
    asyncio.run(submit_player_intent(handle, "char:wiz", PlayerIntent(intent_type="pass")))
    drain_pending_events(handle)
    asked: list[ReactionOffer] = []
    thawed = thaw_combat(freeze_combat(handle), choose_reaction=lambda o: bool(asked.append(o)))
    monster_turn(thawed)
    assert [offer.spell_id for offer in asked] == ["shield"]


def test_events_are_drained_before_a_combat_is_frozen() -> None:
    handle, _ = start([pc(HERO)], seed=1)
    with pytest.raises(ValueError, match="drain"):
        freeze_combat(handle)


def test_an_ended_combat_is_not_frozen() -> None:
    handle, _ = start([pc(HERO)], seed=1)
    drain_pending_events(handle)
    asyncio.run(end_combat(handle))
    with pytest.raises(IntentRejectedError, match="combat_ended"):
        freeze_combat(handle)


def test_a_thawed_combat_is_released_like_any_other() -> None:
    reset_registry()
    handle, _ = start([pc(HERO)], seed=1)
    drain_pending_events(handle)
    thawed = thaw_combat(freeze_combat(handle))
    assert thawed != handle
    release_combat(handle)
    release_combat(thawed)
    assert not registry
