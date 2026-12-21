"""A cast or an item use the engine cannot evaluate is refused before it costs
anything.

SRD 5.2 Cure Wounds: the creature regains Hit Points "equal to 2d8 plus your
spellcasting ability modifier". A Rogue has no spellcasting ability, so its own
Cure Wounds is refused ``no_spellcasting``. The refusal is only for a spell
nothing gives the caster an ability for:

- a feat's spell names one (SRD 5.2 Magic Initiate: "Intelligence, Wisdom, or
  Charisma is your spellcasting ability for this feat's spells");
- so does a species' (SRD 5.2 Fiendish Legacy: "Intelligence, Wisdom, or
  Charisma is your spellcasting ability for the spells you cast with this
  trait");
- an item's needs none (SRD 5.2 Spells Cast from Items: "If the user doesn't
  have a spellcasting ability, their spellcasting ability modifier is +0 for
  the item").

A formula the engine evaluates for nobody is refused ``unsupported_activity``.

A spell or an item the loaded dataset does not hold is refused
``unknown_content``: the intent could never resolve.
"""

from __future__ import annotations

import copy
from collections.abc import Iterator
from dataclasses import fields
from typing import Any

import pytest
from dnd5e_srd_data.loader import BundledAssetLoader, MemoryAssetLoader

from dnd5e_engine.events import (
    AttackRolled,
    CastFailed,
    DamageApplied,
    EffectApplied,
    HealingApplied,
    IntentSubmitted,
    SaveRolled,
)
from dnd5e_engine.lib_loader import set_lib_loader_for_tests
from dnd5e_engine.orchestrator import _LiveCombat
from tests.c20_support import act, combatant, events, foe, pc, start

_SRD = BundledAssetLoader()
_HERO = "char:hero"
_FOE = "mon:foe"
_ROGUE: dict[str, Any] = {"class_slug": "rogue", "character_level": 5}
_CLERIC: dict[str, Any] = {"class_slug": "cleric", "character_level": 5, "wisdom": 16}
_REFUSALS = {"no_spellcasting", "unsupported_activity", "unknown_content"}


@pytest.fixture(autouse=True)
def _bundled_loader() -> Iterator[None]:
    set_lib_loader_for_tests(_SRD)
    yield
    set_lib_loader_for_tests(None)


def _start(seed: int = 1, **hero: Any):
    """A hero at 5 of 30 Hit Points with one slot of every level."""
    slots = {level: 1 for level in range(1, 10)}
    return start([pc(**{"hp_current": 5, "spell_slots": slots} | hero)], seed=seed)


def _cast(handle: Any, spell_id: str, target_id: str = _HERO, **intent: Any) -> None:
    act(handle, _HERO, intent_type="cast_spell", spell_id=spell_id, target_id=target_id, **intent)


# The grid never changes and the hooks are functions; every other field of the
# live combat is compared, the event stream apart.
_NOT_COMPARED = {"topology", "lifecycle", "event_listeners", "event_log", "event_queue", "rng"}


def _state(live: _LiveCombat) -> dict[str, Any]:
    state = {f.name: getattr(live, f.name) for f in fields(live) if f.name not in _NOT_COMPARED}
    return copy.deepcopy(state) | {"rng": live.rng.getstate()}


def _assert_refused(handle: Any, live: _LiveCombat, reason: str, **intent: Any) -> None:
    """The intent emits one ``CastFailed`` and changes nothing else."""
    before, logged, queued = _state(live), len(live.event_log), live.event_queue.qsize()
    act(handle, _HERO, **intent)
    assert _state(live) == before
    [failure] = live.event_log[logged:]
    assert isinstance(failure, CastFailed)
    assert (failure.actor_id, failure.reason) == (_HERO, reason)
    assert failure.spell_id == intent.get("spell_id", "")
    assert live.event_queue.qsize() == queued + 1


# ── no spellcasting ability ──────────────────────────────────────────────────


