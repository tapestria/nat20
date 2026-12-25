"""A character made question by question, and corrected by saying only what changes."""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from glitnir_mcp import srd
from tests.conftest import BROM, MIRA, Player

PIP_SCORES = {"str": 12, "dex": 15, "con": 14, "int": 10, "wis": 13, "cha": 8}
ROGUE: dict[str, Any] = {
    "name": "Pip",
    "species": "halfling",
    "class_levels": {"rogue": 1},
    "background": "criminal",
    "ability_scores": PIP_SCORES,
    "score_method": "standard array",
    "choices": ["background:dexterity+2,constitution+1"],
}
SKILLS = ["skill:acrobatics", "skill:athletics", "skill:insight", "skill:perception"]
WIZARD: dict[str, Any] = {
    "name": "Mira",
    "species": "human",
    "class_levels": {"wizard": 1},
    "background": "sage",
    "ability_scores": {"str": 8, "dex": 13, "con": 14, "int": 15, "wis": 12, "cha": 10},
    "score_method": "standard array",
    "choices": [
        "background:intelligence+2,constitution+1",
        "skill:insight",
        "skill:investigation",
        "skill:perception",
    ],
    "spells": [
        *("light", "mage-hand", "ray-of-frost"),
        *("mage-armor", "magic-missile", "sleep", "thunderwave"),
    ],
    "spellbook": ["mage-armor", "magic-missile", "sleep", "thunderwave", "detect-magic"],
}


def ready(reply: str) -> dict[str, Any] | None:
    """The call a reply has ready for "you pick the rest"."""
    found = re.search(r"all of it suggested: (\{.*\})$", reply, re.MULTILINE)
    return json.loads(found[1]) if found else None


def row(sheet: str, label: str) -> str:
    found = re.search(rf"^  {label}: (.*)$", sheet, re.MULTILINE)
    return found[1] if found else ""


def options(reply: str) -> list[str]:
    return [line[2:].partition(":")[0] for line in reply.splitlines() if line.startswith("- ")]


async def test_the_questions_come_one_at_a_time_until_the_character_can_play(
    player: Player,
) -> None:
    await player.begin()
    answers: dict[str, Any] = {}
    reply = await player.play("add_character")
    assert reply.startswith("Nothing is saved yet. The player chooses the class")
    assert options(reply) == sorted(srd.library().list_slugs("classes"))
    assert "- rogue: Dexterity, d8, no spells; expertise" in reply

    answers["class_levels"] = {"rogue": 1}
    reply = await player.play("add_character", **answers)
    assert "chooses the background" in reply
    assert options(reply)[0] == "criminal"

    answers["background"] = "criminal"
    reply = await player.play("add_character", **answers)
    assert "chooses the species" in reply
    assert len(options(reply)) == len(srd.library().list_slugs("species"))

    answers["species"] = "halfling"
    reply = await player.play("add_character", **answers)
    assert "Suggested: standard array, str 12, dex 15, con 14, int 10, wis 13, cha 8" in reply
    assert "No characters yet" in await player.play("get_campaign")

    answers |= {key: ROGUE[key] for key in ("ability_scores", "score_method", "choices")}
    assert "name is still missing, in `name`" in await player.play("add_character", **answers)

    reply = await player.play("add_character", **answers, name="Pip")
    assert "Saved, and can play now." in reply
    assert "Starting equipment or gold" in reply
    assert "Open after that: Skill proficiency (Rogue): choose 4" in reply
    assert "  Abilities: " not in reply  # one question, not the sheet

    rest = ready(reply)
    assert rest is not None
    assert rest["replaces"] == "Pip"
    assert {"expertise:sleight_of_hand", "expertise:stealth"} <= set(rest["choices"])
    finished = await player.play("add_character", **rest)
    assert row(finished, "Skills").count("(Expertise)") == 2
    assert row(finished, "Money") == "24 GP"
    assert row(await player.play("get_campaign"), "Still to choose") == ""


@pytest.mark.parametrize("level", [1, 7, 20])
@pytest.mark.parametrize("class_name", sorted(srd.library().list_slugs("classes")))
async def test_every_suggestion_is_one_the_rules_take(
    player: Player, class_name: str, level: int
) -> None:
    await player.begin()
    asked = await player.play("add_character", class_levels={class_name: level})
    background = options(asked)[0]
    start: dict[str, Any] = {
        "name": "Vala",
        "species": "human",
        "class_levels": {class_name: level},
        "background": background,
    }
    asked = await player.play("add_character", **start)
    scores = json.loads(asked.partition("As arguments: ")[2].splitlines()[0])
    reply = await player.play("add_character", **start, **scores)
    without: list[str] = []
    for _ in range(3):
        rest = ready(reply)
        if rest is None:
            break
        named = re.search(r"Nothing is suggested for: (.*)\.$", reply, re.MULTILINE)
        without = named[1].split("; ") if named else []
        always = ("Ability Score", "Skill", "Subclass", "Starting", "the rest of Skill")
        assert not [one for one in without if one.startswith(always)]
        reply = await player.play("add_character", **rest)
    assert ready(reply) is None, reply
    # Only what has no suggestion is left.
    if "Saved, and can play now." in reply:
        question = re.search(r"Next question for the player: (.*?: choose \d+)", reply)
        assert question, reply
        title = question[1].rpartition(": choose ")[0]
        assert any(title in one for one in without), (title, without)


