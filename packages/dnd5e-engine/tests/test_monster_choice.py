"""What a creature the engine plays does with its turn, by its own stat block.

Each fight runs through the public API against one hero who only passes. The hero
has Armor Class 1 and 5000 Hit Points, and scores of 1, so that attacks hit and
saves fail but for a natural 1 or 20. The reasons for a choice are in
``activities/monster_choice.py``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from dnd5e_srd_data import BundledAssetLoader
from dnd5e_srd_data.schema.monster import Monster

from dnd5e_engine import Adjudication, CombatHandle, adjudicate, advance_monster_turn
from dnd5e_engine.events import (
    ActorMoved,
    AreaTargeted,
    AttackRolled,
    CastFailed,
    ConcentrationDropped,
    ConditionApplied,
    DamageApplied,
    DashTaken,
    LegendaryActionUsed,
    SaveRolled,
    SpellCast,
    TurnEnded,
)
from dnd5e_engine.lib_loader import set_lib_loader_for_tests
from dnd5e_engine.orchestrator import _LiveCombat
from dnd5e_engine.spatial import cell_id
from dnd5e_engine.specs import GridScene
from tests.c21_support import act, events, foe, monster_turn, pc, start
from tests.test_unresolvable_monster_act import _Broken

HERO, FOE = "char:hero", "mon:foe"
WEAK: dict[str, Any] = {
    "ac": 1,
    "hp_current": 5000,
    "hp_max": 5000,
    **dict.fromkeys(("strength", "dexterity", "constitution", "wisdom", "charisma"), 1),
}


@pytest.fixture(autouse=True)
def _bundled_loader() -> Iterator[None]:
    set_lib_loader_for_tests(BundledAssetLoader())
    yield
    set_lib_loader_for_tests(None)


class Turn:
    """What a creature did, from the events of its turn."""

    def __init__(self, log: list[Any]) -> None:
        self.log = log
        self.attacks = len(self.of(AttackRolled))
        self.damage = {e.damage_type for e in self.of(DamageApplied)}
        self.saves = [e.source_id for e in self.of(SaveRolled)]
        self.spells = [e.spell_id for e in self.of(SpellCast)]
        self.conditions = [e.condition for e in self.of(ConditionApplied)]
        self.steps = len(self.of(ActorMoved))

    def of[T](self, kind: type[T]) -> list[T]:
        return [e for e in self.log if isinstance(e, kind)]


def _fight(
    slug: str, column: int, *more: Any, seed: int = 1, **hero: Any
) -> tuple[CombatHandle, _LiveCombat]:
    return start(
        [pc(**(WEAK | hero))],
        seed=seed,
        encounter=[foe(monster_template_slug=slug, zone_id=cell_id(column, 0)), *more],
        grid_scene=GridScene(width=40, height=10),
    )


def _turn(handle: CombatHandle, live: _LiveCombat) -> Turn:
    """The current creature's turn, after the hero's if it is the hero's."""
    if live.current_actor_id == HERO:
        act(handle, HERO, intent_type="pass")
    first = len(live.event_log)
    monster_turn(handle)
    log = live.event_log[first:]
    return Turn(log[: next(i for i, e in enumerate(log) if isinstance(e, TurnEnded)) + 1])


def _first_turn(slug: str, column: int, **kwargs: Any) -> Turn:
    return _turn(*_fight(slug, column, **kwargs))


def _against_two(slug: str) -> Turn:
    """The first turn of ``slug`` against two heroes."""
    heroes = [pc(f"char:{n}", **WEAK, zone_id=cell_id(0, n)) for n in range(2)]
    handle, live = start(heroes, seed=1, encounter=[foe(monster_template_slug=slug)])
    for hero in heroes:
        act(handle, hero.entity_id, intent_type="pass")
    return _turn(handle, live)


def _with_multiattack(text: str, **fields: Any) -> BundledAssetLoader:
    """A host's own stat blocks: every Multiattack says ``text``, and every other action has
    ``fields``."""

    class _Own(BundledAssetLoader):
        def get_monster(self, slug: str) -> Monster | None:
            monster = super().get_monster(slug)
            assert monster is not None
            actions = [
                a.model_copy(update={"description": text} if a.slug == "multiattack" else fields)
                for a in monster.actions
            ]
            return monster.model_copy(update={"actions": actions})

    return _Own()


