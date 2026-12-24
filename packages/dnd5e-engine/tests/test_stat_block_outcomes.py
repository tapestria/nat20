"""What a stat-block action does beyond its damage (``MonsterAction.outcome``).

Each monster is the bundled one, fought through the public calls. The heroes
have AC 1, so an attack misses on a natural 1 alone, and a save they are meant
to fail or make has an ability score of 1 or 30."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from typing import Any, ClassVar

import pytest
from dnd5e_srd_data.loader import BundledAssetLoader
from dnd5e_srd_data.schema.monster import CreatureSize, Monster
from dnd5e_srd_data.schema.species import Species

from dnd5e_engine import CombatHandle, IntentRejectedError, adjudicate
from dnd5e_engine.events import (
    ActionOutcomeText,
    AttackRolled,
    CheckRolled,
    CombatEvent,
    ConditionApplied,
    ConditionRemoved,
    DamageApplied,
    EffectApplied,
    EffectExpired,
    SaveRolled,
)
from dnd5e_engine.lib_loader import set_lib_loader_for_tests
from dnd5e_engine.orchestrator import _LiveCombat, advance_monster_turn
from dnd5e_engine.spatial import cell_id
from dnd5e_engine.specs import Adjudication
from tests.c21_support import (
    act,
    anchor_effect,
    combatant,
    druid,
    events,
    foe,
    monster_turn,
    pc,
    seat_summon,
    start,
    summoner,
)

WEAK: dict[str, Any] = {"strength": 1, "dexterity": 1, "constitution": 1, "wisdom": 1}
HARDY: dict[str, Any] = {"strength": 30, "dexterity": 30, "constitution": 30, "wisdom": 30}


class _OneAction(BundledAssetLoader):
    """A host's stat block: ``<slug>/<action>`` is the bundled monster with that
    action alone, so its turn takes it."""

    athletics: ClassVar[dict[str, int]] = {}

    def get_monster(self, slug: str) -> Monster | None:
        slug, _, only = slug.partition("/")
        monster = super().get_monster(slug)
        if monster is not None and slug in self.athletics:
            skills = monster.skills.model_copy(update={"athletics": self.athletics[slug]})
            monster = monster.model_copy(update={"skills": skills})
        if monster is None or not only:
            return monster
        return monster.model_copy(
            update={"actions": [a for a in monster.actions if a.slug == only]}
        )


@pytest.fixture(autouse=True)
def _host_loader() -> Iterator[None]:
    set_lib_loader_for_tests(_OneAction())
    yield
    set_lib_loader_for_tests(None)


def beast(slug: str, **fields: Any) -> Any:
    return foe(**({"monster_template_slug": slug} | fields))


def hero(entity_id: str = "char:hero", **fields: Any) -> Any:
    return pc(entity_id, **({"ac": 1, "hp_current": 900, "hp_max": 900} | WEAK | fields))


def fight(slug: str, *party: Any, seed: int = 3, **fields: Any) -> tuple[CombatHandle, _LiveCombat]:
    return start(list(party) or [hero()], seed=seed, encounter=[beast(slug, **fields)])


def round_of(handle: CombatHandle, live: _LiveCombat, *heroes: str) -> list[CombatEvent]:
    """Every hero passes and the monster takes its turn; what that did."""
    before = len(live.event_log)
    for name in heroes or ("char:hero",):
        act(handle, name, intent_type="pass")
    monster_turn(handle)
    return live.event_log[before:]


def held(live: _LiveCombat, entity_id: str = "char:hero") -> set[str]:
    names = {c.condition for c in combatant(live, entity_id).conditions}
    assert names == live.active_conditions.get(entity_id, set())
    return names


def of[T](log: list[CombatEvent], kind: type[T]) -> list[T]:
    return [e for e in log if isinstance(e, kind)]


# ── Prone, and the size it is limited to ─────────────────────────────────────


def test_a_wolfs_bite_leaves_a_medium_hero_prone() -> None:
    """SRD 5.2 Wolf, Bite: "If the target is a Medium or smaller creature, it
    has the Prone condition." """
    handle, live = fight("wolf")
    log = round_of(handle, live)
    assert [a.is_hit for a in of(log, AttackRolled)] == [True]
    assert [(c.target_id, c.condition) for c in of(log, ConditionApplied)] == [
        ("char:hero", "prone")
    ]
    assert held(live) == {"prone"}


