"""One hit that deals several damage types is one instance of damage.

An Imp's Sting deals Piercing and Poison damage and emits a ``DamageApplied``
for each; what the hit causes comes once, after the last.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from dnd5e_srd_data.loader import BundledAssetLoader

from dnd5e_engine import CombatHandle
from dnd5e_engine.events import (
    ConcentrationCheck,
    ConditionApplied,
    DamageApplied,
    Death,
    DeathSaveRolled,
    SaveRolled,
    Unconscious,
)
from dnd5e_engine.lib_loader import set_lib_loader_for_tests
from dnd5e_engine.orchestrator import _LiveCombat
from tests.c20_support import act, combatant, events, foe, pc, start

HERO = "char:hero"
IMP = "mon:foe"


@pytest.fixture(autouse=True)
def _bundled_loader() -> Iterator[None]:
    set_lib_loader_for_tests(BundledAssetLoader())
    yield
    set_lib_loader_for_tests(None)


def _stung(seed: int = 1, *, stings: int = 1, **hero: Any) -> tuple[CombatHandle, _LiveCombat]:
    """The hero (AC 1) after the Imp's Stings."""
    imp = foe(name="Imp", monster_template_slug="imp", initiative=30, hp_current=500, hp_max=500)
    handle, live = start([pc(ac=1, **hero)], seed=seed, encounter=[imp])
    for sting in range(stings):
        if sting:
            act(handle, HERO, intent_type="pass")
        act(
            handle,
            IMP,
            intent_type="attack",
            stat_block_action_id="sting",
            target_id=HERO,
            knock_out=hero.get("damage_immunities") is not None,
        )
    return handle, live


def _failures_from_damage(live: _LiveCombat) -> int:
    """The hero's Death Saving Throw failures its own turn-start saves did not
    roll."""
    cost = {"failure": 1, "crit_failure": 2}
    on_saves = sum(cost.get(e.outcome, 0) for e in events(live, DeathSaveRolled))
    return combatant(live).death_saves["failures"] - on_saves


def test_a_hit_names_its_last_damage() -> None:
    _, live = _stung()
    assert [(e.damage_type, e.hit_continues) for e in events(live, DamageApplied)] == [
        ("piercing", True),
        ("poison", False),
    ]


def test_a_hit_at_0_hit_points_is_one_failure_or_two_on_a_critical() -> None:
    """SRD 5.2 Damage at 0 Hit Points: "you suffer a Death Saving Throw failure.
    If the damage is from a Critical Hit, you suffer two failures instead." The
    second Sting hits an Unconscious creature within 5 feet, so it is critical."""
    _, live = _stung(seed=5, stings=2, hp_current=1, hp_max=200)
    assert events(live, DamageApplied)[-1].is_crit
    assert _failures_from_damage(live) == 2
    assert events(live, Death) == []


def test_the_hit_that_drops_a_character_charges_no_failure() -> None:
    _, live = _stung(hp_current=1, hp_max=200)
    assert len(events(live, Unconscious)) == 1
    assert _failures_from_damage(live) == 0
    kinds = [type(e) for e in live.event_log]
    assert kinds.index(Unconscious) > len(kinds) - 1 - kinds[::-1].index(DamageApplied)


def test_massive_damage_counts_the_whole_hit() -> None:
    """SRD 5.2 Instant Death: the remainder of the hit, not of one damage type."""
    _, live = _stung()
    total = sum(e.amount for e in events(live, DamageApplied))
    largest = max(e.amount for e in events(live, DamageApplied))
    assert largest < total - 1
    _, live = _stung(hp_current=1, hp_max=total - 1)
    assert [e.reason for e in events(live, Death)] == ["instant_kill"]


def test_concentration_is_saved_once_against_the_whole_hit() -> None:
    """SRD 5.2 Concentration, Damage: "The DC equals 10 or half the damage taken
    (round down), whichever number is higher"."""
    imp = foe(name="Imp", monster_template_slug="imp", hp_current=500, hp_max=500)
    cleric = pc(
        ac=1,
        class_slug="cleric",
        wisdom=16,
        spells_known=["bless"],
        spell_slots={1: 1},
        hp_current=300,
        hp_max=300,
    )
    handle, live = start([cleric], seed=1, encounter=[imp])
    act(handle, HERO, intent_type="cast_spell", spell_id="bless", target_id=HERO)
    act(handle, IMP, intent_type="attack", stat_block_action_id="sting", target_id=HERO)
    assert len(events(live, DamageApplied)) == 2
    assert len(events(live, ConcentrationCheck)) == 1


def test_a_pulled_blow_knocks_out_though_the_last_damage_is_nothing() -> None:
    """The Piercing damage would drop the hero and the Poison damage is none:
    the blow was still pulled."""
    _, live = _stung(hp_current=1, hp_max=200, damage_immunities=["poison"])
    assert [e.amount for e in events(live, DamageApplied)][-1] == 0
    assert combatant(live).hp_current == 1
    assert "unconscious" in [e.condition for e in events(live, ConditionApplied)]


def test_undead_fortitude_is_one_save_against_the_whole_hit() -> None:
    """Ice Storm deals Bludgeoning and Cold damage: "DC 5 plus the damage
    taken"."""
    zombie = foe(name="Zombie", monster_template_slug="zombie", hp_current=1, hp_max=22)
    druid = pc(
        class_slug="druid",
        character_level=7,
        wisdom=18,
        spells_known=["ice-storm"],
        spell_slots={4: 1},
        zone_id="9,9",
    )
    handle, live = start([druid], seed=2, encounter=[zombie])
    act(handle, HERO, intent_type="cast_spell", spell_id="ice-storm", target_id=IMP)
    dealt = [e.amount for e in events(live, DamageApplied)]
    saves = [e for e in events(live, SaveRolled) if e.cause == "trait"]
    assert len(dealt) == 2
    assert [e.dc for e in saves] == [5 + sum(dealt)]
    assert bool(events(live, Death)) is not saves[0].succeeded
