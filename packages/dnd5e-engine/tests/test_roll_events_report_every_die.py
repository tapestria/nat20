"""Each roll event's ``dice`` is every d20 drawn for that D20 Test, in draw
order, the discarded one included. The combat's own random stream is recorded,
so ``dice`` is held against what was drawn, not against the event itself.
"""

from __future__ import annotations

import random
from collections.abc import Iterator
from typing import Any

import pytest
from dnd5e_srd_data.loader import BundledAssetLoader

from dnd5e_engine.events import (
    AttackRolled,
    CheckRolled,
    ConcentrationCheck,
    ConditionApplied,
    DamageApplied,
    DeathSaveRolled,
    SaveRolled,
)
from dnd5e_engine.lib_loader import set_lib_loader_for_tests
from dnd5e_engine.orchestrator import (
    _emit,
    _LiveCombat,
    _update_combatant,
    resolve_legendary_resistance,
)
from dnd5e_engine.types.conditions import ActiveCondition
from tests.c20_support import act, events, foe, hold_person, monster_turn, pc, start, wizard

HERO = "char:hero"
WIZ = "char:wiz"
FOE = "mon:foe"
KEEP = {"advantage": max, "disadvantage": min, "normal": max}


class _Recorder(random.Random):
    """A seeded stream that remembers each d20 it drew."""

    def __init__(self, seed: int) -> None:
        super().__init__(seed)
        self.d20s: list[int] = []

    def randint(self, a: int, b: int) -> int:
        value = super().randint(a, b)
        if (a, b) == (1, 20):
            self.d20s.append(value)
        return value


@pytest.fixture(autouse=True)
def _bundled_loader() -> Iterator[None]:
    set_lib_loader_for_tests(BundledAssetLoader())
    yield
    set_lib_loader_for_tests(None)


def _record(live: _LiveCombat) -> _Recorder:
    live.rng = _Recorder(3)
    return live.rng


def _hold(live: _LiveCombat, entity_id: str, condition: Any) -> None:
    _emit(live, ConditionApplied(target_id=entity_id, condition=condition))


@pytest.mark.parametrize(
    "event",
    [
        AttackRolled(
            attacker_id=HERO,
            target_id=FOE,
            roll_total=9,
            advantage="normal",
            is_crit=False,
            is_hit=False,
        ),
        SaveRolled(target_id=FOE, ability="con", dc=9, roll_total=9, succeeded=True),
        CheckRolled(actor_id=HERO, ability="dex", skill=None, dc=9, roll_total=9, succeeded=True),
        ConcentrationCheck(target_id=HERO, dc=10, roll_total=9, succeeded=False),
        DeathSaveRolled(
            target_id=HERO,
            roll_total=9,
            outcome="failure",
            running_successes=0,
            running_failures=1,
        ),
    ],
    ids=lambda event: event.type,
)
def test_an_event_without_dice_stays_valid(event: Any) -> None:
    assert event.dice == []
    stored = event.model_dump()
    del stored["dice"]
    assert type(event).model_validate(stored) == event


@pytest.mark.parametrize(
    ("holder", "condition", "mode"),
    [(None, None, "normal"), (FOE, "restrained", "advantage"), (HERO, "poisoned", "disadvantage")],
)
def test_an_attack_reports_every_die(holder: str | None, condition: str | None, mode: str) -> None:
    handle, live = start([pc()], seed=1)
    if holder is not None:
        _hold(live, holder, condition)
    rng = _record(live)
    act(handle, HERO, intent_type="attack", weapon_id="longsword", target_id=FOE)
    [roll] = events(live, AttackRolled)
    assert roll.advantage == mode
    assert roll.dice == rng.d20s
    assert len(roll.dice) == (1 if mode == "normal" else 2)
    assert roll.natural == KEEP[mode](roll.dice)


def test_a_cleaved_attack_reports_its_own_die() -> None:
    """The mastery's extra attack is a second D20 Test, with its own dice."""
    second = foe(entity_id="mon:second", zone_id="1,1")
    fighter = pc(attack_bonus=30, strength=16)
    handle, live = start([fighter], seed=1, encounter=[foe(), second])
    rng = _record(live)
    act(handle, HERO, intent_type="attack", weapon_id="greataxe", target_id=FOE)
    rolls = events(live, AttackRolled)
    assert [r.target_id for r in rolls] == [FOE, "mon:second"]
    assert [r.dice for r in rolls] == [[die] for die in rng.d20s]


@pytest.mark.parametrize(
    ("condition", "count"), [(None, 1), ("restrained", 2), ("stunned", 0)], ids=str
)
def test_an_activitys_save_reports_every_die(condition: str | None, count: int) -> None:
    """Restrained: "Disadvantage on Dexterity saving throws". Stunned: "You
    automatically fail Strength and Dexterity saving throws" — no die."""
    caster = wizard(initiative=25, spells_known=["sacred-flame"])
    handle, live = start([caster], seed=1)
    if condition is not None:
        _hold(live, FOE, condition)
    rng = _record(live)
    act(handle, WIZ, intent_type="cast_spell", spell_id="sacred-flame", target_id=FOE)
    [save] = events(live, SaveRolled)
    assert save.dice == rng.d20s
    assert len(save.dice) == count
    assert save.natural == (min(save.dice) if count else None)