@pytest.mark.parametrize("class_slug", ["rogue", "barbarian", None])
@pytest.mark.parametrize(
    ("spell_id", "target_id"),
    [
        ("cure-wounds", _HERO),  # an Action, a slot
        ("healing-word", _HERO),  # a Bonus Action
        ("heroism", _HERO),  # Concentration, Temporary Hit Points
        ("mass-cure-wounds", _HERO),  # an area
        ("sorcerous-burst", _FOE),  # a spell attack cantrip
        ("flame-blade", _FOE),  # a spell attack that adds the modifier on a hit
    ],
)
def test_a_spell_that_needs_an_ability_the_caster_lacks_is_refused(
    class_slug: str | None, spell_id: str, target_id: str
) -> None:
    handle, live = _start(class_slug=class_slug, character_level=5)
    _assert_refused(
        handle,
        live,
        "no_spellcasting",
        intent_type="cast_spell",
        spell_id=spell_id,
        target_id=target_id,
    )


def test_the_refused_caster_still_has_its_turn() -> None:
    handle, live = _start(**_ROGUE)
    _cast(handle, "cure-wounds")
    act(handle, _HERO, intent_type="attack", weapon_id="dagger", target_id=_FOE)
    assert events(live, AttackRolled)


def test_a_refused_cast_keeps_a_running_concentration() -> None:
    handle, live = _start(**_ROGUE)
    _cast(handle, "shield-of-faith")
    assert events(live, EffectApplied)
    assert combatant(live).concentration_effect_id is not None
    _assert_refused(
        handle,
        live,
        "no_spellcasting",
        intent_type="cast_spell",
        spell_id="cure-wounds",
        target_id=_HERO,
    )


def test_readying_the_spell_is_refused_too() -> None:
    """Released on another creature's turn, it would be too late to refuse."""
    handle, live = _start(**_ROGUE)
    _assert_refused(
        handle,
        live,
        "no_spellcasting",
        intent_type="ready",
        spell_id="cure-wounds",
        reaction_trigger="hit_by_attack",
    )


# ── the casters that have one ────────────────────────────────────────────────


def _healing(modifier_from: dict[str, Any], *, seed: int = 1) -> int:
    handle, live = _start(seed, **modifier_from)
    _cast(handle, "cure-wounds")
    assert not events(live, CastFailed)
    [healed] = events(live, HealingApplied)
    return healed.amount


def test_a_feats_spell_uses_the_ability_the_feat_names() -> None:
    named = {"spell_abilities": {"cure-wounds": "cha"}}
    assert _healing(_ROGUE | named | {"charisma": 18}) == 4 + _healing(_ROGUE | named)


def test_a_multiclass_caster_uses_its_casting_class() -> None:
    """A Rogue 3 / Cleric 2 casts with Wisdom, as a Cleric 5 does."""
    rogue_cleric = _ROGUE | {"classes": {"rogue": 3, "cleric": 2}, "wisdom": 16}
    assert _healing(rogue_cleric) == _healing(_CLERIC)
    handle, live = _start(**rogue_cleric)
    _cast(handle, "sacred-flame", _FOE)
    assert {e.dc for e in events(live, SaveRolled)} == {8 + 3 + 3}


def _species_spells() -> list[tuple[str, str]]:
    granted = [
        (species.slug, spell.slug)
        for slug in _SRD.list_slugs("species")
        if (species := _SRD.get_species(slug)) is not None
        for advancement in species.advancement
        for item in (advancement.configuration or {}).get("items", [])
        if (spell := _SRD.get_spell_by_uuid(item.get("uuid", ""))) is not None
    ]
    return sorted(set(granted))


def test_the_species_spells_are_found() -> None:
    assert ("tiefling-infernal", "fire-bolt") in _species_spells()


