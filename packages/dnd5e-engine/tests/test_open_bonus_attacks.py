"""``open_bonus_attacks``: the bonus attacks a creature can make now, against what
``submit_player_intent`` then accepts or refuses."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from dnd5e_srd_data.loader import BundledAssetLoader
from dnd5e_srd_data.schema.item import WeaponProperty

from dnd5e_engine import BonusAttack, CombatHandle, open_bonus_attacks
from dnd5e_engine.events import AttackFailed, AttackRolled
from dnd5e_engine.lib_loader import set_lib_loader_for_tests
from dnd5e_engine.orchestrator import (
    IntentRejectedError,
    UnknownHandleError,
    _get_live,
    _LiveCombat,
    _update_combatant,
)
from tests.c20_support import act, combatant, events, hold_person, pc, start, wizard

HERO = "char:hero"
_FLURRY = "2ghJTBhilLrFn9xT"
_LOADER = BundledAssetLoader()
_LIGHT = {
    slug: weapon
    for slug in _LOADER.list_slugs("items")
    if (weapon := _LOADER.get_weapon(slug)) is not None
    and WeaponProperty.LIGHT in weapon.properties
}
_UNARMED = ("unarmed-strike",)
_BONUS_STRIKE = BonusAttack("martial_arts_bonus", "bonus_action", _UNARMED)


@pytest.fixture(autouse=True)
def _bundled_loader() -> Iterator[None]:
    set_lib_loader_for_tests(BundledAssetLoader())
    yield
    set_lib_loader_for_tests(None)


def _open(handle: CombatHandle, actor_id: str = HERO) -> tuple[BonusAttack, ...]:
    """The query's answer, having checked that asking left the combat as it was."""
    live = _get_live(handle)
    before = repr(live), live.rng.getstate(), len(live.event_log), live.event_queue.qsize()
    found = open_bonus_attacks(handle, actor_id)
    after = repr(live), live.rng.getstate(), len(live.event_log), live.event_queue.qsize()
    assert after == before
    return found


def _swing(handle: CombatHandle, weapon_id: str, **intent: Any) -> None:
    act(handle, HERO, intent_type="attack", weapon_id=weapon_id, target_id="mon:foe", **intent)


def _accepts(handle: CombatHandle, live: _LiveCombat, weapon_id: str) -> bool:
    """Whether the engine makes this swing as a bonus attack: it rolls, and the
    Attack action's own swings are untouched."""
    rolled, swings = len(events(live, AttackRolled)), combatant(live).attacks_remaining
    _swing(handle, weapon_id, use_bonus_action=True)
    made = len(events(live, AttackRolled)) == rolled + 1
    if not made:
        assert events(live, AttackFailed)[-1].reason == "no_action_economy"
    assert combatant(live).attacks_remaining == swings
    return made


def _by_payment(found: tuple[BonusAttack, ...]) -> dict[str, set[str]]:
    assert {attack.kind for attack in found} <= {"light_offhand"}
    return {attack.paid_by: set(attack.weapon_ids) for attack in found}


# ── The Light property ───────────────────────────────────────────────────────


def test_no_light_attack_is_open_before_a_light_weapon_is_swung() -> None:
    handle, _ = start([pc()], seed=2)
    assert _open(handle) == ()


def test_a_light_swing_opens_every_other_light_weapon() -> None:
    """The Light property's extra attack takes a different Light weapon and the
    Bonus Action. SRD 5.2 Nick: "When you make the extra attack of the Light
    property, you can make it as part of the Attack action instead of as a Bonus
    Action."""
    handle, _ = start([pc()], seed=2)
    _swing(handle, "shortsword")
    others = {slug: weapon for slug, weapon in _LIGHT.items() if slug != "shortsword"}
    nick = {slug for slug, weapon in others.items() if weapon.mastery == "nick"}
    assert {"dagger", "scimitar"} <= nick
    assert "handaxe" in set(others) - nick
    assert _by_payment(_open(handle)) == {
        "attack_action": nick,
        "bonus_action": set(others) - nick,
    }