@pytest.mark.parametrize(
    ("level", "said"),
    [
        (1, ""),
        (2, "At level 2 the game master may give more: magic items: 1 Common."),
        (5, "500 GP plus 1d10 × 25 GP; magic items: 1 Common, 1 Uncommon."),
        (11, "5,000 GP plus 1d10 × 250 GP; magic items: 2 Common, 3 Uncommon, 1 Rare."),
        (17, "20,000 GP plus 1d10 × 250 GP; magic items: 2 Common, 4 Uncommon, 3 Rare, 1 Very"),
    ],
)
async def test_the_equipment_of_a_higher_level_is_the_srds_table(
    player: Player, level: int, said: str
) -> None:
    await player.begin()
    subclass = "champion" if level >= 3 else None
    hero = BROM | {"class_levels": {"fighter": level}, "subclass": subclass}
    reply = await player.play("add_character", **hero)
    if said:
        assert said in reply, reply
    else:
        assert "the game master may give more" not in reply


async def test_a_new_pick_keeps_everything_else(player: Player) -> None:
    await player.begin(MIRA)
    await player.play("change_inventory", character="Mira", gain={"rope": 1}, gold=3)
    before = await player.play("get_campaign")
    await player.play("add_character", replaces="Mira", choices=["skill:insight"])
    after = await player.play("get_campaign")
    assert "insight" in row(after, "Skills")
    for label in ("Background", "Feats", "Spells", "Spellbook", "Carries", "Money", "Subclass"):
        assert row(after, label) == row(before, label), label


async def test_wounds_and_spent_slots_stay(player: Player) -> None:
    await player.begin(MIRA)
    await player.play("change_hp", character="Mira", kind="damage", amount="20")
    await player.play("cast_or_use", character="Mira", spell="magic missile")
    hurt = (await player.play("get_campaign")).split("\n\n")[1].splitlines()[0]
    reply = await player.play("add_character", replaces="Mira", choices=["skill:insight"])
    assert hurt.partition("Wizard 5. ")[2] in reply
    # With other levels the character is at full strength.
    reply = await player.play("add_character", replaces="Mira", class_levels={"wizard": 4})
    assert "26/26 HP" in reply


async def test_another_class_takes_off_what_no_longer_fits_and_says_so(player: Player) -> None:
    await player.begin(WIZARD)
    reply = await player.play("add_character", replaces="Mira", class_levels={"druid": 1})
    gone = reply.partition("No longer fits, and was taken off: ")[2].partition(". ")[0]
    for lost in ("the spellbook", "light", "mage-hand", "ray-of-frost", "mage-armor", "sleep"):
        assert lost in gone.split(", "), (lost, gone)
    assert "thunderwave" not in gone  # a Druid's spell too
    assert "skill:insight" not in gone
    assert "The scores were placed for a Wizard. A Druid lives by Wisdom, which is 12." in reply
    sheet = await player.play("get_campaign")
    assert row(sheet, "Spells") == "thunderwave"
    assert row(sheet, "Background") == "Sage"


@pytest.mark.parametrize(
    ("background", "stays", "goes"),
    [
        ("soldier", ["background:dexterity+2,constitution+1"], ["expertise:stealth"]),
        ("acolyte", [], ["expertise:stealth", "background:dexterity+2,constitution+1"]),
    ],
)
async def test_another_background_keeps_what_it_can_have(
    player: Player, background: str, stays: list[str], goes: list[str]
) -> None:
    await player.begin(ROGUE | {"choices": [*ROGUE["choices"], *SKILLS, "expertise:stealth"]})
    reply = await player.play("add_character", replaces="Pip", background=background)
    gone = reply.partition("No longer fits, and was taken off: ")[2].partition(" Stays:")[0]
    for name in goes:
        assert name in gone, reply
    chosen = row(await player.play("get_campaign"), "Choices")
    for name in stays:
        assert f"`{name}`" in chosen
    for name in goes:
        assert f"`{name}`" not in chosen
    assert "`skill:insight`" in chosen or background == "acolyte"  # which gives it itself


async def test_a_subclass_of_another_class_goes_and_is_named(player: Player) -> None:
    await player.begin(MIRA)
    reply = await player.play("add_character", replaces="Mira", class_levels={"druid": 5})
    assert "the subclass evoker" in reply
    assert row(await player.play("get_campaign"), "Subclass") == ""


