"""A spell cast from an item uses its user's spellcasting ability.

SRD 5.2 §Magic Items, Spells Cast from Items: "A magic item may require the
user to use their own spellcasting ability when casting a spell from the item.
If the user has more than one spellcasting ability, the user chooses which one
to use with the item. If the user doesn't have a spellcasting ability, their
spellcasting ability modifier is +0 for the item, and the user's Proficiency
Bonus applies."

SRD 5.2 Staff of Fire: "you can cast one of the spells on the following table
from it, using your spell save DC."

SRD 5.2 §Spellcasting: Spell save DC = 8 + your spellcasting ability modifier +
your Proficiency Bonus; spell attack modifier = your spellcasting ability
modifier + your Proficiency Bonus.

An item that prints its own DC or to-hit keeps it (SRD 5.2 Wand of Fireballs:
"cast Fireball (save DC 15) from it"). A host's pinned ``attack_bonus`` is a
weapon to-hit and never reaches the spell. A monster's or an NPC's item use
keeps its stat-block-derived numbers.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from dnd5e_srd_data.loader import BundledAssetLoader, MemoryAssetLoader

from dnd5e_engine.events import AttackRolled, SaveRolled
from dnd5e_engine.lib_loader import set_lib_loader_for_tests
from dnd5e_engine.spatial import cell_id
from dnd5e_engine.types.effects import ActiveEffect, ActiveEffectChange, ActiveEffectDuration
from tests.c20_support import act, events, foe, pc, start

_SRD = BundledAssetLoader()
_HERO = "char:hero"
_FOE = "mon:foe"
_STAFF = "staff-of-fire"


@pytest.fixture(autouse=True)
def _reset_lib_loader() -> Iterator[None]:
    yield
    set_lib_loader_for_tests(None)


def _staff_activity(spell_slug: str) -> str:
    staff = _SRD.get_item(_STAFF)
    spell = _SRD.get_spell(spell_slug)
    assert staff is not None
    assert spell is not None
    [activity] = [
        a for a in staff.activities if a.kind == "cast" and a.spell.uuid == spell.foundry_uuid
    ]
    return activity.id


def _burning_hands_dcs(**hero) -> set[int]:
    """The DCs the foe saves against when the hero casts Burning Hands from a
    Staff of Fire."""
    handle, live = start([pc(attuned_items=(_STAFF,), **hero)], seed=1)
    act(
        handle,
        _HERO,
        intent_type="use_item",
        item_id=_STAFF,
        activity_id=_staff_activity("burning-hands"),
        target_id=_FOE,
    )
    saves = events(live, SaveRolled)
    assert saves
    return {s.dc for s in saves}


_WIZARD = {"class_slug": "wizard", "character_level": 5, "intelligence": 18}
_FIGHTER = {"class_slug": "fighter", "character_level": 5, "charisma": 16}


# ── the save DC ──────────────────────────────────────────────────────────────


def test_a_wizards_staff_of_fire_uses_the_wizards_spell_save_dc() -> None:
    """Wizard 5 (PB +3), INT 18 (+4): DC 8 + 3 + 4."""
    assert _burning_hands_dcs(**_WIZARD) == {15}


def test_a_pinned_weapon_to_hit_never_reaches_the_items_spell_dc() -> None:
    assert _burning_hands_dcs(**_WIZARD, attack_bonus=9) == {15}


def test_a_user_with_no_spellcasting_ability_adds_only_proficiency() -> None:
    """A Fighter 5 has no spellcasting ability: modifier +0, PB +3 applies."""
    assert _burning_hands_dcs(**_FIGHTER) == {11}
    assert _burning_hands_dcs(**_FIGHTER, attack_bonus=9) == {11}


def test_a_multiclass_user_uses_their_better_spellcasting_ability() -> None:
    """Wizard 3 / Cleric 2 with INT 12 (+1) and WIS 18 (+4): the user chooses,
    and WIS gives the higher DC, 8 + 3 + 4."""
    hero = {
        "class_slug": "wizard",
        "classes": {"wizard": 3, "cleric": 2},
        "character_level": 5,
        "intelligence": 12,
        "wisdom": 18,
    }
    assert _burning_hands_dcs(**hero) == {15}


def test_a_feat_spellcasting_ability_counts_as_the_users() -> None:
    """A Fighter 5 whose Magic Initiate spells use CHA 16 (+3): DC 8 + 3 + 3."""
    assert _burning_hands_dcs(**_FIGHTER, spell_abilities={"guidance": "cha"}) == {14}


def test_an_items_fixed_dc_is_kept() -> None:
    """Wand of Fireballs prints save DC 15, whoever casts from it."""
    for hero in ({**_WIZARD, "intelligence": 20}, {**_FIGHTER, "attack_bonus": 9}):
        handle, live = start([pc(attuned_items=("wand-of-fireballs",), **hero)], seed=1)
        act(handle, _HERO, intent_type="use_item", item_id="wand-of-fireballs", target_id=_FOE)
        assert {s.dc for s in events(live, SaveRolled)} == {15}


def _cast(
    spell_slug: str,
    *,
    save: int | None = None,
    attack: int | None = None,
    ability: str = "",
    activity_id: str = "hostcast00000001",
):
    """A copy of Staff of Fire's Burning Hands cast activity, spending no
    charge, that casts ``spell_slug``, with an optional printed DC or to-hit and an optional forced
    casting ability (``spell.ability``)."""
    staff = _SRD.get_item(_STAFF)
    spell = _SRD.get_spell(spell_slug)
    assert staff is not None
    assert spell is not None
    [base] = [a for a in staff.activities if a.id == _staff_activity("burning-hands")]
    fixed = save is not None or attack is not None
    challenge = base.spell.challenge.model_copy(
        update={"override": fixed, "save": save, "attack": attack}
    )
    return base.model_copy(
        update={
            "id": activity_id,
            "consumption": type(base.consumption)(),
            "spell": base.spell.model_copy(
                update={
                    "uuid": spell.foundry_uuid,
                    "challenge": challenge,
                    "level": spell.level,
                    "ability": ability,
                }
            ),
        }
    )


def _load(slug: str, activities: list, *, spells: list | None = None) -> None:
    """Load a host-defined copy of Staff of Fire, needing no attunement and
    with no charges, carrying ``activities``."""
    staff = _SRD.get_item(_STAFF)
    assert staff is not None
    item = staff.model_copy(
        update={
            "slug": slug,
            "activities": activities,
            "requires_attunement": False,
            "uses": None,
        }
    )
    srd_spells = [
        s for slug_ in ("burning-hands", "fire-bolt") if (s := _SRD.get_spell(slug_)) is not None
    ]
    classes = [c for slug_ in ("wizard", "fighter") if (c := _SRD.get_class(slug_)) is not None]
    assert len(classes) == 2
    set_lib_loader_for_tests(
        MemoryAssetLoader(items=[item], spells=[*srd_spells, *(spells or [])], classes=classes)
    )


def _host_item(slug: str, spell_slug: str, **cast) -> None:
    _load(slug, [_cast(spell_slug, **cast)])


def test_a_host_items_own_dc_is_kept() -> None:
    _host_item("dc-staff", "burning-hands", save=13)
    handle, live = start([pc(**_WIZARD, attack_bonus=9)], seed=1)
    act(handle, _HERO, intent_type="use_item", item_id="dc-staff", target_id=_FOE)
    assert {s.dc for s in events(live, SaveRolled)} == {13}


def test_a_negative_spellcasting_modifier_lowers_the_dc() -> None:
    """Wizard 1 with INT 8 (-1): DC 8 + 2 - 1; the modifier is not floored at 0."""
    assert _burning_hands_dcs(class_slug="wizard", intelligence=8) == {9}


def test_a_bonus_to_the_spell_save_dc_applies_once() -> None:
    """An effect adding 2 to the user's spell save DC: Wizard 5, INT 18, DC 15 + 2."""
    handle, live = start(
        [pc(attuned_items=(_STAFF,), **_WIZARD)], seed=1, active_effects=_war_mage()
    )
    act(
        handle,
        _HERO,
        intent_type="use_item",
        item_id=_STAFF,
        activity_id=_staff_activity("burning-hands"),
        target_id=_FOE,
    )
    assert {s.dc for s in events(live, SaveRolled)} == {17}


