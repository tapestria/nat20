"""C24 — opportunity attacks through the activity context. SRD 5.2
Opportunity Attacks: "take a Reaction to make one melee attack with a weapon
or an Unarmed Strike against the provoking creature." Which attack a creature
makes, the reach it threatens, and the once-per-turn Sneak Attack it can deal
on another creature's turn. All on a 10x10 grid at seed 1 (first d20: a
natural 5).
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from dnd5e_engine import PlayerIntent
from dnd5e_engine.events import (
    ActorMoved,
    AttackRolled,
    CombatantMoved,
    ConditionRemoved,
    DamageApplied,
)
from dnd5e_engine.orchestrator import (
    _find_combatant,
    _get_live,
    _LiveCombat,
    _opportunity_attackers,
    _update_combatant,
    start_combat,
    submit_player_intent,
)
from dnd5e_engine.spatial import cell_id
from dnd5e_engine.specs import EncounterMemberSpec, GridScene, PartyMemberSpec
from dnd5e_engine.types.conditions import ActiveCondition


def _hero(**fields: Any) -> PartyMemberSpec:
    base: dict[str, Any] = {
        "entity_id": "char:hero",
        "name": "Hero",
        "initiative": 1,
        "hp_current": 30,
        "hp_max": 30,
        "ac": 12,
        "strength": 14,
        "dexterity": 16,
        "zone_id": cell_id(0, 0),
    }
    return PartyMemberSpec(**(base | fields))


def _monster(entity_id: str = "mon:foe", **fields: Any) -> EncounterMemberSpec:
    """A template-less, AC 1 foe on 1,0 that acts first (any roll but a
    natural 1 hits it)."""
    base: dict[str, Any] = {
        "entity_id": entity_id,
        "entity_type": "Monster",
        "name": entity_id.removeprefix("mon:").title(),
        "initiative": 20,
        "hp_current": 100,
        "hp_max": 100,
        "ac": 1,
        "zone_id": cell_id(1, 0),
    }
    return EncounterMemberSpec(**(base | fields))


def _start(
    party: list[PartyMemberSpec], encounter: list[EncounterMemberSpec]
) -> tuple[Any, _LiveCombat]:
    async def _inner():
        result = await start_combat(
            session_id="c24-aoo-context",
            party=party,
            encounter=encounter,
            grid_scene=GridScene(width=10, height=10),
            rng_seed=1,
        )
        return result.handle, _get_live(result.handle)

    return asyncio.run(_inner())


def _act(handle: Any, actor_id: str, **intent: Any) -> None:
    asyncio.run(submit_player_intent(handle, actor_id=actor_id, intent=PlayerIntent(**intent)))


def _hero_strike(**hero: Any) -> DamageApplied:
    """The foe walks off (1,0 -> 3,0); return the damage of the hero's
    opportunity attack."""
    handle, live = _start([_hero(**hero)], [_monster()])
    _act(handle, "mon:foe", intent_type="move", target_zone_id=cell_id(3, 0))
    [aoo] = [e for e in live.event_log if isinstance(e, AttackRolled) and e.is_opportunity_attack]
    assert (aoo.attacker_id, aoo.is_hit) == ("char:hero", True)
    [damage] = [e for e in live.event_log if isinstance(e, DamageApplied)]
    return damage


@pytest.mark.parametrize(
    ("hero", "weapon"),
    [
        ({"equipment": ("shortbow", "longsword")}, "longsword"),
        # Dexterity 16 swings a dagger (1d4 + 3); Strength 8 the staff (1d6 - 1).
        ({"equipment": ("quarterstaff", "dagger"), "strength": 8}, "dagger"),
        ({"equipment": ("dagger", "quarterstaff"), "strength": 18, "dexterity": 8}, "quarterstaff"),
        ({"equipment": ("club", "greatsword"), "strength": 16}, "greatsword"),
        # SRD 5.2 Attunement: its +2 counts for an attuned wielder only.
        ({"equipment": ("longsword", "sun-blade"), "attuned_items": ("sun-blade",)}, "sun-blade"),
        # SRD 5.2: "A Two-Handed weapon requires two hands when you attack with it."
        ({"equipment": ("greatsword", "shield", "longsword")}, "longsword"),
        ({"equipment": ("greatsword", "shield")}, "unarmed-strike"),
        # A Monk rolls the Martial Arts die with a Monk weapon, which a Longsword isn't.
        (
            {"equipment": ("longsword", "dagger"), "class_slug": "monk", "character_level": 17},
            "dagger",
        ),
        # Of two as good, the one listed first.
        ({"equipment": ("shortsword", "scimitar")}, "shortsword"),
    ],
)
def test_a_character_strikes_with_the_best_melee_weapon_it_carries(
    hero: dict[str, Any], weapon: str
) -> None:
    assert _hero_strike(**hero).source_id == weapon


def test_a_hard_to_hit_foe_is_struck_with_the_weapon_that_hits() -> None:
    """A Greatsword deals more than a Mace, but without proficiency it hits AC
    18 on a 15 (+3), where the Mace needs a 9 (+9)."""
    handle, live = _start(
        [
            _hero(
                equipment=("greatsword", "mace"),
                strength=16,
                weapon_proficiencies=("simple_melee",),
                character_level=17,
            )
        ],
        [_monster(ac=18)],
    )
    _act(handle, "mon:foe", intent_type="move", target_zone_id=cell_id(3, 0))
    [aoo] = [e for e in live.event_log if isinstance(e, AttackRolled)]
    assert (aoo.modifier, aoo.weapon_id) == (9, "mace")


def test_a_heavy_weapon_too_heavy_for_its_wielder_is_not_the_best() -> None:
    """SRD 5.2 Heavy: "You have Disadvantage on attack rolls with a Heavy weapon if
    it's a Melee weapon and your Strength score isn't at least 13"."""
    hero = _hero(equipment=("greatsword", "longsword"), strength=12)
    handle, live = _start([hero], [_monster(ac=15)])
    _act(handle, "mon:foe", intent_type="move", target_zone_id=cell_id(3, 0))
    [aoo] = [e for e in live.event_log if isinstance(e, AttackRolled)]
    assert aoo.weapon_id == "longsword"