async def test_which_skill_makes_room_is_the_players_to_say(player: Player) -> None:
    await player.begin(ROGUE | {"choices": [*ROGUE["choices"], *SKILLS]})
    before = await player.play("get_campaign")
    refused = await player.denied("add_character", replaces="Pip", choices=["skill:deception"])
    assert "No room for skill:deception beside " in refused
    for skill in SKILLS:
        assert skill in refused
    assert "`drop`" in refused
    assert await player.play("get_campaign") == before
    await player.play(
        "add_character", replaces="Pip", choices=["skill:deception"], drop=["skill:athletics"]
    )
    skills = row(await player.play("get_campaign"), "Skills")
    assert "deception" in skills and "athletics" not in skills


async def test_the_only_pick_of_its_kind_is_replaced_and_named(player: Player) -> None:
    await player.begin(BROM)
    reply = await player.play("add_character", replaces="Brom", choices=["archery"])
    assert "Replaced by what was just chosen: defense." in reply
    assert "`archery`" in row(await player.play("get_campaign"), "Choices")


async def test_a_new_pick_against_the_rules_is_refused_not_dropped(player: Player) -> None:
    await player.begin(ROGUE)
    refused = await player.denied("add_character", replaces="Pip", choices=["skill:arcana"])
    assert "no room for skill:arcana" in refused
    refused = await player.denied("add_character", replaces="Pip", drop=["skill:arcana"])
    assert "no choice or spell called 'skill:arcana'" in refused
    await player.play("add_character", replaces="Pip", choices=SKILLS)
    refused = await player.denied("add_character", replaces="Pip", drop=["skill"])
    assert "no choice or spell called 'skill'" in refused  # four of them
    await player.play("add_character", replaces="Pip", drop=["background"])
    chosen = row(await player.play("get_campaign"), "Choices")
    assert "background" not in chosen and "`skill:insight`" in chosen
    assert "goes with `replaces`" in await player.denied("add_character", drop=["light"])


async def test_a_prepared_spell_given_up_stays_in_the_book(player: Player) -> None:
    await player.begin(WIZARD)
    await player.play("add_character", replaces="Mira", drop=["sleep", "light", "sleep"])
    sheet = await player.play("get_campaign")
    assert "sleep" not in row(sheet, "Spells") and "light" not in row(sheet, "Spells")
    assert "sleep" in row(sheet, "Spellbook")
    await player.play("add_character", replaces="Mira", drop=["spellbook:sleep"])
    assert "sleep" not in row(await player.play("get_campaign"), "Spellbook")


async def test_a_house_rule_stays_with_what_it_allowed(player: Player) -> None:
    rule = "Everyone gets one more skill."
    extra = [*ROGUE["choices"], *SKILLS, "skill:deception"]
    await player.begin()
    await player.play("add_character", **ROGUE | {"choices": extra}, house_rule=rule)
    reply = await player.play("add_character", replaces="Pip", choices=["mastery:dagger"])
    assert "Kept as a house rule" in reply
    sheet = await player.play("get_campaign")
    assert row(sheet, "House rule") == rule
    assert "deception" in row(sheet, "Skills")
    # The rule doesn't open the door to what is new.
    refused = await player.denied("add_character", replaces="Pip", choices=["skill:arcana"])
    assert "no room for skill:arcana" in refused
    reply = await player.play("add_character", replaces="Pip", class_levels={"fighter": 1})
    assert row(await player.play("get_campaign"), "House rule") == ""
    assert "No longer fits" in reply


async def test_an_npc_joins_question_by_question_and_keeps_the_wounds(player: Player) -> None:
    await player.begin(BROM)
    await player.play("save_npc", name="Vero", stat_block="guard")
    await player.play("change_hp", character="Vero", kind="damage", amount="4")
    reply = await player.play("add_character", replaces="Vero")
    assert reply.startswith("Nothing is saved yet.") and "`replaces`: 'Vero'" in reply
    assert "- Vero: " in await player.play("get_campaign")
    joined = await player.play(
        "add_character", replaces="Vero", **{k: v for k, v in ROGUE.items() if k != "name"}
    )
    assert joined.startswith("Vero joins the party and is no longer an NPC.")
    assert "Vero keeps their wounds: 4 Hit Points lost." in joined
    assert "Vero: Halfling, Rogue 1. 6/10 HP" in joined


async def test_a_whole_build_in_one_call_answers_with_the_sheet(player: Player) -> None:
    await player.begin()
    picked = [*SKILLS, "expertise:stealth", "expertise:insight"]
    masteries = ["mastery:dagger", "mastery:shortsword"]
    build = ROGUE | {
        "choices": [*ROGUE["choices"], *picked, *masteries],
        "equipment": ["dagger", "shortsword"],
        "gold": 8,
    }
    reply = await player.play("add_character", **build)
    assert "Saved, and can play now." not in reply
    assert row(reply, "Skills") and row(reply, "Money") == "8 GP"


