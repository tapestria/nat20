"""One cast resolves a spell once.

A spell its caster can aim again while it lasts carries the cast and the
later-turn repeat as two activities landing the same effects. Only the cast's
resolve when the spell is cast. SRD 5.2 Hunter's Mark: "You magically mark one
creature", and "If the target drops to 0 Hit Points before this spell ends,
you can take a Bonus Action to move the mark to a new creature". Sunbeam:
"Until the spell ends, you can take a Magic action to create a new Line of
radiance."
"""

from __future__ import annotations

import random

import pytest
from dnd5e_srd_data.loader import BundledAssetLoader
from dnd5e_srd_data.schema.common import CastActivity

from dnd5e_engine.activities.build_context import build_activity_context
from dnd5e_engine.activities.cast import resolve_cast
from dnd5e_engine.activities.preflight import unresolvable_formula
from dnd5e_engine.events import (
    CombatEvent,
    ConcentrationDropped,
    DamageApplied,
    EffectApplied,
    EffectExpired,
    SaveRolled,
)
from dnd5e_engine.orchestrator import _drop_concentration, _emit
from dnd5e_engine.spellcasting import cast_activities
from tests.c21_support import act, combatant, events, foe, monster_turn, pc, start

HERO = "char:hero"
FOE = "mon:foe"


def _caster(spell: str, level: int) -> dict[str, object]:
    return {"class_slug": "wizard", "spells_known": [spell], "spell_slots": {level: 2}}


def _left_out(slug: str) -> list[str]:
    spell = BundledAssetLoader().get_spell(slug)
    assert spell is not None
    kept = [a.id for a in cast_activities(spell)]
    return [a.name or a.kind for a in spell.activities if a.id not in kept]


@pytest.mark.parametrize(
    ("slug", "left_out"),
    [
        # Repeats of the cast, and the damage of later hits.
        ("eyebite", ["While Concentrating"]),
        ("hex", ["Bonus Hex Damage", "Curse New Creature"]),
        ("hunters-mark", ["Bonus Mark Damage", "Move Mark"]),
        ("sunbeam", ["Create New Sunbeam"]),
        # What a later turn or event calls for.
        ("acid-arrow", ["Lingering Acid Damage"]),
        ("call-lightning", ["damage"]),
        ("ensnaring-strike", ["Start of Turn Damage"]),
        ("haste", ["Apply Lethargy"]),
        ("heat-metal", ["Reheat"]),
        ("searing-smite", ["Start of Turn Save"]),
        ("weird", ["End of Turn Save"]),
        # Alternatives, of which one cast does one.
        ("blade-barrier", ["Blade Ring"]),
        ("divine-smite", ["Unholy Creature Damage"]),
        ("freezing-sphere", ["Freeze Water", "Cast and Hold", "Throw Held Globe"]),
        ("wall-of-fire", ["Create Ring", "damage"]),
        # A spell whose cast is its first use keeps it.
        ("spirit-guardians", []),
        ("stinking-cloud", []),
        ("fireball", []),
    ],
)
def test_what_a_cast_leaves_out(slug: str, left_out: list[str]) -> None:
    assert _left_out(slug) == left_out


def test_no_cast_harms_one_creature_twice() -> None:
    """Every spell of the dataset resolves at most one harmful activity when it
    is cast, but for the four whose text has two at once."""
    twice = set()
    loader = BundledAssetLoader()
    for slug in loader.list_slugs("spells"):
        spell = loader.get_spell(slug)
        assert spell is not None
        harm = [a for a in cast_activities(spell) if a.kind in ("attack", "damage", "save")]
        if len(harm) > 1:
            twice.add(slug)
    assert twice == {
        "delayed-blast-fireball",  # refused before it resolves
        "heat-metal",  # the damage, and the save against dropping the object
        "scrying",  # nine ways to know the target, none in a fight
        "true-strike",  # refused before it resolves
    }


def test_hunters_mark_marks_its_target_once_and_ends_whole() -> None:
    handle, live = start([pc(**_caster("hunters-mark", 1))], seed=1)
    act(handle, HERO, intent_type="cast_spell", spell_id="hunters-mark", target_id=FOE)
    assert [e.effect.target_id for e in events(live, EffectApplied)] == [FOE]
    assert [e.name for e in live.active_effects[FOE]] == ["Hunter's Mark"]
    assert [c.condition for c in combatant(live, FOE).conditions] == ["marked"]

    _drop_concentration(live, HERO)
    assert len(events(live, ConcentrationDropped)) == 1
    assert len(events(live, EffectExpired)) == 1
    assert live.active_effects[FOE] == []
    assert combatant(live, FOE).conditions == []


