"""Making a character: what is still to choose, and what the rules don't allow."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from glitnir_mcp import srd
from tests.climbs import CLIMBS
from tests.conftest import BROM, MIRA, Player

# A fighter with nothing left open: SRD 5.2 gives a Human one skill and an Origin
# feat, and a Fighter two skills, a Fighting Style and, at level 5, four masteries.
WHOLE: dict[str, Any] = BROM | {
    "gold": 14,
    "choices": [
        *BROM["choices"],
        "skill:perception",
        "skill:survival",
        "skill:arcana",
        "alert",
        "asi:fighter:4:strength+2",
        *(f"mastery:{kind}" for kind in ("longsword", "javelin", "pike", "maul")),
    ],
}


def line(text: str, title: str) -> str:
    """The row of a sheet with this title, or "" when the sheet has none."""
    found = [row for row in text.splitlines() if row.startswith(f"  {title}: ")]
    return found[0].partition(": ")[2] if found else ""


def owed(text: str) -> list[str]:
    return [part for part in line(text, "Still to choose").split("; ") if part]


# ── still to choose ──────────────────────────────────────────────────────────


async def test_a_new_fighter_is_told_everything_still_to_choose(player: Player) -> None:
    await player.begin()
    kept = ("name", "species", "class_levels", "ability_scores", "score_method")
    text = await player.sheet(**{key: BROM[key] for key in kept})
    shown = line(text, "Still to choose")
    assert "a background, in `background`: acolyte, criminal, sage, soldier" in shown
    assert "a subclass, in `subclass`: champion" in shown
    # The class list of SRD 5.2, and a Human's free choice.
    assert (
        "2 for skill proficiency (Fighter), in `choices`, as `skill:<name>`: acrobatics, "
        "animal_handling, athletics, history, insight, intimidation, perception, persuasion, "
        "survival" in shown
    )
    assert "1 for skill proficiency (Skillful)" in shown
    assert "1 for Origin feat, in `choices`, by name: alert, magic-initiate" in shown
    assert "1 for Fighting Style, in `choices`, by name: archery, defense" in shown
    assert "4 for kind of weapon to master" in shown
    assert "until one is chosen, every such weapon counts" in shown
    assert "as `asi:fighter:4:<ability>+2` or `feat:fighter:4:<feat>`" in shown
    assert line(await player.play("get_campaign"), "Still to choose") == shown


async def test_a_finished_character_has_nothing_still_to_choose(player: Player) -> None:
    await player.begin()
    text = await player.play("add_character", **WHOLE)
    assert owed(text) == []


async def test_the_increases_of_a_background_are_still_to_choose(player: Player) -> None:
    await player.begin()
    choices = [choice for choice in WHOLE["choices"] if not choice.startswith("background:")]
    text = await player.sheet(**WHOLE | {"choices": choices})
    assert owed(text) == [
        "1 for set of Soldier increases, for strength, dexterity, constitution, in `choices`, as "
        "`background:<ability>+2,<ability>+1` or `+1` three times"
    ]


@pytest.mark.parametrize("class_name", sorted(CLIMBS))
async def test_what_a_climb_chose_is_no_longer_asked_for(player: Player, class_name: str) -> None:
    """A climb makes every choice of its class, and leaves the background open."""
    built, climb = CLIMBS[class_name]
    await player.begin(built)
    text = await player.play("get_campaign")
    for level in range(2, 7):
        text = await player.play("level_up", character="Vala", **climb.get(level, {}))
    assert [part.partition(",")[0] for part in owed(text)] == ["a background"], text


async def test_a_wizard_is_told_the_spells_and_the_book_still_to_choose(player: Player) -> None:
    """SRD 5.2, Wizard 5: 4 cantrips and 9 prepared spells, 6 spells in the book at
    level 1 and 2 more for each level. An Evoker adds two at level 3, one at 5."""
    await player.begin(MIRA)
    shown = line(await player.play("get_campaign"), "Still to choose")
    assert "2 for Wizard cantrip, in `spells`" in shown
    assert "6 for spell to prepare from the spellbook" in shown
    assert "Evocation school for the spellbook (Evocation Savant), in `spellbook`" in shown
    assert "(up to level 3)" in shown


async def test_an_unfinished_character_plays(player: Player) -> None:
    await player.begin(BROM)
    assert owed(await player.play("get_campaign"))
    await player.play("start_fight", monsters=["commoner"])
    await player.play("fight_action", action="dodge")


async def test_level_up_fills_what_was_left_open(player: Player) -> None:
    left_out = {"skill:perception", "asi:fighter:4:strength+2"}
    choices = [choice for choice in WHOLE["choices"] if choice not in left_out]
    await player.begin(WHOLE | {"choices": choices})
    asked = await player.denied("level_up", character="Brom")
    assert "1 for skill proficiency (Fighter)" in asked
    assert "`asi:fighter:4:<ability>+2`" in asked
    now = [*sorted(left_out), "asi:fighter:6:constitution+2"]
    text = await player.play("level_up", character="Brom", choices=now)
    assert owed(text) == []
    assert "perception" in line(text, "Skills")
    assert "Strength 19" in line(text, "Abilities")


# ── the picks counted ────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("more", "reason"),
    [
        # A Human Fighter has three skills, one of them of any kind.
        (["skill:stealth"], "no room for skill:stealth."),
        (["skill:athletics"], "no room for skill:athletics."),  # the Soldier has it
        (["archery"], "no room for archery."),
        (["expertise:arcana"], "no room for expertise:arcana."),
        (["dr:fire"], "not a trait choice of the species"),
    ],
)
async def test_a_new_character_has_no_more_picks_than_the_build(
    player: Player, more: list[str], reason: str
) -> None:
    await player.begin()
    refused = await player.denied(
        "add_character", **WHOLE | {"choices": [*WHOLE["choices"], *more]}
    )
    assert reason in refused
    assert "No characters yet" in await player.play("get_campaign")


async def test_class_skills_come_from_the_class_list(player: Player) -> None:
    """An Orc has no skill of its own, and Arcana isn't on the Fighter's list."""
    await player.begin()
    orc = BROM | {"species": "orc"}
    wrong = [*BROM["choices"], "skill:arcana", "skill:history"]
    refused = await player.denied("add_character", **orc | {"choices": wrong})
    assert "no room for skill:arcana." in refused
    assert "2 for skill proficiency (Fighter), in `choices`, as `skill:<name>`: acro" in refused
    right = [*BROM["choices"], "skill:survival", "skill:history"]
    await player.play("add_character", **orc | {"choices": right})


async def test_every_choice_finds_the_place_that_takes_it(player: Player) -> None:
    """The one skill a Human chooses freely can't be used up by one of the class's,
    in whichever order the player names them."""
    await player.begin()
    for skills in (("arcana", "history", "survival"), ("survival", "history", "arcana")):
        choices = [*BROM["choices"], *(f"skill:{skill}" for skill in skills)]
        text = await player.play(
            "add_character", **BROM | {"name": f"Brom {skills[0]}", "choices": choices}
        )
        assert "skill:" not in line(text, "Still to choose")


@pytest.mark.parametrize(
    ("spells", "reason"),
    [
        # Three cantrips at level 1, four prepared spells of level 1.
        (["light", "mending", "message", "dancing lights"], "no room for dancing-lights."),
        (["sleep", "shield", "alarm", "identify", "jump"], "no room for jump."),
        (["fireball"], "no room for fireball."),
    ],
)
async def test_spells_are_counted_by_the_class_table(
    player: Player, spells: list[str], reason: str
) -> None:
    await player.begin()
    wizard = MIRA | {"class_levels": {"wizard": 1}, "subclass": None, "spells": spells}
    assert reason in await player.denied("add_character", **wizard)
    await player.play("add_character", **wizard | {"spells": spells[: len(spells) - 1]})


async def test_spells_that_come_by_themselves_take_no_place(player: Player) -> None:
    """A Life Domain Cleric 3 prepares six spells next to the four of the domain,
    and a High Elf knows Prestidigitation and Detect Magic."""
    await player.begin()
    prepared = ["guiding bolt", "healing word", "sanctuary", "shield of faith", "hold person"]
    cleric = {
        "name": "Aldis",
        "species": "elf-high",
        "class_levels": {"cleric": 3},
        "subclass": "life",
        "score_method": "standard array",
        "ability_scores": {"str": 13, "dex": 10, "con": 14, "int": 8, "wis": 15, "cha": 12},
        "spells": [*prepared, "silence", "bless", "detect magic", "prestidigitation"],
    }
    text = await player.sheet(**cleric)
    assert "to prepare" not in line(text, "Still to choose")
    assert "3 for Cleric cantrip" in line(text, "Still to choose")
    always = line(text, "Always prepared")
    for spell in ("bless", "cure-wounds", "aid", "lesser-restoration", "detect-magic"):
        assert spell in always
    await player.play("cast_or_use", character="Aldis", spell="cure wounds")
    refused = await player.denied(
        "add_character", replaces="Aldis", **cleric | {"spells": [*cleric["spells"], "command"]}
    )
    assert "no room for command." in refused


# ── the sheet ────────────────────────────────────────────────────────────────


async def test_a_sheet_says_what_the_player_needs(player: Player) -> None:
    await player.begin(WHOLE)
    text = await player.play("get_campaign")
    assert line(text, "Subclass") == "Champion"
    assert line(text, "Background") == "Soldier"
    assert line(text, "Armor training") == "light, medium, heavy, shield"
    assert line(text, "Weapon proficiencies") == "simple weapons, martial weapons"
    assert line(text, "Feature uses left") == "second-wind 3/3, action-surge 1/1"
    assert line(text, "Ability scores before increases") == (
        "str 15, dex 13, con 14, int 8, wis 12, cha 10 (standard array)"
    )
    assert "`background:strength+2,constitution+1`, `defense`" in line(text, "Choices")
    assert line(text, "Hit Points by level") == "the fixed value after level 1"
    assert line(text, "Spellcasting") == line(text, "Senses") == ""


async def test_a_sheet_counts_the_feature_uses_that_are_left(player: Player) -> None:
    await player.begin(WHOLE)
    await player.play("start_fight", monsters=["commoner"])
    await player.play("fight_action", action="use_feature", feature="second wind")
    await player.play("end_fight")
    text = await player.play("get_campaign")
    assert line(text, "Feature uses left") == "second-wind 2/3, action-surge 1/1"


async def test_a_sheet_has_the_numbers_of_the_spells(player: Player) -> None:
    """SRD 5.2: a spell save DC is 8 plus the ability modifier and the Proficiency
    Bonus. Magic Initiate has an ability of its own."""
    initiate = "magic-initiate:wizard:wis:light,ray-of-frost:shield"
    await player.begin(MIRA | {"choices": [*MIRA["choices"], initiate]})
    text = await player.play("get_campaign")
    assert line(text, "Senses") == "darkvision 60 ft"
    assert line(text, "Spellcasting") == (
        "Intelligence, spell save DC 14, spell attack +6; light, ray-of-frost, shield "
        "with Wisdom, spell save DC 12, spell attack +4"
    )
    ring = {"name": "Ring of Embers", "description": "Warm.", "kind": "ring", "rarity": "rare"}
    await player.play("create_item", **ring, spell_bonus=1)
    await player.play("change_inventory", character="Mira", gain={"Ring of Embers": 1})
    text = await player.play("get_campaign")
    assert "Intelligence, spell save DC 15, spell attack +7" in line(text, "Spellcasting")


async def test_a_sheet_says_which_armor_the_wearer_is_not_trained_with(player: Player) -> None:
    await player.begin(MIRA | {"equipment": ["chain mail"]})
    text = line(await player.play("get_campaign"), "Armor training")
    assert text.startswith("none; chain-mail is worn without training: apply Disadvantage")


# ── ability scores ───────────────────────────────────────────────────────────

BOUGHT = {"str": 15, "dex": 14, "con": 14, "int": 8, "wis": 12, "cha": 8}  # 27 points


@pytest.mark.parametrize(
    ("method", "scores"),
    [
        ("standard array", BROM["ability_scores"]),
        ("point buy", BOUGHT),
        ("rolled", {"str": 18, "dex": 3, "con": 14, "int": 14, "wis": 7, "cha": 16}),
    ],
)
async def test_scores_of_a_named_method_are_shown_with_it(
    player: Player, method: str, scores: dict[str, int]
) -> None:
    await player.begin()
    text = await player.sheet(**BROM | {"score_method": method, "ability_scores": scores})
    assert line(text, "Ability scores before increases").endswith(f"cha {scores['cha']} ({method})")


@pytest.mark.parametrize(
    ("method", "scores", "reason"),
    [
        ("standard array", BOUGHT, "standard array needs 15, 14, 13, 12, 10, 8 in any order"),
        ("point buy", BOUGHT | {"cha": 10}, "point buy"),
        ("rolled", BOUGHT | {"cha": 19}, "rolled scores above 18: 19"),
        ("house rule", BOUGHT, "a method of the table's own"),
        ("rolled", BOUGHT | {"str": 21}, "3 to 20 before increases"),
        ("rolled", BOUGHT | {"dex": 2}, "3 to 20 before increases"),
        ("rolled", {"str": 15, "dex": 14, "strength": 9}, "Missing: con, int, wis, cha"),
    ],
)
async def test_scores_that_do_not_fit_the_method_are_refused(
    player: Player, method: str, scores: dict[str, int], reason: str
) -> None:
    await player.begin()
    wrong = BROM | {"score_method": method, "ability_scores": scores}
    assert reason in await player.denied("add_character", **wrong)
    assert "No characters yet" in await player.play("get_campaign")


async def test_scores_are_whole_numbers_and_come_with_their_method(player: Player) -> None:
    await player.begin()
    half = BROM | {"ability_scores": BOUGHT | {"str": 14.5}}
    assert "integer" in await player.denied("add_character", **half)
    unnamed = {key: value for key, value in BROM.items() if key != "score_method"}
    asked = await player.play("add_character", **unnamed)
    assert asked.startswith("Nothing is saved yet.") and "`score_method`" in asked
    assert "No characters yet" in await player.play("get_campaign")


# ── the house rule ───────────────────────────────────────────────────────────


async def test_a_house_rule_allows_what_the_rules_refuse_and_shows(player: Player) -> None:
    await player.begin()
    broken = WHOLE | {
        "score_method": "point buy",
        "ability_scores": BOUGHT | {"cha": 18},
        "choices": [*WHOLE["choices"], "skill:stealth"],
    }
    refused = await player.denied("add_character", **broken)
    assert "point buy" in refused
    assert "no room for skill:stealth" in refused
    rule = "Everyone gets one more skill and an 18."
    told = await player.play("add_character", **broken, house_rule=rule)
    assert "Kept as a house rule" in told
    assert line(told, "House rule") == rule
    assert line(told, "Ability scores before increases").endswith("(house rule)")
    assert "stealth" in line(told, "Skills")
    # Given again, to correct something, it stands in the campaign's log once.
    await player.play("add_character", **broken, house_rule=rule, replaces="Brom")
    shown = await player.play("get_campaign")
    kept = [row for row in shown.splitlines() if row.startswith("- Brom, house rule: ")]
    assert len(kept) == 1
    assert kept[0].startswith(f"- Brom, house rule: {rule} (against the rules: ability scores that")
    assert "no room for skill:stealth" in kept[0]


async def test_a_house_rule_is_kept_short_and_goes_with_what_it_allowed(player: Player) -> None:
    await player.begin()
    book = [slug for kind, slug, _ in srd.index() if kind == "spells"][:80]
    many = MIRA | {"spells": book}
    for number in range(3):
        rule = f"She knows them all, draft {number}."
        again = {"replaces": "Mira"} if number else {}
        await player.play("add_character", **many, house_rule=rule, **again)
    shown = await player.play("get_campaign")
    kept = [row for row in shown.splitlines() if row.startswith("- Mira, house rule: ")]
    assert len(kept) == 1
    assert "draft 2" in kept[0]
    assert len(kept[0]) < 600
    # Corrected to what the rules allow, she needs no house rule. What isn't named stays, so
    # the spells she gives up are named.
    mine = {srd.find("spells", spell) for spell in MIRA["spells"]}
    given_up = [f"spellbook:{spell}" for spell in book if spell not in mine]
    await player.play("add_character", **MIRA, replaces="Mira", drop=given_up)
    assert "Rulings" not in await player.play("get_campaign")


async def test_a_house_rule_that_nothing_needs_is_not_kept(player: Player) -> None:
    await player.begin()
    told = await player.play("add_character", **WHOLE, house_rule="We play by our own rules.")
    assert "no house rule was needed" in told
    assert "House rule: " not in told
    assert "Rulings" not in await player.play("get_campaign")


async def test_a_house_rule_needs_a_sentence_and_has_limits(player: Player) -> None:
    await player.begin()
    extra = WHOLE | {"choices": [*WHOLE["choices"], "skill:stealth"]}
    assert "in a sentence" in await player.denied("add_character", **extra, house_rule="ok")
    rule = "Our heroes are different."
    # What the engine can't play stays refused, and so does a score of 25.
    twice = WHOLE | {"choices": [*WHOLE["choices"], "background:strength+2,dexterity+1"]}
    refused = await player.denied("add_character", **twice, house_rule=rule)
    assert "can't play this as a house rule either" in refused
    giant = WHOLE | {"score_method": "house rule", "ability_scores": BOUGHT | {"str": 25}}
    assert "3 to 20" in await player.denied("add_character", **giant, house_rule=rule)


async def test_a_new_character_with_two_classes_needs_13_in_both(player: Player) -> None:
    await player.begin()
    both = BROM | {"class_levels": {"fighter": 4, "wizard": 1}, "choices": BROM["choices"]}
    refused = await player.denied("add_character", **both)
    assert "Wizard needs Intelligence of 13 or more" in refused
    await player.play("add_character", **both, house_rule="Any class goes with any other.")


async def test_a_class_is_named_once_and_has_twenty_levels(player: Player) -> None:
    await player.begin()
    twice = BROM | {"class_levels": {"fighter": 2, "Fighter": 3}}
    assert "names a class twice" in await player.denied("add_character", **twice)
    much = BROM | {"class_levels": {"fighter": 15, "rogue": 6}}
    assert "20 levels at most" in await player.denied("add_character", **much)


async def test_two_spellcasting_abilities_come_with_a_warning(player: Player) -> None:
    await player.begin()
    both = MIRA | {
        "class_levels": {"wizard": 3, "cleric": 1},
        "score_method": "rolled",
        "ability_scores": MIRA["ability_scores"] | {"wis": 13},
        "spells": ["fire bolt", "alarm", "bless"],
        "spellbook": ["alarm"],
    }
    told = await player.sheet(**both)
    assert "Wizard spells use Intelligence and Cleric spells Wisdom" in told
    assert line(told, "Spellbook") == "alarm"  # and not the Cleric's Bless


# ── spells ───────────────────────────────────────────────────────────────────


async def test_a_spellbook_has_its_size_and_grows_with_what_is_found(player: Player) -> None:
    """SRD 5.2: six spells at level 1, and more only by copying those one finds."""
    await player.begin()
    book = ["shield", "sleep", "alarm", "grease", "identify", "jump"]
    wizard = MIRA | {"class_levels": {"wizard": 1}, "subclass": None, "spells": []}
    refused = await player.denied("add_character", **wizard, spellbook=[*book, "longstrider"])
    assert "no room for longstrider." in refused
    await player.play("add_character", **wizard, spellbook=book)
    found = await player.sheet(**wizard, spellbook=[*book, "longstrider"], replaces="Mira")
    assert "longstrider" in line(found, "Spellbook")
    refused = await player.denied(
        "add_character", **wizard, spellbook=[*book, "fireball"], replaces="Mira"
    )
    assert "no room for fireball." in refused


# ── equipment and gold ───────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("class_name", "background", "options"),
    [
        ("fighter", "soldier", ["(C) 155 GP", "Soldier: Choose A or B: (A) Spear, Shortbow"]),
        ("wizard", "sage", ["Spellbook, Scholar's Pack, and 5 GP; or (B) 55 GP", "(B) 50 GP"]),
    ],
)
async def test_the_starting_equipment_is_offered_until_it_is_taken(
    player: Player, class_name: str, background: str, options: list[str]
) -> None:
    hero = CLIMBS[class_name][0] | {"background": background, "choices": []}
    del hero["gold"]
    await player.begin(hero)
    shown = line(await player.play("get_campaign"), "Still to choose")
    assert "starting equipment or gold" in shown
    for option in options:
        assert option in shown
    taken = await player.sheet(**hero, gold=12.5, replaces="Vala")
    assert "starting equipment" not in taken
    assert line(taken, "Money") == "12.50 GP"
    # A correction leaves the money alone, unless it names another sum.
    assert line(await player.sheet(**hero, replaces="Vala"), "Money") == "12.50 GP"


async def test_the_starting_equipment_can_come_later(player: Player) -> None:
    await player.begin(BROM)
    assert "starting equipment" in await player.play("get_campaign")
    await player.play("change_inventory", character="Brom", take_off=["shield"])
    assert "starting equipment" in await player.play("get_campaign")
    await player.play("change_inventory", character="Brom", gain={"spear": 1}, gold=14)
    assert "starting equipment" not in await player.play("get_campaign")


@pytest.mark.parametrize("class_name", sorted(CLIMBS))
async def test_every_class_has_its_starting_equipment(player: Player, class_name: str) -> None:
    hero = {key: value for key, value in CLIMBS[class_name][0].items() if key != "gold"}
    await player.begin(hero)
    shown = line(await player.play("get_campaign"), "Still to choose")
    assert f"{class_name.title()}: Choose A" in shown


async def test_the_names_of_the_starting_equipment_are_found(player: Player) -> None:
    await player.begin()
    named = ["Holy Symbol", "Spellbook", "Traveler's Clothes", "Arcane Focus", "Druidic Focus"]
    text = await player.sheet(**BROM | {"equipment": named})
    assert line(text, "Carries").count(",") == len(named) - 1


# ── Hit Points ───────────────────────────────────────────────────────────────


async def test_the_server_rolls_the_hit_points_and_keeps_them(player: Player) -> None:
    await player.begin()
    text = await player.play("add_character", **WHOLE, hit_points="rolled")
    title, _, results = line(text, "Hit Points by level").partition(": fighter ")
    assert title == "Hit Point Dice after level 1"
    rolls = [int(result) for result in results.split(", ")]
    assert len(rolls) == 4
    assert all(1 <= roll <= 10 for roll in rolls)
    # Constitution 15 with the background's increase: +2 for each of five levels.
    total = 10 + sum(rolls) + 5 * 2
    assert f"{total}/{total} HP" in text
    # Asking again, or asking for the fixed value, doesn't change what was rolled.
    for asked in ("rolled", "fixed"):
        again = await player.play("add_character", **WHOLE, hit_points=asked, replaces="Brom")
        assert line(again, "Hit Points by level") == line(text, "Hit Points by level")
    lower = WHOLE | {"class_levels": {"fighter": 4}, "hit_points": "rolled"}
    again = await player.play("add_character", **lower, replaces="Brom")
    assert line(again, "Hit Points by level").endswith(", ".join(map(str, rolls[:3])))


async def test_each_class_rolls_its_own_hit_point_dice(player: Player) -> None:
    await player.begin()
    both = BROM | {"class_levels": {"fighter": 2, "rogue": 3}, "subclass": None}
    text = await player.sheet(**both, hit_points="rolled")
    fighter, rogue = line(text, "Hit Points by level").partition(": ")[2].split("; ")
    assert len(fighter.split(", ")) == 1
    assert len(rogue.split(", ")) == 3


# ── campaigns from before ────────────────────────────────────────────────────


async def test_an_old_campaign_with_too_many_picks_keeps_playing(
    player: Player, database: Path
) -> None:
    """Older versions counted no skills, spells or scores, and saved no method."""
    await player.begin(MIRA)
    spells = ["fire-bolt", "light", "mending", "message", "mage-hand", "wish", "fireball"]
    with closing(sqlite3.connect(database)) as db, db:
        state = json.loads(db.execute("SELECT state FROM campaigns").fetchone()[0])
        mira = state["characters"][0]
        for new in ("kit_due", "score_method", "house_rule"):
            del mira[new]
        mira["spells"] = spells
        mira["build"]["ability_scores"]["int"] = 18
        mira["build"]["selected_choices"] += [
            "skill:stealth",
            "skill:athletics",
            "skill:medicine",
            "skill:nature",
        ]
        db.execute("UPDATE campaigns SET state = ?", (json.dumps(state),))
    shown = await player.play("get_campaign")
    assert "stealth" in line(shown, "Skills")
    assert "wish" in line(shown, "Spells")
    assert "starting equipment" not in shown
    await player.play("start_fight", monsters=["commoner"])
    await player.play("fight_action", action="dodge")
    await player.play("end_fight")
    await player.play("take_rest", kind="long")
    raised = await player.play(
        "level_up", character="Mira", spellbook=["haste", "blink"], spells=["haste"]
    )
    assert "Wizard 6" in raised
    assert "wish" in line(raised, "Spells")


async def test_a_bard_who_discovered_a_spell_that_is_gone_keeps_playing(
    player: Player, database: Path
) -> None:
    """Magical Discoveries has places of its own for its spells."""
    bard = MIRA | {
        "class_levels": {"bard": 6},
        "subclass": "college-of-lore",
        "spells": [],
        "choices": [*MIRA["choices"], "discovery:shield", "discovery:fireball"],
    }
    await player.begin(bard)
    _change(database, "discovery:shield", "discovery:arcane-vigor")
    shown = await player.play("get_campaign")
    assert "arcane-vigor isn't in the SRD 5.2" in line(shown, "Taken off the sheet")
    assert "arcane-vigor" not in line(shown, "Always prepared")
    assert "fireball" in line(shown, "Always prepared")
    await player.play("take_rest", kind="long")


async def test_whoever_has_an_item_with_a_spell_that_is_gone_keeps_playing(
    player: Player, database: Path
) -> None:
    await player.begin(MIRA)
    wand = {
        "name": "Vigor Wand",
        "description": "It hums.",
        "kind": "wand",
        "rarity": "rare",
        "charges": 3,
        "save_bonus": 1,
    }
    await player.play("create_item", **wand, casts="shield")
    await player.play("change_inventory", character="Mira", gain={"vigor wand": 1})
    _change(database, '"casts":"shield"', '"casts":"arcane-vigor"')

    shown = await player.play("get_campaign")
    assert "Vigor Wand (out of use: the SRD no longer has arcane-vigor." in shown
    assert "vigor-wand" in shown
    await player.play("take_rest", kind="long")
    await player.play("change_inventory", character="Mira", gain={"rope": 1})
    raised = {"spellbook": ["haste", "blink"], "spells": ["haste"]}
    await player.play("level_up", character="Mira", **raised)
    read = await player.play("find_items", query="vigor wand")
    assert "Casts nothing: arcane-vigor isn't in the SRD 5.2. Make it anew with create_item" in read
    used = await player.play("cast_or_use", character="Mira", item="vigor wand")
    assert "it isn't used up" in used
    assert "Casts nothing: arcane-vigor isn't in the SRD 5.2." in used

    await player.play("create_item", **wand, casts="shield")
    assert "out of use" not in await player.play("get_campaign")
    used = await player.play("cast_or_use", character="Mira", item="vigor wand")
    assert "2 left" in used
    assert "Casts shield" in used


def _change(database: Path, was: str, now: str) -> None:
    """Put into the saved campaign what an older version of the dataset had."""
    with closing(sqlite3.connect(database)) as db, db:
        [state] = db.execute("SELECT state FROM campaigns").fetchone()
        assert was in state
        db.execute("UPDATE campaigns SET state = ?", (state.replace(was, now),))


async def test_a_character_with_a_spell_that_is_gone_keeps_playing(
    player: Player, database: Path, dice: Callable[[int], None]
) -> None:
    """The dataset had Arcane Vigor, which the SRD 5.2 lacks, until version 0.10.0."""
    await player.begin(MIRA)
    _change(database, '"alarm"', '"arcane-vigor"')
    shown = await player.play("get_campaign")
    assert "arcane-vigor" not in line(shown, "Spells")
    assert "arcane-vigor isn't in the SRD 5.2" in line(shown, "Taken off the sheet")
    assert "for spell to prepare" in line(shown, "Still to choose")
    refused = await player.denied("cast_or_use", character="Mira", spell="arcane vigor")
    assert "arcane vigor" in refused
    dice(5)  # Mira stands to the end of this
    await player.play("start_fight", monsters=["ogre"])
    await player.play("fight_action", action="cast_spell", spell="fire bolt", targets=["Ogre 1"])
    await player.play("end_fight")
    await player.play("take_rest", kind="long")
    raised = await player.play(
        "level_up", character="Mira", spellbook=["haste", "blink"], spells=["haste", "blink"]
    )
    assert "Wizard 6" in raised
    assert "Taken off the sheet" not in raised
    assert "for spell to prepare" in line(raised, "Still to choose")
    again = MIRA | {"spells": ["fire bolt", "fireball", "alarm"], "replaces": "Mira"}
    assert "Taken off the sheet" not in await player.play("add_character", **again)


async def test_a_refusal_names_no_part_of_the_engine(player: Player) -> None:
    await player.begin()
    wrong = {"choices": ["feat:wizard:8:war caster:intelligence+1"]}
    text = await player.denied("add_character", **MIRA | {"class_levels": {"wizard": 8}} | wrong)
    assert "`feat:wizard:8:war caster:intelligence+1`: 'war caster' is not a feat." in text