def _war_mage() -> list[ActiveEffect]:
    """A host effect adding 2 to the hero's spell save DC and spell attacks."""
    return [
        ActiveEffect(
            id="effect:war-mage",
            name="War Mage",
            origin="item:test",
            target_id=_HERO,
            changes=[
                ActiveEffectChange(key="system.bonuses.spell.dc", mode="add", value="2"),
                ActiveEffectChange(key="system.bonuses.rsak.attack", mode="add", value="2"),
            ],
            duration=ActiveEffectDuration(),
        )
    ]


# ── a forced casting ability ─────────────────────────────────────────────────


def test_an_items_forced_casting_ability_sets_its_dc() -> None:
    """A host item that casts with WIS (``spell.ability``), used by a Wizard 5
    with INT 18 and WIS 12 (+1): DC 8 + 3 + 1."""
    _host_item("wis-staff", "burning-hands", ability="wis")
    handle, live = start([pc(**_WIZARD, wisdom=12)], seed=1)
    act(handle, _HERO, intent_type="use_item", item_id="wis-staff", target_id=_FOE)
    assert {s.dc for s in events(live, SaveRolled)} == {12}


def test_an_items_forced_casting_ability_sets_its_spell_attack() -> None:
    """The same user's Fire Bolt from a WIS item: +3 PB + 1 WIS, pin or not."""
    for pin in ({}, {"attack_bonus": 9}):
        _host_item("wis-staff", "fire-bolt", ability="wis")
        handle, live = start([pc(**_WIZARD, wisdom=12, **pin)], seed=1)
        act(handle, _HERO, intent_type="use_item", item_id="wis-staff", target_id=_FOE)
        assert [a.modifier for a in events(live, AttackRolled)] == [4]