@pytest.mark.parametrize(("species_slug", "spell_id"), _species_spells())
def test_a_species_spell_resolves_for_a_rogue(species_slug: str, spell_id: str) -> None:
    """With the ability its trait asks for named, or not named by the host."""
    for named in ({}, {"spell_abilities": {spell_id: "cha"}}):
        handle, live = _start(**_ROGUE, species_slug=species_slug, **named)
        _cast(handle, spell_id, _FOE)
        assert not {e.reason for e in events(live, CastFailed)} & _REFUSALS


def test_a_species_spell_attacks_with_the_ability_the_trait_names() -> None:
    handle, live = _start(
        **_ROGUE,
        species_slug="tiefling-infernal",
        charisma=18,
        spell_abilities={"fire-bolt": "cha"},
    )
    _cast(handle, "fire-bolt", _FOE)
    assert [e.modifier for e in events(live, AttackRolled)] == [3 + 4]


# ── items ────────────────────────────────────────────────────────────────────


def _staff_of_healing(user: dict[str, Any]) -> int:
    """The Hit Points a Staff of Healing's Cure Wounds restores to its user."""
    staff, spell = _SRD.get_item("staff-of-healing"), _SRD.get_spell("cure-wounds")
    assert staff is not None
    assert spell is not None
    [activity] = [
        a for a in staff.activities if a.kind == "cast" and a.spell.uuid == spell.foundry_uuid
    ]
    handle, live = _start(attuned_items=(staff.slug,), **user)
    act(
        handle,
        _HERO,
        intent_type="use_item",
        item_id=staff.slug,
        activity_id=activity.id,
        target_id=_HERO,
    )
    [healed] = events(live, HealingApplied)
    return healed.amount


def test_an_items_healing_spell_adds_the_users_modifier_or_zero() -> None:
    rogue = _staff_of_healing(_ROGUE | {"wisdom": 16, "charisma": 18})
    assert _staff_of_healing(_CLERIC) == rogue + 3
    assert _staff_of_healing(_CLERIC | {"wisdom": 10}) == rogue
    assert _staff_of_healing(_ROGUE | {"charisma": 18, "spell_abilities": {"light": "cha"}}) == (
        rogue + 4
    )


@pytest.mark.parametrize(("monster_id", "modifier"), [("mage", 3), (None, 0)])
def test_a_monsters_item_heals_with_its_own_modifier(monster_id: str | None, modifier: int) -> None:
    """A Mage's Intelligence 17, or +0 for a creature with no spellcasting."""
    staff, spell = _SRD.get_item("staff-of-healing"), _SRD.get_spell("cure-wounds")
    mage = _SRD.get_monster("mage")
    assert staff is not None
    assert spell is not None
    assert mage is not None
    activity = next(
        a for a in staff.activities if a.kind == "cast" and a.spell.uuid == spell.foundry_uuid
    )
    # A flat 10 + modifier in place of the dice, cast at its own level.
    [heal] = spell.activities
    flat = heal.healing.model_copy(update={"number": None, "bonus": "10 + @mod"})
    activity = activity.model_copy(
        update={"spell": activity.spell.model_copy(update={"level": spell.level})}
    )
    loader = MemoryAssetLoader(
        items=[staff.model_copy(update={"activities": [activity], "requires_attunement": False})],
        spells=[
            spell.model_copy(update={"activities": [heal.model_copy(update={"healing": flat})]})
        ],
        monsters=[mage],
    )
    set_lib_loader_for_tests(loader)
    user = foe(entity_id="mon:user", initiative=30, monster_template_slug=monster_id, hp_current=1)
    handle, live = start([pc()], seed=1, encounter=[user])
    act(handle, "mon:user", intent_type="use_item", item_id=staff.slug, target_id="mon:user")
    assert [e.amount for e in events(live, HealingApplied)] == [10 + modifier]


# ── formulas the engine evaluates for nobody ─────────────────────────────────


@pytest.mark.parametrize(
    "spell_id", ["delayed-blast-fireball", "phantasmal-killer", "sorcerous-burst", "tsunami"]
)
def test_a_spell_the_engine_cannot_evaluate_is_refused(spell_id: str) -> None:
    handle, live = _start(**_CLERIC)
    _assert_refused(
        handle,
        live,
        "unsupported_activity",
        intent_type="cast_spell",
        spell_id=spell_id,
        target_id=_FOE,
        direction=(1, 0),
    )


