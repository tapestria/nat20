"""A monster beside an enemy it can harm doesn't pass its turn.

The built-in AI goes for the enemy with the fewest Hit Points. These fights put that
enemy out of its reach: behind somebody in the only door, too far for a creature that
can't move, away from the legendary action's reach. Whom a monster attacks is this
engine's choice, not SRD text. What binds it is: SRD 5.2 Grappled and Restrained ("Your
Speed is 0 and can't increase"), Ending a Grapple ("A Grappled creature can use its
action to make a Strength (Athletics) or Dexterity (Acrobatics) check against the
grapple's escape DC") and Moving Around Other Creatures ("you can pass through the
space of an ally, a creature that has the Incapacitated condition [...]. Another
creature's space is Difficult Terrain for you unless that creature is Tiny or your
ally.").
"""

from __future__ import annotations

import asyncio
import random
from typing import Any

import pytest

from dnd5e_engine import ActiveEffect, CombatHandle
from dnd5e_engine.events import (
    ActorMoved,
    AreaTargeted,
    AttackRolled,
    CheckRolled,
    ConditionRemoved,
    DashTaken,
    IntentSubmitted,
    LegendaryActionUsed,
    MoveFailed,
    SaveRolled,
)
from dnd5e_engine.orchestrator import (
    IntentRejectedError,
    _LiveCombat,
    adjudicate,
    advance_monster_turn,
)
from dnd5e_engine.specs import Adjudication, EncounterMemberSpec, GridScene, PartyMemberSpec
from dnd5e_engine.testing import rng_factory
from tests.c21_support import act, combatant, events, foe, monster_turn, pc, start

FOE, WEAK, STRONG = "mon:foe", "char:weak", "char:strong"
#: Two rooms with one door between them, at 5,2.
ROOMS = GridScene(width=11, height=5, blocked_cells=[f"5,{row}" for row in range(5) if row != 2])
OPEN = GridScene(width=20, height=5)

SWING: dict[str, Any] = {"attack_bonus": 4, "damage_dice": "1d6", "damage_type": "piercing"}


def _shows(face: int) -> type[random.Random]:
    """Every d20 shows ``face``."""

    class _Rigged(random.Random):
        def randint(self, a: int, b: int) -> int:
            return face if (a, b) == (1, 20) else super().randint(a, b)

    return _Rigged


def _heroes(weak_at: str, strong_at: str, **strong: Any) -> list[PartyMemberSpec]:
    return [
        pc(WEAK, zone_id=weak_at, hp_current=39),
        pc(STRONG, initiative=19, zone_id=strong_at, **strong),
    ]


def _monster(slug: str, at: str, **fields: Any) -> EncounterMemberSpec:
    return foe(monster_template_slug=slug, zone_id=at, **fields)


def _fight(
    heroes: list[PartyMemberSpec],
    monster: EncounterMemberSpec,
    scene: GridScene,
    *effects: ActiveEffect,
    d20: int = 10,
    target: str | None = None,
) -> tuple[CombatHandle, _LiveCombat]:
    """The heroes pass and the monster takes its turn."""
    with rng_factory(_shows(d20)):
        handle, live = start(
            heroes, seed=1, encounter=[monster], grid_scene=scene, active_effects=list(effects)
        )
    for hero in heroes:
        act(handle, hero.entity_id, intent_type="pass")
    asyncio.run(advance_monster_turn(handle, target_id=target))
    return handle, live


def _attacked(live: _LiveCombat) -> set[str]:
    return {e.target_id for e in events(live, AttackRolled) if e.attacker_id == FOE}


def _intent(live: _LiveCombat) -> str:
    [intent] = [e.intent_type for e in events(live, IntentSubmitted) if e.actor_id == FOE]
    return intent


def _hold(condition: str) -> ActiveEffect:
    return ActiveEffect(
        id=f"effect:{condition}",
        name=condition.title(),
        origin="cast:web:char:strong",
        target_id=FOE,
        statuses=(condition,),
    )


# -- the way is taken ---------------------------------------------------------