def test_a_forced_ability_dc_keeps_the_dc_bonus() -> None:
    _host_item("wis-staff", "burning-hands", ability="wis")
    handle, live = start([pc(**_WIZARD, wisdom=12)], seed=1, active_effects=_war_mage())
    act(handle, _HERO, intent_type="use_item", item_id="wis-staff", target_id=_FOE)
    assert {s.dc for s in events(live, SaveRolled)} == {14}


# ── the spell attack ─────────────────────────────────────────────────────────


def _fire_bolt_modifier(**hero) -> int | None:
    _host_item("bolt-staff", "fire-bolt")
    handle, live = start([pc(**hero)], seed=1)
    act(handle, _HERO, intent_type="use_item", item_id="bolt-staff", target_id=_FOE)
    [attack] = events(live, AttackRolled)
    return attack.modifier


def test_an_items_spell_attack_uses_the_users_spellcasting_ability() -> None:
    """Wizard 5, INT 18: +3 PB + 4 INT."""
    assert _fire_bolt_modifier(**_WIZARD) == 7


def test_a_pinned_weapon_to_hit_never_reaches_the_items_spell_attack() -> None:
    assert _fire_bolt_modifier(**_WIZARD, attack_bonus=9) == 7
    assert _fire_bolt_modifier(**_FIGHTER, attack_bonus=9) == 3


def test_a_host_items_own_to_hit_is_kept() -> None:
    _host_item("aim-staff", "fire-bolt", attack=5)
    handle, live = start([pc(**_WIZARD)], seed=1)
    act(handle, _HERO, intent_type="use_item", item_id="aim-staff", target_id=_FOE)
    assert [a.modifier for a in events(live, AttackRolled)] == [5]