@pytest.mark.parametrize(
    "item_id", ["hat-of-many-spells", "helm-of-brilliance", "staff-of-striking"]
)
def test_an_item_the_engine_cannot_evaluate_is_refused(item_id: str) -> None:
    handle, live = _start(**_CLERIC, attuned_items=(item_id,))
    _assert_refused(
        handle,
        live,
        "unsupported_activity",
        intent_type="use_item",
        item_id=item_id,
        target_id=_FOE,
    )


@pytest.mark.parametrize(
    ("item_id", "activity_id"),
    [
        ("poisoned-darts", None),  # resolves its (1d3) * 2d6 trigger among the four
        ("wand-of-wonder", "R4TuLg6r7fTmIMF9"),  # Stream of Gems, 1d4 * 10
    ],
)
def test_an_item_whose_formula_is_a_product_is_not_refused(
    item_id: str, activity_id: str | None
) -> None:
    handle, live = _start(**_CLERIC, attuned_items=(item_id,))
    act(
        handle,
        _HERO,
        intent_type="use_item",
        item_id=item_id,
        activity_id=activity_id,
        target_id=_FOE,
    )
    assert events(live, CastFailed) == []
    assert events(live, IntentSubmitted)
    assert events(live, DamageApplied)


# ── content the dataset does not hold ────────────────────────────────────────


@pytest.mark.parametrize(
    "intent",
    [
        {"intent_type": "cast_spell", "spell_id": "no-such-spell", "target_id": _FOE},
        {"intent_type": "cast_spell", "spell_id": "no-such-spell", "slot_level": 3},
        {
            "intent_type": "ready",
            "spell_id": "no-such-spell",
            "reaction_trigger": "hit_by_attack",
        },
        {"intent_type": "use_item", "item_id": "no-such-item", "target_id": _FOE},
    ],
    ids=["cast", "upcast", "ready", "item"],
)
def test_content_the_dataset_lacks_is_refused(intent: dict[str, Any]) -> None:
    """The Action, the slots and the charges are untouched, and the turn stays."""
    handle, live = _start(**_CLERIC)
    _assert_refused(handle, live, "unknown_content", **intent)
    act(handle, _HERO, intent_type="attack", weapon_id="dagger", target_id=_FOE)
    assert events(live, AttackRolled)


def test_a_charged_item_whose_spell_the_dataset_lacks_is_refused() -> None:
    """A Wand of Fireballs in a dataset with no Fireball spends no charge."""
    wand = _SRD.get_item("wand-of-fireballs")
    assert wand is not None
    set_lib_loader_for_tests(MemoryAssetLoader(items=[wand]))
    handle, live = _start(**_ROGUE, attuned_items=(wand.slug,))
    for charges in ({}, {"charges_to_spend": 2}):
        _assert_refused(
            handle,
            live,
            "unknown_content",
            intent_type="use_item",
            item_id=wand.slug,
            target_id=_FOE,
            **charges,
        )


def _casts(item: Any) -> list[tuple[str, bool]]:
    """``(activity id, whether the dataset holds its spell)`` per cast of ``item``."""
    return [
        (a.id, _SRD.get_spell_by_uuid(a.spell.uuid) is not None)
        for a in item.activities
        if a.kind == "cast"
    ]


def test_the_rod_of_alertness_is_the_one_bundled_item_with_a_missing_spell() -> None:
    items = [item for slug in _SRD.list_slugs("items") if (item := _SRD.get_item(slug))]
    assert [i.slug for i in items if not all(held for _, held in _casts(i))] == ["rod-of-alertness"]


