"""How long a spell's effect lasts when it is short, or its data says so.

SRD 5.2 Ray of Frost: "its Speed is reduced by 10 feet until the start of your
next turn." Longstrider: "The
target's Speed increases by 10 feet until the spell ends", Duration: 1 hour.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from dnd5e_srd_data.loader import BundledAssetLoader

from dnd5e_engine.events import EffectExpired
from dnd5e_engine.lib_loader import set_lib_loader_for_tests
from tests.c20_support import act, events, foe, monster_turn, start, wizard

_WIZ, _FOE = "char:wiz", "mon:foe"


@pytest.fixture(autouse=True)
def _bundled_loader() -> Iterator[None]:
    set_lib_loader_for_tests(BundledAssetLoader())
    yield
    set_lib_loader_for_tests(None)


def test_a_one_round_effect_ends_with_the_casters_next_turn() -> None:
    caster = wizard(spells_known=["ray-of-frost"], hp_current=500, hp_max=500)
    handle, live = start([caster], seed=1)
    act(handle, _WIZ, intent_type="cast_spell", spell_id="ray-of-frost", target_id=_FOE)
    assert live.active_effects[_FOE]
    monster_turn(handle)
    assert live.active_effects[_FOE]
    act(handle, _WIZ, intent_type="pass")
    assert not live.active_effects.get(_FOE)
    assert [e.reason for e in events(live, EffectExpired)] == ["duration"]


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