def test_an_opportunity_attack_names_its_weapon_hit_or_miss() -> None:
    handle, live = _start([_hero(equipment=("dagger",))], [_monster(ac=40)])
    _act(handle, "mon:foe", intent_type="move", target_zone_id=cell_id(3, 0))
    [aoo] = [e for e in live.event_log if isinstance(e, AttackRolled)]
    assert (aoo.is_hit, aoo.weapon_id) == (False, "dagger")


def test_the_opportunity_attack_weapon_wins_over_equipment() -> None:
    damage = _hero_strike(equipment=("longsword",), opportunity_attack_weapon_id="dagger")
    assert (damage.source_id, damage.damage_type) == ("dagger", "piercing")


def test_a_character_with_no_melee_weapon_makes_an_unarmed_strike() -> None:
    damage = _hero_strike(equipment=("shortbow",))
    assert (damage.source_id, damage.damage_type) == ("unarmed-strike", "bludgeoning")


def test_an_unattuned_sun_blade_strikes_without_its_bonus() -> None:
    """SRD 5.2 Attunement: "Without becoming attuned to an item that requires
    Attunement, you gain only its nonmagical benefits". The Sun Blade's +2 to
    damage counts for an attuned wielder only."""
    unattuned = _hero_strike(equipment=("sun-blade",))
    attuned = _hero_strike(equipment=("sun-blade",), attuned_items=("sun-blade",))
    assert attuned.amount == unattuned.amount + 2


@pytest.mark.parametrize("slug", ["longbow", "chain-mail", "no-such-weapon"])
def test_an_opportunity_attack_weapon_must_be_a_melee_weapon(slug: str) -> None:
    with pytest.raises(ValueError, match="char:hero opportunity_attack_weapon_id"):
        _start([_hero(opportunity_attack_weapon_id=slug)], [_monster()])


def test_a_reach_weapon_threatens_ten_feet() -> None:
    _handle, live = _start([_hero(equipment=("glaive",))], [_monster(zone_id=cell_id(2, 0))])
    # 10 ft -> 15 ft leaves a glaive's reach; 5 ft -> 10 ft stays inside it.
    assert _opportunity_attackers(
        live, mover_id="mon:foe", from_cell=cell_id(2, 0), to_cell=cell_id(3, 0)
    ) == ["char:hero"]
    assert (
        _opportunity_attackers(
            live, mover_id="mon:foe", from_cell=cell_id(1, 0), to_cell=cell_id(2, 0)
        )
        == []
    )