@pytest.mark.parametrize("monster", [{"monster_template_slug": "wolf"}, SWING])
@pytest.mark.parametrize("at", ["4,2", "0,2"])
def test_who_holds_the_only_door_is_fought_there(monster: dict[str, Any], at: str) -> None:
    _, live = _fight(_heroes("9,2", "5,2"), foe(zone_id=at, **monster), ROOMS)
    assert _attacked(live) == {STRONG}


def test_a_foe_sent_against_who_is_behind_the_door_comes_up_to_it_and_waits() -> None:
    _, live = _fight(_heroes("9,2", "5,2"), _monster("wolf", "1,2"), ROOMS, target=WEAK)
    assert not _attacked(live)
    assert live.actor_zone[FOE] == "4,2"


def test_an_archer_goes_where_it_sees_past_who_holds_the_door() -> None:
    """The way there takes the archer more than one turn."""
    long_rooms = GridScene(
        width=9, height=24, blocked_cells=[f"5,{row}" for row in range(24) if row != 2]
    )
    handle, live = _fight(_heroes("8,2", "5,2"), _monster("scout", "0,23"), long_rooms, target=WEAK)
    assert live.actor_zone[FOE] != "0,23"
    for _ in range(3):
        act(handle, WEAK, intent_type="pass")
        act(handle, STRONG, intent_type="pass")
        asyncio.run(advance_monster_turn(handle, target_id=WEAK))
    assert _attacked(live) == {WEAK}


def test_a_foe_harms_who_is_near_and_does_not_run_after_a_weaker_one_far_away() -> None:
    _, live = _fight(_heroes("19,2", "1,2"), _monster("wolf", "2,2"), OPEN)
    assert _attacked(live) == {STRONG}
    assert not events(live, DashTaken)


def test_of_two_it_can_get_to_this_turn_a_foe_goes_for_the_weaker() -> None:
    _, live = _fight(_heroes("7,2", "1,2"), _monster("wolf", "2,2", base_speed=40), OPEN)
    assert _attacked(live) == {WEAK}


# -- a body in the way --------------------------------------------------------


def test_a_foe_goes_over_a_body_in_the_only_door() -> None:
    heroes = [pc(WEAK, zone_id="8,2"), pc(STRONG, initiative=19, zone_id="5,2")]
    wolf = _monster("wolf", "3,2", base_speed=40)
    handle, live = start(heroes, seed=1, encounter=[wolf], grid_scene=ROOMS)
    blow = Adjudication(
        target_id=STRONG,
        kind="damage",
        reason="A beam falls.",
        amount=40,
        damage_type="bludgeoning",
    )
    adjudicate(handle, blow)
    act(handle, WEAK, intent_type="pass")
    act(handle, STRONG, intent_type="pass")
    monster_turn(handle)
    walk = [(e.to_zone, e.distance_ft) for e in events(live, ActorMoved)]
    assert walk[:2] == [("4,2", 5), ("5,2", 10)]
    assert live.actor_zone[FOE] != "5,2"
    assert _attacked(live) == {WEAK}


def _before_a_body(speed: int, scene: GridScene) -> _LiveCombat:
    """STRONG lies in the door at 5,2, the wolf stands before it and WEAK is far behind."""
    heroes = [pc(WEAK, zone_id="10,2"), pc(STRONG, initiative=19, zone_id="5,2")]
    wolf = _monster("wolf", "4,2", base_speed=speed)
    handle, live = start(heroes, seed=1, encounter=[wolf], grid_scene=scene)
    blow = Adjudication(
        target_id=STRONG,
        kind="damage",
        reason="A beam falls.",
        amount=40,
        damage_type="bludgeoning",
    )
    adjudicate(handle, blow)
    act(handle, WEAK, intent_type="pass")
    act(handle, STRONG, intent_type="pass")
    monster_turn(handle)
    return live


def test_a_foe_too_slow_to_step_over_a_body_dashes_over_it() -> None:
    """Over the body and off it costs 15 feet, and it may not stop on the way."""
    live = _before_a_body(10, ROOMS)
    assert events(live, DashTaken)
    assert live.topology.distance_ft(live.actor_zone[FOE], "10,2") == 15


def test_a_foe_that_cannot_dash_over_a_body_goes_round_it() -> None:
    two_doors = GridScene(
        width=11, height=9, blocked_cells=[f"5,{row}" for row in range(9) if row not in (2, 6)]
    )
    live = _before_a_body(5, two_doors)
    assert not events(live, DashTaken)
    assert live.topology.distance_ft(live.actor_zone[FOE], "5,6") == 15


