"""How long an effect lasts when it is short, or its data says so.

SRD 5.2 Ray of Frost: "its Speed is reduced by 10 feet until the start of your
next turn." Longstrider: "The
target's Speed increases by 10 feet until the spell ends", Duration: 1 hour.
"""

from __future__ import annotations

import random
import re
from collections.abc import Iterator
from typing import Any

import pytest
from dnd5e_srd_data.loader import BundledAssetLoader

from dnd5e_engine import PartyMemberSpec
from dnd5e_engine.activities.build_context import build_activity_context
from dnd5e_engine.activities.effects import passive_effect_to_active_effect
from dnd5e_engine.events import ConcentrationDropped, EffectExpired, TurnEnded, TurnStarted
from dnd5e_engine.lib_loader import get_lib_loader, set_lib_loader_for_tests
from dnd5e_engine.orchestrator import _update_combatant
from dnd5e_engine.spatial import cell_id
from dnd5e_engine.types.effects import EffectSource
from tests.c20_support import act, combatant, events, foe, monster_turn, pc, start, wizard

_WIZ, _FOE = "char:wiz", "mon:foe"


@pytest.fixture(autouse=True)
def _bundled_loader() -> Iterator[None]:
    set_lib_loader_for_tests(BundledAssetLoader())
    yield
    set_lib_loader_for_tests(None)


def _wizard(**fields: Any) -> PartyMemberSpec:
    return wizard(hp_current=500, hp_max=500, **fields)


def test_until_the_start_of_your_next_turn_ends_as_that_turn_starts() -> None:
    handle, live = start([_wizard(spells_known=["ray-of-frost"])], seed=1)
    act(handle, _WIZ, intent_type="cast_spell", spell_id="ray-of-frost", target_id=_FOE)
    assert live.active_effects[_FOE]
    monster_turn(handle)
    # The foe had its turn with the slower Speed, and the caster's own began.
    assert live.current_actor_id == _WIZ
    assert not live.active_effects[_FOE]
    assert [e.reason for e in events(live, EffectExpired)] == ["duration"]
    ended = live.event_log.index(events(live, EffectExpired)[0])
    assert ended > live.event_log.index(
        next(e for e in reversed(live.event_log) if isinstance(e, TurnStarted))
    )


def test_until_the_start_of_its_next_turn_ends_as_the_targets_turn_starts() -> None:
    """SRD 5.2 Shocking Grasp: "it can't make Opportunity Attacks until the start of its
    next turn"."""
    caster = _wizard(spells_known=["shocking-grasp"], zone_id=cell_id(5, 5))
    second = pc("char:second", initiative=10, zone_id=cell_id(9, 9))
    handle, live = start([caster, second], seed=1, encounter=[foe(zone_id=cell_id(5, 6))])
    act(handle, _WIZ, intent_type="cast_spell", spell_id="shocking-grasp", target_id=_FOE)
    assert live.active_effects[_FOE]
    act(handle, "char:second", intent_type="pass")
    assert not live.active_effects[_FOE]
    log = [e for e in live.event_log if isinstance(e, TurnStarted | TurnEnded | EffectExpired)]
    assert isinstance(log[-1], EffectExpired)
    assert log[-2] == TurnStarted(actor_id=_FOE)


def test_until_the_end_of_your_next_turn_outlasts_the_targets_turn() -> None:
    """SRD 5.2 Staff of Thunder and Lightning: "the Stunned condition until the end of
    your next turn". Its data counts one of the target's turns."""
    bearer = _wizard(
        attuned_items=("staff-of-thunder-and-lightning",),
    )
    staff = get_lib_loader().get_item("staff-of-thunder-and-lightning")
    assert staff is not None
    thunder = next(a.id for a in staff.activities if a.name == "Thunder")
    handle, live = start([bearer], seed=1, encounter=[foe(hp_current=500, hp_max=500)])
    _update_combatant(live, _FOE, constitution=1)
    act(
        handle,
        _WIZ,
        intent_type="use_item",
        item_id="staff-of-thunder-and-lightning",
        activity_id=thunder,
        target_id=_FOE,
    )
    assert "stunned" in live.active_conditions[_FOE]
    monster_turn(handle)
    assert "stunned" in live.active_conditions[_FOE]
    act(handle, _WIZ, intent_type="pass")
    assert "stunned" not in live.active_conditions[_FOE]