async def test_a_character_saved_with_a_house_rule_and_a_lost_spell_can_be_repaired(
    player: Player, database: Path
) -> None:
    """The dataset had Arcane Vigor until version 0.10.0, and a spell can be lost again."""
    await player.begin()
    await player.play(
        "add_character",
        **MIRA | {"choices": [*MIRA["choices"], "skill:stealth"]},
        house_rule="Mira was a thief.",
    )
    with closing(sqlite3.connect(database)) as db, db:
        [state] = db.execute("SELECT state FROM campaigns").fetchone()
        db.execute("UPDATE campaigns SET state = ?", (state.replace('"alarm"', '"tasty-burn"'),))
    reply = await player.play("add_character", replaces="Mira", choices=["skill:insight"])
    assert "No longer fits, and was taken off: tasty-burn." in reply
    sheet = await player.play("get_campaign")
    assert "stealth" in row(sheet, "Skills")


# ── nothing twice, nothing lost without a word ───────────────────────────────


async def test_equipment_without_gold_is_not_offered_a_second_time(player: Player) -> None:
    await player.begin(ROGUE)
    kit = ready(await player.play("add_character", replaces="Pip", choices=SKILLS))
    assert kit is not None
    reply = await player.play("add_character", replaces="Pip", equipment=kit["equipment"])
    assert "Next question for the player: Gold Pieces besides the equipment given" in reply
    assert "Suggested: `gold`: 24" in reply
    rest = ready(reply)
    assert rest is not None
    assert rest["gold"] == 24 and "equipment" not in rest
    before = row(await player.play("get_campaign"), "Carries")
    reply = await player.play("add_character", **rest)
    assert row(reply, "Carries") == before
    assert "dagger x4" in before and row(reply, "Money") == "24 GP"
    # What isn't option A has no sum to suggest.
    other = ROGUE | {"name": "Pep", "equipment": ["dagger"]}
    assert "Suggested: `gold`" not in await player.play("add_character", **other)


async def test_a_cleric_is_not_asked_for_cantrips_the_list_does_not_have(player: Player) -> None:
    """Seven Cleric cantrips, two of them from the Acolyte's feat, leave five for six places."""
    cleric = {
        "name": "Aldis",
        "species": "orc",
        "class_levels": {"cleric": 10},
        "background": "acolyte",
        "ability_scores": {"str": 10, "dex": 12, "con": 14, "int": 8, "wis": 15, "cha": 13},
        "score_method": "standard array",
        "choices": [
            "divine-order-thaumaturge",
            "magic-initiate:cleric:wis:thaumaturgy,spare-the-dying:guiding-bolt",
        ],
        "spells": ["guidance", "light", "mending", "resistance"],
    }
    await player.begin()
    reply = await player.play("add_character", **cleric)
    assert "Cleric cantrip: choose 1;" in reply
    reply = await player.play("add_character", replaces="Aldis", spells=["sacred-flame"])
    assert "Cleric cantrip" not in reply
    assert "Cleric cantrip" not in row(await player.play("get_campaign"), "Still to choose")


async def test_one_call_takes_the_background_and_its_increases(player: Player) -> None:
    await player.begin()
    rogue = {key: value for key, value in ROGUE.items() if key not in ("background", "choices")}
    rest = ready(await player.play("add_character", **rogue))
    assert rest is not None
    assert rest["background"] == "criminal"
    assert "background:dexterity+2,constitution+1" in rest["choices"]


async def test_the_spells_the_srd_recommends_are_those_of_the_class(player: Player) -> None:
    await player.begin()
    wizard = WIZARD | {"spells": [], "spellbook": []}
    rest = ready(await player.play("add_character", **wizard))
    assert rest is not None
    # SRD 5.2, Wizard: "Detect Magic, Feather Fall, Mage Armor, Magic Missile, Sleep, and
    # Thunderwave are recommended."
    recommended = ["detect-magic", "feather-fall", "mage-armor", "magic-missile", "sleep"]
    assert rest["spellbook"] == [*recommended, "thunderwave"]
    assert rest["spells"] == ["light", "mage-hand", "ray-of-frost"]
    both = wizard | {
        "name": "Vala",
        "class_levels": {"wizard": 1, "cleric": 1},
        "ability_scores": {"str": 8, "dex": 12, "con": 13, "int": 15, "wis": 14, "cha": 10},
        "spells": ["fire-bolt", "message", "mending"],
        "choices": ["divine-order-protector"],
    }
    rest = ready(await player.play("add_character", **both))
    assert rest is not None
    assert "spells" not in rest  # the Cleric's text recommends none


