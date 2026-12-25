"""What one cast does, chosen by its caster, and what the effects it leaves
change in the numbers: Armor Class, saving throws and Speed.
"""

from __future__ import annotations

from typing import Any

import pytest
from dnd5e_srd_data.loader import BundledAssetLoader

from dnd5e_engine import ActiveEffect, cast_options, later_activities, unread_changes
from dnd5e_engine.events import (
    AttackRolled,
    CastFailed,
    DamageApplied,
    EffectApplied,
    SaveRolled,
    SpellCast,
    TurnEnded,
)
from dnd5e_engine.orchestrator import _effective_speed, _LiveCombat
from dnd5e_engine.spatial import cell_id
from tests.c21_support import act, combatant, events, foe, monster_turn, pc, start

HERO, FOE = "char:hero", "mon:foe"
_SRD = BundledAssetLoader()


def _caster(spell: str, **fields: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "class_slug": "wizard",
        "character_level": 17,
        "intelligence": 18,
        "spells_known": [spell],
        "spell_slots": {level: 3 for level in range(1, 10)},
    }
    return base | fields


def _cast(
    spell: str,
    target: str = FOE,
    *,
    seed: int = 1,
    hero: Any = None,
    foes: Any = None,
    **intent: Any,
) -> tuple[Any, _LiveCombat]:
    handle, live = start([pc(**_caster(spell, **(hero or {})))], seed=seed, encounter=foes)
    act(handle, HERO, intent_type="cast_spell", spell_id=spell, target_id=target, **intent)
    return handle, live


def _smite(
    spell: str,
    *,
    weapon: str = "longsword",
    crit: bool = False,
    foes: Any = None,
    hero: Any = None,
    **cast: Any,
) -> tuple[Any, _LiveCombat]:
    """A cast right after a hit with ``weapon``, a Critical Hit or not."""
    for seed in range(1, 200):
        fields = _caster(spell, weapon_proficiencies=["simple", "martial"], strength=18)
        handle, live = start([pc(**fields | (hero or {}))], seed=seed, encounter=foes)
        act(handle, HERO, intent_type="attack", weapon_id=weapon, target_id=FOE)
        [swing] = events(live, AttackRolled)
        if swing.is_hit and swing.is_crit == crit:
            act(handle, HERO, intent_type="cast_spell", spell_id=spell, target_id=FOE, **cast)
            return handle, live
    raise AssertionError("no such hit")


def _option(spell: str, name: str) -> str:
    doc = _SRD.get_spell(spell)
    assert doc is not None
    return next(o.id for o in cast_options(doc) if o.name == name)


def _landed(live: _LiveCombat) -> list[str]:
    return [e.effect.name for e in events(live, EffectApplied)]


# ── one of several ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("spell", "name"),
    [
        ("hex", "Hexed Wisdom"),
        ("protection-from-energy", "Fire Protection"),
        ("guidance", "Stealth Guidance"),
    ],
)
def test_a_cast_lands_the_one_effect_chosen(spell: str, name: str) -> None:
    """SRD 5.2 Hex: "Choose one ability when you cast the spell." """
    _, live = _cast(spell, HERO, activity_id=_option(spell, name))
    assert _landed(live) == [name]


def test_alter_self_takes_one_shape_and_attacks_nobody() -> None:
    _, live = _cast("alter-self", HERO, activity_id=_option("alter-self", "Aquatic Adaptation"))
    assert _landed(live) == ["Aquatic Adaptation"]
    assert events(live, AttackRolled) == []


def test_a_cast_that_names_no_choice_takes_the_first() -> None:
    _, live = _cast("hex")
    assert _landed(live) == ["Hexed Strength"]


def test_a_choice_the_spell_does_not_offer_is_refused_and_costs_nothing() -> None:
    _, live = _cast("hex", activity_id="nonsense")
    assert [e.reason for e in events(live, CastFailed)] == ["unknown_content"]
    assert live.spell_slots_by_entity[HERO][1] == 3
    assert events(live, SpellCast) == []


@pytest.mark.parametrize(("kind", "dice"), [("undead", 3), ("fiend", 3), ("beast", 2), (None, 2)])
def test_divine_smite_adds_a_die_against_a_fiend_or_an_undead(kind: str | None, dice: int) -> None:
    """SRD 5.2 Divine Smite: "The target takes an extra 2d8 Radiant damage from
    the attack. The damage increases by 1d8 if the target is a Fiend or an
    Undead." """
    _, live = _smite("divine-smite", foes=[foe(creature_type=kind)])
    [_, hit] = events(live, DamageApplied)
    assert hit.roll is not None
    assert sum(len(group.faces) for group in hit.roll.dice) == dice