def test_the_rod_of_alertness_refuses_only_the_spell_that_is_missing() -> None:
    rod = _SRD.get_item("rod-of-alertness")
    assert rod is not None
    for activity_id, held in _casts(rod):
        handle, live = _start(**_CLERIC, attuned_items=(rod.slug,))
        use = {"intent_type": "use_item", "item_id": rod.slug, "activity_id": activity_id}
        if held:
            act(handle, _HERO, **use)
            assert not events(live, CastFailed)
            assert events(live, IntentSubmitted)
        else:
            _assert_refused(handle, live, "unknown_content", **use)


# ── a charge spend that buys a level no spell has ────────────────────────────


def _host_wand(*, level: int, pool: int) -> str:
    """Install a host's wand: Fireball at ``level`` for 1 charge, one level
    higher per extra charge, with no stated maximum."""
    wand, fireball = _SRD.get_item("wand-of-fireballs"), _SRD.get_spell("fireball")
    assert wand is not None
    assert wand.uses is not None
    assert fireball is not None
    [cast] = wand.activities
    scaling = cast.consumption.scaling.model_copy(update={"max": ""})
    cast = cast.model_copy(
        update={
            "spell": cast.spell.model_copy(update={"level": level}),
            "consumption": cast.consumption.model_copy(update={"scaling": scaling}),
        }
    )
    homebrew = wand.model_copy(
        update={
            "slug": "host-wand",
            "requires_attunement": False,
            "activities": [cast],
            "uses": wand.uses.model_copy(update={"max": str(pool)}),
        }
    )
    set_lib_loader_for_tests(MemoryAssetLoader(items=[homebrew], spells=[fireball]))
    return homebrew.slug


def test_charges_that_buy_a_level_above_9_are_refused() -> None:
    """Level 5 for 1 charge: 5 charges buy level 9, 6 would buy level 10."""
    item_id = _host_wand(level=5, pool=20)
    for charges in (6, 20):
        handle, live = _start(**_ROGUE)
        _assert_refused(
            handle,
            live,
            "invalid_charge_spend",
            intent_type="use_item",
            item_id=item_id,
            target_id=_FOE,
            charges_to_spend=charges,
        )


def test_charges_that_buy_level_9_are_spent() -> None:
    item_id = _host_wand(level=5, pool=20)
    handle, live = _start(**_ROGUE)
    act(
        handle,
        _HERO,
        intent_type="use_item",
        item_id=item_id,
        target_id=_FOE,
        charges_to_spend=5,
    )
    assert not events(live, CastFailed)
    assert events(live, DamageApplied)
    assert live.custom_counters_by_entity[_HERO] == {f"item_use:{item_id}": {"spent": 5}}


# ── the whole dataset ────────────────────────────────────────────────────────


@pytest.mark.parametrize("hero", [_ROGUE, _CLERIC], ids=["rogue", "cleric"])
def test_no_bundled_spell_raises_or_is_refused_after_it_is_spent(hero: dict[str, Any]) -> None:
    for slug in _SRD.list_slugs("spells"):
        handle, live = _start(**hero)
        before = _state(live)
        _cast(handle, slug, _FOE, direction=(1, 0))
        if {e.reason for e in events(live, CastFailed)} & _REFUSALS:
            assert _state(live) == before, slug
            assert not events(live, IntentSubmitted), slug


def test_no_bundled_item_raises_or_is_refused_after_it_is_spent() -> None:
    items = [item for slug in _SRD.list_slugs("items") if (item := _SRD.get_item(slug))]
    for item in items:
        for activity_id in [None, *(a.id for a in item.activities)] if item.activities else []:
            handle, live = _start(**_ROGUE, attuned_items=(item.slug,))
            before = _state(live)
            act(
                handle,
                _HERO,
                intent_type="use_item",
                item_id=item.slug,
                activity_id=activity_id,
                target_id=_FOE,
                direction=(1, 0),
            )
            if {e.reason for e in events(live, CastFailed)} & _REFUSALS:
                assert _state(live) == before, (item.slug, activity_id)
                assert not events(live, IntentSubmitted), (item.slug, activity_id)
