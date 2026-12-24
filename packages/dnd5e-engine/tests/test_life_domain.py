"""SRD 5.2 Life Domain: what a spell cast with a slot heals on top.

Cure Wounds restores 2d8 plus the spellcasting modifier, which is +0 here."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from dnd5e_srd_data import BundledAssetLoader

from dnd5e_engine.events import HealingApplied, TempHpApplied
from dnd5e_engine.lib_loader import set_lib_loader_for_tests
from dnd5e_engine.spatial import cell_id
from tests.c21_support import act, cleric, events, pc, start

CLERIC, ALLY = "char:cleric", "char:ally"


@pytest.fixture(autouse=True)
def _bundled_loader() -> Iterator[None]:
    set_lib_loader_for_tests(BundledAssetLoader())
    yield
    set_lib_loader_for_tests(None)


def _healed(
    target: str = ALLY, *, spell: str = "cure-wounds", slot: int | None = 1, **fields: Any
) -> dict[str, int]:
    """What each creature regained, by the same dice each time."""
    healer = cleric(
        **{
            "wisdom": 10,
            "hp_current": 5,
            "spells_known": [spell],
            "spell_slots": {1: 1, 3: 1},
            "subclass_slug": "life",
        }
        | fields
    )
    handle, live = start(
        [healer, pc(ALLY, hp_current=1, initiative=10, zone_id=cell_id(0, 1))], seed=4
    )
    act(handle, CLERIC, intent_type="cast_spell", spell_id=spell, slot_level=slot, target_id=target)
    healing = events(live, HealingApplied)
    assert all(e.regained == e.amount for e in healing)
    return {e.target_id: e.amount for e in healing}


@pytest.mark.parametrize(("slot", "more"), [(1, 3), (3, 5)])
def test_disciple_of_life_adds_2_plus_the_slots_level(slot: int, more: int) -> None:
    """ "The additional Hit Points equal 2 plus the spell slot's level." """
    plain = _healed(slot=slot, subclass_slug=None)
    assert _healed(slot=slot) == {ALLY: plain[ALLY] + more}


def test_a_cast_without_a_slot_heals_no_more() -> None:
    """ "When a spell you cast with a spell slot restores Hit Points" """
    plain = _healed(subclass_slug=None)
    assert _healed(slotless_casts=["cure-wounds"]) == plain


def test_blessed_healer_heals_the_cleric_as_well() -> None:
    """ "Immediately after you cast a spell with a spell slot that restores Hit Points
    to one or more creatures other than yourself, you regain Hit Points equal to 2 plus
    the spell slot's level." """
    healed = _healed(slot=3, character_level=6)
    assert healed == {ALLY: _healed(slot=3)[ALLY], CLERIC: 5}


def test_blessed_healer_needs_somebody_else() -> None:
    assert _healed(CLERIC, character_level=6) == _healed(CLERIC)


def test_temporary_hit_points_are_not_healing() -> None:
    def gained(subclass: str | None) -> list[int]:
        healer = cleric(
            subclass_slug=subclass,
            character_level=6,
            spells_known=["false-life"],
            spell_slots={1: 1},
        )
        handle, live = start([healer], seed=4)
        cast = {"spell_id": "false-life", "slot_level": 1, "target_id": CLERIC}
        act(handle, CLERIC, intent_type="cast_spell", **cast)
        assert events(live, HealingApplied) == []
        return [e.amount for e in events(live, TempHpApplied)]

    assert len(gained("life")) == 1
    assert gained("life") == gained(None)