@pytest.mark.parametrize(
    ("spell", "dice"), [("divine-smite", 2), ("searing-smite", 1), ("shining-smite", 2)]
)
def test_a_smite_on_a_critical_hit_rolls_its_dice_twice(spell: str, dice: int) -> None:
    """SRD 5.2 Critical Hits: "If the attack involves other damage dice, ... you also
    roll those dice twice"; the smites deal "an extra ... damage from the attack"."""
    for crit in (False, True):
        _, live = _smite(spell, crit=crit)
        roll = events(live, DamageApplied)[-1].roll
        assert roll is not None
        assert sum(len(group.faces) for group in roll.dice) == dice * (2 if crit else 1)


# Whose turn a miss doesn't end.
FIGHTER = {"class_slug": "fighter"}
SMITES = ["divine-smite", "searing-smite", "shining-smite", "ensnaring-strike"]


@pytest.mark.parametrize("spell", SMITES)
def test_a_smite_needs_a_hit_on_its_target_this_turn(spell: str) -> None:
    """SRD 5.2 Divine Smite: "Bonus Action, which you take immediately after hitting a
    target with a Melee weapon or an Unarmed Strike"."""
    _, live = _cast(spell)
    assert [e.reason for e in events(live, CastFailed)] == ["target_invalid"]
    assert live.spell_slots_by_entity[HERO][1] == 3

    other = foe(entity_id="mon:other", name="Other", zone_id=cell_id(0, 1))
    handle, live = _smite(spell, foes=[foe(), other])
    assert events(live, CastFailed) == []

    for seed in range(1, 60):
        fields = _caster(spell, weapon_proficiencies=["martial"], strength=18, **FIGHTER)
        handle, live = start([pc(**fields)], seed=seed, encounter=[foe(ac=25), other])
        act(handle, HERO, intent_type="attack", weapon_id="longsword", target_id=FOE)
        [swing] = events(live, AttackRolled)
        victim = "mon:other" if swing.is_hit else FOE
        act(handle, HERO, intent_type="cast_spell", spell_id=spell, target_id=victim)
        assert [e.reason for e in events(live, CastFailed)] == ["target_invalid"]


@pytest.mark.parametrize("spell", SMITES)
def test_only_ensnaring_strike_follows_an_arrow(spell: str) -> None:
    _, live = _smite(spell, weapon="longbow", hero=FIGHTER)
    assert bool(events(live, CastFailed)) == (spell != "ensnaring-strike")


def test_a_hit_that_a_smite_can_follow_leaves_the_turn_open() -> None:
    """The one attack of a level 1 Paladin ends the turn when nothing can follow it."""
    ends = []
    for slots in ({1: 1}, {}):
        for seed in range(1, 60):
            fields = {
                "weapon_proficiencies": ["martial"],
                "class_slug": "paladin",
                "spells_known": ["divine-smite"],
                "spell_slots": slots,
            }
            handle, live = start([pc(**fields)], seed=seed)
            act(handle, HERO, intent_type="attack", weapon_id="longsword", target_id=FOE)
            if events(live, AttackRolled)[0].is_hit:
                ends.append(len(events(live, TurnEnded)))
                break
    assert ends == [0, 1]


def test_a_smite_waits_for_nobody_elses_turn() -> None:
    handle, live = _smite("divine-smite", crit=False)
    act(handle, HERO, intent_type="pass")
    monster_turn(handle)
    act(handle, HERO, intent_type="cast_spell", spell_id="divine-smite", target_id=FOE)
    assert [e.reason for e in events(live, CastFailed)] == ["target_invalid"]


def test_a_bolt_of_call_lightning_strikes_once_and_near_its_point() -> None:
    """The caster, 10 feet off, is outside the "5 feet of that point"."""
    _, live = _cast("call-lightning", foes=[foe(zone_id=cell_id(3, 0))])
    assert [e.target_id for e in events(live, SaveRolled)] == [FOE]
    assert len(events(live, DamageApplied)) == 1