def test_a_miss_leaves_nobody_prone() -> None:
    handle, live = fight("wolf", hero(ac=60))
    log = round_of(handle, live)
    assert [a.is_hit for a in of(log, AttackRolled)] == [False]
    assert held(live) == set()


def against(slug: str, victim: str, *, seed: int = 3, **fields: Any) -> _LiveCombat:
    """``slug`` hits the hero's ally, the bundled monster ``victim``."""
    stat_block = BundledAssetLoader().get_monster(victim)
    assert stat_block is not None
    ally = beast(
        victim,
        **{
            "entity_id": "npc:victim",
            "entity_type": "NPC",
            "side": "party",
            "creature_type": stat_block.creature_type.value,
            "initiative": 10,
            "zone_id": cell_id(2, 0),
            **fields,
        },
    )
    handle, live = start([pc(zone_id=cell_id(9, 9))], seed=seed, encounter=[beast(slug), ally])
    act(handle, "char:hero", intent_type="pass")
    if live.current_actor_id == "npc:victim":
        monster_turn(handle)
    asyncio.run(advance_monster_turn(handle, target_id="npc:victim"))
    [struck] = [a for a in events(live, AttackRolled) if a.attacker_id == "mon:foe"]
    assert (struck.is_hit, struck.target_id) == (True, "npc:victim")
    return live


@pytest.mark.parametrize(
    ("size", "prone"), [("wolf", True), ("commoner", True), ("ogre", False), ("ghost", False)]
)
def test_size_and_immunity_decide(size: str, prone: bool) -> None:
    """The Ogre is Large; the Ghost is Medium and immune to Prone."""
    assert ("prone" in held(against("wolf", size), "npc:victim")) is prone


def test_an_immune_creature_gets_no_effect_either() -> None:
    live = against("wyvern/sting", "skeleton")
    assert events(live, EffectApplied) == []
    assert held(live, "npc:victim") == set()


def test_a_heros_size_is_its_species() -> None:
    """No species of the SRD is Large; a host's can be."""

    class Large(_OneAction):
        def get_species(self, slug: str) -> Species | None:
            species = super().get_species(slug)
            assert species is not None
            return species.model_copy(update={"size": CreatureSize.LARGE})

    set_lib_loader_for_tests(Large())
    handle, live = fight("wolf", hero(species_slug="orc"))
    assert of(round_of(handle, live), AttackRolled)[0].is_hit
    assert held(live) == set()


def test_the_next_attack_of_a_multiattack_sees_the_prone_target() -> None:
    """The Water Elemental's first Slam drops the target, and its second has
    Advantage: "An attack roll against you has Advantage if the attacker is
    within 5 feet of you." """
    handle, live = fight("water-elemental")
    log = round_of(handle, live)
    assert [
        e.condition if isinstance(e, ConditionApplied) else e.advantage
        for e in log
        if isinstance(e, AttackRolled | ConditionApplied)
    ] == ["normal", "prone", "advantage"]


def test_a_wild_shaped_druid_bites_as_the_wolf_does() -> None:
    handle, live = start([druid()], seed=3, encounter=[foe()])
    act(handle, "char:druid", intent_type="use_feature", feature_id="wild-shape", form_id="wolf")
    act(
        handle,
        "char:druid",
        intent_type="attack",
        stat_block_action_id="bite",
        target_id="mon:foe",
    )
    assert events(live, AttackRolled)[0].is_hit
    assert "prone" in held(live, "mon:foe")