async def test_the_options_of_masteries_and_magic_initiate_are_shown(player: Player) -> None:
    await player.begin()
    reply = await player.play(
        "add_character",
        **ROGUE | {"choices": [*SKILLS, "expertise:stealth", "expertise:insight"]},
        equipment=["rope"],
        gold=0,
    )
    reply = await player.play("add_character", replaces="Pip", choices=ROGUE["choices"])
    assert "Next question for the player: Kind of weapon to master" in reply
    assert "shortsword" in reply and "longsword" not in reply  # not one of a Rogue's weapons
    orc = {"species": "orc", "choices": WIZARD["choices"][:3], "equipment": ["rope"], "gold": 0}
    reply = await player.play("add_character", **WIZARD | orc)
    assert "Next question for the player: Set of Magic Initiate spells" in reply
    assert "- level 1: alarm, burning-hands" in reply
    assert "bless" not in reply


async def test_a_spell_that_comes_by_itself_is_named(player: Player) -> None:
    await player.begin()
    druid = WIZARD | {
        "class_levels": {"druid": 5},
        "choices": [],
        "spellbook": [],
        "spells": ["longstrider", "thunderwave"],
    }
    await player.play("add_character", **druid)
    # SRD 5.2: a level 3 Wood Elf always has Longstrider prepared.
    reply = await player.play("add_character", replaces="Mira", species="elf-wood")
    assert "Always prepared without being chosen, so no place is used: longstrider." in reply


async def test_a_spell_only_no_longer_prepared_is_said_to_be_in_the_book(player: Player) -> None:
    await player.begin(WIZARD | {"class_levels": {"wizard": 2}, "spells": WIZARD["spells"]})
    await player.play("add_character", replaces="Mira", spells=["detect-magic"])
    reply = await player.play("add_character", replaces="Mira", class_levels={"wizard": 1})
    assert "thunderwave (no longer prepared, still in the book)" in reply
    assert "thunderwave" in row(await player.play("get_campaign"), "Spellbook")


async def test_attunement_and_spent_charges_belong_to_the_items(player: Player) -> None:
    await player.begin(MIRA)
    gain = {"cloak of protection": 1, "wand of magic missiles": 1}
    await player.play("change_inventory", character="Mira", gain=gain)
    await player.play("change_inventory", character="Mira", attuned_items=["cloak of protection"])
    await player.play("cast_or_use", character="Mira", item="wand of magic missiles")
    carried = ["quarterstaff", "cloak of protection", "wand of magic missiles", "rope"]
    await player.play("add_character", replaces="Mira", equipment=carried)
    assert "cloak-of-protection" in row(await player.play("get_campaign"), "Attuned to")
    for levels in ({"wizard": 4}, {"druid": 4}):
        reply = await player.play("add_character", replaces="Mira", class_levels=levels)
        assert "wand-of-magic-missiles (1 spent)" in reply


async def test_rolled_hit_points_stay_rolled_with_other_levels(player: Player) -> None:
    await player.begin()
    await player.play("add_character", **BROM, hit_points="rolled")
    label = "Hit Points by level"
    rolled = row(await player.play("get_campaign"), label)
    await player.play("add_character", replaces="Brom", class_levels={"fighter": 4})
    after = row(await player.play("get_campaign"), label)
    assert after == rolled.rpartition(", ")[0]


@pytest.mark.parametrize(
    "change",
    [
        {"choices": ["skill:insight"]},
        {"name": "brom", "choices": ["skill:insight"]},
        {"class_levels": {"fighter": 4}},
        {"new_name": "Bram"},
    ],
    ids=["no name", "the same name", "other levels", "a new name for the same person"],
)
async def test_a_dead_hero_who_is_corrected_stays_dead(
    player: Player, change: dict[str, Any]
) -> None:
    await player.begin(BROM)
    await player.play("change_hp", character="Brom", kind="damage", amount="200")
    reply = await player.play("add_character", replaces="Brom", **change)
    name = change.get("new_name") or change.get("name") or "Brom"
    assert f"{name} is still dead" in reply
    assert "make_ruling with kind revive" in reply
    assert re.search(rf"^{name}: Human, Fighter \d\. Dead\.$", reply, re.MULTILINE)
    assert "can play now" not in reply
    healing = {"character": name, "kind": "healing", "amount": "5"}
    assert "is dead" in await player.denied("change_hp", **healing)
    revive = {"target": name, "kind": "revive", "reason": "The priest casts Revivify."}
    assert "alive again with 1 HP" in await player.play("make_ruling", **revive)


async def test_the_dead_can_be_corrected_beside_six_who_live(player: Player) -> None:
    await player.begin(BROM)
    await player.play("change_hp", character="Brom", kind="damage", amount="200")
    for number in range(6):
        await player.play("add_character", **BROM | {"name": f"Hero {number}"})
    reply = await player.play("add_character", replaces="Brom", choices=["skill:insight"])
    assert "Brom is still dead" in reply
    # Another person in that place would be a seventh.
    assert "holds 6 living" in await player.denied(
        "add_character", **BROM | {"name": "Fay"}, replaces="Brom"
    )