@pytest.mark.parametrize("bonus_action", [True, False])
@pytest.mark.parametrize("weapon_id", ["dagger", "handaxe", "shortsword", "longsword"])
def test_the_light_answer_is_what_the_engine_then_does(weapon_id: str, bonus_action: bool) -> None:
    """After a Shortsword: a Dagger (Nick) resolves with or without the Bonus
    Action and never spends it; a Handaxe spends it; a second Shortsword and a
    Longsword (not Light) are refused."""
    handle, live = start([pc()], seed=2)
    _swing(handle, "shortsword")
    if not bonus_action:
        _update_combatant(live, HERO, bonus_action_available=False)
    payment = {
        weapon: paid_by
        for paid_by, weapons in _by_payment(_open(handle)).items()
        for weapon in weapons
    }.get(weapon_id)
    assert _accepts(handle, live, weapon_id) == (payment is not None)
    spent = bonus_action and not combatant(live).bonus_action_available
    assert spent == (payment == "bonus_action")
    if payment is not None:
        # "You can make this extra attack only once per turn."
        assert _open(handle) == ()


def test_every_weapon_is_listed_exactly_when_the_engine_accepts_it() -> None:
    """A Monk after a Shortsword swing, each weapon of the dataset in turn."""
    weapons = [slug for slug in _LOADER.list_slugs("items") if _LOADER.get_weapon(slug)]
    listed = set()
    for weapon_id in weapons:
        handle, live = _monk()
        _swing(handle, "shortsword")
        found = {slug for attack in _open(handle) for slug in attack.weapon_ids}
        rolled = len(events(live, AttackRolled))
        swings = combatant(live).attacks_remaining
        _swing(handle, weapon_id, use_bonus_action=True)
        accepted = len(events(live, AttackRolled)) > rolled
        assert combatant(live).attacks_remaining == swings, weapon_id
        assert accepted == (weapon_id in found), weapon_id
        listed |= found & {weapon_id}
    assert listed == {"unarmed-strike", *_LIGHT} - {"shortsword"}


def test_the_light_attack_can_come_between_an_extra_attackers_swings() -> None:
    handle, live = start([pc(class_slug="fighter", character_level=5)], seed=2)
    _swing(handle, "shortsword")
    assert "handaxe" in _by_payment(_open(handle))["bonus_action"]
    assert _accepts(handle, live, "handaxe")
    assert combatant(live).attacks_remaining == 1


def test_a_loading_weapon_already_fired_is_not_listed() -> None:
    """SRD 5.2 Loading: "You can fire only one piece of ammunition from a Loading
    weapon when you use an action, a Bonus Action, or a Reaction to fire it"."""
    handle, live = start([pc()], seed=2)
    _swing(handle, "shortsword")
    assert "hand-crossbow" in _by_payment(_open(handle))["bonus_action"]
    _update_combatant(live, HERO, loading_weapon_fired_this_turn=True)
    assert "hand-crossbow" not in _by_payment(_open(handle))["bonus_action"]
    _swing(handle, "hand-crossbow", use_bonus_action=True)
    assert [e.reason for e in events(live, AttackFailed)] == ["weapon_already_fired"]


# ── The Monk ─────────────────────────────────────────────────────────────────


def _monk(**fields: Any) -> tuple[CombatHandle, _LiveCombat]:
    hero = {"class_slug": "monk", "character_level": 2, "dexterity": 16, "attack_bonus": 5}
    return start([pc(**(hero | fields))], seed=4)


def test_an_unarmored_monk_has_its_bonus_unarmed_strike() -> None:
    """SRD 5.2 Martial Arts: "Bonus Unarmed Strike. You can make an Unarmed Strike
    as a Bonus Action." """
    handle, live = _monk()
    assert _open(handle) == (_BONUS_STRIKE,)
    assert _accepts(handle, live, "unarmed-strike")
    assert not combatant(live).bonus_action_available
    assert _open(handle) == ()
    assert not _accepts(handle, live, "unarmed-strike")


@pytest.mark.parametrize(
    "fields",
    [
        {"equipment": ("leather-armor",)},
        {"equipment": ("shield",)},
        {"class_slug": "fighter"},
    ],
)
def test_without_martial_arts_the_strike_is_the_attack_action(fields: dict[str, Any]) -> None:
    """ "...and you aren't wearing armor or wielding a Shield": the engine takes
    the swing out of the Attack action, so no bonus attack is reported."""
    handle, live = _monk(**fields)
    assert _open(handle) == ()
    _swing(handle, "unarmed-strike", use_bonus_action=True)
    assert len(events(live, AttackRolled)) == 1
    hero = combatant(live)
    assert (hero.action_available, hero.bonus_action_available) == (False, True)


