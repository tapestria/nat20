"""A creature repeats its save against a spell when, and only when, the spell's own text
says so, and a success ends what that text says it ends."""

from __future__ import annotations

import random
from collections.abc import Iterator
from typing import Any

import pytest
from dnd5e_srd_data import BundledAssetLoader

from dnd5e_engine import CombatHandle
from dnd5e_engine.events import (
    ConcentrationDropped,
    ConditionRemoved,
    DamageApplied,
    EffectApplied,
    EffectExpired,
    SaveRolled,
)
from dnd5e_engine.lib_loader import set_lib_loader_for_tests
from dnd5e_engine.orchestrator import _LiveCombat
from dnd5e_engine.spatial import cell_id
from dnd5e_engine.specs import EncounterMemberSpec, GridScene
from dnd5e_engine.testing import emit, rng_factory
from dnd5e_engine.types.effects import ActiveEffect
from tests.c21_support import act, combatant, events, foe, monster_turn, pc, start

WIZ, FOE = "char:wiz", "mon:foe"
SRD = BundledAssetLoader()


@pytest.fixture(autouse=True)
def _bundled_loader() -> Iterator[None]:
    set_lib_loader_for_tests(SRD)
    yield
    set_lib_loader_for_tests(None)


class Dice(random.Random):
    """Every die shows ``face``, or its highest number, once ``next`` is used up."""

    def __init__(self) -> None:
        super().__init__(0)
        self.face = 1
        self.next: list[int] = []

    def randint(self, a: int, b: int) -> int:
        return min(self.next.pop(0) if self.next else self.face, b)


def _cast(
    spell: str,
    *encounter: EncounterMemberSpec,
    scene: GridScene | None = None,
    **intent: Any,
) -> tuple[CombatHandle, _LiveCombat, Dice]:
    """A Wizard 17 with a spell save DC of 18 casts ``spell`` at the foe 5 feet away, who
    rolls a 1."""
    level = SRD.get_spell(spell).level  # type: ignore[union-attr]
    dice = Dice()
    wizard = pc(
        WIZ,
        class_slug="wizard",
        character_level=17,
        intelligence=18,
        hp_current=400,
        hp_max=400,
        spells_known=[spell, "fire-bolt", "magic-missile"],
        spell_slots={level: 2} | ({1: 2} if level != 1 else {}),
    )
    with rng_factory(lambda _: dice):
        handle, live = start(
            [wizard],
            seed=1,
            encounter=list(encounter) or [foe(ac=11)],
            grid_scene=scene,
        )
    aim = intent or {"target_id": FOE}
    act(handle, WIZ, intent_type="cast_spell", spell_id=spell, slot_level=level, **aim)
    return handle, live, dice


def _repeats(live: _LiveCombat, target: str = FOE) -> list[SaveRolled]:
    return [e for e in events(live, SaveRolled) if e.cause == "repeat" and e.target_id == target]


def _held(live: _LiveCombat, target: str = FOE) -> set[str]:
    """The effects on ``target`` that last as long as the spell."""
    effects = live.active_effects.get(target, [])
    return {e.name for e in effects if e.duration.rounds is None or e.duration.rounds > 1}


def _foes_turn(handle: CombatHandle, live: _LiveCombat) -> None:
    if live.current_actor_id == WIZ:
        act(handle, WIZ, intent_type="pass")
    monster_turn(handle)


# ── at the end of each of its turns ─────────────────────────────────────────


@pytest.mark.parametrize(
    ("spell", "ability"),
    [
        ("blindness-deafness", "con"),
        ("confusion", "wis"),
        ("hold-monster", "wis"),
        ("hold-person", "wis"),
        ("phantasmal-killer", "wis"),
        ("power-word-stun", "con"),
        ("ray-of-enfeeblement", "con"),
        ("slow", "wis"),
        ("sunburst", "con"),
        ("weird", "wis"),
    ],
)
def test_a_success_at_the_end_of_a_turn_ends_the_spell(spell: str, ability: str) -> None:
    handle, live, dice = _cast(spell, foe(ac=11, creature_type="humanoid"))
    held = _held(live)
    assert held

    _foes_turn(handle, live)
    assert [(s.ability, s.dc, s.succeeded) for s in _repeats(live)] == [(ability, 18, False)]

    dice.face = 20
    _foes_turn(handle, live)
    assert [s.succeeded for s in _repeats(live)] == [False, True]
    assert _held(live) & held == set()
    assert not combatant(live, FOE).conditions
    assert combatant(live, WIZ).concentration_effect_id is None
    # Free of it, long before its duration is over.
    assert events(live, EffectExpired)[-1].reason == "freed"

    _foes_turn(handle, live)
    assert len(_repeats(live)) == 2