# ── a Multiattack with its options ──────────────────────────────────────────


@pytest.mark.parametrize(
    ("slug", "column", "attacks", "damage"),
    [
        # "one Claws attack and one Tail attack, or it makes two Hurl Flame attacks"
        ("barbed-devil", 1, 2, {"piercing", "slashing"}),
        ("barbed-devil", 20, 2, {"fire"}),
        # "two Claw attacks and one Snake Hair attack, or it makes three Poison Ray
        # attacks"
        ("medusa", 1, 3, {"slashing", "piercing", "poison"}),
        ("medusa", 20, 3, {"poison"}),
        # "two attacks, using Shortsword and Longbow in any combination"
        ("scout", 20, 2, {"piercing"}),
        # "as many Bite attacks as it has heads"
        ("hydra", 1, 5, {"piercing"}),
    ],
)
def test_a_multiattack_is_taken_the_way_that_fits_the_distance(
    slug: str, column: int, attacks: int, damage: set[str]
) -> None:
    turn = _first_turn(slug, column)
    assert turn.attacks == attacks
    assert turn.damage == damage
    assert turn.of(DashTaken) == []


def test_a_dragon_replaces_an_attack_with_its_second_breath() -> None:
    """SRD 5.2 Adult Silver Dragon: "It can replace one attack with a use of (A)
    Paralyzing Breath". Its Cold Breath is worth more once the hero is
    Incapacitated by the first."""
    handle, live = _fight("adult-silver-dragon", 2)
    first, second = _turn(handle, live), _turn(handle, live)
    assert (first.saves, first.attacks) == (["paralyzing-breath"], 2)
    assert first.conditions == ["incapacitated"]
    assert (second.saves, second.attacks) == (["cold-breath"], 0)


def test_a_text_that_names_no_action_repeats_its_best_unlimited_attack() -> None:
    """A host's own stat block may say no more than "makes two attacks"."""
    set_lib_loader_for_tests(_with_multiattack("The owlbear makes two attacks."))
    turn = _first_turn("owlbear", 1)
    assert (turn.attacks, turn.saves) == (2, [])


def test_a_multiattack_uses_one_of_what_it_lists() -> None:
    """SRD 5.2 Kraken: "two Tentacle attacks and uses Fling, Lightning Strike, or
    Swallow", which are all Actions."""
    handle, live = _fight("kraken", 2)
    turns = [_turn(handle, live) for _ in range(6)]
    assert all(turn.attacks == 2 and len(turn.saves) == 1 for turn in turns)


def test_two_attacks_are_the_price_where_the_text_says_so() -> None:
    """SRD 5.2 Young Brass Dragon: "makes three Rend attacks. It can replace two attacks
    with a use of Sleep Breath"."""
    turn = _against_two("young-brass-dragon")
    assert (turn.saves, turn.attacks) == (["sleep-breath"] * 2, 1)


def test_half_the_damage_on_a_success_counts() -> None:
    """SRD 5.2 Adult Silver Dragon: Cold Breath, "54 (12d8) Cold damage. Success: Half
    damage", is worth more against two than Paralyzing Breath and two Rends."""
    assert _against_two("adult-silver-dragon").saves == ["cold-breath"] * 2


def test_a_multiattack_that_uses_spellcasting_casts_any_harmful_spell() -> None:
    """SRD 5.2 Oni: "It can replace one attack with a use of Spellcasting", whose Sleep and
    Charm Person are 1/Day."""
    turn = _first_turn("oni", 1)
    assert (turn.spells, turn.attacks) == (["sleep"], 1)


def test_a_recharge_action_is_used_once_in_a_multiattack() -> None:
    """A host's own text can replace any attack with one that recharges."""
    set_lib_loader_for_tests(
        _with_multiattack(
            "The naga makes two [[/item Bite]] attacks. It can replace any attack with a use "
            "of [[/item Poisonous Spittle]].",
            recharge="5-6",
        )
    )
    turn = _first_turn("guardian-naga", 1)
    assert turn.saves == ["poisonous-spittle"]


# ── a condition the target lacks ────────────────────────────────────────────