def test_a_spell_attack_bonus_applies_once_on_top() -> None:
    """An effect adding 2 to ranged spell attacks rides on top of the +7:
    the roll is the d20 + 7 + 2."""
    _host_item("bolt-staff", "fire-bolt")
    handle, live = start([pc(**_WIZARD)], seed=1, active_effects=_war_mage())
    act(handle, _HERO, intent_type="use_item", item_id="bolt-staff", target_id=_FOE)
    [attack] = events(live, AttackRolled)
    assert attack.modifier == 7
    assert attack.natural is not None
    assert attack.roll_total == attack.natural + 7 + 2


def test_the_items_own_weapon_attack_keeps_its_weapon_to_hit() -> None:
    """Staff of Power's own quarterstaff attack is not a spell: a Wizard 5
    with INT 18 swings it at +3 (PB, no governing ability), or at a pinned
    weapon to-hit, never at the +7 spell attack."""
    staff = _SRD.get_item("staff-of-power")
    assert staff is not None
    [swing] = [a for a in staff.activities if a.kind == "attack"]
    for pin, expected in (({}, 3), ({"attack_bonus": 9}, 9)):
        handle, live = start([pc(attuned_items=("staff-of-power",), **_WIZARD, **pin)], seed=1)
        act(
            handle,
            _HERO,
            intent_type="use_item",
            item_id="staff-of-power",
            activity_id=swing.id,
            target_id=_FOE,
        )
        assert [a.modifier for a in events(live, AttackRolled)] == [expected]


def test_a_nested_cast_does_not_inherit_the_items_spell_attack() -> None:
    """A host spell whose only activity casts Fire Bolt, cast from an item
    beside a direct Fire Bolt cast. The direct cast attacks at the user's +7;
    the nested one, like any grandchild, inherits no challenge from its
    parent and rolls with its own (empty) casting ability: +3 PB."""
    fire_bolt = _SRD.get_spell("fire-bolt")
    assert fire_bolt is not None
    echo = fire_bolt.model_copy(
        update={
            "slug": "echo-bolt",
            "foundry_uuid": "Compendium.test.spells.Item.echobolt0000000",
            "activities": [_cast("fire-bolt", activity_id="echocast00000001")],
        }
    )
    outer = _cast("fire-bolt", activity_id="hostcast00000001")
    nested = _cast("fire-bolt", activity_id="hostcast00000002").model_copy(
        update={"spell": outer.spell.model_copy(update={"uuid": echo.foundry_uuid})}
    )
    _load("echo-staff", [nested, outer], spells=[echo])
    handle, live = start([pc(**_WIZARD)], seed=1)
    act(handle, _HERO, intent_type="use_item", item_id="echo-staff", target_id=_FOE)
    assert [a.modifier for a in events(live, AttackRolled)] == [3, 7]


# ── a monster or NPC user ────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("entity_type", "attack_bonus", "dc"),
    [
        # 8 + attack_bonus: 9, where the NPC formula and the SRD formula give 10.
        ("Monster", 1, 9),
        # 8 + 2 + max(0, attack_bonus - 2): 10, where the monster formula gives 8.
        ("NPC", 0, 10),
        # 15, where the SRD formula (no spellcasting ability, PB 2) gives 10.
        ("NPC", 7, 15),
    ],
)
def test_a_monster_or_npc_users_item_cast_is_unchanged(
    entity_type: str, attack_bonus: int, dc: int
) -> None:
    """A monster's or an NPC's item cast keeps its ``attack_bonus``-derived
    DC, and its spell attack keeps ``attack_bonus`` as the to-hit."""
    _load(
        "plain-staff", [_cast("burning-hands"), _cast("fire-bolt", activity_id="hostcast00000002")]
    )
    user = foe(
        entity_id="mon:user",
        entity_type=entity_type,
        attack_bonus=attack_bonus,
        initiative=30,
        zone_id=cell_id(0, 0),
    )
    handle, live = start([pc(zone_id=cell_id(5, 5))], seed=1, encounter=[user, foe()])
    act(handle, "mon:user", intent_type="use_item", item_id="plain-staff", target_id=_FOE)
    assert {s.dc for s in events(live, SaveRolled) if s.target_id == _FOE} == {dc}
    assert [a.modifier for a in events(live, AttackRolled)] == [attack_bonus]
