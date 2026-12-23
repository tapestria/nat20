"""``CastFailed`` refuses spells, item uses and feature uses alike, so it names
which: ``spell_id``, ``item_id`` or ``feature_id``. ``IntentSubmitted`` names the
same three for an accepted intent. Every refused feature activity's
``feature_id`` is held by ``test_feature_activity_conformance.py``.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from dnd5e_srd_data.loader import BundledAssetLoader, MemoryAssetLoader

from dnd5e_engine.events import CastFailed, IntentSubmitted
from dnd5e_engine.lib_loader import set_lib_loader_for_tests
from dnd5e_engine.orchestrator import IntentRejectedError, _update_combatant
from tests.c20_support import act, events, foe, pc, start

HERO = "char:hero"
FOE = "mon:foe"


@pytest.fixture(autouse=True)
def _bundled_loader() -> Iterator[None]:
    set_lib_loader_for_tests(BundledAssetLoader())
    yield
    set_lib_loader_for_tests(None)


def _refusal(hero: dict[str, Any], **intent: Any) -> CastFailed:
    """The one event a refused ``intent`` emits."""
    handle, live = start([pc(**hero)], seed=1)
    mark = len(live.event_log)
    act(handle, HERO, target_id=FOE, **intent)
    [failure] = live.event_log[mark:]
    assert isinstance(failure, CastFailed)
    return failure


def test_the_fields_default_to_none() -> None:
    """Events built or stored without them stay valid."""
    stored = {"actor_id": HERO, "spell_id": "", "reason": "not_attuned"}
    failure = CastFailed.model_validate(stored)
    assert (failure.item_id, failure.feature_id) == (None, None)
    submitted = IntentSubmitted.model_validate({"actor_id": HERO, "intent_type": "use_feature"})
    assert submitted.feature_id is None


@pytest.mark.parametrize(
    ("item_id", "extra", "reason"),
    [
        ("hat-of-many-spells", {}, "not_attuned"),
        ("potion-of-healing", {"charges_to_spend": 2}, "invalid_charge_spend"),
    ],
)
def test_a_refused_item_use_names_the_item(
    item_id: str, extra: dict[str, Any], reason: str
) -> None:
    failure = _refusal({}, intent_type="use_item", item_id=item_id, **extra)
    assert failure == CastFailed(actor_id=HERO, spell_id="", reason=reason, item_id=item_id)


def test_an_item_refused_by_the_action_economy_is_named_too() -> None:
    """A gate that knows nothing of items: the Action is already spent."""
    handle, live = start([pc()], seed=1)
    _update_combatant(live, HERO, action_available=False, bonus_action_available=False)
    act(handle, HERO, intent_type="use_item", item_id="potion-of-healing", target_id=HERO)
    [failure] = events(live, CastFailed)
    assert (failure.reason, failure.item_id) == ("no_action_economy", "potion-of-healing")


@pytest.mark.parametrize(
    ("item_id", "extra", "reason"),
    [
        ("no-such-item", {}, "unknown_content"),
        # Its Detect Evil and Good points at a spell the dataset lacks.
        ("rod-of-alertness", {"activity_id": "1QtWQjNgCeQvsRXb"}, "unknown_content"),
        # ``10 + @scaling``, which the engine evaluates for nobody.
        ("hat-of-many-spells", {}, "unsupported_activity"),
    ],
)
def test_an_item_refused_for_its_content_is_named(
    item_id: str, extra: dict[str, Any], reason: str
) -> None:
    failure = _refusal(
        {"attuned_items": (item_id,)}, intent_type="use_item", item_id=item_id, **extra
    )
    assert failure == CastFailed(actor_id=HERO, spell_id="", reason=reason, item_id=item_id)


def test_an_item_refused_for_a_level_no_spell_has_is_named() -> None:
    """A host's wand: 6 charges cast its level 5 Fireball at level 10."""
    srd = BundledAssetLoader()
    wand, fireball = srd.get_item("wand-of-fireballs"), srd.get_spell("fireball")
    assert wand is not None
    assert wand.uses is not None
    assert fireball is not None
    [cast] = wand.activities
    scaling = cast.consumption.scaling.model_copy(update={"max": ""})
    cast = cast.model_copy(
        update={
            "spell": cast.spell.model_copy(update={"level": 5}),
            "consumption": cast.consumption.model_copy(update={"scaling": scaling}),
        }
    )
    uses = wand.uses.model_copy(update={"max": "20"})
    host = wand.model_copy(update={"activities": [cast], "uses": uses})
    set_lib_loader_for_tests(MemoryAssetLoader(items=[host], spells=[fireball]))
    failure = _refusal(
        {"attuned_items": (host.slug,)},
        intent_type="use_item",
        item_id=host.slug,
        charges_to_spend=6,
    )
    assert failure == CastFailed(
        actor_id=HERO, spell_id="", reason="invalid_charge_spend", item_id=host.slug
    )


@pytest.mark.parametrize(
    "intent",
    [
        {"intent_type": "cast_spell"},
        {"intent_type": "ready", "reaction_trigger": "hit_by_attack"},
    ],
    ids=["cast", "ready"],
)
def test_an_unknown_spell_names_only_the_spell(intent: dict[str, Any]) -> None:
    failure = _refusal({}, spell_id="no-such-spell", **intent)
    assert failure == CastFailed(actor_id=HERO, spell_id="no-such-spell", reason="unknown_content")


def test_a_refused_feature_use_names_the_feature() -> None:
    failure = _refusal({}, intent_type="use_feature", feature_id="rage")
    assert failure == CastFailed(
        actor_id=HERO, spell_id="", reason="feature_not_granted", feature_id="rage"
    )


def test_a_refused_spell_names_only_the_spell() -> None:
    """An ``item_id`` the intent carries but ``cast_spell`` ignores is not what
    was refused."""
    failure = _refusal(
        {"class_slug": "rogue"},
        intent_type="cast_spell",
        spell_id="cure-wounds",
        slot_level=1,
        item_id="potion-of-healing",
    )
    assert failure == CastFailed(actor_id=HERO, spell_id="cure-wounds", reason="no_spellcasting")


def test_the_intent_is_forgotten_once_it_is_resolved() -> None:
    """Accepted, refused or raising, nothing leaks into a later event."""
    handle, live = start([pc()], seed=1, encounter=[foe()])
    act(handle, HERO, intent_type="use_feature", feature_id="rage")
    assert live.submitted_intent is None
    with pytest.raises(IntentRejectedError):
        act(handle, HERO, intent_type="stand_up")
    assert live.submitted_intent is None
    act(handle, HERO, intent_type="use_item", item_id="potion-of-healing", target_id=HERO)
    assert live.submitted_intent is None


def test_an_accepted_feature_use_is_submitted_under_its_feature() -> None:
    handle, live = start([pc(class_slug="fighter", character_level=1)], seed=1)
    act(handle, HERO, intent_type="use_feature", feature_id="second-wind")
    [submitted] = events(live, IntentSubmitted)
    assert (submitted.intent_type, submitted.feature_id) == ("use_feature", "second-wind")