def test_a_save_turned_by_legendary_resistance_keeps_its_dice() -> None:
    caster = wizard(initiative=25, spells_known=["sacred-flame"])
    lich = foe(monster_template_slug="lich")
    handle, live = start([caster], seed=1, encounter=[lich])
    _update_combatant(live, FOE, dexterity=1, save_proficiencies=[])
    resolve_legendary_resistance(handle, FOE)
    rng = _record(live)
    act(handle, WIZ, intent_type="cast_spell", spell_id="sacred-flame", target_id=FOE)
    [save] = events(live, SaveRolled)
    assert save.succeeded
    assert save.roll_total < save.dc
    assert save.dice == rng.d20s != []


@pytest.mark.parametrize(("condition", "count"), [(None, 1), ("paralyzed", 0)], ids=str)
def test_a_contest_reports_its_die(condition: str | None, count: int) -> None:
    handle, live = start([pc()], seed=1)
    if condition is not None:
        _hold(live, FOE, condition)
    rng = _record(live)
    act(handle, HERO, intent_type="shove", target_id=FOE)
    [save] = events(live, SaveRolled)
    assert save.dice == rng.d20s
    assert len(save.dice) == count


def test_topple_and_undead_fortitude_report_their_die() -> None:
    zombie = foe(monster_template_slug="zombie", hp_current=1, hp_max=22)
    for encounter, weapon in (([foe()], "battleaxe"), ([zombie], "longsword")):
        handle, live = start([pc(attack_bonus=30)], seed=1, encounter=encounter)
        rng = _record(live)
        act(handle, HERO, intent_type="attack", weapon_id=weapon, target_id=FOE)
        [attack] = events(live, AttackRolled)
        [save] = events(live, SaveRolled)
        assert [*attack.dice, *save.dice] == rng.d20s


@pytest.mark.parametrize(("ability", "count"), [("wis", 1), ("str", 0)])
def test_a_repeat_save_reports_its_die(ability: str, count: int) -> None:
    """Paralyzed: "You automatically fail Strength and Dexterity saving
    throws"."""
    handle, live = start([wizard(initiative=25)], seed=1)
    _update_combatant(live, FOE, wisdom=1)
    hold_person(handle, FOE)
    [[spec]] = live.repeat_save_on_turn_end.values()
    spec["ability"] = ability
    rng = _record(live)
    monster_turn(handle)
    repeat = events(live, SaveRolled)[-1]
    assert repeat.cause == "repeat"
    assert repeat.dice == rng.d20s
    assert len(repeat.dice) == count


def test_a_check_reports_every_die() -> None:
    """Poisoned: "Disadvantage on ... ability checks"."""
    grapple = ActiveCondition(
        condition="grappled", source_entity_id="implied:grapple", scope="combat", save_dc=12
    )
    poison = ActiveCondition(
        condition="poisoned", source_entity_id="implied:effect", scope="combat"
    )
    handle, live = start([pc()], seed=1)
    _update_combatant(live, HERO, conditions=[grapple, poison])
    rng = _record(live)
    act(handle, HERO, intent_type="escape_grapple")
    [check] = events(live, CheckRolled)
    assert check.dice == rng.d20s
    assert (len(check.dice), check.natural) == (2, min(check.dice))


def test_a_concentration_check_reports_its_die() -> None:
    handle, live = start([wizard(initiative=25)], seed=1)
    _update_combatant(live, FOE, wisdom=1)
    hold_person(handle, FOE)
    rng = _record(live)
    _emit(live, DamageApplied(target_id=WIZ, amount=4, damage_type="fire", is_overkill=False))
    [check] = events(live, ConcentrationCheck)
    assert check.dice == rng.d20s == [check.natural]


def test_a_death_save_reports_its_die() -> None:
    handle, live = start([pc(), pc("char:ally", initiative=10)], seed=1)
    _emit(live, DamageApplied(target_id=HERO, amount=30, damage_type="fire", is_overkill=False))
    rng = _record(live)
    act(handle, HERO, intent_type="pass")
    act(handle, "char:ally", intent_type="pass")
    monster_turn(handle)
    # The foe's own attack, then the hero's death save as its turn starts.
    rolls = [e for e in live.event_log if isinstance(e, AttackRolled | DeathSaveRolled)]
    assert [die for roll in rolls for die in roll.dice] == rng.d20s
    assert isinstance(rolls[-1], DeathSaveRolled)
    assert rolls[-1].dice == [rolls[-1].natural]
