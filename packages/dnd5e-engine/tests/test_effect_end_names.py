"""The end of an effect names itself: ``EffectExpired`` carries the effect's
display name and the spell, item or feature it came from, on every path that
ends one, so a host can narrate "Rage ends" from that event alone.
``ConcentrationDropped`` carries the same two fields.

Each test drives one ending path and reads the event; what the path does to
combat state is covered by that mechanic's own tests.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from typing import Any

import pytest
from dnd5e_srd_data.loader import BundledAssetLoader

from dnd5e_engine import ActiveEffect, ActiveEffectDuration, EffectSource, end_combat
from dnd5e_engine.events import (
    CombatantLeft,
    ConcentrationDropped,
    DamageApplied,
    EffectApplied,
    EffectExpired,
)
from dnd5e_engine.lib_loader import set_lib_loader_for_tests
from dnd5e_engine.orchestrator import _drop_concentration, _emit, _leave_roster, _LiveCombat
from dnd5e_engine.spatial import cell_id
from tests.c21_support import (
    act,
    cleric,
    druid,
    events,
    foe,
    monster_turn,
    pc,
    seat_summon,
    start,
    summoner,
    wizard,
)

HERO = "char:hero"
FOE = "mon:foe"


@pytest.fixture(autouse=True)
def _bundled_loader() -> Iterator[None]:
    set_lib_loader_for_tests(BundledAssetLoader())
    yield
    set_lib_loader_for_tests(None)


def _spell(slug: str, name: str) -> EffectSource:
    return EffectSource(kind="spell", id=slug, name=name)


def _feature(slug: str, name: str) -> EffectSource:
    return EffectSource(kind="feature", id=slug, name=name)


BLESS = _spell("bless", "Bless")
RAGE = _feature("rage", "Rage")
WILD_SHAPE = _feature("wild-shape", "Wild Shape")
POLYMORPH = _spell("polymorph", "Polymorph")


def _ends(live: _LiveCombat) -> list[tuple[str, str | None, EffectSource | None]]:
    return [(e.reason, e.name, e.source) for e in events(live, EffectExpired)]


def _drops(live: _LiveCombat) -> list[tuple[str, str | None, EffectSource | None]]:
    return [(e.effect_name, e.name, e.source) for e in events(live, ConcentrationDropped)]


def _hit(live: _LiveCombat, target_id: str, amount: int) -> None:
    _emit(
        live,
        DamageApplied(target_id=target_id, amount=amount, damage_type="fire", is_overkill=False),
    )


def _rage(handle: Any) -> None:
    act(handle, HERO, intent_type="use_feature", feature_id="rage")


# ── duration ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("duration", "flags"),
    [
        (ActiveEffectDuration(rounds=1), {}),
        (ActiveEffectDuration(seconds=6), {}),
        (ActiveEffectDuration(turns=1), {}),
        (ActiveEffectDuration(), {"until_end_of_next_turn_of": HERO}),
    ],
    ids=["rounds", "seconds", "turns", "until-end-of-next-turn"],
)
@pytest.mark.parametrize(
    "source", [EffectSource(kind="item", id="horn", name="Horn of Valour"), None]
)
def test_a_seeded_effect_that_runs_out_is_named(
    duration: ActiveEffectDuration, flags: dict[str, Any], source: EffectSource | None
) -> None:
    """A host's own effect ends under the name the host gave it, and under its
    source when the host gave one: the engine guesses none."""
    seeded = ActiveEffect(
        id="effect:valour",
        name="Valour",
        origin="item:horn:valour",
        target_id=HERO,
        duration=duration,
        flags=flags,
        source=source,
    )
    handle, live = start([pc()], seed=1, active_effects=[seeded])
    act(handle, HERO, intent_type="pass")
    assert _ends(live) == [("duration", "Valour", source)]


def test_an_items_effect_names_the_item_it_came_from() -> None:
    """A Potion of Climbing's effect is called "Climber"; its source says
    which potion wore off."""
    handle, live = start([pc()], seed=1)
    act(handle, HERO, intent_type="use_item", item_id="potion-of-climbing", target_id=HERO)
    [effect] = live.active_effects[HERO]
    live.active_effects[HERO] = [
        effect.model_copy(update={"duration": ActiveEffectDuration(rounds=1)})
    ]
    while not events(live, EffectExpired):
        if live.current_actor_id == HERO:
            act(handle, HERO, intent_type="pass")
        else:
            monster_turn(handle)
    potion = EffectSource(kind="item", id="potion-of-climbing", name="Potion of Climbing")
    assert _ends(live) == [("duration", "Climber", potion)]
    [applied] = events(live, EffectApplied)
    assert (applied.effect.name, applied.effect.source) == ("Climber", potion)


def test_a_readied_shield_that_lapses_is_named() -> None:
    """SRD 5.2 Shield lasts "until the start of your next turn"."""
    handle, live = start(
        [wizard(spells_known=["shield"], spell_slots={1: 1}), pc("char:ally", initiative=15)],
        seed=1,
        encounter=[foe(attack_bonus=5)],
    )
    act(
        handle,
        "char:wiz",
        intent_type="ready",
        spell_id="shield",
        reaction_trigger="hit_by_attack",
    )
    act(handle, "char:ally", intent_type="attack", weapon_id="mace", target_id="char:wiz")
    assert _ends(live) == []
    if live.current_actor_id == "char:ally":
        act(handle, "char:ally", intent_type="pass")
    monster_turn(handle)
    assert _ends(live) == [("duration", "Imperceptible Barrier", _spell("shield", "Shield"))]


# ── concentration ───────────────────────────────────────────────────────────


def _blessed() -> tuple[Any, _LiveCombat]:
    """The cleric blesses itself, which the dataset calls "Blessed"; the foe is
    too far away to reach it."""
    handle, live = start([cleric()], seed=1, encounter=[foe(zone_id=cell_id(9, 9))])
    act(
        handle,
        "char:cleric",
        intent_type="cast_spell",
        spell_id="bless",
        slot_level=1,
        target_id="char:cleric",
    )
    return handle, live


def test_concentration_ended_by_choice_is_named_on_both_events() -> None:
    handle, live = _blessed()
    monster_turn(handle)
    act(handle, "char:cleric", intent_type="drop_concentration")
    assert _drops(live) == [("effect:blessed", "Blessed", BLESS)]
    assert _ends(live) == [("concentration_drop", "Blessed", BLESS)]


@pytest.mark.parametrize("amount", [40, 80], ids=["dying", "dead"])
def test_a_concentrator_that_drops_names_what_it_held(amount: int) -> None:
    """40 damage leaves the 40-HP cleric Unconscious; 80 kills it outright
    (SRD 5.2 Instant Death)."""
    _, live = _blessed()
    _hit(live, "char:cleric", amount)
    assert ("char:cleric" in live.dead_ids) == (amount == 80)
    assert _drops(live) == [("effect:blessed", "Blessed", BLESS)]
    assert _ends(live) == [("concentration_drop", "Blessed", BLESS)]


def test_a_failed_concentration_save_names_what_broke() -> None:
    """39 damage: DC 19, which a CON 10 cleric's +0 reaches only on a 19 or 20."""
    _, live = _blessed()
    _hit(live, "char:cleric", 39)
    assert _drops(live) == [("effect:blessed", "Blessed", BLESS)]
    assert _ends(live) == [("concentration_drop", "Blessed", BLESS)]