def test_a_moved_mark_leaves_nothing_on_the_old_target() -> None:
    handle, live = start(
        [pc(**_caster("hunters-mark", 1))],
        seed=1,
        encounter=[foe(), foe(entity_id="mon:next", initiative=2)],
    )
    act(handle, HERO, intent_type="cast_spell", spell_id="hunters-mark", target_id=FOE)
    _emit(
        live,
        DamageApplied(target_id=FOE, amount=500, damage_type="force", is_overkill=False),
        dealer_id=HERO,
    )
    while live.initiative[live.current_turn_index].entity_id != HERO:
        monster_turn(handle)
    combatant(live).bonus_action_available = True
    act(handle, HERO, intent_type="move_mark", target_id="mon:next")
    held = {who: [e.name for e in effects] for who, effects in live.active_effects.items()}
    assert held == {FOE: [], "mon:next": ["Hunter's Mark"]}


def test_hex_lands_each_effect_once() -> None:
    handle, live = start([pc(**_caster("hex", 1))], seed=1)
    act(handle, HERO, intent_type="cast_spell", spell_id="hex", target_id=FOE)
    ids = [e.effect.id for e in events(live, EffectApplied)]
    assert ids
    assert len(ids) == len(set(ids))


@pytest.mark.parametrize("spell", ["eyebite", "sunbeam"])
def test_a_save_spell_cast_once_calls_for_one_save(spell: str) -> None:
    handle, live = start([pc(**_caster(spell, 6))], seed=1)
    act(handle, HERO, intent_type="cast_spell", spell_id=spell, target_id=FOE, slot_level=6)
    assert [e.target_id for e in events(live, SaveRolled)] == [FOE]
    assert len(events(live, DamageApplied)) == (1 if spell == "sunbeam" else 0)


def test_a_mark_cast_through_an_item_lands_once() -> None:
    _, live = start([pc()], seed=1)
    spell = BundledAssetLoader().get_spell("hunters-mark")
    assert spell is not None
    assert spell.foundry_uuid is not None
    out: list[CombatEvent] = []
    ctx = build_activity_context(
        combatant(live),
        [combatant(live, FOE)],
        rng=random.Random(1),
        event_emitter=out.append,
        slot_level=1,
        base_spell_level=1,
        spellcasting_ability=None,
        concentration=False,
        source_passive_effects=[],
        passive_damage_modifiers={},
        save_modifiers={},
        spell_book={spell.foundry_uuid: spell},
    )
    wrapper = CastActivity.model_validate(
        {"id": "a", "kind": "cast", "spell": {"uuid": spell.foundry_uuid}}
    )
    resolve_cast(wrapper, ctx)
    assert len([e for e in out if isinstance(e, EffectApplied)]) == 1


@pytest.mark.parametrize("broken", ["Sunbeam", "Create New Sunbeam"])
def test_only_what_the_cast_resolves_can_refuse_an_items_cast(broken: str) -> None:
    """The check made before an item's cast is paid for reads the activities the
    cast resolves. A formula it can't evaluate refuses the cast when the cast
    would roll it, and not when only the later-turn repeat would."""
    _, live = start([pc()], seed=1)
    spell = BundledAssetLoader().get_spell("sunbeam")
    assert spell is not None
    assert spell.foundry_uuid is not None
    spell = spell.model_copy(deep=True)
    repeat = next(a for a in spell.activities if a.name == "Create New Sunbeam")
    activity = repeat if broken == repeat.name else cast_activities(spell)[0]
    part = activity.damage.parts[0]
    activity.damage.parts[0] = part.model_copy(update={"bonus": "@item.uses.value"})
    ctx = build_activity_context(
        combatant(live),
        [],
        rng=random.Random(1),
        event_emitter=lambda _event: None,
        slot_level=6,
        base_spell_level=6,
        spellcasting_ability=None,
        concentration=False,
        source_passive_effects=[],
        passive_damage_modifiers={},
        save_modifiers={},
        spell_book={spell.foundry_uuid: spell},
    )
    wrapper = CastActivity.model_validate(
        {"id": "a", "kind": "cast", "spell": {"uuid": spell.foundry_uuid}}
    )
    assert (unresolvable_formula([wrapper], ctx) is None) == (activity is repeat)
