"""SRD 5.2 Weapon Mastery as a class feature: who may use a weapon's mastery
property, and for which kinds of weapons."""

from __future__ import annotations

from typing import Any

import pytest
from dnd5e_srd_data.loader import BundledAssetLoader

from dnd5e_engine import CombatInstance, build_party_member, make_build_spec
from dnd5e_engine.build_spec import DerivedSheet, derive_sheet
from dnd5e_engine.orchestrator import open_bonus_attacks
from dnd5e_engine.spatial import cell_id
from dnd5e_engine.specs import PartyMemberSpec

from .c20_support import act, foe, pc, start

LOADER = BundledAssetLoader()


def _sheet(classes: dict[str, int], *tokens: str) -> DerivedSheet:
    spec = make_build_spec(species_slug="human", classes=classes, selected_choices=tokens)
    return derive_sheet(spec, loader=LOADER)


def _built(classes: dict[str, int], *tokens: str) -> PartyMemberSpec:
    spec = make_build_spec(species_slug="human", classes=classes, selected_choices=tokens)
    hero = CombatInstance(
        entity_id="char:hero", name="Hero", initiative=20, zone_id=cell_id(0, 0), hp_max=30
    )
    return build_party_member(spec, hero, loader=LOADER)


def _hits_with_mastery(member: PartyMemberSpec, weapon_id: str) -> bool:
    """Whether a hit with ``weapon_id`` leaves the mark of its mastery property
    (Sap, Slow or Vex)."""
    handle, live = start([member], seed=2, encounter=[foe(zone_id=cell_id(1, 0))])
    act(handle, "char:hero", intent_type="attack", weapon_id=weapon_id, target_id="mon:foe")
    return bool(live.sap_marks or live.slow_marks or live.vex_grants)


# ── The choice ──


@pytest.mark.parametrize(
    ("classes", "count"),
    [
        ({"barbarian": 1}, 2),
        ({"barbarian": 4}, 3),
        ({"barbarian": 10}, 4),
        ({"fighter": 1}, 3),
        ({"fighter": 4}, 4),
        ({"fighter": 10}, 5),
        ({"fighter": 16}, 6),
        ({"paladin": 20}, 2),
        ({"ranger": 20}, 2),
        ({"rogue": 20}, 2),
        ({"monk": 20}, 0),
        ({"wizard": 20}, 0),
        ({"wizard": 5, "fighter": 1, "rogue": 1}, 5),
    ],
)
def test_the_sheet_counts_the_kinds_each_class_table_gives(
    classes: dict[str, int], count: int
) -> None:
    sheet = _sheet(classes)
    assert (sheet.weapon_mastery_count, sheet.weapon_masteries) == (count, ())


def test_chosen_kinds_are_on_the_sheet_and_the_party_spec() -> None:
    tokens = ("mastery:longsword", "mastery:longbow")
    assert _sheet({"fighter": 1}, *tokens).weapon_masteries == ("longsword", "longbow")
    assert _built({"fighter": 1}, *tokens).weapon_masteries == ("longsword", "longbow")