@pytest.mark.parametrize(
    "spell",
    [
        "banishment",
        "black-tentacles",
        "charm-monster",
        "compulsion",
        "dominate-beast",
        "dominate-monster",
        "dominate-person",
        "entangle",
        "eyebite",
        "fear",
        "hypnotic-pattern",
        "suggestion",
        "web",
    ],
)
def test_a_spell_without_that_sentence_gives_no_save_as_a_turn_ends(spell: str) -> None:
    kind = "beast" if spell == "dominate-beast" else "humanoid"
    handle, live, dice = _cast(spell, foe(ac=11, creature_type=kind))
    held = _held(live)
    assert held
    dice.face = 20
    for _ in range(3):
        _foes_turn(handle, live)
    assert _repeats(live) == []
    assert [e for e in events(live, EffectExpired) if e.reason == "concentration_drop"] == []


# ── Hideous Laughter ────────────────────────────────────────────────────────


def test_hideous_laughter_is_one_save_that_ends_both_conditions() -> None:
    """SRD 5.2: "it makes another Wisdom saving throw. ... On a successful save, the spell
    ends"."""
    handle, live, dice = _cast("hideous-laughter")
    dice.next = [20, 1]
    _foes_turn(handle, live)
    assert [s.natural for s in _repeats(live)] == [20]
    assert {e.condition for e in events(live, ConditionRemoved)} == {"incapacitated", "prone"}
    assert len([e for e in events(live, EffectExpired)]) == 1
    assert combatant(live, FOE).conditions == []

    dice.face = 1
    _foes_turn(handle, live)
    assert len(_repeats(live)) == 1


def test_damage_asks_for_a_save_with_advantage_against_hideous_laughter() -> None:
    """SRD 5.2: "each time it takes damage ... The target has Advantage on the save if the
    save is triggered by damage"."""
    _, live, dice = _cast("hideous-laughter")
    dice.next = [3, 19]
    emit(live, DamageApplied(target_id=FOE, amount=4, damage_type="fire", is_overkill=False))
    [save] = _repeats(live)
    assert (save.dice, save.advantage, save.causes) == ([3, 19], "advantage", ["damaged"])
    assert save.succeeded
    assert _held(live) == set()
    assert combatant(live, WIZ).concentration_effect_id is None


# ── damage, and nothing else ────────────────────────────────────────────────


def test_a_dominated_creature_repeats_its_save_when_it_takes_damage() -> None:
    """SRD 5.2 Dominate Person: "Whenever the target takes damage, it repeats the save,
    ending the spell on itself on a success"."""
    handle, live, dice = _cast("dominate-person", foe(ac=11, creature_type="humanoid"))
    _foes_turn(handle, live)
    assert _repeats(live) == []

    act(
        handle,
        WIZ,
        intent_type="cast_spell",
        spell_id="magic-missile",
        slot_level=1,
        target_id=FOE,
    )
    assert _repeats(live)
    assert all(s.advantage == "normal" and not s.succeeded for s in _repeats(live))
    assert "Dominated" in _held(live)

    dice.face = 20
    emit(live, DamageApplied(target_id=FOE, amount=4, damage_type="fire", is_overkill=False))
    assert _repeats(live)[-1].succeeded
    assert _held(live) == set()


@pytest.mark.parametrize("spell", ["hypnotic-pattern", "eyebite", "sleep"])
def test_damage_wakes_a_creature_without_a_save(spell: str) -> None:
    """SRD 5.2 Hypnotic Pattern: "The spell ends for an affected creature if it takes any
    damage"."""
    _, live, _ = _cast(spell)
    assert _held(live)
    emit(live, DamageApplied(target_id=FOE, amount=1, damage_type="fire", is_overkill=False))
    assert _held(live) == set()
    assert {c.condition for c in combatant(live, FOE).conditions} <= {"prone"}
    assert _repeats(live) == []