def test_the_ghoul_claws_who_isnt_paralyzed_and_bites_who_is() -> None:
    """SRD 5.2 Ghoul: two Bites (Piercing and Necrotic), or one Claw that can
    paralyze. The second ghoul finds the hero Paralyzed by the first."""
    second = foe(
        entity_id="mon:second",
        monster_template_slug="ghoul",
        initiative=0,
        zone_id=cell_id(0, 1),
    )
    handle, live = _fight("ghoul", 1, second)
    first, then = _turn(handle, live), _turn(handle, live)
    assert (first.attacks, first.conditions) == (1, ["paralyzed"])
    assert "slashing" in first.damage
    assert then.attacks == 2
    assert "slashing" not in then.damage


def test_a_condition_the_target_cant_have_is_no_reason() -> None:
    turn = _first_turn("ghoul", 1, condition_immunities=["paralyzed"])
    assert turn.attacks == 2
    assert "slashing" not in turn.damage


def test_who_a_save_spares_is_no_reason() -> None:
    """SRD 5.2 Ghoul, Claw: "a creature that isn't an Undead or elf"."""
    turn = _first_turn("ghoul", 1, species_slug="elf")
    assert turn.attacks == 2
    assert "slashing" not in turn.damage


def test_who_is_too_large_is_no_reason() -> None:
    """SRD 5.2 Constrictor Snake, Constrict: "one Medium or smaller creature"."""
    ogre = foe(entity_id="npc:ogre", monster_template_slug="ogre", side="party", initiative=0)
    for target, saves in ((HERO, ["constrict"]), ("npc:ogre", [])):
        handle, live = _fight("constrictor-snake", 0, ogre, zone_id=cell_id(0, 1))
        act(handle, HERO, intent_type="pass")
        asyncio.run(advance_monster_turn(handle, target_id=target))
        assert [e.source_id for e in events(live, SaveRolled)] == saves


def test_what_needs_a_grappled_target_waits_for_one() -> None:
    """SRD 5.2 Giant Toad: Swallow is for a "target it is grappling", and Bite grapples."""
    handle, live = _fight("giant-toad", 1)
    assert _turn(handle, live).attacks == 1
    assert (swallow := _turn(handle, live)).attacks == 0
    assert swallow.damage == {"acid"}


def test_a_multiattack_leaves_out_a_spell_that_would_do_nothing() -> None:
    """SRD 5.2 Dryad: "one Vine Lash or Thorn Burst attack, and it can use Spellcasting to
    cast Charm Monster", for nothing if the target is Charmed."""
    handle, live = _fight("dryad", 1)
    assert [_turn(handle, live).spells for _ in range(2)] == [["charm-monster"], []]


def test_what_the_host_was_told_once_is_no_reason_again() -> None:
    """SRD 5.2 Aboleth, Dominate Mind (2/Day): the hero has the Charmed condition by a text the
    host applies. The second turn uses Consume Memories, which deals damage."""
    handle, live = _fight("aboleth", 1, seed=3)
    assert [_turn(handle, live).saves for _ in range(2)] == [
        ["dominate-mind"],
        ["consume-memories"],
    ]


# ── near and far ────────────────────────────────────────────────────────────


def test_a_creature_strikes_within_its_walk_and_throws_beyond_it() -> None:
    """SRD 5.2 Ogre: Greatclub 13 (2d8 + 4), Javelin 11 (2d6 + 4), range 30/120."""
    near = _first_turn("ogre", 6)
    assert (near.attacks, near.damage) == (1, {"bludgeoning"})
    far = _first_turn("ogre", 10)
    assert (far.attacks, far.damage) == (1, {"piercing"})


