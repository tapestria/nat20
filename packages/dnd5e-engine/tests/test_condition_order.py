"""The conditions of one effect land, count and end in one order in every
process, so a fight with a fixed seed replays event for event.

A set of strings iterates in the order of the process's string hash seed, so
each play here runs in processes of its own.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

_DIVINE_WORD = """
from tests.c21_support import act, cleric, combatant, foe, pc, start
from dnd5e_srd_data import BundledAssetLoader
from dnd5e_engine.lib_loader import set_lib_loader_for_tests

set_lib_loader_for_tests(BundledAssetLoader())
handle, live = start(
    [
        cleric(character_level=17, wisdom=20, spells_known=["divine-word"], spell_slots={7: 1}),
        pc("char:b", initiative=15, attack_bonus=5, equipment=["longsword"]),
    ],
    seed=2,
    encounter=[foe(hp_current=15, hp_max=15)],
)
act(
    handle, "char:cleric", intent_type="cast_spell", spell_id="divine-word", slot_level=7,
    target_id="mon:foe",
)
act(handle, "char:cleric", intent_type="pass")
act(handle, "char:b", intent_type="attack", weapon_id="longsword", target_id="mon:foe")
print([c.condition for c in combatant(live, "mon:foe").conditions])
for event in live.event_log:
    print(event.model_dump_json())
"""

_SEEDED = """
from tests.c21_support import act, combatant, pc, start
from dnd5e_engine import ActiveEffect

curse = ActiveEffect(
    id="effect:curse",
    name="Curse",
    origin="cast:curse:char:hero",
    target_id="mon:foe",
    statuses={"prone", "blinded", "frightened", "restrained", "poisoned"},
    flags={"concentration": True},
)
handle, live = start([pc(attack_bonus=5, equipment=["longsword"])], seed=1, active_effects=[curse])
print([c.condition for c in combatant(live, "mon:foe").conditions])
act(handle, "char:hero", intent_type="drop_concentration")
act(handle, "char:hero", intent_type="attack", weapon_id="longsword", target_id="mon:foe")
for event in live.event_log:
    print(event.model_dump_json())
"""


def _plays(script: str) -> set[str]:
    return {
        subprocess.run(
            [sys.executable, "-c", script],
            env={**os.environ, "PYTHONHASHSEED": seed},
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        for seed in ("0", "1", "2", "3")
    }


def test_a_spell_with_several_conditions_plays_the_same_in_every_process() -> None:
    [play] = _plays(_DIVINE_WORD)
    assert "'blinded', 'deafened', 'stunned']" in play


def test_an_effect_a_creature_starts_with_plays_the_same_in_every_process() -> None:
    [play] = _plays(_SEEDED)
    assert play.startswith("['blinded', 'frightened', 'poisoned', 'prone', 'restrained']")