def test_ensnaring_strike_deals_its_damage_on_later_turns() -> None:
    """SRD 5.2: "While Restrained, the target takes 1d6 Piercing damage at the
    start of each of its turns." """
    _, live = _smite("ensnaring-strike")
    assert len(events(live, SaveRolled)) == 1
    assert len(events(live, DamageApplied)) == 1  # the weapon's
    spell = _SRD.get_spell("ensnaring-strike")
    assert spell is not None
    assert [a.name for a in later_activities(spell)] == ["Start of Turn Damage"]


def test_what_a_repeated_save_deals_is_not_left_to_the_host() -> None:
    spell = _SRD.get_spell("weird")
    assert spell is not None
    assert later_activities(spell) == ()


def test_true_strike_is_refused_for_want_of_a_weapon() -> None:
    _, live = _cast("true-strike")
    assert [e.reason for e in events(live, CastFailed)] == ["unsupported_activity"]
    assert events(live, AttackRolled) == []
    assert combatant(live).action_available


# ── beams and rays ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(("level", "beams"), [(1, 1), (4, 1), (5, 2), (11, 3), (17, 4)])
def test_eldritch_blast_makes_a_beam_more_at_5_11_and_17(level: int, beams: int) -> None:
    hero = {"class_slug": "warlock", "character_level": level}
    _, live = _cast("eldritch-blast", hero=hero)
    assert [e.target_id for e in events(live, AttackRolled)] == [FOE] * beams


@pytest.mark.parametrize(("slot", "rays"), [(2, 3), (3, 4), (5, 6)])
def test_scorching_ray_makes_a_ray_more_for_each_slot_level(slot: int, rays: int) -> None:
    _, live = _cast("scorching-ray", slot_level=slot)
    assert len(events(live, AttackRolled)) == rays


def test_rays_go_round_the_creatures_named() -> None:
    """SRD 5.2 Scorching Ray: "You can hurl them at one target within range or
    at several." """
    foes = [foe(), foe(entity_id="mon:two", zone_id=cell_id(2, 0), initiative=2)]
    _, live = _cast("scorching-ray", foes=foes, target_ids=(FOE, "mon:two"))
    assert [e.target_id for e in events(live, AttackRolled)] == [FOE, "mon:two", FOE]


def test_more_targets_than_rays_is_refused() -> None:
    _, live = _cast("scorching-ray", target_ids=(FOE,) * 4)
    assert [e.reason for e in events(live, CastFailed)] == ["target_invalid"]
    assert live.spell_slots_by_entity[HERO][2] == 3


# ── what an effect changes ───────────────────────────────────────────────────


def _foe_attacks(live: _LiveCombat, handle: Any) -> list[AttackRolled]:
    if live.initiative[live.current_turn_index].entity_id == HERO:
        act(handle, HERO, intent_type="pass")
    monster_turn(handle)
    return [e for e in events(live, AttackRolled) if e.attacker_id == FOE]


def _armor_class_seen(spell: str, **hero: Any) -> int:
    """The lowest total that hits the hero once ``spell`` is on it, over many
    seeded goblin attacks, a natural 20 apart."""
    hits, misses = set(), set()
    for seed in range(1, 121):
        fields = _caster(spell, dexterity=13, ac=11, hp_current=400, hp_max=400) | hero
        attacker = foe(monster_template_slug="goblin-warrior")
        handle, live = start([pc(**fields)], seed=seed, encounter=[attacker])
        act(handle, HERO, intent_type="cast_spell", spell_id=spell, target_id=HERO)
        for roll in _foe_attacks(live, handle):
            if roll.natural not in (1, 20):
                (hits if roll.is_hit else misses).add(roll.roll_total)
    assert max(misses) + 1 == min(hits)
    return min(hits)


@pytest.mark.parametrize(
    ("spell", "hero", "expected"),
    [
        ("mage-armor", {}, 14),
        ("mage-armor", {"ac": 16}, 16),
        ("mage-armor", {"ac": 14, "equipment": ["leather-armor"]}, 14),
        ("barkskin", {}, 17),
        ("barkskin", {"ac": 18}, 18),
    ],
)
def test_a_spell_that_sets_an_armor_class(spell: str, hero: dict[str, Any], expected: int) -> None:
    """SRD 5.2 Mage Armor: "the target's base AC becomes 13 plus its Dexterity
    modifier", for a creature "who isn't wearing armor". Barkskin: "the target
    has an Armor Class of 17 if its AC is lower than that." """
    assert _armor_class_seen(spell, **hero) == expected