def test_a_hero_goes_over_a_sleeping_foe_as_over_difficult_terrain() -> None:
    sleeper = foe(zone_id="5,2")
    asleep = ActiveEffect(
        id="effect:sleep",
        name="Sleep",
        origin="cast:sleep:char:hero",
        target_id=FOE,
        statuses=("unconscious",),
    )
    handle, live = start(
        [pc(zone_id="4,2")], seed=1, encounter=[sleeper], grid_scene=ROOMS, active_effects=[asleep]
    )
    act(handle, "char:hero", intent_type="move", target_zone_id="5,2")
    assert [e.reason for e in events(live, MoveFailed)] == ["occupied"]
    act(handle, "char:hero", intent_type="move", target_zone_id="6,2")
    assert live.actor_zone["char:hero"] == "6,2"
    assert combatant(live).movement_remaining == 15


# -- held in place ------------------------------------------------------------


@pytest.mark.parametrize("condition", ["grappled", "restrained"])
def test_a_foe_that_cannot_move_attacks_whom_it_reaches(condition: str) -> None:
    _, live = _fight(_heroes("5,2", "1,2"), _monster("wolf", "2,2"), OPEN, _hold(condition))
    assert _attacked(live) == {STRONG}


def test_a_foe_that_cannot_move_throws_at_who_is_out_of_its_reach() -> None:
    _, live = _fight(_heroes("5,2", "19,2"), _monster("ogre", "2,2"), OPEN, _hold("restrained"))
    assert _attacked(live) == {WEAK}


def _grappled(
    *, d20: int, target: str | None = None, **monster: Any
) -> tuple[CombatHandle, _LiveCombat]:
    """STRONG grapples the foe, which then takes its turn, its d20s showing ``d20``."""
    heroes = [pc(STRONG, zone_id="1,2", strength=30), pc(WEAK, initiative=19, zone_id="8,2")]
    with rng_factory(_shows(10)):
        handle, live = start(
            heroes,
            seed=1,
            encounter=[_monster("wolf", "2,2", base_speed=40, **monster)],
            grid_scene=OPEN,
        )
    act(handle, STRONG, intent_type="grapple", target_id=FOE)
    act(handle, WEAK, intent_type="pass")
    assert "grappled" in {c.condition for c in combatant(live, FOE).conditions}
    live.rng = _shows(d20)()
    asyncio.run(advance_monster_turn(handle, target_id=target))
    return handle, live


def test_a_grappled_foe_kept_from_its_target_escapes_and_goes_there() -> None:
    _, live = _grappled(d20=20, target=WEAK)
    assert [(e.actor_id, e.succeeded) for e in events(live, CheckRolled)] == [(FOE, True)]
    assert _intent(live) == "escape_grapple"
    assert events(live, ConditionRemoved)
    assert live.topology.distance_ft(live.actor_zone[FOE], "8,2") == 5
    assert not _attacked(live)


def test_a_grappled_foe_that_fails_to_escape_stays() -> None:
    _, live = _grappled(d20=1, target=WEAK)
    assert [(e.actor_id, e.succeeded) for e in events(live, CheckRolled)] == [(FOE, False)]
    assert live.actor_zone[FOE] == "2,2"
    assert not _attacked(live)


def test_a_grappled_foe_with_no_target_named_bites_who_holds_it() -> None:
    _, live = _grappled(d20=10)
    assert _attacked(live) == {STRONG}
    assert not events(live, CheckRolled)


def test_what_hinders_the_escape_is_named() -> None:
    poisoned = _hold("poisoned")
    heroes = [pc(STRONG, zone_id="1,2", strength=30), pc(WEAK, initiative=19, zone_id="8,2")]
    with rng_factory(_shows(10)):
        handle, live = start(
            heroes,
            seed=1,
            encounter=[_monster("wolf", "2,2")],
            grid_scene=OPEN,
            active_effects=[poisoned],
        )
    act(handle, STRONG, intent_type="grapple", target_id=FOE)
    act(handle, WEAK, intent_type="pass")
    asyncio.run(advance_monster_turn(handle, target_id=WEAK))
    [check] = events(live, CheckRolled)
    assert (check.actor_id, check.advantage, check.causes) == (FOE, "disadvantage", ["Poisoned"])


