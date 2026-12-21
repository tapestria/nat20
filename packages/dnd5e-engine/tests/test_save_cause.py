"""``SaveRolled`` says why the save was rolled: the kind of thing that forced it
(``cause``), which one (``source_id``) and whose (``source_entity_id``), at
every site that rolls one. What each save does is covered by its mechanic's own
tests.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from typing import Any

import pytest
from dnd5e_srd_data.loader import BundledAssetLoader
from dnd5e_srd_data.schema.common import SaveActivity

from dnd5e_engine.events import DamageApplied, EffectApplied, SaveRolled
from dnd5e_engine.lib_loader import get_lib_loader, set_lib_loader_for_tests
from dnd5e_engine.orchestrator import (
    _LiveCombat,
    _resolve_monster_parts,
    _resolve_opportunity_attack,
    advance_monster_turn,
)
from tests.c20_support import act, combatant, events, foe, hold_person, monster_turn, pc, start
from tests.c20_support import wizard as _wizard

HERO = "char:hero"
WIZ = "char:wiz"
FOE = "mon:foe"


@pytest.fixture(autouse=True)
def _bundled_loader() -> Iterator[None]:
    set_lib_loader_for_tests(BundledAssetLoader())
    yield
    set_lib_loader_for_tests(None)


def wizard(**fields: Any) -> Any:
    return _wizard(**({"initiative": 25} | fields))


def _causes(live: _LiveCombat) -> list[tuple[str, str | None, str | None, str | None]]:
    """Each save as ``(who saved, cause, source_id, source_entity_id)``."""
    return [
        (e.target_id, e.cause, e.source_id, e.source_entity_id) for e in events(live, SaveRolled)
    ]


def test_the_fields_default_to_none() -> None:
    """An event built or stored without them stays valid."""
    stored = {"target_id": FOE, "ability": "con", "dc": 10, "roll_total": 3, "succeeded": False}
    save = SaveRolled.model_validate(stored)
    assert (save.cause, save.source_id, save.source_entity_id) == (None, None, None)


# ── activity ────────────────────────────────────────────────────────────────


def test_a_spells_save_names_the_spell_and_its_caster() -> None:
    handle, live = start([wizard()], seed=1)
    hold_person(handle, FOE)
    assert _causes(live)[0] == (FOE, "activity", "hold-person", WIZ)


def test_an_items_own_save_names_the_item_and_its_user() -> None:
    handle, live = start([pc()], seed=1)
    act(handle, HERO, intent_type="use_item", item_id="pipes-of-haunting", target_id=FOE)
    assert _causes(live) == [(FOE, "activity", "pipes-of-haunting", HERO)]


def test_a_spell_cast_from_an_item_is_the_source_not_the_item() -> None:
    handle, live = start([pc(attuned_items=("hat-of-many-spells",))], seed=1)
    act(
        handle,
        HERO,
        intent_type="use_item",
        item_id="hat-of-many-spells",
        activity_id="1Oov0JtLLqUAI5g2",
        target_id=FOE,
    )
    assert {c[1:] for c in _causes(live)} == {("activity", "fireball", HERO)}


def test_a_features_save_names_the_feature() -> None:
    """Breath Weapon's Cone."""
    drake = pc(species_slug="dragonborn", character_level=5)
    handle, live = start([drake], seed=1)
    act(
        handle,
        HERO,
        intent_type="use_feature",
        feature_id="breath-weapon",
        activity_id="dxCRYmNSSGp6L2yh",
        direction=(1, 0),
    )
    assert _causes(live) == [(FOE, "activity", "breath-weapon", HERO)]


def test_a_weapon_riders_save_names_the_weapon() -> None:
    """The Mace of Disruption's rider, on the swing that hit."""
    handle, live = start([pc(attuned_items=("mace-of-disruption",), attack_bonus=30)], seed=1)
    act(handle, HERO, intent_type="attack", weapon_id="mace-of-disruption", target_id=FOE)
    assert _causes(live) == [(FOE, "activity", "mace-of-disruption", HERO)]


def test_a_monster_attacks_rider_names_the_action() -> None:
    handle, live = start([pc(ac=1)], seed=1, encounter=[foe(monster_template_slug="cockatrice")])
    act(handle, HERO, intent_type="pass")
    monster_turn(handle)
    assert {c[1:] for c in _causes(live)} == {("activity", "petrifying-bite", FOE)}