@pytest.mark.parametrize(
    ("slug", "reaches_ten_feet"),
    [
        # Centaur Trooper's Pike: a melee attack, "reach 10 ft."
        ("centaur-trooper", True),
        # Guard's Spear: "reach 5 ft. or range 20/60 ft." — the 20 ft is a throw.
        ("guard", False),
    ],
)
def test_a_stat_block_attack_reaches_its_melee_range_only(
    slug: str, reaches_ten_feet: bool
) -> None:
    _handle, live = _start(
        [_hero(zone_id=cell_id(2, 0))],
        [_monster(monster_template_slug=slug, zone_id=cell_id(0, 0))],
    )
    attackers = _opportunity_attackers(
        live, mover_id="char:hero", from_cell=cell_id(2, 0), to_cell=cell_id(3, 0)
    )
    assert attackers == (["mon:foe"] if reaches_ten_feet else [])


def test_a_creature_with_no_melee_attack_makes_no_opportunity_attack() -> None:
    # The Shrieker Fungus's stat block has no attack at all.
    handle, live = _start(
        [_hero(initiative=20)], [_monster(monster_template_slug="shrieker-fungus", initiative=1)]
    )
    _act(handle, "char:hero", intent_type="move", target_zone_id=cell_id(0, 2))
    assert [e for e in live.event_log if isinstance(e, AttackRolled)] == []
    shrieker = next(c for c in live.initiative if c.entity_id == "mon:foe")
    assert shrieker.reaction_available is True


def test_sneak_attack_is_once_per_turn_of_any_creature() -> None:
    # SRD 5.2 Sneak Attack: "Once per turn". The rogue spent it on its own
    # turn; the next creature's turn starts a new turn, so its opportunity
    # attack on the foe's turn — an ally beside the foe — can deal it again.
    handle, live = _start(
        [
            _hero(
                entity_id="char:rogue",
                name="Rogue",
                initiative=20,
                class_slug="rogue",
                equipment=("rapier",),
            ),
            _hero(entity_id="char:ally", name="Ally", initiative=15, zone_id=cell_id(1, 1)),
        ],
        [_monster(initiative=1)],
    )
    _update_combatant(live, "char:rogue", sneak_attack_spent_this_turn=True)
    _act(handle, "char:rogue", intent_type="pass")

    def rogue():
        return next(c for c in live.initiative if c.entity_id == "char:rogue")

    assert rogue().sneak_attack_spent_this_turn is False  # reset at the ally's turn start
    _act(handle, "char:ally", intent_type="pass")
    _act(handle, "mon:foe", intent_type="move", target_zone_id=cell_id(3, 0))
    assert rogue().sneak_attack_spent_this_turn is True  # the opportunity attack dealt it


def test_a_pushing_opportunity_attack_ends_the_walk_where_the_mover_lands() -> None:
    # SRD 5.2 Opportunity Attacks: "The attack occurs right before the
    # creature leaves your reach." A Push mastery hit carries the mover off
    # by forced movement before the walk loop would otherwise step it, so
    # the walk must end where the push landed it, not where the step aimed.
    handle, live = _start([_hero(equipment=("warhammer",))], [_monster()])
    _act(handle, "mon:foe", intent_type="move", target_zone_id=cell_id(5, 0))
    [aoo] = [e for e in live.event_log if isinstance(e, AttackRolled) and e.is_opportunity_attack]
    assert aoo.is_hit
    [moved] = [
        e for e in live.event_log if isinstance(e, CombatantMoved) and e.actor_id == "mon:foe"
    ]
    assert (moved.from_zone, moved.to_zone, moved.forced) == (cell_id(1, 0), cell_id(3, 0), True)
    assert [
        e for e in live.event_log if isinstance(e, ActorMoved) and e.actor_id == "mon:foe"
    ] == []
    assert live.actor_zone["mon:foe"] == cell_id(3, 0)
    foe = _find_combatant(live, "mon:foe")
    assert foe is not None
    assert foe.movement_remaining == 30


def test_vex_from_an_opportunity_attack_lasts_until_the_end_of_the_attackers_next_turn() -> None:
    # SRD 5.2 Vex: Advantage "before the end of your next turn" — on an
    # off-turn opportunity attack that span is only the attacker's own next
    # turn-end, not two of them.
    handle, live = _start([_hero(equipment=("rapier",))], [_monster()])
    _act(handle, "mon:foe", intent_type="move", target_zone_id=cell_id(3, 0))
    assert live.vex_grants == {"char:hero": {"mon:foe": 1}}
    _act(handle, "mon:foe", intent_type="pass")
    _act(handle, "char:hero", intent_type="pass")
    assert "char:hero" not in live.vex_grants