# -- slowed for a round --------------------------------------------------------


@pytest.mark.parametrize(
    ("does", "attacked"),
    [
        ({"intent_type": "pass"}, [WEAK]),
        (
            {"intent_type": "cast_spell", "spell_id": "ray-of-frost", "target_id": FOE},
            [STRONG, WEAK],
        ),
    ],
)
def test_a_foe_slowed_until_the_casters_next_turn_fights_who_is_near(
    does: dict[str, Any], attacked: list[str]
) -> None:
    """Ray of Frost takes 10 feet of its Speed "until the start of your next turn", which the
    walk to the weakest needs. One round later it has them again."""
    caster = pc(
        WEAK,
        zone_id="7,2",
        hp_current=39,
        class_slug="wizard",
        character_level=5,
        intelligence=20,
        spells_known=["ray-of-frost"],
    )
    strong = pc(STRONG, initiative=19, zone_id="2,4", hp_current=90, hp_max=90)
    with rng_factory(_shows(15)):
        handle, live = start(
            [caster, strong], seed=1, encounter=[foe(zone_id="1,2", **SWING)], grid_scene=OPEN
        )
    act(handle, WEAK, **does)
    for more in range(len(attacked)):
        if more:
            act(handle, WEAK, intent_type="pass")
        act(handle, STRONG, intent_type="pass")
        monster_turn(handle)
    assert [e.target_id for e in events(live, AttackRolled) if e.attacker_id == FOE] == attacked


# -- running away -------------------------------------------------------------


@pytest.mark.parametrize(("d20", "away"), [(20, True), (1, False)])
def test_a_grappled_foe_that_wants_to_run_tries_to_escape_first(d20: int, away: bool) -> None:
    _, live = _grappled(d20=d20, hp_current=20)
    assert [e.succeeded for e in events(live, CheckRolled)] == [away]
    assert (live.actor_zone[FOE] != "2,2") == away
    assert combatant(live, FOE).has_fled


def test_a_foe_that_wants_to_run_and_cannot_fights() -> None:
    corner = GridScene(width=4, height=1)
    _, live = _fight([pc(zone_id="1,0")], _monster("wolf", "0,0", hp_current=20), corner)
    assert _attacked(live) == {"char:hero"}
    assert not combatant(live, FOE).has_fled


# -- areas that catch only others ---------------------------------------------


def test_a_foe_does_not_leave_who_its_area_caught_for_a_weaker_one_far_away() -> None:
    """The doppelganger's Unsettling Visage reaches the hero beside it alone, so that is
    the one it fights, with the rest of its Multiattack too."""
    _, live = _fight(_heroes("19,2", "1,2"), _monster("doppelganger", "2,2"), OPEN)
    assert [e.affected_ids for e in events(live, AreaTargeted)] == [[STRONG]]
    assert _attacked(live) == {STRONG}
    assert not events(live, ActorMoved)


def test_a_foe_that_likes_to_stay_back_walks_when_its_area_from_there_is_no_use() -> None:
    """From there its breath catches as many friends as heroes."""
    lane = GridScene(width=8, height=2)
    dragon = _monster("white-dragon-wyrmling", "1,0", behavior_profile="RANGED")
    friend = foe(entity_id="mon:friend", zone_id="2,0", initiative=0)
    with rng_factory(_shows(10)):
        handle, live = start(
            [pc(zone_id="3,0")], seed=1, encounter=[dragon, friend], grid_scene=lane
        )
    act(handle, "char:hero", intent_type="pass")
    monster_turn(handle)
    assert events(live, ActorMoved)
    assert [e.affected_ids for e in events(live, AreaTargeted)] == [["char:hero"]]


def test_a_foe_sent_against_one_out_of_reach_still_uses_its_area_on_others() -> None:
    heroes, monster = _heroes("19,2", "1,2"), _monster("red-dragon-wyrmling", "2,2")
    _, live = _fight(heroes, monster, OPEN, target=WEAK)
    assert [e.affected_ids for e in events(live, AreaTargeted)] == [[STRONG]]
    assert not _attacked(live)