def test_haste_doubles_a_speed_and_leaves_the_target_able_to_act() -> None:
    """SRD 5.2 Haste: "the target's Speed is doubled, it gains a +2 bonus to
    Armor Class, it has Advantage on Dexterity saving throws"; the target is
    Incapacitated only "when the spell ends"."""
    _, live = _cast("haste", HERO)
    assert _landed(live) == ["Hasted"]
    assert combatant(live).conditions == []
    assert _effective_speed(combatant(live), live) == 60


@pytest.mark.parametrize(("spell", "speed"), [("longstrider", 40), ("ray-of-frost", 20)])
def test_a_spell_moves_a_speed(spell: str, speed: int) -> None:
    for seed in range(1, 10):
        _, live = _cast(spell, seed=seed)
        if _landed(live):
            assert _effective_speed(combatant(live, FOE), live) == speed
            return
    pytest.fail("the spell never landed")


def test_an_effect_gives_advantage_on_one_abilitys_saves() -> None:
    """Haste's Advantage is on Dexterity saves alone."""
    for spell, dice in (("fireball", 2), ("cone-of-cold", 1)):
        ally = pc("char:ally", initiative=19, **_caster(spell))
        handle, live = start([pc(**_caster("haste")), ally], seed=1)
        act(handle, HERO, intent_type="cast_spell", spell_id="haste", target_id=FOE)
        act(handle, "char:ally", intent_type="cast_spell", spell_id=spell, target_id=FOE)
        save = next(e for e in events(live, SaveRolled) if e.target_id == FOE)
        assert len(save.dice) == dice


def _effect(spell: str, name: str | None = None) -> ActiveEffect:
    option = _option(spell, name) if name else None
    for seed in range(1, 20):
        _, live = _cast(spell, HERO, seed=seed, activity_id=option)
        if landed := events(live, EffectApplied):
            return landed[0].effect
    pytest.fail(f"{spell} never landed")


@pytest.mark.parametrize(
    ("spell", "name", "unread"),
    [
        ("bless", None, ()),
        ("haste", None, ()),
        ("mage-armor", None, ()),
        ("barkskin", None, ()),
        ("hex", "Hexed Wisdom", ("system.abilities.wis.check.roll.mode",)),
        ("enlarge-reduce", "Enlarged", ("system.abilities.str.check.roll.mode",)),
        ("aid", None, ("system.attributes.hp.tempmax",)),
        ("fly", None, None),
        ("darkvision", None, ("system.attributes.senses.darkvision",)),
    ],
)
def test_an_effect_names_the_changes_nothing_reads(
    spell: str, name: str | None, unread: tuple[str, ...] | None
) -> None:
    found = unread_changes(_effect(spell, name))
    assert found == unread if unread is not None else found


# ── casts that take no slot ──────────────────────────────────────────────────


def _slotless(**fields: Any) -> tuple[Any, _LiveCombat]:
    return start([pc(**_caster("hunters-mark", spell_slots={}, **fields))], seed=1)


def _casts_until_refused(handle: Any, live: _LiveCombat, limit: int = 5) -> int:
    for made in range(limit):
        while live.initiative[live.current_turn_index].entity_id != HERO:
            monster_turn(handle)
        combatant(live).bonus_action_available = True
        before = len(events(live, CastFailed))
        act(handle, HERO, intent_type="cast_spell", spell_id="hunters-mark", target_id=FOE)
        if len(events(live, CastFailed)) > before:
            return made
    return limit


def test_a_spell_named_twice_is_cast_twice_without_a_slot() -> None:
    """SRD 5.2 Favored Enemy: "You can cast it twice without expending a spell
    slot." """
    assert _casts_until_refused(*_slotless(slotless_casts=("hunters-mark",) * 2)) == 2


def test_an_at_will_spell_takes_no_slot_and_no_tally() -> None:
    handle, live = _slotless(at_will_casts=("hunters-mark",))
    assert _casts_until_refused(handle, live) == 5
    assert "slotless_cast:hunters-mark" not in live.custom_counters_by_entity.get(HERO, {})


def test_dimension_door_hurts_nobody_at_the_cast() -> None:
    """ "If you, the other creature, or both would arrive in a space occupied by a
    creature or completely filled by one or more objects, you and any creature
    traveling with you each take 4d6 Force damage"."""
    _, live = _cast("dimension-door", FOE)
    assert not events(live, DamageApplied)