def test_an_unarmed_strike_at_ten_feet_rolls_no_long_range_disadvantage() -> None:
    # An Unarmed Strike opportunity attack may reach reach_ft (10 ft
    # here); the trigger already proved the target inside that reach, so it
    # is never a ranged-attack "beyond normal range" roll.
    handle, live = _start([_hero(reach_ft=10)], [_monster(zone_id=cell_id(2, 0))])
    _act(handle, "mon:foe", intent_type="move", target_zone_id=cell_id(3, 0))
    [aoo] = [e for e in live.event_log if isinstance(e, AttackRolled) and e.is_opportunity_attack]
    assert aoo.advantage == "normal"
    assert "range:long" not in aoo.sources


def test_a_template_monsters_opportunity_attack_reports_no_source_id() -> None:
    # The on-turn convention for a stat-block attack's damage: source_id is
    # the attack's own typed slug, never surfaced here, so DamageApplied
    # reports None (mirrors the on-turn monster-attack path).
    handle, live = _start(
        [_hero(initiative=20)],
        [_monster(monster_template_slug="goblin-warrior", initiative=1, attack_bonus=20)],
    )
    _act(handle, "char:hero", intent_type="move", target_zone_id=cell_id(0, 3))
    [damage] = [e for e in live.event_log if isinstance(e, DamageApplied)]
    assert damage.source_id is None
    assert damage.damage_type == "slashing"


def test_a_foe_whose_template_does_not_resolve_makes_no_opportunity_attack() -> None:
    # Matches the on-turn behaviour: an unresolvable monster_template_slug
    # makes the foe unable to act at all, not a legacy-swing fallback.
    handle, live = _start(
        [_hero(initiative=20)],
        [_monster(monster_template_slug="no-such-monster", initiative=1, attack_bonus=20)],
    )
    _act(handle, "char:hero", intent_type="move", target_zone_id=cell_id(0, 3))
    assert [e for e in live.event_log if isinstance(e, AttackRolled)] == []
    foe = next(c for c in live.initiative if c.entity_id == "mon:foe")
    assert foe.reaction_available is True


def test_a_hidden_reactor_stops_being_hidden_when_it_strikes() -> None:
    # SRD 5.2 Hide: the Invisible condition "ends on you immediately after
    # ... you make an attack roll" — including one made as a reaction.
    handle, live = _start([_hero(initiative=20)], [_monster(attack_bonus=0, initiative=1)])
    foe = next(c for c in live.initiative if c.entity_id == "mon:foe")
    foe.conditions.append(
        ActiveCondition(condition="invisible", source_entity_id="implied:hide", scope="combat")
    )
    live.hidden_entities.add("mon:foe")
    live.active_conditions.setdefault("mon:foe", set()).add("invisible")
    _act(handle, "char:hero", intent_type="move", target_zone_id=cell_id(0, 3))
    [aoo] = [e for e in live.event_log if isinstance(e, AttackRolled) and e.is_opportunity_attack]
    assert aoo.advantage == "advantage"
    aoo_index = live.event_log.index(aoo)
    removed = next(
        e
        for e in live.event_log[aoo_index:]
        if isinstance(e, ConditionRemoved) and e.target_id == "mon:foe"
    )
    assert removed.condition == "invisible"
    assert "mon:foe" not in live.hidden_entities


def test_a_slowing_opportunity_attack_cuts_the_walk_short() -> None:
    # SRD 5.2 Weapon Mastery — Slow: a mid-walk proc clamps the budget, so
    # the walk can't finish the move it already committed to.
    handle, live = _start([_hero(strength=16, equipment=("club",))], [_monster()])
    _act(handle, "mon:foe", intent_type="move", target_zone_id=cell_id(6, 0))
    assert live.actor_zone["mon:foe"] == cell_id(5, 0)
    foe = _find_combatant(live, "mon:foe")
    assert foe is not None
    assert foe.movement_remaining == 0
    moves = [
        (e.from_zone, e.to_zone, e.distance_ft)
        for e in live.event_log
        if isinstance(e, ActorMoved) and e.actor_id == "mon:foe"
    ]
    assert moves == [(cell_id(1, 0), cell_id(5, 0), 20)]