def test_a_concentration_spell_that_runs_its_course_is_named() -> None:
    handle, live = _blessed()
    monster_turn(handle)
    live.concentration_rounds_remaining["char:cleric"] = 1
    act(handle, "char:cleric", intent_type="pass")
    assert _drops(live) == [("effect:blessed", "Blessed", BLESS)]
    assert _ends(live) == [("duration", "Blessed", BLESS)]


def test_a_new_concentration_spell_names_the_one_it_ends() -> None:
    """Spiritual Weapon applies no effect of its own: its anchor on the caster
    is named after the spell too."""
    handle, live = start([cleric()], seed=1, active_effects=[_seeded_bless("char:cleric")])
    act(
        handle,
        "char:cleric",
        intent_type="cast_spell",
        spell_id="spiritual-weapon",
        slot_level=2,
        target_id=FOE,
        target_zone_id=cell_id(1, 1),
    )
    assert _ends(live) == [("concentration_drop", "Bless", BLESS)]
    _drop_concentration(live, "char:cleric")
    force = _spell("spiritual-weapon", "Spiritual Weapon")
    assert _ends(live)[1:] == [("concentration_drop", "Spiritual Weapon", force)]


def _seeded_bless(target_id: str, caster_id: str = "char:cleric") -> ActiveEffect:
    return ActiveEffect(
        id="effect:bless",
        name="Bless",
        origin=f"cast:bless:{caster_id}",
        target_id=target_id,
        flags={"concentration": True},
        source=BLESS,
    )