def test_a_short_effect_of_a_concentration_spell_ends_before_the_spell() -> None:
    """SRD 5.2 Sunbeam: "the Blinded condition until the start of your next turn", of a
    spell that lasts a minute."""
    caster = _wizard(spells_known=["sunbeam"], spell_slots={6: 1}, character_level=11)
    handle, live = start([caster], seed=1, encounter=[foe(hp_current=500, hp_max=500)])
    _update_combatant(live, _FOE, constitution=1)
    act(
        handle,
        _WIZ,
        intent_type="cast_spell",
        spell_id="sunbeam",
        target_id=_FOE,
        slot_level=6,
    )
    assert "blinded" in live.active_conditions[_FOE]
    monster_turn(handle)
    assert "blinded" not in live.active_conditions[_FOE]
    assert live.concentration_chain[_WIZ]
    assert not events(live, ConcentrationDropped)


def test_every_one_round_effect_ends_when_its_text_says() -> None:
    """Each effect that a spell or an item of the SRD leaves for a round, against the
    words of its entry."""
    loader = get_lib_loader()
    _, live = start([wizard()], seed=1)
    caster = combatant(live, _WIZ)
    checked = 0
    for category, get in (("spells", loader.get_spell), ("items", loader.get_item)):
        for slug in loader.list_slugs(category):
            entry = get(slug)
            assert entry is not None
            given = {ref.id for a in entry.activities for ref in getattr(a, "effects", ())}
            said = {
                (moment, whose)
                for moment, whose in re.findall(
                    r"until the (start|end)(?: of)? (your|its) next turn", entry.description
                )
            }
            for pe in entry.passive_effects:
                counted = pe.duration or {}
                if pe.id not in given or 1 not in (counted.get("rounds"), counted.get("turns")):
                    continue
                if len(said) != 1 or (counted.get("seconds") or 0) > 6:
                    continue
                checked += 1
                [(moment, whose)] = said
                ctx = build_activity_context(
                    caster,
                    [caster],
                    rng=random.Random(1),
                    event_emitter=lambda _event: None,
                    slot_level=None,
                    base_spell_level=None,
                    spellcasting_ability="int",
                    concentration=False,
                    source_passive_effects=[pe],
                    spell_book={},
                    passive_damage_modifiers={},
                    save_modifiers={},
                    effect_source=EffectSource(kind=category[:-1], id=slug, name=entry.name),
                )
                effect = passive_effect_to_active_effect(
                    pe, target_id=_FOE, caster_id=_WIZ, ctx=ctx
                )
                named = effect.flags.get(f"until_{moment}_of_next_turn_of")
                # The round counter ends with the caster's next turn, and the turn
                # counter with the target's.
                counts = effect.duration.rounds if whose == "your" else effect.duration.turns
                by_count = moment == "end" and counts == 1
                assert by_count or named == (_WIZ if whose == "your" else _FOE), (slug, pe.name)
    assert checked > 15


def test_an_hour_long_effect_with_a_one_round_counter_lasts_the_hour() -> None:
    caster = wizard(spells_known=["longstrider"], spell_slots={1: 1}, hp_current=500, hp_max=500)
    handle, live = start([caster], seed=1, encounter=[foe()])
    act(
        handle,
        _WIZ,
        intent_type="cast_spell",
        spell_id="longstrider",
        target_id=_WIZ,
        slot_level=1,
    )
    for _ in range(12):
        monster_turn(handle)
        act(handle, _WIZ, intent_type="pass")
    assert [e.name for e in live.active_effects[_WIZ]] == ["Longstrider"]