@pytest.mark.parametrize("feet", [15, 30, 60])
@pytest.mark.parametrize("slug", ["bandit", "goblin-warrior", "skeleton"])
def test_on_equal_worth_it_stays_where_it_is_and_shoots(slug: str, feet: int) -> None:
    """SRD 5.2 Goblin Warrior: Scimitar and Shortbow both deal 5 (1d6 + 2)."""
    handle, live = _fight(slug, feet // 5, seed=feet)
    for _ in range(3):
        turn = _turn(handle, live)
        assert (turn.steps, turn.attacks, turn.of(DashTaken)) == (0, 1, [])
        assert turn.damage <= {"piercing"}


def test_a_ranged_creature_shoots_from_where_it_stands() -> None:
    archer = foe(monster_template_slug="ogre", zone_id=cell_id(6, 0), behavior_profile="RANGED")
    handle, live = start(
        [pc(**WEAK)], seed=1, encounter=[archer], grid_scene=GridScene(width=40, height=10)
    )
    turn = _turn(handle, live)
    assert (turn.steps, turn.damage) == (0, {"piercing"})


def test_it_chooses_again_where_its_walk_ends() -> None:
    """SRD 5.2 Chimera: 25 feet away, Fire Breath's 15-foot Cone reaches nobody."""
    turn = _first_turn("chimera", 5)
    assert turn.steps > 0
    assert (turn.saves, turn.attacks) == (["fire-breath"], 2)


def test_a_long_reach_strikes_from_where_it_stands() -> None:
    """SRD 5.2 Adult Black Dragon: Rend, reach 10 ft; the Kraken's Tentacle, 30."""
    for slug, column in (("adult-black-dragon", 2), ("kraken", 6)):
        turn = Turn([])
        handle, live = _fight(slug, column)
        for _ in range(3):
            turn = _turn(handle, live)
            assert turn.steps == 0
            if turn.attacks:
                break
        assert turn.attacks


def test_an_action_on_one_creature_stays_within_its_distance() -> None:
    """SRD 5.2 Aboleth: "uses either Consume Memories or Dominate Mind if available",
    Dominate Mind (2/Day) on "one creature the aboleth can see within 30 feet"."""
    handle, live = _fight("aboleth", 14, seed=2)
    far, near = _turn(handle, live), _turn(handle, live)
    assert far.saves == []
    assert "dominate-mind" in near.saves


def test_an_area_used_twice_is_aimed_twice() -> None:
    """SRD 5.2 Planetar: "makes three Radiant Sword attacks or uses Holy Burst
    twice"; 60 feet away with a Speed of 0 only the burst reaches."""
    planetar = foe(monster_template_slug="planetar", zone_id=cell_id(12, 0), base_speed=0)
    handle, live = start(
        [pc(**WEAK)], seed=1, encounter=[planetar], grid_scene=GridScene(width=40, height=10)
    )
    turn = _turn(handle, live)
    assert [e.source_id for e in turn.of(AreaTargeted)] == ["holy-burst"] * 2


def _dragons_turn(*allies: Any, more: int = 0) -> Turn:
    """An Adult Silver Dragon's first turn against a hero, with ``more`` dying ones."""
    heroes = [pc(**WEAK)]
    heroes += [
        pc(f"char:{n}", **WEAK | {"hp_current": 1}, zone_id=cell_id(0, n))
        for n in range(1, more + 1)
    ]
    dragon = foe(monster_template_slug="adult-silver-dragon", zone_id=cell_id(2, 0))
    handle, live = start(heroes, seed=1, encounter=[dragon, *allies])
    for hero in heroes[1:]:
        fall = Adjudication(
            kind="damage", target_id=hero.entity_id, amount=1, damage_type="fire", reason="Fire."
        )
        adjudicate(handle, fall)
    while live.current_actor_id != FOE:
        act(handle, live.current_actor_id, intent_type="pass")
    return _turn(handle, live)


def test_who_is_down_is_no_reason_for_an_area() -> None:
    """The breath that is worth it for four heroes isn't for one standing among three who
    are dying."""
    assert _dragons_turn().saves == ["paralyzing-breath"]
    assert _dragons_turn(more=3).attacks == 2


def test_an_ally_in_an_area_counts_against_it() -> None:
    """Any breath that reaches the hero catches an ogre too: the dragon casts Hold Monster."""
    beside = [
        foe(entity_id=f"mon:{n}", monster_template_slug="ogre", initiative=0, zone_id=cell_id(x, y))
        for n, (x, y) in enumerate(((1, 0), (0, 1), (1, 1)))
    ]
    turn = _dragons_turn(*beside)
    assert (turn.of(AreaTargeted), turn.spells) == ([], ["hold-monster"])


# ── what a turn has besides its Action, and what it must not have ───────────


def test_a_bonus_action_comes_with_the_action() -> None:
    """SRD 5.2 Medusa, Bonus Actions: Petrifying Gaze (Recharge 5-6)."""
    turn = _first_turn("medusa", 1)
    assert turn.attacks == 3
    assert turn.saves == ["petrifying-gaze"]


def test_a_bonus_action_goes_to_another_once_its_target_is_down() -> None:
    """SRD 5.2 Bugbear Stalker, Bonus Actions: Quick Grapple."""
    weak = pc("char:weak", **WEAK | {"hp_current": 1, "hp_max": 1}, zone_id=cell_id(0, 1))
    stalker = foe(monster_template_slug="bugbear-stalker")
    handle, live = start([pc(**WEAK), weak], seed=1, encounter=[stalker])
    for hero in (HERO, "char:weak"):
        act(handle, hero, intent_type="pass")
    turn = _turn(handle, live)
    assert [e.target_id for e in turn.of(AttackRolled)] == ["char:weak", HERO]
    assert {e.target_id for e in turn.of(SaveRolled) if e.source_id == "quick-grapple"} == {HERO}


def test_a_spell_never_ends_the_concentration_on_another() -> None:
    """SRD 5.2 Ancient Green Dragon: Modify Memory (1/Day) and Mind Spike (at will, also in
    place of an attack) both need it. Modify Memory: "If it takes any damage or is
    targeted by another spell, this spell ends", and only then comes Mind Spike."""
    handle, live = _fight("ancient-green-dragon", 1)
    for _ in range(6):
        _turn(handle, live)
    log = [e for e in live.event_log if isinstance(e, (SpellCast, ConcentrationDropped))]
    assert [(e.type, e.spell_id if isinstance(e, SpellCast) else e.effect_name) for e in log] == [
        ("spell_cast", "modify-memory"),
        ("concentration_dropped", "effect:memory_modification"),
        ("spell_cast", "mind-spike"),
    ]


def test_a_reaction_is_no_action() -> None:
    """SRD 5.2 Chain Devil, Reactions: Unnerving Gaze."""
    handle, live = _fight("chain-devil", 1)
    turns = [_turn(handle, live) for _ in range(4)]
    assert all(turn.attacks == 2 for turn in turns)
    assert "unnerving-gaze" not in {save for turn in turns for save in turn.saves}


def test_a_daily_action_is_used_as_often_as_it_says() -> None:
    """SRD 5.2 Sphinx of Valor: Roar (3/Day), a Wisdom save that this hero always makes, so
    that it is as good the fourth time."""
    wise = {"wisdom": 30, "character_level": 20, "save_proficiencies": ["wis"]}
    handle, live = _fight("sphinx-of-valor", 1, seed=4, **wise)
    rolled = [e for _ in range(6) for e in _turn(handle, live).of(SaveRolled)]
    assert [e.source_id for e in rolled] == ["roar"] * 3
    assert all(e.succeeded for e in rolled)


def test_what_the_engine_cant_resolve_is_tried_once_and_another_act_follows() -> None:
    """SRD 5.2 Night Hag: Phantasmal Killer (2/Day), here with damage nobody can
    read, then Magic Missile at will, then its Claws."""
    set_lib_loader_for_tests(_Broken("night-hag", "phantasmal-killer"))
    handle, live = _fight("night-hag", 12)
    first, second, third = (_turn(handle, live) for _ in range(3))
    assert [e.spell_id for e in first.of(CastFailed)] == ["phantasmal-killer"]
    assert first.spells == ["magic-missile"]
    assert second.of(CastFailed) == third.of(CastFailed) == []
    assert (third.attacks, third.damage) == (2, {"slashing"})


# ── Legendary Actions ───────────────────────────────────────────────────────


def test_legendary_actions_take_the_best_and_not_the_first_listed() -> None:
    """SRD 5.2 Adult Red Dragon: Commanding Presence casts Command, Fiery Rays casts
    Scorching Ray, Pounce makes a Rend attack. The first two can't be taken again
    before its next turn, and Command does nothing the engine resolves."""
    heroes = [pc(f"char:{n}", **WEAK, zone_id=cell_id(n, 0)) for n in range(3)]
    dragon = foe(monster_template_slug="adult-red-dragon", zone_id=cell_id(1, 2))
    handle, live = start(heroes, seed=1, encounter=[dragon])
    for hero in heroes:
        act(handle, hero.entity_id, intent_type="pass")
        asyncio.run(advance_monster_turn(handle, legendary=True))
    used = [e.action_slug for e in events(live, LegendaryActionUsed)]
    assert used == ["fiery-rays", "pounce", "pounce"]
    monster_turn(handle)
    act(handle, heroes[0].entity_id, intent_type="pass")
    asyncio.run(advance_monster_turn(handle, legendary=True))
    assert events(live, LegendaryActionUsed)[-1].action_slug == "fiery-rays"


@pytest.mark.parametrize(
    ("slug", "action"),
    [("adult-gold-dragon", "banish"), ("ancient-gold-dragon", "banish"), ("mummy-lord", "glare")],
)
def test_a_legendary_action_is_not_taken_again_before_its_next_turn(slug: str, action: str) -> None:
    """SRD 5.2: "can't take this action again until the start of its next turn".
    Each hero in turn is the target, so it is worth as much the second time."""
    heroes = [pc(f"char:{n}", **WEAK, zone_id=cell_id(n, 0)) for n in range(3)]
    handle, live = start(
        heroes, seed=1, encounter=[foe(monster_template_slug=slug, zone_id=cell_id(1, 2))]
    )
    for hero in heroes:
        act(handle, hero.entity_id, intent_type="pass")
        asyncio.run(advance_monster_turn(handle, legendary=True, target_id=hero.entity_id))
    used = [e.action_slug for e in events(live, LegendaryActionUsed)]
    assert (len(used), used.count(action)) == (3, 1)


def test_an_action_for_under_water_stays_unused() -> None:
    """SRD 5.2 Kraken, Toxic Ink: "while it is underwater", which nothing on the grid is."""
    handle, live = start([pc(**WEAK)], seed=1, encounter=[foe(monster_template_slug="kraken")])
    act(handle, HERO, intent_type="pass")
    asyncio.run(advance_monster_turn(handle, legendary=True))
    assert [e.action_slug for e in events(live, LegendaryActionUsed)] == ["storm-bolt"]


# ── the same dice, the same fight ───────────────────────────────────────────


def _log(fight: Callable[[], tuple[CombatHandle, _LiveCombat]]) -> list[Any]:
    handle, live = fight()
    for _ in range(4):
        _turn(handle, live)
    return live.event_log


@pytest.mark.parametrize("slug", ["lich", "adult-silver-dragon", "ghoul", "medusa"])
def test_the_same_seed_gives_the_same_turns(slug: str) -> None:
    assert _log(lambda: _fight(slug, 6, seed=9)) == _log(lambda: _fight(slug, 6, seed=9))


# ── a hero who falls in the middle of a Multiattack ─────────────────────────


def _swings(slug: str, *heroes: Any, column: int = 1, seed: int = 1) -> list[tuple[str, bool]]:
    """Whom ``slug`` attacks in its first turn, and whether that one was up."""
    handle, live = start(
        list(heroes),
        seed=seed,
        encounter=[foe(monster_template_slug=slug, zone_id=cell_id(column, 0))],
    )
    while live.current_actor_id != FOE:
        act(handle, live.current_actor_id, intent_type="pass")
    left = {each.entity_id: each.hp_current for each in heroes}
    swings = []
    for event in _turn(handle, live).log:
        if isinstance(event, AttackRolled):
            swings.append((event.target_id, left[event.target_id] > 0))
        elif isinstance(event, DamageApplied):
            left[event.target_id] -= event.amount
    return swings


def test_the_rest_of_a_multiattack_goes_to_another_hero() -> None:
    """The Troll's three Rends: the first fells the hero with 1 Hit Point."""
    weak = pc("char:weak", **WEAK | {"hp_current": 1, "hp_max": 40}, zone_id=cell_id(0, 0))
    strong = pc("char:strong", **WEAK, zone_id=cell_id(0, 1))
    assert _swings("troll", weak, strong) == [
        ("char:weak", True),
        ("char:strong", True),
        ("char:strong", True),
    ]


def test_a_multiattack_ends_when_nobody_within_reach_is_up() -> None:
    weak = pc("char:weak", **WEAK | {"hp_current": 1, "hp_max": 40}, zone_id=cell_id(0, 0))
    far = pc("char:far", **WEAK, zone_id=cell_id(9, 9))
    assert _swings("troll", weak) == [("char:weak", True)]
    assert _swings("troll", weak, far) == [("char:weak", True)]