@pytest.mark.parametrize(
    ("classes", "tokens", "message"),
    [
        ({"wizard": 5}, ("mastery:quarterstaff",), "no Weapon Mastery feature"),
        (
            {"rogue": 1},
            ("mastery:dagger", "mastery:rapier", "mastery:shortbow"),
            "rogue may choose 2",
        ),
        ({"rogue": 1}, ("mastery:longsword",), "no proficiency"),
        ({"barbarian": 1}, ("mastery:longbow",), "no Weapon Mastery feature"),
        ({"fighter": 1}, ("mastery:chain-mail",), "not a weapon"),
        ({"fighter": 1}, ("mastery:unarmed-strike",), "not a weapon with a mastery"),
        ({"fighter": 1}, ("mastery:scimitar-of-speed",), "mastery:scimitar$"),
        ({"fighter": 1}, ("mastery:dagger", "mastery:dagger"), "repeats"),
        # Three ranged kinds: only the Rogue's two may be ranged.
        (
            {"barbarian": 1, "rogue": 1},
            ("mastery:shortbow", "mastery:longbow", "mastery:sling"),
            "rogue may choose 2",
        ),
    ],
)
def test_a_choice_the_feature_does_not_allow_is_refused(
    classes: dict[str, int], tokens: tuple[str, ...], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        _sheet(classes, *tokens)


def test_two_classes_features_add_up() -> None:
    kinds = ("longbow", "shortbow", "greataxe", "maul")
    sheet = _sheet({"barbarian": 1, "rogue": 1}, *(f"mastery:{kind}" for kind in kinds))
    assert sheet.weapon_masteries == kinds


# ── In a fight ──


def test_a_class_without_the_feature_uses_no_mastery() -> None:
    assert not _hits_with_mastery(_built({"wizard": 5}), "mace")
    assert not _hits_with_mastery(pc(class_slug="monk", character_level=5), "shortsword")


def test_only_the_chosen_kinds_work() -> None:
    fighter = _built({"fighter": 1}, "mastery:longsword")
    assert _hits_with_mastery(fighter, "longsword")
    assert not _hits_with_mastery(fighter, "mace")


def test_a_magic_weapon_is_the_kind_it_is_made_from() -> None:
    rogue = _built({"rogue": 1}, "mastery:mace")
    assert _hits_with_mastery(rogue, "mace-of-disruption")


def test_a_build_that_chose_none_uses_every_weapon_it_could_have_chosen() -> None:
    assert _hits_with_mastery(_built({"fighter": 1}), "longsword")
    assert _hits_with_mastery(_built({"rogue": 1}), "rapier")
    assert not _hits_with_mastery(_built({"rogue": 1}), "longsword")  # no proficiency
    barbarian = _built({"barbarian": 1})
    assert _hits_with_mastery(barbarian, "longsword")
    assert not _hits_with_mastery(barbarian, "shortbow")  # "Simple or Martial Melee weapons"


def test_a_hand_built_member_may_say_which_kinds() -> None:
    fields: dict[str, Any] = {"class_slug": "fighter", "character_level": 1}
    assert _hits_with_mastery(pc(**fields), "mace")
    assert not _hits_with_mastery(pc(**fields, weapon_masteries=()), "mace")
    assert _hits_with_mastery(pc(**fields, weapon_masteries=("mace",)), "mace")
    # With no class recorded the engine can't tell, as with weapon proficiency.
    assert _hits_with_mastery(pc(), "mace")


def test_a_monster_uses_no_mastery() -> None:
    """A host may have a foe swing a weapon; no stat block has the feature."""
    orc = foe(initiative=25, attack_bonus=20)
    handle, live = start([_built({"fighter": 1})], seed=2, encounter=[orc])
    act(handle, "mon:foe", intent_type="attack", weapon_id="longsword", target_id="char:hero")
    assert any(event.type == "damage_applied" for event in live.event_log)
    assert not live.sap_marks


@pytest.mark.parametrize(
    ("masteries", "payments"),
    [(("scimitar",), {"attack_action", "bonus_action"}), (("shortsword",), {"bonus_action"})],
)
def test_nick_pays_for_the_light_attack_only_with_the_mastery(
    masteries: tuple[str, ...], payments: set[str]
) -> None:
    member = pc(class_slug="rogue", character_level=1, weapon_masteries=masteries)
    handle, live = start([member], seed=2)
    act(handle, "char:hero", intent_type="attack", weapon_id="shortsword", target_id="mon:foe")
    open_attacks = open_bonus_attacks(handle, "char:hero")
    assert {attack.paid_by for attack in open_attacks} == payments
    # The attack itself is paid the same way: Nick leaves the Bonus Action.
    act(
        handle,
        "char:hero",
        intent_type="attack",
        weapon_id="scimitar",
        target_id="mon:foe",
        use_bonus_action=True,
    )
    assert live.initiative[0].bonus_action_available is ("attack_action" in payments)


def test_cleave_needs_the_mastery() -> None:
    def spent(masteries: tuple[str, ...]) -> bool:
        member = pc(class_slug="fighter", character_level=5, weapon_masteries=masteries)
        second = foe(entity_id="mon:second", zone_id=cell_id(1, 1))
        handle, live = start([member], seed=2, encounter=[foe(), second])
        act(handle, "char:hero", intent_type="attack", weapon_id="greataxe", target_id="mon:foe")
        return live.initiative[0].cleave_spent_this_turn

    assert spent(("greataxe",))
    assert not spent(("longsword",))