def test_an_effect_on_a_creature_that_left_is_still_named() -> None:
    """A summon leaves with its effects; the concentration that blessed it runs
    on, and its end still says what ended."""
    _, live = start([cleric(), summoner(initiative=15, zone_id=cell_id(0, 1))], seed=1)
    spirit = seat_summon(live, "char:summoner", zone_id=cell_id(0, 2))
    _emit(live, EffectApplied(effect=_seeded_bless(spirit)))
    live.concentration_chain["char:cleric"] = [(spirit, "effect:bless", "cast:bless:char:cleric")]
    _leave_roster(live, spirit, "spell_ended")
    assert [e.entity_id for e in events(live, CombatantLeft)] == [spirit]
    _drop_concentration(live, "char:cleric")
    assert _drops(live) == [("effect:bless", "Bless", BLESS)]
    assert _ends(live) == [("concentration_drop", "Bless", BLESS)]


def test_a_repeat_save_that_ends_a_spell_names_it_every_time() -> None:
    """Hideous Laughter imposes two conditions, so its end is reported once per
    condition; the second report comes after the effect is gone. Seed 1: the
    Tough's first Wisdom save fails."""
    handle, live = start(
        [wizard(spells_known=["hideous-laughter"], spell_slots={1: 1})],
        seed=1,
        encounter=[foe(monster_template_slug="tough")],
    )
    act(
        handle,
        "char:wiz",
        intent_type="cast_spell",
        spell_id="hideous-laughter",
        slot_level=1,
        target_id=FOE,
    )
    [specs] = live.repeat_save_on_turn_end.values()
    assert len(specs) == 2
    for spec in specs:
        spec["dc"] = -10
    if live.current_actor_id == "char:wiz":
        act(handle, "char:wiz", intent_type="pass")
    monster_turn(handle)
    laughter = _spell("hideous-laughter", "Hideous Laughter")
    assert _ends(live) == [("duration", "Uncontrollable Laughter", laughter)] * 2


# ── the effect's owner, and explicit removal ────────────────────────────────


def _barbarian() -> Any:
    return pc(class_slug="barbarian", character_level=1, strength=16)


def test_an_unextended_rage_is_named() -> None:
    handle, live = start([_barbarian()], seed=1)
    _rage(handle)
    act(handle, HERO, intent_type="pass")
    monster_turn(handle)
    act(handle, HERO, intent_type="pass")
    assert _ends(live) == [("not_extended", "Rage", RAGE)]


def test_a_rage_that_ends_as_its_barbarian_drops_is_named() -> None:
    handle, live = start([_barbarian()], seed=1)
    _rage(handle)
    _hit(live, HERO, 40)
    assert _ends(live) == [("incapacitated", "Rage", RAGE)]


def _wild_shaped() -> tuple[Any, _LiveCombat]:
    handle, live = start([druid()], seed=1, encounter=[foe(zone_id=cell_id(9, 9))])
    act(handle, "char:druid", intent_type="use_feature", feature_id="wild-shape", form_id="wolf")
    return handle, live


def test_a_wild_shape_left_early_is_named() -> None:
    handle, live = _wild_shaped()
    act(handle, "char:druid", intent_type="pass")
    monster_turn(handle)
    act(handle, "char:druid", intent_type="use_feature", feature_id="wild-shape")
    assert _ends(live) == [("remove_ieffect", "Wild Shape", WILD_SHAPE)]


def test_a_wild_shape_that_ends_with_its_druid_is_named() -> None:
    """6 Temporary Hit Points, then 40 Hit Points and as much again."""
    _, live = _wild_shaped()
    _hit(live, "char:druid", 86)
    assert "char:druid" in live.dead_ids
    assert _ends(live) == [("source_dead", "Wild Shape", WILD_SHAPE)]


def test_a_polymorph_that_runs_out_of_temporary_hit_points_is_named() -> None:
    """Seed 1: the Tough's Wisdom save fails; the badger form has 15."""
    tough = foe(monster_template_slug="tough", hp_current=40, hp_max=40, ac=10)
    handle, live = start([wizard()], seed=1, encounter=[tough])
    act(
        handle,
        "char:wiz",
        intent_type="cast_spell",
        spell_id="polymorph",
        target_id=FOE,
        form_id="giant-badger",
        slot_level=4,
    )
    _hit(live, FOE, 15)
    assert _drops(live) == [("effect:polymorph", "Polymorph", POLYMORPH)]
    assert _ends(live) == [("temp_hp_depleted", "Polymorph", POLYMORPH)]


def test_an_enchantment_ended_by_a_recast_is_named() -> None:
    hero = pc(character_level=5, spells_known=["magic-weapon"], spell_slots={2: 2})
    handle, live = start([hero], seed=1)
    cast = {
        "intent_type": "cast_spell",
        "spell_id": "magic-weapon",
        "target_id": HERO,
        "slot_level": 2,
    }
    act(handle, HERO, weapon_id="longsword", **cast)
    act(handle, HERO, intent_type="pass")
    monster_turn(handle)
    act(handle, HERO, weapon_id="dagger", **cast)
    source = _spell("magic-weapon", "Magic Weapon")
    assert _ends(live) == [("remove_ieffect", "Magic Weapon +1", source)]