# ── another person in a hero's place, and a hero renamed ─────────────────────

FAY = {key: value for key, value in WIZARD.items() if key != "name"} | {"name": "Fay"}


async def _worn_out(player: Player) -> None:
    """Mira with everything that another person must not have, and what they inherit."""
    await player.begin(
        MIRA
        | {"attuned_items": ["cloak-of-protection"], "gold": 12}
        | {"equipment": ["quarterstaff", "cloak-of-protection", "potion-of-healing"]},
        BROM,
    )
    await player.play("change_hp", character="Mira", kind="damage", amount="20")
    await player.play("cast_or_use", character="Mira", spell="magic missile")


async def test_another_name_is_another_person_who_has_only_the_belongings(player: Player) -> None:
    await _worn_out(player)
    before = await player.play("get_campaign")
    assert row(before, "Attuned to") == "cloak-of-protection"
    reply = await player.play("add_character", **FAY, replaces="Mira")
    assert reply.startswith("Fay takes the place of Mira as another person, fresh and whole.")
    assert "None of Mira's choices, wounds, spent slots or attunements carries over." in reply
    left = "quarterstaff, cloak-of-protection, potion-of-healing and 12 GP"
    assert f"Fay has what Mira left: {left}." in reply
    assert "Starting equipment or gold" not in reply

    shown = await player.play("get_campaign")
    assert "Mira:" not in shown
    fay = next(part for part in shown.split("\n\n") if part.startswith("Fay: "))
    assert "Fay: Human, Wizard 1. 8/8 HP" in fay
    assert "level 1: 2/2" in fay
    assert row(fay, "Spells") == ", ".join(WIZARD["spells"])
    assert "fireball" not in fay and "Evoker" not in fay
    assert row(fay, "Attuned to") == ""
    assert row(fay, "Carries") == "quarterstaff, cloak-of-protection, potion-of-healing"
    assert row(fay, "Money") == "12 GP"
    # The party keeps its order.
    assert shown.index("Fay: ") < shown.index("Brom: ")


async def test_the_same_class_and_level_begin_fresh_too(player: Player) -> None:
    await _worn_out(player)
    reply = await player.sheet(**MIRA | {"name": "Fay", "equipment": []}, replaces="Mira")
    assert "32/32 HP" in reply
    assert "level 1: 4/4" in reply


@pytest.mark.parametrize(
    ("given", "carries", "money"),
    [
        ({"equipment": ["dagger"]}, "dagger", "12 GP"),
        ({"gold": 3}, "quarterstaff, cloak-of-protection, potion-of-healing", "3 GP"),
        ({"equipment": ["dagger"], "gold": 3}, "dagger", "3 GP"),
    ],
)
async def test_what_is_given_takes_the_place_of_what_was_left(
    player: Player, given: dict[str, Any], carries: str, money: str
) -> None:
    await _worn_out(player)
    reply = await player.sheet(**FAY, **given, replaces="Mira")
    assert row(reply, "Carries") == carries
    assert row(reply, "Money") == money
    told = reply.partition("Fay has what Mira left: ")[2].partition(".")[0]
    assert ("12 GP" in told) == ("gold" not in given)
    assert ("quarterstaff" in told) == ("equipment" not in given)


async def test_the_charges_spent_of_an_item_are_handed_down_with_it(player: Player) -> None:
    await player.begin(MIRA | {"equipment": ["wand-of-magic-missiles"]})
    await player.play("cast_or_use", character="Mira", item="wand of magic missiles")
    used = "wand-of-magic-missiles (1 spent)"
    assert used in await player.play("get_campaign")
    assert used in await player.sheet(**FAY, replaces="Mira")
    own = {"name": "Ada", "equipment": ["wand of magic missiles"]}
    assert "spent)" not in await player.sheet(**FAY | own, replaces="Fay")


async def test_a_new_hero_in_a_dead_ones_place_lives(player: Player) -> None:
    await player.begin(BROM)
    await player.play("change_hp", character="Brom", kind="damage", amount="200")
    reply = await player.play("add_character", **FAY, replaces="Brom")
    assert "Fay: Human, Wizard 1. 8/8 HP" in reply
    assert "still dead" not in reply
    # Worn by somebody without the training, it would stop every spell.
    assert "In the pack, as Fay isn't trained with it: chain-mail, shield." in reply
    sheet = await player.play("get_campaign")
    assert row(sheet, "In the pack, not worn") == "chain-mail, shield"