def test_a_monks_strike_is_open_after_its_attack_action() -> None:
    """The turn stays open for it; once made, the turn is over."""
    handle, live = _monk()
    _swing(handle, "quarterstaff")
    assert live.current_actor_id == HERO
    assert _open(handle) == (_BONUS_STRIKE,)
    assert _accepts(handle, live, "unarmed-strike")
    assert live.current_actor_id == "mon:foe"
    assert _open(handle) == ()


def test_a_monk_with_a_light_weapon_has_both() -> None:
    handle, _ = _monk()
    _swing(handle, "shortsword")
    found = {(attack.kind, attack.paid_by) for attack in _open(handle)}
    # No Nick, which would pay with the Attack action: a Monk has no Weapon Mastery.
    assert found == {("martial_arts_bonus", "bonus_action"), ("light_offhand", "bonus_action")}


def test_flurry_strikes_are_counted_down_as_already_paid() -> None:
    """SRD 5.2 Flurry of Blows: "You can expend 1 Focus Point to make two Unarmed
    Strikes as a Bonus Action." The Bonus Action bought them, so the Bonus
    Unarmed Strike is gone; then only the Attack action is left."""
    handle, live = _monk()
    act(handle, HERO, intent_type="use_feature", feature_id="monks-focus", activity_id=_FLURRY)
    for owed in (2, 1):
        assert _open(handle) == (BonusAttack("flurry", "already_paid", _UNARMED, count=owed),)
        assert _accepts(handle, live, "unarmed-strike")
    assert _open(handle) == ()
    assert not _accepts(handle, live, "unarmed-strike")
    assert combatant(live).action_available


def test_owed_flurry_strikes_are_not_open_on_another_creatures_turn() -> None:
    handle, live = _monk()
    act(handle, HERO, intent_type="use_feature", feature_id="monks-focus", activity_id=_FLURRY)
    act(handle, HERO, intent_type="pass")
    assert combatant(live).flurry_strikes_remaining == 2
    assert _open(handle) == ()


# ── Creatures that can make none, and refusals ───────────────────────────────


def test_an_incapacitated_monk_has_none() -> None:
    """SRD 5.2 Incapacitated: "You can't take any action, Bonus Action, or
    Reaction." The wizard's Hold Person paralyzes the monk before its turn."""
    monk = pc(class_slug="monk", character_level=2, wisdom=1, initiative=10)
    handle, live = start([wizard(initiative=20), monk], seed=1)
    hold_person(handle, HERO)
    assert "paralyzed" in {c.condition for c in combatant(live).conditions}
    assert live.current_actor_id == HERO
    assert _open(handle) == ()
    with pytest.raises(IntentRejectedError, match="actor_incapacitated"):
        _swing(handle, "unarmed-strike", use_bonus_action=True)


def test_a_dead_monk_has_none() -> None:
    handle, live = _monk()
    _update_combatant(live, HERO, is_alive=False)
    assert _open(handle) == ()
    with pytest.raises(IntentRejectedError, match="actor_dead"):
        _swing(handle, "unarmed-strike", use_bonus_action=True)


def test_a_shape_shifted_monk_has_none() -> None:
    """In a Beast form a Monk / Druid makes no weapon attack, an Unarmed Strike
    named as one included; its turn's Bonus Action is still unspent."""
    handle, live = _monk(class_slug="druid", character_level=4, classes={"druid": 2, "monk": 2})
    act(handle, HERO, intent_type="use_feature", feature_id="wild-shape", form_id="wolf")
    assert HERO in live.transforms
    _update_combatant(live, HERO, bonus_action_available=True)
    assert _open(handle) == ()
    _swing(handle, "unarmed-strike", use_bonus_action=True)
    assert [e.reason for e in events(live, AttackFailed)] == ["action_unavailable"]


def test_the_refusals() -> None:
    handle, live = _monk()
    with pytest.raises(IntentRejectedError) as unknown_actor:
        open_bonus_attacks(handle, "char:nobody")
    assert unknown_actor.value.reason == "actor_not_in_initiative"
    live.ended = True
    with pytest.raises(IntentRejectedError) as ended:
        open_bonus_attacks(handle, HERO)
    assert ended.value.reason == "combat_ended"
    with pytest.raises(UnknownHandleError):
        open_bonus_attacks(CombatHandle(handle_id="nope"), HERO)