def test_each_part_of_a_monsters_turn_names_its_own_action() -> None:
    """Parts resolved together against one target keep their own source."""
    _, live = start([pc()], seed=1, encounter=[foe(monster_template_slug="ghoul")])
    parts = [
        (action, activity)
        for monster, slug in (("ghoul", "claw"), ("ghast", "claw"), ("death-dog", "bite"))
        for action in get_lib_loader().get_monster(monster).actions
        if action.slug == slug
        for activity in action.activities
        if isinstance(activity, SaveActivity)
    ]
    _resolve_monster_parts(live, combatant(live, FOE), combatant(live, HERO), parts)
    assert [c[2] for c in _causes(live)] == ["claw", "claw", "bite"]


def test_a_monsters_area_save_names_the_action() -> None:
    handle, live = start([pc()], seed=1, encounter=[foe(monster_template_slug="hell-hound")])
    act(handle, HERO, intent_type="pass")
    monster_turn(handle)
    assert _causes(live)[0] == (HERO, "activity", "fire-breath", FOE)


def test_a_legendary_actions_save_names_the_action() -> None:
    handle, live = start([pc()], seed=1, encounter=[foe(monster_template_slug="lich")])
    act(handle, HERO, intent_type="pass")
    asyncio.run(advance_monster_turn(handle, legendary=True))
    assert _causes(live) == [(HERO, "activity", "disrupt-life", FOE)]


def test_an_opportunity_attacks_rider_names_the_action() -> None:
    """The Cockatrice's Petrifying Bite, made as a Reaction."""
    _, live = start([pc(ac=1)], seed=1, encounter=[foe(monster_template_slug="cockatrice")])
    _resolve_opportunity_attack(live, combatant(live, FOE), combatant(live, HERO))
    assert {c[1:] for c in _causes(live)} == {("activity", "petrifying-bite", FOE)}


# ── mastery, contest, trait ─────────────────────────────────────────────────


def test_topples_save_is_a_masterys() -> None:
    handle, live = start([pc(attack_bonus=30)], seed=1)
    act(handle, HERO, intent_type="attack", weapon_id="battleaxe", target_id=FOE)
    assert _causes(live) == [(FOE, "mastery", "mastery:topple", HERO)]


@pytest.mark.parametrize("option", ["grapple", "shove"])
def test_an_unarmed_strike_options_save_is_a_contest(option: str) -> None:
    handle, live = start([pc()], seed=1)
    act(handle, HERO, intent_type=option, target_id=FOE)
    assert _causes(live) == [(FOE, "contest", f"contest:{option}", HERO)]


def test_undead_fortitudes_save_is_the_creatures_own() -> None:
    """It is emitted just before the damage it answers, so the attacker is on
    neither event; the save names the trait's bearer."""
    zombie = foe(monster_template_slug="zombie", hp_current=1, hp_max=22)
    handle, live = start([pc(attack_bonus=30)], seed=1, encounter=[zombie])
    act(handle, HERO, intent_type="attack", weapon_id="longsword", target_id=FOE)
    assert _causes(live) == [(FOE, "trait", "trait:undead-fortitude", FOE)]
    log = live.event_log
    save = next(i for i, e in enumerate(log) if isinstance(e, SaveRolled))
    assert isinstance(log[save + 1], DamageApplied)


# ── repeat ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("auto_fails", [False, True])
def test_a_repeat_save_names_the_spell_and_the_caster_it_repeats(auto_fails: bool) -> None:
    seed = next(s for s in range(50) if _held(s))
    handle, live = start([wizard()], seed=seed)
    hold_person(handle, FOE)
    if auto_fails:
        [spec] = next(iter(live.repeat_save_on_turn_end.values()))
        spec["ability"] = "str"  # Paralyzed: "You automatically fail Strength ... saves"
    monster_turn(handle)
    assert _causes(live) == [
        (FOE, "activity", "hold-person", WIZ),
        (FOE, "repeat", "hold-person", WIZ),
    ]


def _held(seed: int) -> bool:
    handle, live = start([wizard()], seed=seed)
    hold_person(handle, FOE)
    return bool(events(live, EffectApplied)) and bool(live.repeat_save_on_turn_end)
