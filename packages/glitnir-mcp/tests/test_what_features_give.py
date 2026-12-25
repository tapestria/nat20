"""The spells, casts and choices that a species, a class or a feature brings."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from glitnir_mcp import srd
from tests.conftest import MIRA, Player
from tests.test_told_in_a_fight import turn_of

Dice = Callable[[int], None]

WARLOCK: dict[str, Any] = {
    "name": "Vex",
    "species": "dwarf",
    "class_levels": {"warlock": 2},
    "background": "sage",
    "score_method": "standard array",
    "ability_scores": {"str": 8, "dex": 14, "con": 13, "int": 10, "wis": 12, "cha": 15},
}
DRUID: dict[str, Any] = {
    **WARLOCK,
    "name": "Fern",
    "class_levels": {"druid": 3},
    "subclass": "land",
    "ability_scores": {"str": 8, "dex": 13, "con": 14, "int": 10, "wis": 15, "cha": 12},
}
FIGHTER: dict[str, Any] = {
    **WARLOCK,
    "name": "Kael",
    "species": "tiefling-infernal",
    "class_levels": {"fighter": 3},
    "ability_scores": {"str": 13, "dex": 12, "con": 14, "int": 8, "wis": 15, "cha": 10},
}


def row(text: str, label: str) -> str:
    """The value behind a label of the sheet, or "" when the sheet has no such line."""
    lines = [line for line in text.splitlines() if line.startswith(f"  {label}: ")]
    return lines[0].partition(": ")[2] if lines else ""


async def made(player: Player, who: dict[str, Any], **changes: Any) -> str:
    text = await player.call("start_campaign", name="The Sunken Keep")
    player.code = text.partition("code is ")[2].split()[0].strip(".,`")
    return await player.sheet(**{**who, **changes})


# ── what a build has room for ────────────────────────────────────────────────


async def test_the_chosen_land_brings_its_circle_spells(player: Player) -> None:
    text = await made(player, DRUID)
    assert "type of land" in row(text, "Still to choose")
    text = await made(player, DRUID, choices=["land:Arid"])
    assert "type of land" not in row(text, "Still to choose")
    assert {"blur", "burning-hands", "fire-bolt"} <= set(row(text, "Always prepared").split(", "))
    assert "blur" in await player.play("cast_or_use", character="Fern", spell="blur")
    text = await player.sheet(
        **{**DRUID, "class_levels": {"druid": 5}},
        choices=["land:tropical"],
        replaces="Fern",
    )
    known = row(text, "Always prepared").split(", ")
    assert {"acid-splash", "ray-of-sickness", "web", "stinking-cloud"} <= set(known)
    assert not {"blur", "polymorph"} & set(known)
    assert "arid, polar, temperate, tropical" in await player.denied(
        "add_character", **{**DRUID, "name": "Moss"}, choices=["land:swamp"]
    )


async def test_lessons_of_the_first_ones_brings_an_origin_feat(player: Player) -> None:
    text = await made(player, WARLOCK, choices=["lessons-of-the-first-ones"])
    assert "1 for Origin feat (Lessons of the First Ones)" in row(text, "Still to choose")
    text = await made(player, WARLOCK, choices=["lessons-of-the-first-ones", "alert"])
    assert "alert" in row(text, "Feats")
    assert "Origin feat" not in row(text, "Still to choose")
    text = await made(
        player,
        WARLOCK,
        species="human",
        choices=["lessons-of-the-first-ones", "alert", "savage-attacker"],
    )
    assert {"alert", "savage-attacker"} <= set(row(text, "Feats").split(", "))
    why = await player.denied("add_character", **{**WARLOCK, "name": "Nix"}, choices=["alert"])
    assert "alert" in why


async def test_a_lesson_goes_with_its_invocation(player: Player) -> None:
    await made(
        player,
        WARLOCK,
        choices=["lessons-of-the-first-ones", "alert", "armor-of-shadows", "misty-visions"],
        spells=["eldritch-blast", "mage-hand", "hex", "charm-person", "bane"],
    )
    text = await player.play(
        "level_up",
        character="Vex",
        subclass="fiend",
        spells=["darkness"],
        swaps={"lessons-of-the-first-ones": "fiendish-vigor"},
    )
    assert "alert" not in row(text, "Feats")
    assert "false-life at will" in row(text, "Cast without a slot")


async def test_a_high_elf_swaps_prestidigitation(player: Player) -> None:
    elf = {**MIRA, "class_levels": {"wizard": 1}, "subclass": None, "spells": []}
    text = await made(player, elf)
    assert "prestidigitation" in row(text, "Always prepared")
    assert "Prestidigitation" not in row(text, "Still to choose")
    text = await made(player, elf, choices=[*MIRA["choices"], "lineage:ray of frost"])
    assert row(text, "Always prepared").split(", ")[0] == "ray-of-frost"
    assert "prestidigitation" not in row(text, "Always prepared")


async def test_a_house_rule_opens_a_level_too(player: Player) -> None:
    wizard = {
        **MIRA,
        "class_levels": {"wizard": 3},
        "species": "dwarf",
        "spells": ["fire bolt", "light", "mage hand", "ray of frost"],
        "house_rule": "Everyone knows one cantrip more.",
    }
    text = await made(player, wizard)
    assert row(text, "House rule") == "Everyone knows one cantrip more."
    # The one on top doesn't take the place of the cantrip that level 4 brings.
    up: dict[str, Any] = {
        "character": "Mira",
        "choices": ["asi:wizard:4:intelligence+2"],
        "spellbook": ["sleep", "shield"],
    }
    why = await player.denied("level_up", **up)
    assert "Wizard cantrip: choose 1" in why
    two = ["acid splash", "mending", "sleep"]
    why = await player.denied("level_up", **up, spells=two)
    assert "say the rule in `house_rule`" in why
    text = await player.play("level_up", **up, spells=two, house_rule="Two cantrips at level 4.")
    assert "mending" in row(text, "Spells")
    assert "acid-splash" in row(text, "Spells")
    assert "Two cantrips at level 4." in row(text, "House rule")
    assert "Two cantrips at level 4." in await player.play("get_campaign")


async def test_a_second_class_without_its_subclass_is_told(player: Player) -> None:
    text = await made(
        player,
        FIGHTER,
        class_levels={"fighter": 3, "rogue": 3},
        subclass="champion",
        ability_scores={"str": 13, "dex": 14, "con": 15, "int": 8, "wis": 12, "cha": 10},
    )
    assert "Rogue 3 brings a subclass too" in text
    text = await made(
        player,
        FIGHTER,
        class_levels={"fighter": 3, "rogue": 2},
        subclass="champion",
        ability_scores={"str": 13, "dex": 14, "con": 15, "int": 8, "wis": 12, "cha": 10},
    )
    assert "brings a subclass too" not in text


async def test_a_species_casts_with_the_ability_chosen(player: Player, dice: Dice) -> None:
    text = await made(player, FIGHTER, subclass="champion")
    assert "ability the species' spells are cast with" in row(text, "Still to choose")
    text = await made(player, FIGHTER, subclass="champion", choices=["lineage-ability:Wis"])
    assert "cast with" not in row(text, "Still to choose")
    assert "hellish-rebuke" in row(text, "Spellcasting")
    assert "Wisdom, spell save DC 12, spell attack +4" in row(text, "Spellcasting")
    dice(3)
    await player.play("start_fight", monsters=["ogre"], distance_ft=5)
    text = await player.play(
        "fight_action", action="cast_spell", spell="hellish-rebuke", targets=["ogre"]
    )
    assert "vs DC 12" in text


# ── casts without a slot ─────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("invocation", "spell"),
    [
        ("armor-of-shadows", "mage-armor"),
        ("mask-of-many-faces", "disguise-self"),
        ("misty-visions", "silent-image"),
        ("fiendish-vigor", "false-life"),
        ("pact-of-the-chain", "find-familiar"),
    ],
)
async def test_an_invocation_casts_at_will(player: Player, invocation: str, spell: str) -> None:
    text = await made(player, WARLOCK, choices=[invocation])
    assert f"{spell} at will" in row(text, "Cast without a slot")
    for _ in range(3):
        cast = await player.play("cast_or_use", character="Vex", spell=spell)
        assert f"casts {srd.name_of('spells', spell)}: without a slot." in cast
    assert "Pact Magic slots 2/2" in await player.play("get_campaign")


async def test_casts_without_a_slot_are_counted(player: Player, dice: Dice) -> None:
    ranger = {"class_levels": {"ranger": 1}, "species": "gnome-forest", "name": "Tam"}
    text = await made(player, WARLOCK, **ranger)
    casts = row(text, "Cast without a slot")
    assert "hunters-mark 2/2 until a Long Rest" in casts
    assert "speak-with-animals 2/2 until a Long Rest" in casts
    assert "favored-enemy" not in row(text, "Feature uses left")
    text = await player.play("cast_or_use", character="Tam", spell="hunters-mark")
    assert "without a slot, 1 of 2 such casts left until a Long Rest" in text
    dice(3)
    await player.play("start_fight", monsters=["ogre"], distance_ft=30)
    mark = {"action": "cast_spell", "spell": "hunters-mark", "targets": ["ogre"]}
    text = await player.play("fight_action", **mark)
    assert "Tam casts Hunter's Mark." in text
    assert "without a slot, 0 of 2 such casts left" in text
    await player.play("end_fight")
    text = await player.play("cast_or_use", character="Tam", spell="hunters-mark")
    assert "one level 1 spell slot spent" in text
    await player.play("take_rest", kind="long")
    assert "hunters-mark 2/2" in await player.play("get_campaign")


async def test_a_paladin_smites_once_for_free(player: Player, dice: Dice) -> None:
    paladin = {
        "class_levels": {"paladin": 2},
        "name": "Ana",
        "ability_scores": {"str": 15, "dex": 10, "con": 13, "int": 8, "wis": 12, "cha": 14},
    }
    text = await made(player, WARLOCK, **paladin)
    assert "divine-smite 1/1 until a Long Rest" in row(text, "Cast without a slot")
    for seed in range(1, 40):
        dice(seed)
        await player.play("start_fight", monsters=["ogre"], distance_ft=5)
        await turn_of(player, "Ana")
        fist = {"action": "attack", "weapon": "unarmed-strike", "targets": ["ogre"]}
        if ", hits." in (await player.play("fight_action", **fist)).partition("turn begins")[0]:
            break
        await player.play("end_fight")
        await player.play("take_rest", kind="long")
    smite = {"action": "cast_spell", "spell": "divine-smite", "targets": ["ogre"]}
    text = await player.play("fight_action", **smite)
    assert "Divine Smite was cast without a slot, once until a Long Rest." in text
    assert "level 1: 2/2" in await player.play("end_fight")


async def test_a_cast_for_oneself_goes_on_nobody_else(player: Player, dice: Dice) -> None:
    dice(3)
    await made(player, WARLOCK, choices=["armor-of-shadows"])
    await player.play("start_fight", monsters=["ogre"], distance_ft=30)
    mage_armor = {"action": "cast_spell", "spell": "mage-armor"}
    assert "on themself only" in await player.denied("fight_action", **mage_armor, targets=["ogre"])
    text = await player.play("fight_action", **mage_armor)
    assert "Mage Armor takes effect on Vex" in text
    assert "Mage Armor was cast without a slot." in text


async def test_signature_spells_come_back_after_a_short_rest(player: Player) -> None:
    wizard = {
        **MIRA,
        "species": "dwarf",
        "class_levels": {"wizard": 20},
        "spells": [],
        "spellbook": ["shield", "invisibility", "fireball", "fly"],
        "choices": [
            *MIRA["choices"],
            "spell-mastery:invisibility",
            "signature-spell:fireball",
            "signature-spell:fly",
        ],
    }
    text = await made(player, wizard)
    casts = row(text, "Cast without a slot")
    assert "invisibility at will" in casts
    assert "fireball 1/1 until a Short or Long Rest" in casts
    fireball = {"character": "Mira", "spell": "fireball"}
    assert "once until a Short or Long Rest" in await player.play("cast_or_use", **fireball)
    assert "slot spent" in await player.play("cast_or_use", **fireball)
    await player.play("take_rest", kind="short")
    assert "once until a Short or Long Rest" in await player.play("cast_or_use", **fireball)


async def test_what_lasts_after_a_cast_is_left_to_the_table(player: Player) -> None:
    await made(player, WARLOCK, choices=["armor-of-shadows"], spells=["hellish-rebuke"])
    text = await player.play("cast_or_use", character="Vex", spell="mage-armor")
    assert "a fight starts without it" in text
    text = await player.play("cast_or_use", character="Vex", spell="hellish-rebuke")
    assert "a fight starts without it" not in text


# ── uses ─────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("level", "played", "own"),
    [
        ({"sorcerer": 2}, "font-of-magic 2/2", "innate-sorcery 2"),
        ({"ranger": 10}, "", "tireless 1"),
        ({"barbarian": 11}, "rage 4/4", ""),
    ],
)
async def test_uses_no_tool_spends_are_the_tables(
    player: Player, level: dict[str, int], played: str, own: str
) -> None:
    text = await made(player, WARLOCK, class_levels=level)
    assert played in row(text, "Feature uses left")
    counted = row(text, "Uses the table counts itself, as no tool spends them")
    assert own in counted
    assert "relentless-rage" not in counted + row(text, "Feature uses left")


async def test_a_boon_gives_truesight(player: Player) -> None:
    text = await made(
        player,
        DRUID,
        class_levels={"druid": 20},
        choices=["feat:druid:19:boon-of-truesight:wisdom+1"],
    )
    assert "truesight 60 ft" in row(text, "Senses")


# ── names as the player says them ────────────────────────────────────────────


@pytest.mark.parametrize(
    ("said", "carried"),
    [
        ("arcane focus (crystal)", "crystal"),
        ("arcane focus (a bone)", "arcane-focus"),
        ("Arcane Focus (Quarterstaff)", "quarterstaff"),
        ("book (history)", "book"),
        ("arrow", "arrows"),
        ("daggers", "dagger"),
        ("Druidic Focus (sprig of mistletoe)", "sprig-of-mistletoe"),
    ],
)
async def test_things_are_found_as_the_starting_equipment_names_them(
    player: Player, said: str, carried: str
) -> None:
    await made(player, WARLOCK)
    text = await player.play("change_inventory", character="Vex", gain={said: 1})
    assert carried in row(text, "Carries")


@pytest.mark.parametrize(
    ("said", "options"),
    [
        ("musical instrument", "flute, lyre, pan-flute"),
        ("Gaming Set (same as above)", "dice, dragonchess"),
        ("artisan's tools", "smiths-tools"),
    ],
)
async def test_a_tool_of_ones_choice_is_asked_for(player: Player, said: str, options: str) -> None:
    await made(player, WARLOCK)
    assert options in await player.denied("change_inventory", character="Vex", gain={said: 1})


async def test_choices_are_read_as_they_are_written_in_the_book(player: Player) -> None:
    cleric = {
        "class_levels": {"cleric": 1},
        "score_method": "standard_array",
        "choices": ["Divine Order: Protector", "Skill: Insight"],
    }
    text = await made(player, WARLOCK, **cleric)
    assert "divine-order-protector" in row(text, "Features")
    assert "insight" in row(text, "Skills")


CLERIC: dict[str, Any] = {
    **WARLOCK,
    "name": "Cael",
    "class_levels": {"cleric": 1},
    "ability_scores": {"str": 14, "dex": 8, "con": 13, "int": 10, "wis": 15, "cha": 12},
}


@pytest.mark.parametrize(
    ("who", "said", "chosen"),
    [
        (CLERIC, ["protector"], "divine-order-protector"),
        (WARLOCK, ["blade", "agonizing"], "pact-of-the-blade"),
        ({**WARLOCK, "species": "goliath"}, ["Cloud's"], "clouds-jaunt"),
    ],
)
async def test_a_short_name_will_do_for_an_option(
    player: Player, who: dict[str, Any], said: list[str], chosen: str
) -> None:
    assert chosen in row(await made(player, who, choices=said), "Features")


async def test_a_short_name_will_do_at_a_new_level_and_in_a_swap(player: Player) -> None:
    await made(player, WARLOCK, class_levels={"warlock": 1}, choices=["armor"])
    text = await player.play(
        "level_up",
        character="Vex",
        choices=["blade", "agonizing"],
        spells=["hex"],
        swaps={"armor": "mask"},
    )
    features = row(text, "Features")
    assert "pact-of-the-blade" in features and "agonizing-blast" in features
    assert "mask-of-many-faces" in features and "armor-of-shadows" not in features
    why = await player.denied(
        "level_up", character="Vex", spells=["misty step"], subclass="fiend", swaps={"mask": "eld"}
    )
    assert "Vex can swap mask-of-many-faces for one of:" in why


@pytest.mark.parametrize(
    ("who", "said", "reason"),
    [
        (CLERIC, "divine order", "divine-order-protector or divine-order-thaumaturge"),
        (CLERIC, "protecter", "Options now: divine-order-protector, divine-order-thaumaturge"),
        (WARLOCK, "blast", "agonizing-blast"),
        (WARLOCK, "agonising blast", "Did you mean agonizing-blast"),
        (CLERIC, "insight", "`skill:insight`"),
    ],
)
async def test_a_refused_option_names_the_spelling_that_works(
    player: Player, who: dict[str, Any], said: str, reason: str
) -> None:
    await made(player, WARLOCK, name="Someone")
    why = await player.denied("add_character", **{**who, "choices": [said]})
    assert reason in why


async def test_an_option_named_twice_is_said_to_be(player: Player) -> None:
    await made(player, WARLOCK)
    twice = ["protector", "divine-order-protector"]
    why = await player.denied("add_character", **{**CLERIC, "choices": twice})
    assert "names divine-order-protector twice. Name it once." in why


async def test_a_focus_of_any_form_goes_by_its_plain_name(player: Player) -> None:
    text = await made(player, CLERIC, equipment=["Holy Symbol", "arcane focus", "ammunition"])
    assert row(text, "Carries") == "holy-symbol, arcane-focus, ammunition"
    for name in ("holy-symbol", "holy-symbol-varies"):
        entry = await player.call("get_srd_entry", name=name, category="items")
        assert entry.startswith("Holy Symbol (items, holy-symbol)")
    assert "- Holy Symbol (items): holy-symbol, gear" in await player.call(
        "search_srd", query="holy symbol"
    )
    text = await player.play("change_inventory", character="Cael", lose={"holy-symbol": 1})
    assert "loses holy-symbol" in text
    why = await player.denied("change_inventory", character="Cael", lose={"holy symbol": 1})
    assert "varies" not in why


async def test_a_refused_pick_says_why(player: Player) -> None:
    await made(player, WARLOCK)
    why = await player.denied(
        "add_character",
        **{**WARLOCK, "name": "Nix", "class_levels": {"warlock": 5}},
        choices=["thirsting-blade"],
    )
    assert "thirsting-blade: Level 5+ Warlock, Pact of the Blade Invocation" in why
    for form, reason in (
        ("brown bear", "its CR is 1, and the highest now 1/4"),
        ("owl", "it has a Fly Speed"),
        ("goblin warrior", "it is no Beast"),
    ):
        why = await player.denied(
            "add_character", **{**DRUID, "name": "Moss"}, choices=[f"form:{form}"]
        )
        assert reason in why


async def test_a_way_to_use_a_feature_is_a_name_for_it(player: Player, dice: Dice) -> None:
    dice(3)
    monk = {"class_levels": {"monk": 2}, "name": "Ila"}
    await made(player, WARLOCK, **monk)
    await player.play("start_fight", monsters=["ogre"], distance_ft=5)
    why = await player.denied("fight_action", action="use_feature", feature="monks-focus")
    assert "Flurry of Blows" in why
    text = await player.play(
        "fight_action", action="use_feature", feature="flurry of blows", targets=["ogre"]
    )
    assert "A bonus attack is open" in text
