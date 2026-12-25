"""Whom a spell with a Range of Self reaches: nobody but its caster, or somebody as near
as its text says."""

from __future__ import annotations

from typing import Any

import pytest

from dnd5e_engine.events import CastFailed, DamageApplied, HealingApplied, SaveRolled, SpellCast
from dnd5e_engine.orchestrator import _LiveCombat
from dnd5e_engine.spatial import cell_id
from dnd5e_engine.specs import GridScene
from tests.c21_support import act, events, foe, monster_turn, pc, start

HERO, FOE = "char:hero", "mon:foe"


def _cast(spell: str, *, cell: int, seed: int = 1, target: str | None = FOE) -> _LiveCombat:
    hero = pc(
        class_slug="wizard",
        character_level=17,
        intelligence=18,
        hp_current=5,
        spells_known=[spell],
        spell_slots={level: 3 for level in range(1, 10)},
    )
    handle, live = start(
        [hero],
        seed=seed,
        encounter=[foe(zone_id=cell_id(cell, 0))],
        grid_scene=GridScene(width=30, height=10),
    )
    act(handle, HERO, intent_type="cast_spell", spell_id=spell, target_id=target)
    return live


@pytest.mark.parametrize(
    ("spell", "cells"),
    [("spirit-guardians", 3), ("vampiric-touch", 1), ("flame-blade", 1), ("produce-flame", 12)],
)
def test_a_spell_from_its_caster_reaches_as_far_as_its_text_says(spell: str, cells: int) -> None:
    """SRD 5.2 Spirit Guardians: "a 15-foot Emanation"; Vampiric Touch: "one creature
    within reach"; Produce Flame: "a creature ... within 60 feet of you"."""
    assert events(_cast(spell, cell=cells), CastFailed) == []
    far = _cast(spell, cell=cells + 1)
    assert [e.reason for e in events(far, CastFailed)] == ["out_of_range"]
    assert events(far, SpellCast) == []


@pytest.mark.parametrize(
    "spell", ["mirror-image", "blink", "blur", "antilife-shell", "false-life", "see-invisibility"]
)
def test_a_spell_on_its_caster_takes_nobody_else(spell: str) -> None:
    live = _cast(spell, cell=1)
    assert [e.reason for e in events(live, CastFailed)] == ["target_invalid"]
    for target in (HERO, None):
        assert events(_cast(spell, cell=1, target=target), CastFailed) == []


def test_vampiric_touch_heals_half_of_what_it_takes() -> None:
    """SRD 5.2: "you regain Hit Points equal to half the amount of Necrotic damage
    dealt"."""
    healed: list[Any] = []
    for seed in range(1, 12):
        live = _cast("vampiric-touch", cell=1, seed=seed)
        dealt = sum(e.amount for e in events(live, DamageApplied))
        healed = [(e.target_id, e.amount) for e in events(live, HealingApplied)]
        assert healed == ([(HERO, dealt // 2)] if dealt else [])
    assert healed


def test_spike_growth_hurts_nobody_as_it_is_cast() -> None:
    """SRD 5.2: "When a creature moves into or within the area, it takes 2d4"."""
    live = _cast("spike-growth", cell=4)
    assert events(live, CastFailed) == []
    assert events(live, DamageApplied) == []


def test_a_priest_burns_nobody_across_the_field_with_spirit_guardians() -> None:
    """A stat block's caster keeps to the same 15 feet."""
    hero = pc(hp_current=200, hp_max=200, base_speed=0)
    priest = foe(
        entity_id="mon:priest", name="Priest", monster_template_slug="priest", hp_current=38
    )
    wall = [f"{x},{y}" for x in (12,) for y in range(10)]
    for cell, caught in ((2, True), (20, False)):
        scene = GridScene(width=30, height=10, blocked_cells=[] if caught else wall[:-1])
        handle, live = start(
            [hero],
            seed=2,
            encounter=[priest.model_copy(update={"zone_id": cell_id(cell, 9), "hp_max": 38})],
            grid_scene=scene,
        )
        for _ in range(2):
            act(handle, HERO, intent_type="pass")
            monster_turn(handle)
        for cast in events(live, SpellCast):
            if cast.spell_id == "spirit-guardians" and not caught:
                at = live.event_log.index(cast)
                saves = [e for e in live.event_log[at:] if isinstance(e, SaveRolled)]
                assert saves == []