def test_a_spent_bardic_inspiration_die_is_named() -> None:
    """The effect is called "Inspired"; its source is the feature. AC 40: every
    roll but a natural 20 misses, so the ally rolls the die."""
    handle, live = start(
        [
            pc("char:bard", class_slug="bard", character_level=3, charisma=16),
            pc("char:ally", initiative=15, zone_id=cell_id(0, 1)),
        ],
        seed=1,
        encounter=[foe(ac=40)],
    )
    act(
        handle,
        "char:bard",
        intent_type="use_feature",
        feature_id="bardic-inspiration",
        target_id="char:ally",
    )
    act(handle, "char:bard", intent_type="pass")
    act(
        handle,
        "char:ally",
        intent_type="attack",
        weapon_id="mace",
        target_id=FOE,
        redeem_granted_die="feature_grant:bardic-inspiration",
    )
    inspiration = _feature("bardic-inspiration", "Bardic Inspiration")
    assert _ends(live) == [("expended", "Inspired", inspiration)]


def _mark_dead(live: _LiveCombat, entity_id: str) -> None:
    """``move_mark`` reads the slot's own ``is_alive`` flag, not ``dead_ids``."""
    for idx, c in enumerate(live.initiative):
        if c.entity_id == entity_id:
            live.initiative[idx] = c.model_copy(update={"is_alive": False})


def test_a_moved_hunters_mark_is_named_where_it_was_and_where_it_goes() -> None:
    ranger = pc(ac=30, spells_known=["hunters-mark"], spell_slots={1: 1})
    other = foe(entity_id="mon:other", name="Other", zone_id=cell_id(0, 1))
    handle, live = start([ranger], seed=1, encounter=[foe(hp_current=5), other])
    act(
        handle,
        HERO,
        intent_type="cast_spell",
        spell_id="hunters-mark",
        slot_level=1,
        target_id=FOE,
    )
    _hit(live, FOE, 5)
    act(handle, HERO, intent_type="pass")
    while live.current_actor_id != HERO:
        monster_turn(handle)
    _mark_dead(live, FOE)
    act(handle, HERO, intent_type="move_mark", target_id="mon:other")
    mark = _spell("hunters-mark", "Hunter's Mark")
    assert _ends(live) == [("moved", "Hunter's Mark", mark)]
    moved = events(live, EffectApplied)[-1].effect
    assert (moved.target_id, moved.name, moved.source) == ("mon:other", "Hunter's Mark", mark)


# ── end of combat, and the events themselves ────────────────────────────────


def test_the_end_of_combat_hands_back_named_effects_and_ends_none() -> None:
    """Effects outlive the fight for the host to keep or drop, so none is
    reported ended; each one handed back still names itself."""
    handle, live = _blessed()
    result = asyncio.run(end_combat(handle))
    assert _ends(live) == []
    assert [(e.name, e.source) for e in result.final_active_effects] == [("Blessed", BLESS)]


def test_an_item_that_casts_a_spell_leaves_the_spells_effect() -> None:
    """The source is the spell whose effect it is, not the item that cast it."""
    handle, live = start([pc()], seed=1)
    act(handle, HERO, intent_type="use_item", item_id="potion-of-speed", target_id=HERO)
    applied = events(live, EffectApplied)
    assert applied
    assert {e.effect.source for e in applied} == {_spell("haste", "Haste")}


def test_the_new_fields_are_optional() -> None:
    """An event built or stored without them still loads; a filled one survives
    a JSON round trip."""
    stored = {
        "type": "effect_expired",
        "effect_id": "effect:rage",
        "target_id": HERO,
        "origin": f"cast:rage:{HERO}",
        "reason": "not_extended",
    }
    old = EffectExpired.model_validate(stored)
    assert (old.name, old.source) == (None, None)
    dropped = ConcentrationDropped(target_id=HERO, effect_name="effect:bless")
    assert (dropped.name, dropped.source) == (None, None)
    filled = EffectExpired.model_validate(stored | {"name": "Rage", "source": RAGE})
    assert EffectExpired.model_validate_json(filled.model_dump_json()) == filled


def test_the_end_of_an_effect_the_engine_never_held_stays_unnamed() -> None:
    _, live = start([pc()], seed=1)
    _emit(
        live,
        EffectExpired(
            effect_id="effect:unknown", target_id=HERO, origin="cast:x:y", reason="dispelled"
        ),
    )
    assert _ends(live) == [("dispelled", None, None)]
