"""Hunter's Mark and Hex deal their damage when the caster hits.

SRD 5.2 Hunter's Mark: "Until the spell ends, you deal an extra 1d6 Force damage
to the target whenever you hit it with an attack roll"; Hex says the same of
Necrotic damage.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from dnd5e_srd_data.loader import BundledAssetLoader

from dnd5e_engine import CombatHandle
from dnd5e_engine.events import AttackRolled, DamageApplied
from dnd5e_engine.lib_loader import set_lib_loader_for_tests
from dnd5e_engine.orchestrator import _drop_concentration, _emit, _LiveCombat, _update_combatant
from tests.c20_support import act, combatant, events, foe, pc, start

HERO, FOE, OTHER = "char:hero", "mon:foe", "mon:other"
SPELLS = pytest.mark.parametrize(
    ("spell", "damage_type"), [("hunters-mark", "force"), ("hex", "necrotic")]
)


@pytest.fixture(autouse=True)
def _bundled_loader() -> Iterator[None]:
    set_lib_loader_for_tests(BundledAssetLoader())
    yield
    set_lib_loader_for_tests(None)


def _on_the_foe(spell: str, *, seed: int = 1, **hero: Any) -> tuple[CombatHandle, _LiveCombat]:
    """The hero has cast ``spell`` on the foe and it is the hero's turn again."""
    caster = pc(
        **{
            "class_slug": "warlock",
            "character_level": 5,
            "charisma": 18,
            "strength": 18,
            "spells_known": [spell, "eldritch-blast"],
            "spell_slots": {1: 1},
        }
        | hero
    )
    handle, live = start(
        [caster],
        seed=seed,
        encounter=[
            foe(ac=1, hp_current=500, hp_max=500),
            foe(entity_id=OTHER, ac=1, hp_current=500, hp_max=500, initiative=1, zone_id="0,1"),
        ],
    )
    act(handle, HERO, intent_type="cast_spell", spell_id=spell, target_id=FOE)
    _next_turn(handle, live)
    return handle, live


def _next_turn(handle: CombatHandle, live: _LiveCombat) -> None:
    """The foes pass, so nothing breaks the caster's Concentration."""
    if live.current_actor_id == HERO:
        act(handle, HERO, intent_type="pass")
    while (actor := live.current_actor_id) != HERO:
        assert actor is not None
        act(handle, actor, intent_type="pass")


def _dealt(live: _LiveCombat, damage_type: str) -> list[DamageApplied]:
    return [e for e in events(live, DamageApplied) if e.damage_type == damage_type]


def _swing(handle: CombatHandle, target_id: str = FOE) -> None:
    act(handle, HERO, intent_type="attack", weapon_id="longsword", target_id=target_id)


@SPELLS
def test_the_cast_deals_nothing_and_every_hit_adds_1d6(spell: str, damage_type: str) -> None:
    handle, live = _on_the_foe(spell)
    assert _dealt(live, damage_type) == []
    for swing in range(1, 4):
        _swing(handle)
        attack = events(live, AttackRolled)[-1]
        assert attack.is_hit
        assert len(_dealt(live, damage_type)) == swing
        assert 1 <= _dealt(live, damage_type)[-1].amount <= (12 if attack.is_crit else 6)
        _next_turn(handle, live)


@SPELLS
def test_a_spell_attack_adds_it_too(spell: str, damage_type: str) -> None:
    handle, live = _on_the_foe(spell)
    before = len(_dealt(live, damage_type))
    act(handle, HERO, intent_type="cast_spell", spell_id="eldritch-blast", target_id=FOE)
    attack = [e for e in events(live, AttackRolled) if e.attacker_id == HERO][-1]
    assert attack.is_hit
    assert len(_dealt(live, damage_type)) > before


@SPELLS
def test_only_the_creature_under_the_spell_takes_it(spell: str, damage_type: str) -> None:
    handle, live = _on_the_foe(spell)
    _swing(handle, OTHER)
    assert events(live, AttackRolled)[-1].is_hit
    assert _dealt(live, damage_type) == []


@SPELLS
def test_it_ends_with_the_spell(spell: str, damage_type: str) -> None:
    handle, live = _on_the_foe(spell)
    _drop_concentration(live, HERO)
    _swing(handle)
    assert events(live, AttackRolled)[-1].is_hit
    assert _dealt(live, damage_type) == []


def test_an_ally_does_not_deal_the_casters_extra_damage() -> None:
    ally = pc(entity_id="char:ally", initiative=19, strength=18, zone_id="1,1")
    ranger = pc(class_slug="ranger", spells_known=["hunters-mark"], spell_slots={1: 1})
    handle, live = start([ranger, ally], seed=1, encounter=[foe(ac=1)])
    act(handle, HERO, intent_type="cast_spell", spell_id="hunters-mark", target_id=FOE)
    if live.current_actor_id == HERO:
        act(handle, HERO, intent_type="pass")
    act(handle, "char:ally", intent_type="attack", weapon_id="longsword", target_id=FOE)
    assert events(live, AttackRolled)[-1].is_hit
    assert _dealt(live, "force") == []


def test_a_critical_hit_doubles_the_die() -> None:
    """SRD 5.2 Critical Hits: "Roll the attack's damage dice twice"."""
    for seed in range(1, 400):
        handle, live = _on_the_foe("hunters-mark", seed=seed)
        _swing(handle)
        dealt = _dealt(live, "force")[-1].amount
        assert events(live, AttackRolled)[-1].is_crit or dealt <= 6
        if dealt > 6:
            return
    pytest.fail("no critical hit dealt more than one die")


def test_a_moved_mark_takes_the_damage_with_it() -> None:
    handle, live = _on_the_foe("hunters-mark")
    _emit(
        live,
        DamageApplied(target_id=FOE, amount=500, damage_type="cold", is_overkill=False),
        dealer_id=HERO,
    )
    _update_combatant(live, HERO, bonus_action_available=True)
    act(handle, HERO, intent_type="move_mark", target_id=OTHER)
    assert combatant(live, FOE).hp_current == 0
    _swing(handle, OTHER)
    assert events(live, AttackRolled)[-1].is_hit
    assert [e.target_id for e in _dealt(live, "force")] == [OTHER]