async def test_a_house_rule_goes_with_the_one_it_was_made_for(player: Player) -> None:
    await player.begin()
    thief = MIRA | {"choices": [*MIRA["choices"], "skill:stealth"]}
    await player.play("add_character", **thief, house_rule="Mira was a thief.")
    await player.play("add_character", **FAY, replaces="Mira")
    assert "Mira was a thief" not in await player.play("get_campaign")


async def test_another_person_is_asked_for_question_by_question(player: Player) -> None:
    await _worn_out(player)
    before = await player.play("get_campaign")
    reply = await player.play("add_character", replaces="Mira", name="Myra")
    assert reply.startswith("Nothing is saved yet. Myra is another person than Mira")
    assert "give it in `new_name`" in reply
    assert "chooses the class" in reply and "`replaces`: 'Mira'" in reply
    assert await player.play("get_campaign") == before
    refused = await player.denied("add_character", **FAY, replaces="Mira", drop=["alarm"])
    assert "Somebody new has none" in refused


@pytest.mark.parametrize("again", [{}, {"name": "Mira"}, {"name": "Myra"}])
async def test_a_renamed_hero_keeps_everything(player: Player, again: dict[str, str]) -> None:
    await _worn_out(player)
    before = await player.play("get_campaign")
    reply = await player.play("add_character", replaces="Mira", new_name="Myra", **again)
    assert reply.startswith("Mira is now called Myra, and is the same person.")
    after = await player.play("get_campaign")
    assert after == before.replace("Mira", "Myra")
    assert "Characters: Myra, Brom." in await player.denied("level_up", character="Mira")
    check = {"kind": "skill", "name": "athletics", "dc": 10}
    assert "Myra" in await player.play("make_check", character="char:myra", **check)


async def test_a_rename_can_correct_something_too_and_keeps_the_house_rule(
    player: Player,
) -> None:
    await player.begin()
    thief = MIRA | {"choices": [*MIRA["choices"], "skill:stealth"]}
    await player.play("add_character", **thief, house_rule="She was a thief.")
    await player.play("add_character", replaces="Mira", new_name="Myra", gold=7)
    shown = await player.play("get_campaign")
    assert row(shown, "Money") == "7 GP" and row(shown, "House rule") == "She was a thief."
    assert "- Myra, house rule: She was a thief." in shown and "Mira" not in shown


async def test_what_can_not_be_a_rename_is_refused(player: Player) -> None:
    await player.begin(MIRA, BROM)
    assert "goes in `name`" in await player.denied("add_character", new_name="Myra")
    both = {"replaces": "Mira", "new_name": "Myra", "name": "Fay"}
    assert "Give one of the two" in await player.denied("add_character", **both)
    taken = await player.denied("add_character", replaces="Mira", new_name="Brom")
    assert "Brom is already in this campaign" in taken


async def test_an_npc_has_no_picks_to_drop(player: Player) -> None:
    await player.begin(BROM)
    await player.play("save_npc", name="Vero", stat_block="guard")
    rogue = {key: value for key, value in ROGUE.items() if key != "name"}
    refused = await player.denied("add_character", replaces="Vero", drop=["light"], **rogue)
    assert "takes picks off a saved character" in refused
    assert "- Vero: " in await player.play("get_campaign")


async def test_a_level_below_the_subclass_takes_it_off(player: Player) -> None:
    await player.begin(BROM)
    reply = await player.play("add_character", replaces="Brom", class_levels={"fighter": 2})
    assert "No longer fits, and was taken off: the subclass champion." in reply
    assert "a subclass" not in row(await player.play("get_campaign"), "Still to choose")


async def test_picks_that_need_each_other_stay_in_any_order(player: Player) -> None:
    await player.begin()
    warlock = ROGUE | {
        "name": "Zed",
        "class_levels": {"warlock": 5},
        "ability_scores": {"str": 8, "dex": 13, "con": 14, "int": 10, "wis": 12, "cha": 15},
        # SRD 5.2: Thirsting Blade asks for level 5 and Pact of the Blade.
        "choices": ["thirsting-blade", "pact-of-the-blade"],
    }
    await player.play("add_character", **warlock)
    reply = await player.play("add_character", replaces="Zed", species="orc")
    assert "No longer fits" not in reply
    assert "thirsting-blade" in row(await player.play("get_campaign"), "Choices")


async def test_a_spent_feature_stays_spent(player: Player) -> None:
    await player.begin(BROM)
    await player.play("start_fight", monsters=["commoner"], distance_ft=60)
    await player.play("fight_action", action="use_feature", feature="second wind")
    await player.play("end_fight")
    await player.play("add_character", replaces="Brom", choices=["skill:insight"])
    left = row(await player.play("get_campaign"), "Feature uses left")
    assert left == "second-wind 2/3, action-surge 1/1"


