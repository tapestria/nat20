"""SRD 5.2 Potent Cantrip (Evoker 3): "When you cast a cantrip at a creature and
you miss with the attack roll or the target succeeds on a saving throw against the
cantrip, the target takes half the cantrip's damage (if any) but suffers no
additional effect from the cantrip." """

from __future__ import annotations

import pytest

from dnd5e_engine import (
    EncounterMemberSpec,
    GridScene,
    PartyMemberSpec,
    PlayerIntent,
    drain_pending_events,
    start_combat,
    submit_player_intent,
)
from tests.e2e.harness import cell, run_async


def _cast(spell: str, *, level: int, subclass: str | None, foe: dict, **intent):
    async def go():
        start = await start_combat(
            session_id=f"potent-{spell}-{level}-{subclass}",
            party=[
                PartyMemberSpec(
                    entity_id="char:mage",
                    name="Mage",
                    initiative=20,
                    hp_current=20,
                    hp_max=20,
                    intelligence=16,
                    class_slug="wizard",
                    subclass_slug=subclass,
                    character_level=level,
                    spell_slots={1: 2},
                    zone_id=cell(0, 0),
                )
            ],
            encounter=[
                EncounterMemberSpec(
                    entity_id="mon:foe",
                    entity_type="Monster",
                    name="Foe",
                    initiative=1,
                    hp_current=200,
                    hp_max=200,
                    zone_id=cell(3, 0),
                    **foe,
                )
            ],
            grid_scene=GridScene(width=10, height=10),
            rng_seed=3,
        )
        await submit_player_intent(
            start.handle,
            "char:mage",
            PlayerIntent(intent_type="cast_spell", spell_id=spell, target_id="mon:foe", **intent),
        )
        return drain_pending_events(start.handle)

    return run_async(go())


def _damage(events):
    return [e for e in events if e.type == "damage_applied" and e.target_id == "mon:foe"]


def test_a_missed_cantrip_deals_half_and_nothing_more():
    events = _cast("ray-of-frost", level=5, subclass="evoker", foe={"ac": 40})
    assert not next(e for e in events if e.type == "attack_rolled").is_hit
    (hit,) = _damage(events)
    assert hit.amount == hit.roll.total // 2 > 0
    assert len([f for group in hit.roll.dice for f in group.faces]) == 2
    assert not [e for e in events if e.type == "effect_applied"]


def test_a_saved_against_cantrip_deals_half():
    events = _cast("sacred-flame", level=3, subclass="evoker", foe={"dexterity": 30, "ac": 10})
    assert next(e for e in events if e.type == "save_rolled").succeeded
    (hit,) = _damage(events)
    assert hit.amount == hit.roll.total // 2


@pytest.mark.parametrize(
    ("spell", "level", "subclass", "intent"),
    [
        ("fire-bolt", 2, "evoker", {}),
        ("fire-bolt", 5, None, {}),
        ("guiding-bolt", 5, "evoker", {"slot_level": 1}),
    ],
)
def test_other_misses_deal_nothing(spell, level, subclass, intent):
    events = _cast(spell, level=level, subclass=subclass, foe={"ac": 40}, **intent)
    assert not next(e for e in events if e.type == "attack_rolled").is_hit
    assert _damage(events) == []