@pytest.mark.parametrize(
    "spell", ["animal-friendship", "charm-monster", "charm-person", "mass-suggestion", "suggestion"]
)
def test_only_the_casters_side_frees_a_charmed_creature_by_harming_it(spell: str) -> None:
    """SRD 5.2 Suggestion: "for the duration or until you or your allies deal damage to the
    target"."""
    handle, live, _ = _cast(spell, foe(ac=11), foe(entity_id="mon:other", initiative=0))
    burn = DamageApplied(target_id=FOE, amount=1, damage_type="fire", is_overkill=False)
    emit(live, burn, dealer_id="mon:other")
    emit(live, burn)
    assert "charmed" in live.active_conditions[FOE]

    _foes_turn(handle, live)
    monster_turn(handle)
    act(handle, WIZ, intent_type="cast_spell", spell_id="fire-bolt", target_id=FOE)
    if live.tracked_hp[FOE] == 500 - 2:  # the bolt missed
        emit(live, burn, dealer_id=WIZ)
    assert "charmed" not in live.active_conditions[FOE]
    assert [e.reason for e in events(live, EffectExpired) if e.target_id == FOE] == ["damage"]
    assert _repeats(live) == []
    assert combatant(live, WIZ).concentration_effect_id is None


# ── out of the caster's sight ───────────────────────────────────────────────


@pytest.mark.parametrize("walled", [False, True])
def test_fear_gives_its_save_out_of_the_casters_sight(walled: bool) -> None:
    """SRD 5.2 Fear: "If the creature ends its turn in a space where it doesn't have line
    of sight to you, the creature makes a Wisdom saving throw."""
    scene = GridScene(width=10, height=10)
    handle, live, dice = _cast("fear", scene=scene)
    assert "Fear" in _held(live)
    if walled:
        live.topology = type(live.topology)(
            GridScene(width=10, height=10, blocked_cells=[cell_id(2, y) for y in range(10)])
        )
        live.actor_zone[FOE] = cell_id(5, 0)
    dice.face = 20
    _foes_turn(handle, live)
    assert [s.succeeded for s in _repeats(live)] == ([True] if walled else [])


# ── once, or three times ────────────────────────────────────────────────────


def test_a_second_failure_against_sleep_is_unconsciousness() -> None:
    """SRD 5.2: "until the end of its next turn, at which point it must repeat the save. If
    the target fails the second save, the target has the Unconscious condition for the
    duration."""
    handle, live, _ = _cast("sleep")
    assert [c.condition for c in combatant(live, FOE).conditions] == ["incapacitated"]
    for _ in range(3):
        _foes_turn(handle, live)
    assert len(_repeats(live)) == 1
    assert "unconscious" in live.active_conditions[FOE]
    assert events(live, ConcentrationDropped) == []

    emit(live, DamageApplied(target_id=FOE, amount=1, damage_type="fire", is_overkill=False))
    assert "unconscious" not in live.active_conditions[FOE]
    assert combatant(live, WIZ).concentration_effect_id is None


@pytest.mark.parametrize(
    ("faces", "saves", "conditions"),
    [([20, 1, 20, 20], 4, set()), ([1, 20, 1, 1, 1], 4, {"petrified"})],
)
def test_flesh_to_stone_counts_to_three(faces: list[int], saves: int, conditions: set[str]) -> None:
    """SRD 5.2: "If it successfully saves against this spell three times, the spell ends. If
    it fails its saves three times, it is turned to stone and has the Petrified condition for
    the duration. The successes and failures needn't be consecutive"."""
    handle, live, dice = _cast("flesh-to-stone")
    for face in [*faces, 20]:
        dice.face = face
        _foes_turn(handle, live)
    assert len(_repeats(live)) == saves
    assert live.active_conditions.get(FOE, set()) == conditions


def test_three_failures_against_contagion_end_the_saves_and_not_the_spell() -> None:
    """SRD 5.2: "If the target fails three of the saves, the spell lasts for 7 days on
    it"."""
    handle, live, dice = _cast("contagion")
    held = _held(live)
    assert held
    for _ in range(3):
        _foes_turn(handle, live)
    dice.face = 20
    _foes_turn(handle, live)
    assert [s.succeeded for s in _repeats(live)] == [False] * 3
    assert _held(live) == held


@pytest.mark.parametrize(("spell", "least"), [("phantasmal-killer", 4), ("weird", 5)])
def test_a_failure_hurts_again(spell: str, least: int) -> None:
    """SRD 5.2 Phantasmal Killer: "On a failed save, it takes the Psychic damage again", 4d10;
    Weird: "On a failed save, it takes 5d10 Psychic damage"."""
    handle, live, _ = _cast(spell)
    first = len(live.event_log)
    _foes_turn(handle, live)
    hurt = [e for e in live.event_log[first:] if isinstance(e, DamageApplied)]
    assert [(e.damage_type, e.amount) for e in hurt if e.target_id == FOE] == [("psychic", least)]