async def test_what_is_open_after_the_question_is_named_before_saving(player: Player) -> None:
    await player.begin()
    reply = await player.play("add_character", class_levels={"cleric": 5}, species="human")
    assert "chooses the background" in reply
    assert "\nOpen after that: ability scores, name, and the choices that class" in reply
    nameless = {key: value for key, value in ROGUE.items() if key != "name"}
    assert "Open after that" not in await player.play("add_character", **nameless)
    nameless.pop("score_method")
    assert "\nOpen after that: name, and" in await player.play("add_character", **nameless)


async def test_the_scores_are_offered_by_the_method_the_player_named(player: Player) -> None:
    await player.begin()
    known: dict[str, Any] = {
        "name": "Brunna",
        "species": "human",
        "class_levels": {"cleric": 5},
        "background": "acolyte",
    }
    reply = await player.play("add_character", **known, score_method="point buy")
    assert "Suggested: point buy, str 12, dex 13, con 14, int 10, wis 15, cha 8" in reply
    answer = json.loads(reply.partition("As arguments: ")[2].splitlines()[0])
    assert answer["score_method"] == "point buy"
    rolled = await player.play("add_character", **known, score_method="rolled")
    assert "roll_dice of 4d6kh3" in rolled
    assert "from the highest to the lowest: Wisdom, Constitution, " in rolled
    assert "standard array" not in rolled
    saved = await player.play("add_character", **known, **answer)
    assert "Saved, and can play now." in saved
    assert row(await player.play("get_campaign"), "Ability scores before increases").endswith(
        "(point buy)"
    )


async def test_another_background_names_what_the_character_has_less_of(player: Player) -> None:
    await player.begin(
        {
            "name": "Brunna",
            "species": "human",
            "class_levels": {"cleric": 5},
            "background": "acolyte",
            "ability_scores": {"str": 14, "dex": 12, "con": 14, "int": 8, "wis": 15, "cha": 8},
            "score_method": "point buy",
            "choices": [
                *("background:wisdom+2,charisma+1", "asi:cleric:4:wisdom+2"),
                *("savage-attacker", "skill:intimidation", "skill:medicine"),
                "magic-initiate:cleric:wis:guidance,light:guiding-bolt",
            ],
        }
    )
    reply = await player.play("add_character", replaces="Brunna", background="soldier")
    assert "Lower than before: Wisdom from 19 to 17, Charisma from 9 to 8." in reply
    assert "Gone with what gave them: insight, religion." in reply
    # The Soldier has both without choosing them, and both places are open again.
    assert (
        "Now on the sheet without being chosen, so no place is used: savage-attacker, "
        "skill:intimidation." in reply
    )
    gone = reply.partition("No longer fits, and was taken off: ")[2].partition(" Stays:")[0]
    assert "magic-initiate:cleric:wis:guidance,light:guiding-bolt" in gone
    assert "savage-attacker" not in gone
    assert "Origin feat: choose 1" in reply

    # A correction that takes nothing away says nothing of the kind.
    reply = await player.play(
        "add_character", replaces="Brunna", choices=["background:strength+2,constitution+1"]
    )
    assert "Lower than before" not in reply
    assert "Gone with" not in reply


async def test_a_feat_that_went_with_the_background_is_named(player: Player) -> None:
    await player.begin(ROGUE)
    reply = await player.play("add_character", replaces="Pip", background="soldier")
    assert "Gone with what gave them: sleight of hand, stealth, alert." in reply


async def test_the_counts_of_one_reply_agree(player: Player) -> None:
    """The Life Domain has Aid by itself, so the subclass suggested makes room for one more."""
    await player.begin()
    cleric = ROGUE | {"class_levels": {"cleric": 5}, "choices": [], "spells": ["aid"]}
    reply = await player.play("add_character", **cleric)
    assert len(set(re.findall(r"Cleric spell to prepare: choose (\d+)", reply))) == 1
    named = re.search(r"Nothing is suggested for: (.*)\.$", reply, re.MULTILINE)
    assert named
    assert "Cleric spell to prepare" in named[1].split("; ")


async def test_the_best_of_the_three_abilities_is_suggested_for_a_species_spells(
    player: Player,
) -> None:
    await player.begin(ROGUE | {"species": "elf-wood"})
    rest = ready(await player.play("add_character", replaces="Pip", choices=["skill:insight"]))
    assert rest is not None
    assert "lineage-ability:wisdom" in rest["choices"]
    finished = await player.play("add_character", **rest)
    assert row(finished, "Lineage spells cast with") == "wisdom"
    assert row(finished, "Spellcasting").startswith("druidcraft with Wisdom")


async def test_a_finished_character_comes_with_the_code_back_to_the_campaign(
    player: Player,
) -> None:
    await player.begin()
    reply = await player.play("add_character", **ROGUE)
    assert player.code not in reply  # still a question to answer
    rest = ready(reply)
    assert rest is not None
    finished = await player.play("add_character", **rest)
    assert finished.splitlines()[-1].startswith(f"The campaign's code is {player.code}, ")