# ── A grapple with an escape DC ──────────────────────────────────────────────


def test_a_crocodile_holds_what_it_bites() -> None:
    """SRD 5.2 Crocodile, Bite: "If the target is a Medium or smaller creature,
    it has the Grappled condition (escape DC 12). While Grappled, the target
    has the Restrained condition." """
    handle, live = fight("crocodile", hero(strength=30))
    log = round_of(handle, live)
    assert {c.condition for c in of(log, ConditionApplied)} == {"grappled", "restrained"}
    assert held(live) == {"grappled", "restrained"}

    act(handle, "char:hero", intent_type="escape_grapple")
    [check] = events(live, CheckRolled)
    assert (check.dc, check.succeeded) == (12, True)
    assert held(live) == set()
    assert {c.condition for c in events(live, ConditionRemoved)} == {"grappled", "restrained"}


def test_the_escape_dc_is_10_plus_the_athletics_the_stat_block_prints(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """SRD 5.2 Escaping a grapple: "the grapple's escape DC" of a monster is
    printed, and every bundled one but the Aboleth's is 10 plus its Athletics; no
    bundled grappler is proficient, a host's can be."""
    monkeypatch.setitem(_OneAction.athletics, "crocodile", 7)
    handle, live = fight("crocodile")
    round_of(handle, live)
    act(handle, "char:hero", intent_type="escape_grapple")
    assert [check.dc for check in events(live, CheckRolled)] == [17]


def test_an_aboleths_tentacle_has_the_escape_dc_it_prints() -> None:
    """SRD 5.2 Aboleth, Tentacle: "(escape DC 14) from one of four tentacles", though
    its Strength of 21 would make it 15."""
    handle, live = fight("aboleth/tentacle", hero(strength=30))
    round_of(handle, live)
    act(handle, "char:hero", intent_type="escape_grapple")
    assert [check.dc for check in events(live, CheckRolled)] == [14]


def test_a_grappler_that_leaves_the_fight_lets_go() -> None:
    """A summoned creature goes when its spell ends."""
    victim = beast(
        "commoner", hp_current=500, hp_max=500, ac=1, initiative=1, zone_id=cell_id(2, 0)
    )
    handle, live = start(
        [summoner()],
        seed=3,
        encounter=[victim],
        active_effects=[anchor_effect("char:summoner")],
    )
    summon = seat_summon(live, "char:summoner", zone_id=cell_id(1, 0))
    live.monster_slug_by_entity[summon] = "crocodile/bite"
    act(handle, "char:summoner", intent_type="pass")
    act(handle, summon, intent_type="attack", stat_block_action_id="bite", target_id="mon:foe")
    assert "grappled" in held(live, "mon:foe")
    act(handle, summon, intent_type="pass")
    monster_turn(handle)
    act(handle, "char:summoner", intent_type="cast_spell", spell_id="fog-cloud", slot_level=1)
    assert summon not in [c.entity_id for c in live.initiative]
    assert held(live, "mon:foe") == set()


def test_text_about_a_hold_isnt_quoted_without_one() -> None:
    """SRD 5.2 Mimic, Pseudopod: "If the target is a Large or smaller creature,
    it has the Grappled condition ... Ability checks made to escape this grapple
    have Disadvantage." The Fire Giant is Huge."""
    live = against("mimic/pseudopod", "fire-giant", ac=1)
    assert [e for e in events(live, ActionOutcomeText) if e.actor_id != "npc:victim"] == []
    live = against("mimic/pseudopod", "commoner", hp_current=500, hp_max=500)
    assert [e.target_ids for e in events(live, ActionOutcomeText)] == [["npc:victim"]]


def test_a_hold_that_lasts_isnt_taken_again() -> None:
    handle, live = fight("crocodile")
    round_of(handle, live)
    again = round_of(handle, live)
    assert of(again, AttackRolled)[0].is_hit
    assert of(again, ConditionApplied) == []


def test_the_grapplers_death_ends_its_hold() -> None:
    handle, live = fight("crocodile")
    round_of(handle, live)
    adjudicate(
        handle,
        Adjudication(
            target_id="mon:foe", kind="damage", amount=9999, damage_type="force", reason="test"
        ),
    )
    assert held(live) == set()


def test_distance_ends_a_hold() -> None:
    """SRD 5.2 Grappling: the condition ends "if the distance between the
    Grappled target and the grappler exceeds the grapple's range"."""
    wizard = hero(
        class_slug="wizard",
        character_level=5,
        spells_known=["thunderwave"],
        spell_slots={1: 4},
        intelligence=30,
    )
    handle, live = fight("crocodile", wizard, seed=2)
    round_of(handle, live)
    assert "grappled" in held(live)
    act(
        handle,
        "char:hero",
        intent_type="cast_spell",
        spell_id="thunderwave",
        target_id="mon:foe",
        direction=(1, 0),
    )
    assert held(live) == set()


def test_a_monster_holds_no_more_than_its_limbs() -> None:
    """SRD 5.2 Giant Crab, Claw: "escape DC 11) from one of two claws"."""
    party = [hero(f"char:h{i}", zone_id=cell_id(i, 0), initiative=20 - i) for i in range(3)]
    names = [p.entity_id for p in party]
    handle, live = start(party, seed=3, encounter=[beast("giant-crab", zone_id=cell_id(1, 1))])
    for i in range(3):
        for name in names:
            act(handle, name, intent_type="pass")
        asyncio.run(advance_monster_turn(handle, target_id=names[i]))
    assert [a.is_hit for a in events(live, AttackRolled)] == [True] * 3
    assert ["grappled" in held(live, name) for name in names] == [True, True, False]


# ── How long a condition lasts ───────────────────────────────────────────────


def test_until_the_start_of_the_monsters_next_turn() -> None:
    """SRD 5.2 Giant Spider's cousin, the Wyvern, Sting: "Poisoned condition
    until the start of the wyvern's next turn"."""
    handle, live = start([hero()], seed=3, encounter=[beast("wyvern")])
    round_of(handle, live)
    [applied] = events(live, EffectApplied)
    assert applied.effect.name == "Sting"
    assert held(live) == {"poisoned"}
    act(handle, "char:hero", intent_type="pass")
    assert [e.reason for e in events(live, EffectExpired)] == ["duration"]
    assert held(live) == set()


def test_until_the_end_of_the_monsters_next_turn() -> None:
    """SRD 5.2 Mummy, Dreadful Glare: "Frightened condition until the end of
    the mummy's next turn"."""
    names = ["char:hero", "char:other"]
    handle, live = fight(
        "mummy/dreadful-glare", hero(), hero(names[1], initiative=19, zone_id=cell_id(0, 1)), seed=2
    )
    for target in names:
        for name in names:
            act(handle, name, intent_type="pass")
            if target == names[1]:
                assert held(live) == {"frightened"}
        asyncio.run(advance_monster_turn(handle, target_id=target))
    assert (held(live), held(live, names[1])) == (set(), {"frightened"})


def test_the_same_condition_from_the_same_creature_starts_over() -> None:
    handle, live = fight("mummy/dreadful-glare", seed=2)
    round_of(handle, live)
    round_of(handle, live)
    assert len(events(live, EffectApplied)) == 2
    assert [e.name for e in live.active_effects["char:hero"]] == ["Dreadful Glare"]
    act(handle, "char:hero", intent_type="pass")
    assert held(live) == {"frightened"}


def test_until_the_end_of_the_targets_next_turn() -> None:
    """SRD 5.2 Ghoul, Claw: "Paralyzed condition until the end of its next
    turn"."""
    handle, live = fight("ghoul/claw", seed=4)
    round_of(handle, live)
    assert held(live) == {"paralyzed"}
    act(handle, "char:hero", intent_type="pass")
    assert held(live) == set()


# ── A save the hit forces ────────────────────────────────────────────────────


def _ghoul_claws(victim: Any, seed: int = 4) -> tuple[_LiveCombat, list[CombatEvent]]:
    handle, live = fight("ghoul/claw", victim, seed=seed)
    return live, round_of(handle, live)


def test_the_hit_forces_the_save_and_a_success_is_spared() -> None:
    """SRD 5.2 Ghoul, Claw: "If the target is a creature that isn't an Undead
    or elf, it is subjected to the following effect. Constitution Saving Throw:
    DC 10." """
    live, log = _ghoul_claws(hero(constitution=30))
    saves = of(log, SaveRolled)
    assert {(s.ability, s.dc, s.succeeded) for s in saves} == {("con", 10, True)}
    assert held(live) == set()


def test_a_miss_forces_no_save() -> None:
    _, log = _ghoul_claws(hero(ac=60), seed=6)
    assert not any(a.is_hit for a in of(log, AttackRolled))
    assert of(log, SaveRolled) == []


def test_an_elf_is_spared_the_ghouls_touch() -> None:
    live, log = _ghoul_claws(hero(species_slug="elf-wood"))
    assert any(a.is_hit for a in of(log, AttackRolled))
    assert of(log, SaveRolled) == []
    assert held(live) == set()


@pytest.mark.parametrize(
    ("action", "victim", "saves"),
    [
        ("ghoul/claw", "zombie", 0),  # "isn't an Undead or elf"
        ("ghoul/claw", "commoner", 1),
        ("werebear/bite", "ogre", 0),  # "If the target is a Humanoid"
        ("werebear/bite", "commoner", 1),
    ],
)
def test_the_targets_type_decides_who_saves(action: str, victim: str, saves: int) -> None:
    live = against(action, victim, ac=1, hp_current=500, hp_max=500)
    assert len(events(live, SaveRolled)) == saves


# ── Species traits against a condition ───────────────────────────────────────


@pytest.mark.parametrize(
    ("action", "species", "helped"),
    [
        ("quasit/scare", "halfling", True),  # Brave: Frightened
        ("quasit/scare", "dwarf", False),
        ("homunculus/bite", "dwarf", True),  # Dwarven Resilience: Poisoned
        ("aboleth/dominate-mind", "elf-high", True),  # Fey Ancestry: Charmed, a quoted condition
        ("basilisk/petrifying-gaze", "elf-high", False),
    ],
)
def test_a_species_trait_gives_advantage_on_the_save_to_avoid_a_condition(
    action: str, species: str, helped: bool
) -> None:
    handle, live = fight(action, hero(species_slug=species))
    [save] = of(round_of(handle, live), SaveRolled)
    assert ("trait" in save.sources) is helped
    assert save.advantage == ("advantage" if helped else "normal")


def test_and_on_the_save_that_ends_it() -> None:
    handle, live = fight("quasit/scare", hero(species_slug="halfling"), seed=2)
    round_of(handle, live)
    assert held(live) == {"frightened"}
    act(handle, "char:hero", intent_type="pass")
    repeat = events(live, SaveRolled)[-1]
    assert (repeat.cause, repeat.advantage, repeat.sources) == ("repeat", "advantage", ["trait"])


def test_an_animals_shape_has_no_species_trait() -> None:
    """SRD 5.2 Wild Shape: "Your game statistics are replaced by the Beast's stat
    block, but you retain your ... class features; languages; and feats"."""
    dwarf = druid("char:hero", species_slug="dwarf", ac=1, hp_current=900, hp_max=900)
    handle, live = start([dwarf], seed=3, encounter=[beast("homunculus/bite")])
    act(handle, "char:hero", intent_type="use_feature", feature_id="wild-shape", form_id="wolf")
    log = round_of(handle, live)
    assert [s.sources for s in of(log, SaveRolled)] == [[]]


def test_a_spell_that_gives_the_condition_counts_too() -> None:
    """SRD 5.2 Hold Person gives Paralyzed, Charm Person Charmed: the elf's Fey
    Ancestry is about the second."""
    for spell, helped in (("hold-person", False), ("charm-person", True)):
        elf = hero(species_slug="elf-high", zone_id=cell_id(3, 3))
        caster = pc(
            "char:mage",
            initiative=25,
            class_slug="wizard",
            character_level=5,
            intelligence=18,
            spells_known=[spell],
            spell_slots={1: 1, 2: 1},
        )
        handle, live = start([caster, elf], seed=1)
        act(
            handle,
            "char:mage",
            intent_type="cast_spell",
            spell_id=spell,
            target_id="char:hero",
        )
        [save] = events(live, SaveRolled)
        assert ("trait" in save.sources) is helped, spell


# ── Something else than damage, for few Hit Points ───────────────────────────


@pytest.mark.parametrize(
    ("action", "hp", "damaged"),
    [
        ("incubus/nightmare", 20, False),
        ("incubus/nightmare", 21, True),
        ("solar/slaying-bow", 100, False),
        ("solar/slaying-bow", 101, True),
    ],
)
def test_few_hit_points_bring_the_text_and_more_the_damage(
    action: str, hp: int, damaged: bool
) -> None:
    """SRD 5.2 Incubus, Nightmare: "If the target has 20 Hit Points or fewer, it
    has the Unconscious condition for 1 hour ... Otherwise, the target takes 18
    (4d8) Psychic damage." """
    handle, live = fight(action, hero(hp_current=hp))
    log = round_of(handle, live)
    assert [s.succeeded for s in of(log, SaveRolled)] == [False]
    assert bool(of(log, DamageApplied)) is damaged
    quoted = [text for e in of(log, ActionOutcomeText) for text in e.text]
    assert len(quoted) == (0 if damaged else 1)
    assert not any("therwise" in text for text in quoted)


def test_a_success_still_takes_half_of_a_slaying_arrow() -> None:
    handle, live = fight("solar/slaying-bow", hero(hp_current=100, dexterity=30), seed=3)
    log = round_of(handle, live)
    assert [s.succeeded for s in of(log, SaveRolled)] == [True]
    assert of(log, DamageApplied) != []
    assert of(log, ActionOutcomeText) == []


# ── Saves that repeat ────────────────────────────────────────────────────────


def test_a_repeated_save_ends_the_condition() -> None:
    """SRD 5.2 Quasit, Scare: "Frightened. At the end of each of its turns, the
    target repeats the save, ending the effect on itself on a success. After 1
    minute, it succeeds automatically." """
    handle, live = fight("quasit/scare")
    round_of(handle, live)
    assert held(live) == {"frightened"}
    act(handle, "char:hero", intent_type="pass")
    repeat = events(live, SaveRolled)[-1]
    assert (repeat.cause, repeat.dc) == ("repeat", 10)
    assert (held(live) == set()) is repeat.succeeded


def test_a_condition_ended_early_repeats_no_save() -> None:
    handle, live = fight("quasit/scare")
    round_of(handle, live)
    adjudicate(
        handle,
        Adjudication(
            target_id="char:hero", kind="end_condition", condition="frightened", reason="x"
        ),
    )
    saves = len(events(live, SaveRolled))
    act(handle, "char:hero", intent_type="pass")
    assert len(events(live, SaveRolled)) == saves


def test_the_single_repeat_waits_for_the_targets_next_turn() -> None:
    """SRD 5.2 Cockatrice, Petrifying Bite: "repeats the save at the end of its
    next turn". Bitten as it walks away, that isn't the turn it is walking in."""
    handle, live = fight("cockatrice", seed=2)
    act(handle, "char:hero", intent_type="move", target_zone_id=cell_id(0, 3))
    assert held(live) == {"restrained"}
    act(handle, "char:hero", intent_type="pass")
    assert [s.cause for s in events(live, SaveRolled) if s.cause == "repeat"] == []
    assert held(live) == {"restrained"}
    monster_turn(handle)
    act(handle, "char:hero", intent_type="pass")
    assert [s.cause for s in events(live, SaveRolled) if s.cause == "repeat"] == ["repeat"]


def test_a_second_failure_is_worse() -> None:
    """SRD 5.2 Basilisk, Petrifying Gaze: "First Failure: Restrained and repeats
    the save at the end of its next turn if it is still Restrained, ending the
    effect on itself on a success. Second Failure: Petrified condition instead
    of the Restrained condition." The basilisk's own turn is not the target's."""
    handle, live = fight("basilisk", seed=2)
    round_of(handle, live)
    assert held(live) == {"restrained"}
    act(handle, "char:hero", intent_type="pass")
    assert events(live, SaveRolled)[-1].cause == "repeat"
    assert held(live) == {"petrified"}


def test_a_blow_wakes_a_creature_the_breath_put_to_sleep() -> None:
    """SRD 5.2 Brass dragons, Sleep Breath: "Second Failure: Unconscious
    condition for 1 minute. This effect ends for the target if it takes damage
    or a creature within 5 feet of it takes an action to wake it." """
    handle, live = fight("young-brass-dragon/sleep-breath", seed=2)
    first = round_of(handle, live)
    assert held(live) == {"incapacitated"}
    assert of(first, ActionOutcomeText) == []
    act(handle, "char:hero", intent_type="pass")
    assert held(live) == {"unconscious"}
    [quoted] = events(live, ActionOutcomeText)
    assert (quoted.actor_id, quoted.target_ids) == ("mon:foe", ["char:hero"])
    assert quoted.text[0].startswith("This effect ends for the target if it takes damage")
    adjudicate(
        handle,
        Adjudication(
            target_id="char:hero", kind="damage", amount=1, damage_type="fire", reason="test"
        ),
    )
    assert held(live) == {"prone"}  # "When this condition ends, you remain Prone."


def test_the_host_can_end_what_a_stat_block_action_imposed() -> None:
    """ "A creature within 5 feet of it takes an action to wake it": the
    storyteller's word ends it."""
    handle, live = fight("crocodile")
    round_of(handle, live)
    adjudicate(
        handle,
        Adjudication(target_id="char:hero", kind="end_condition", condition="grappled", reason="x"),
    )
    assert held(live) == set()


# ── What isn't part of the hit ───────────────────────────────────────────────


def test_a_later_turns_damage_isnt_dealt_with_the_hit() -> None:
    """SRD 5.2 Bearded Devil, Glaive: the wound's damage comes "at the start of
    each of its turns", not with the hit."""
    handle, live = fight("bearded-devil", hero(zone_id=cell_id(2, 0)))
    log = round_of(handle, live)
    hits = [a for a in of(log, AttackRolled) if a.is_hit]
    assert len(of(log, DamageApplied)) == sum(1 for _ in hits)


def test_what_the_engine_leaves_to_the_host_is_said_with_the_hit() -> None:
    """SRD 5.2 Bearded Devil, Beard: "Until this poison ends, the target can't
    regain Hit Points." """
    handle, live = fight("bearded-devil/beard")
    log = round_of(handle, live)
    [left] = of(log, ActionOutcomeText)
    assert (left.actor_id, left.action_slug, left.target_ids) == ("mon:foe", "beard", ["char:hero"])
    assert left.text == ["Until this poison ends, the target can't regain Hit Points."]
    assert held(live) == {"poisoned"}


# ── Whom an action can be used against ───────────────────────────────────────


def test_an_action_that_needs_a_grappled_creature_waits_for_one() -> None:
    """SRD 5.2 Chuul, Paralyzing Tentacles: "one creature Grappled by the
    chuul"; its Multiattack uses them after two Pincers."""
    handle, live = fight("chuul", hero(ac=60))
    log = round_of(handle, live)
    assert not any(a.is_hit for a in of(log, AttackRolled))
    assert of(log, SaveRolled) == []

    handle, live = fight("chuul")
    log = round_of(handle, live)
    assert [s.source_id for s in of(log, SaveRolled)] == ["paralyzing-tentacles"]
    assert held(live) == {"grappled", "poisoned", "paralyzed"}


def test_only_the_chuul_that_holds_it_can_use_its_tentacles() -> None:
    party = [hero()]
    encounter = [
        beast("chuul/pincer", initiative=5),
        beast(
            "chuul/paralyzing-tentacles", entity_id="mon:other", zone_id=cell_id(0, 1), initiative=4
        ),
    ]
    handle, live = start(party, seed=3, encounter=encounter)
    act(handle, "char:hero", intent_type="pass")
    monster_turn(handle)
    assert "grappled" in held(live)
    monster_turn(handle)
    assert events(live, SaveRolled) == []


def test_a_legendary_action_asks_for_the_same_target() -> None:
    """No bundled Legendary Action needs a condition; a host's can. SRD 5.2 Sea
    Hag, Death Glare: "one Frightened creature"."""

    class Legend(_OneAction):
        def get_monster(self, slug: str) -> Monster | None:
            glare = super().get_monster(slug)
            legend = super().get_monster("adult-red-dragon")
            assert glare is not None
            assert legend is not None
            return legend.model_copy(update={"legendary_actions": glare.actions})

    set_lib_loader_for_tests(Legend())
    handle, live = fight("sea-hag/death-glare")
    act(handle, "char:hero", intent_type="pass")
    with pytest.raises(IntentRejectedError):
        asyncio.run(advance_monster_turn(handle, legendary=True, actor_id="mon:foe"))

    adjudicate(
        handle,
        Adjudication(target_id="char:hero", kind="condition", condition="frightened", reason="x"),
    )
    asyncio.run(advance_monster_turn(handle, legendary=True, actor_id="mon:foe"))
    assert events(live, SaveRolled)[-1].source_id == "death-glare"


@pytest.mark.parametrize("slug", ["giant-crocodile", "tyrannosaurus-rex"])
def test_a_tail_spares_whom_the_bite_holds(slug: str) -> None:
    """SRD 5.2 Giant Crocodile, Bite: "While Grappled, the target has the
    Restrained condition and can't be targeted by the giant crocodile's Tail." """
    handle, live = fight(slug)
    log = round_of(handle, live)
    assert held(live) == {"grappled", "restrained"}
    assert len(of(log, AttackRolled)) == 1
    assert of(log, ActionOutcomeText) == []

    handle, live = fight(slug, hero(), hero("char:other", initiative=19, zone_id=cell_id(0, 1)))
    log = round_of(handle, live, "char:hero", "char:other")
    assert len({a.target_id for a in of(log, AttackRolled)}) == len(of(log, AttackRolled))


def test_consume_life_isnt_used_on_a_creature_with_hit_points() -> None:
    """SRD 5.2 Will-o'-Wisp, Consume Life: "one living creature the wisp can see
    within 5 feet that has 0 Hit Points"."""
    handle, live = fight("will-o-wisp", hero(constitution=1))
    for _ in range(3):
        log = round_of(handle, live)
        assert of(log, SaveRolled) == []
        assert of(log, ActionOutcomeText) == []


def test_an_action_that_only_deals_damage_is_named_and_quoted() -> None:
    """SRD 5.2 Giant Toad, Swallow: "While swallowed, the target isn't Grappled but has
    the Blinded and Restrained conditions". It rolls no attack and forces no save."""
    handle, live = fight("giant-toad")
    round_of(handle, live)
    assert "grappled" in held(live)
    log = round_of(handle, live)
    assert [e.damage_type for e in of(log, DamageApplied)] == ["acid"]
    [quoted] = of(log, ActionOutcomeText)
    assert (quoted.action_slug, quoted.target_ids) == ("swallow", ["char:hero"])
    assert "Total Cover" in " ".join(quoted.text)