# ── two spells at once ──────────────────────────────────────────────────────


def test_each_save_is_rolled_under_the_conditions_left_by_the_one_before() -> None:
    """A Restrained creature has Disadvantage on Dexterity saves; the save that ends the
    condition ends that too."""
    dice = Dice()
    with rng_factory(lambda _: dice):
        handle, live = start([pc()], seed=1, encounter=[foe(ac=11)])
    for name, status, ability in (("A", "restrained", "str"), ("B", "", "dex")):
        effect = ActiveEffect(
            id=f"effect:{name}",
            name=name,
            origin=f"cast:{name}:char:hero",
            target_id=FOE,
            statuses={status} if status else set(),
        )
        emit(live, EffectApplied(effect=effect))
        live.repeat_save_on_turn_end[(FOE, effect.id, effect.origin)] = [
            {"ability": ability, "dc": 10, "caster_id": "char:hero", "condition": status}
        ]
    act(handle, "char:hero", intent_type="pass")
    dice.face = 20
    monster_turn(handle)
    assert [(s.ability, s.advantage) for s in _repeats(live)] == [
        ("str", "normal"),
        ("dex", "normal"),
    ]


# ── the caster's concentration ──────────────────────────────────────────────


def _two(spell: str) -> tuple[CombatHandle, _LiveCombat, Dice]:
    pair = [foe(ac=11), foe(entity_id="mon:other", zone_id=cell_id(1, 1), initiative=0)]
    return _cast(spell, *pair, target_ids=[FOE, "mon:other"])


def test_stinking_cloud_poisons_for_one_turn_and_lingers() -> None:
    """SRD 5.2: "Each creature that starts its turn in the Sphere must succeed on a
    Constitution saving throw or have the Poisoned condition until the end of the current
    turn", while "the cloud lingers in the air for the duration"."""
    handle, live, _ = _cast("stinking-cloud")
    assert "poisoned" in live.active_conditions[FOE]
    monster_turn(handle)
    assert "poisoned" not in live.active_conditions[FOE]
    assert _repeats(live) == []
    assert events(live, ConcentrationDropped) == []
    assert combatant(live, WIZ).concentration_effect_id == "effect:stinking-cloud"


def test_concentration_ends_with_the_last_creature_held() -> None:
    """SRD 5.2 Hold Person: "ending the spell on itself on a success"; with nobody left the
    spell has ended, and there is nothing to concentrate on."""
    handle, live, dice = _cast("hold-monster")
    dice.face = 20
    _foes_turn(handle, live)
    assert [e.effect_name for e in events(live, ConcentrationDropped)] == ["effect:paralyzed"]
    assert combatant(live, WIZ).concentration_effect_id is None
    assert live.concentration_chain.get(WIZ, []) == []
    assert WIZ not in live.concentration_rounds_remaining


def test_concentration_goes_on_while_another_creature_is_held() -> None:
    handle, live, dice = _two("slow")
    assert _held(live, "mon:other") == {"Slowed"}
    dice.face = 20
    _foes_turn(handle, live)
    assert _held(live) == set()
    assert events(live, ConcentrationDropped) == []
    assert combatant(live, WIZ).concentration_effect_id == "effect:slowed"


def test_concentration_goes_on_with_a_spell_that_needs_nobody_in_it() -> None:
    """SRD 5.2 Eyebite: "for the duration" the caster can turn on another creature, so waking
    the one asleep leaves the spell running, with its ten rounds."""
    handle, live, _ = _cast("eyebite")
    left = live.concentration_rounds_remaining[WIZ]
    _foes_turn(handle, live)
    act(
        handle,
        WIZ,
        intent_type="cast_spell",
        spell_id="magic-missile",
        slot_level=1,
        target_id=FOE,
    )
    assert _held(live) == set()
    assert events(live, ConcentrationDropped) == []
    assert combatant(live, WIZ).concentration_effect_id == "effect:eyebite"
    assert live.concentration_rounds_remaining[WIZ] == left - 1
    monster_turn(handle)
    act(handle, WIZ, intent_type="drop_concentration")
    assert combatant(live, WIZ).concentration_effect_id is None