# -- legendary actions and Bonus Actions --------------------------------------


def _legendary_action(
    slug: str, *, weak_at: str = "19,2", target: str | None = None
) -> _LiveCombat:
    """The foe's legendary action after the first hero's turn."""
    handle, live = start(
        _heroes(weak_at, "1,2"), seed=1, encounter=[_monster(slug, "2,2")], grid_scene=OPEN
    )
    act(handle, WEAK, intent_type="pass")
    asyncio.run(advance_monster_turn(handle, legendary=True, target_id=target))
    assert events(live, LegendaryActionUsed)
    return live


def _harmed(live: _LiveCombat) -> set[str]:
    return _attacked(live) | {e.target_id for e in events(live, SaveRolled)}


@pytest.mark.parametrize("slug", ["tarrasque", "unicorn", "vampire"])
def test_a_legendary_action_goes_to_who_is_in_its_reach(slug: str) -> None:
    assert _harmed(_legendary_action(slug)) == {STRONG}
    assert _harmed(_legendary_action(slug, weak_at="1,1")) == {WEAK}


def test_a_legendary_action_is_the_best_against_whom_it_harms() -> None:
    """The dragon's Fear reaches only the hero beside it, and Pounce is worth more there."""
    assert _attacked(_legendary_action("adult-white-dragon")) == {STRONG}


def test_a_legendary_action_waits_for_the_one_it_was_sent_against() -> None:
    with pytest.raises(IntentRejectedError, match="no_legendary_action"):
        _legendary_action("vampire", target=WEAK)


def _elephant_between(target: str | None = None) -> _LiveCombat:
    """It gores the weaker hero; the one it could trample lies on the ground."""
    prone = ActiveEffect(
        id="effect:prone",
        name="Prone",
        origin="cast:grease:char:hero",
        target_id=STRONG,
        statuses=("prone",),
    )
    _, live = _fight(_heroes("4,2", "2,1"), _monster("elephant", "3,2"), OPEN, prone, target=target)
    assert _attacked(live) == {WEAK}
    return live


def test_a_bonus_action_goes_to_who_is_in_its_reach() -> None:
    assert [e.target_id for e in events(_elephant_between(), SaveRolled)] == [STRONG]


def test_a_bonus_action_leaves_all_but_the_one_named_alone() -> None:
    assert not events(_elephant_between(target=WEAK), SaveRolled)


# -- who can throw past the one who holds it ----------------------------------


#: The same two rooms, longer, with a second door at 5,10.
TWO_DOORS = GridScene(
    width=11, height=11, blocked_cells=[f"5,{row}" for row in range(11) if row not in (2, 10)]
)


def test_an_ogre_that_throws_past_a_hero_beside_it_stays_and_has_disadvantage() -> None:
    """It used to walk on toward the weaker hero with the movement it had left, and gave
    the one beside it an attack for nothing. SRD 5.2 Ranged Attacks in Close Combat: "When
    you make a ranged attack roll with a weapon, a spell, or some other means, you have
    Disadvantage on the roll if you are within 5 feet of an enemy who can see you"."""
    _, live = _fight(_heroes("9,2", "5,2"), _monster("ogre", "4,2"), TWO_DOORS)
    [thrown] = [e for e in events(live, AttackRolled) if e.attacker_id == FOE]
    assert thrown.target_id == WEAK
    assert thrown.sources == ["ranged_in_melee"]
    assert live.actor_zone[FOE] == "4,2"


def test_an_ogre_with_nobody_beside_it_throws_and_comes_closer() -> None:
    _, live = _fight(_heroes("9,2", "10,10"), _monster("ogre", "3,2"), TWO_DOORS)
    [thrown] = [e for e in events(live, AttackRolled) if e.attacker_id == FOE]
    assert thrown.sources == []
    assert live.actor_zone[FOE] != "3,2"


def test_an_ogre_beside_its_target_strikes_with_its_javelin_at_no_disadvantage() -> None:
    _, live = _fight(_heroes("2,2", "9,2"), _monster("ogre", "3,2"), OPEN)
    assert [e.sources for e in events(live, AttackRolled) if e.attacker_id == FOE] == [[]]
