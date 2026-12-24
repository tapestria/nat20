"""Which class a spell belongs to: what is offered, what is refused, and what features
take from other lists."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from glitnir_mcp import srd
from glitnir_mcp.store import Store
from tests.climbs import CLIMBS
from tests.conftest import BROM, MIRA, Player
from tests.test_characters import line

FULL, HALF, PACT = (
    {2: 1, 5: 3, 9: 5, 13: 7, 17: 9},
    {2: 1, 5: 2, 9: 3, 13: 4, 17: 5},
    {2: 1, 5: 3, 9: 5, 11: 5, 17: 5},
)
# SRD 5.2: the highest level of spell that each class prepares, at some of its levels.
TOPS = {
    "bard": FULL,
    "cleric": FULL,
    "druid": FULL,
    "paladin": HALF,
    "ranger": HALF,
    "sorcerer": FULL,
    "warlock": PACT,
    "wizard": FULL,
}
ANYTHING_GOES = "At this table magic has no schools."


def on_the_lists(classes: set[str], levels: range) -> set[str]:
    return {
        slug
        for slug in srd.library().list_slugs("spells")
        if (spell := srd.lookup("spells", slug)).level in levels and classes & {*spell.classes}
    }


def offered(refused: str, what: str) -> set[str]:
    """The spells that a refused level_up lists on the line that begins so."""
    (asked,) = [row for row in refused.splitlines() if row.startswith(f"- {what}")]
    return {
        slug
        for slug in re.findall(r"[a-z][a-z-]+", asked.partition("`: ")[2])
        if slug not in ("cantrips", "level")
    }


def hero(class_name: str, reached: int, **rest: Any) -> dict[str, Any]:
    start = CLIMBS[class_name][0]
    bare = {key: value for key, value in start.items() if key not in ("spells", "spellbook")}
    return bare | {"class_levels": {class_name: reached}, "choices": [], **rest}


@pytest.mark.parametrize("class_name", sorted(TOPS))
async def test_a_level_offers_the_spells_of_the_class_and_no_others(
    player: Player, class_name: str
) -> None:
    (subclass, *_) = srd.lookup("classes", class_name).subclass_identifiers
    await player.begin(hero(class_name, 1))
    for reached, top in TOPS[class_name].items():
        for at in (reached, reached - 1):
            vala = hero(class_name, at, subclass=subclass if at > 2 else None)
            text = await player.play("add_character", **vala, replaces="Vala")
            if at == reached:
                always = line(text, "Always prepared").split(", ")
        refused = await player.denied("level_up", character="Vala")
        lists = {class_name}
        if class_name == "bard" and reached >= 10:  # Magical Secrets
            lists = {"bard", "cleric", "druid", "wizard"}
        what = "Wizard spell for the" if class_name == "wizard" else class_name.title() + " spell"
        if len(lists) > 1:
            what = "Bard, Cleric, Druid or Wizard spell"
        expected = on_the_lists(lists, range(1, top + 1))
        assert offered(refused, what) == expected - {*always}, (class_name, reached)
        assert "doesn't know" not in refused


@pytest.mark.parametrize(
    ("class_name", "reached", "what", "lists"),
    [
        ("bard", 4, "Bard cantrip", {"bard"}),
        ("cleric", 4, "Cleric cantrip", {"cleric"}),
        ("druid", 10, "Druid cantrip", {"druid"}),
        ("sorcerer", 4, "Sorcerer cantrip", {"sorcerer"}),
        ("warlock", 10, "Warlock cantrip", {"warlock"}),
        ("wizard", 4, "Wizard cantrip", {"wizard"}),
        ("warlock", 11, "Level 6 Warlock spell for Mystic Arcanum", {"warlock"}),
        ("bard", 6, "Cleric, Druid or Wizard cantrip or spell", {"cleric", "druid", "wizard"}),
    ],
)
async def test_cantrips_and_features_offer_their_own_lists(
    player: Player, class_name: str, reached: int, what: str, lists: set[str]
) -> None:
    await player.begin(hero(class_name, reached - 1, subclass="lore" if reached == 6 else None))
    refused = await player.denied("level_up", character="Vala")
    levels = {"Level 6 Warlock spell": range(6, 7), "Cleric, Druid or Wizard": range(4)}
    sizes = next((of for begins, of in levels.items() if what.startswith(begins)), range(1))
    assert offered(refused, what) == on_the_lists(lists, sizes)


async def test_a_spell_of_another_list_is_refused_with_the_reason(player: Player) -> None:
    await player.begin()
    start = CLIMBS["cleric"][0]
    wrong = start | {"spells": [*start["spells"][:-1], "fireball"]}
    assert "no room for fireball" in await player.denied("add_character", **wrong)
    wrong = start | {"spells": [*start["spells"][:-1], "magic missile"]}
    refused = await player.denied("add_character", **wrong)
    assert "no room for magic-missile" in refused
    assert "magic-missile is on the Sorcerer and Wizard spell lists, not the Cleric's." in refused
    allowed = await player.play("add_character", **wrong, house_rule=ANYTHING_GOES)
    assert "magic-missile" in line(allowed, "Spells")
    # The spell of the house rule has the place it was chosen for.
    assert "Cleric spell to prepare" not in line(allowed, "Still to choose")

    refused = await player.denied("level_up", character="Vala", spells=["sleep"])
    assert "sleep is on the Bard, Sorcerer and Wizard spell lists, not the Cleric's." in refused
    assert "in `spells`: " in refused
    raised = await player.play(
        "level_up", character="Vala", spells=["sleep"], house_rule=ANYTHING_GOES
    )
    assert "sleep" in line(raised, "Spells")


@pytest.mark.parametrize(
    ("built", "right", "wrong", "reason"),
    [
        # Any class: two cantrips and a spell, all from the one list that is named.
        (
            BROM,
            {"choices": ["magic-initiate", "magic-initiate:wizard:int:fire-bolt,light:sleep"]},
            {"choices": ["magic-initiate", "magic-initiate:cleric:wis:fire-bolt,light:bless"]},
            "fire-bolt is on the Sorcerer and Wizard spell lists, not the Cleric's.",
        ),
        (
            hero("paladin", 2),
            {"choices": ["blessed-warrior"], "spells": ["guidance", "sacred flame"]},
            {"choices": ["blessed-warrior"], "spells": ["guidance", "fire bolt"]},
            "not the Cleric's",
        ),
        (
            hero("ranger", 2),
            {"choices": ["druidic-warrior"], "spells": ["shillelagh"]},
            {"choices": ["druidic-warrior"], "spells": ["sacred flame"]},
            "sacred-flame is on the Cleric spell list, not the Druid's.",
        ),
        (
            hero("warlock", 1),
            {"choices": ["pact-of-the-tome", "tome:guidance", "tome:fire-bolt", "tome:alarm"]},
            {"spells": ["guidance"]},
            "not the Warlock's",
        ),
        (
            MIRA,
            {"choices": [*MIRA["choices"], "lineage:fire-bolt"], "spells": []},
            {"choices": [*MIRA["choices"], "lineage:guidance"]},
            "guidance is on the Cleric and Druid spell lists, not the Wizard's.",
        ),
        (
            hero("bard", 6, subclass="lore"),
            {"choices": ["discovery:fireball", "discovery:guidance"]},
            {"choices": ["discovery:hex"]},
            "hex is on the Warlock spell list, not the Cleric's, Druid's or Wizard's.",
        ),
        (
            hero("bard", 10),
            {"spells": ["fireball", "spirit guardians", "conjure animals"]},
            {"spells": ["hex"]},
            "not the Bard's, Cleric's, Druid's or Wizard's",
        ),
        (
            hero("bard", 9),
            {"spells": ["dispel magic"]},
            {"spells": ["fireball"]},
            "fireball is on the Sorcerer and Wizard spell lists, not the Bard's.",
        ),
        (
            hero("warlock", 11),
            {"choices": ["arcanum:eyebite"]},
            {"choices": ["arcanum:heal"]},
            "heal is on the Cleric and Druid spell lists, not the Warlock's.",
        ),
        (
            hero("wizard", 1),
            {"spellbook": ["shield"]},
            {"spellbook": ["bless"]},
            "bless is on the Cleric and Paladin spell lists, not the Wizard's.",
        ),
    ],
)
async def test_a_feature_takes_from_the_lists_it_names(
    player: Player, built: dict[str, Any], right: dict[str, Any], wrong: dict[str, Any], reason: str
) -> None:
    await player.begin()
    refused = await player.denied("add_character", **built | wrong)
    assert reason in refused
    await player.play("add_character", **built | right)
    await player.play(
        "add_character",
        **built | wrong,
        house_rule=ANYTHING_GOES,
        replaces="Vala" if built["name"] == "Vala" else built["name"],
    )


async def test_a_wizard_prepares_only_wizard_spells(player: Player) -> None:
    start, climb = CLIMBS["wizard"]
    await player.begin(start)
    level = {"character": "Vala"} | climb[2]
    wrong = level | {"spells": [*climb[2].get("spells", []), "cure wounds"]}
    refused = await player.denied("level_up", **wrong)
    assert "cure-wounds is on the " in refused
    assert "not the Wizard's." in refused
    raised = await player.play("level_up", **wrong, house_rule=ANYTHING_GOES)
    assert "cure-wounds" in line(raised, "Spells")


async def test_an_evoker_hears_what_limits_the_extra_spells(player: Player) -> None:
    """The page of the class lists its spells without their schools."""
    await player.begin(hero("wizard", 3, subclass="evoker"))
    asked = line(await player.play("get_campaign"), "Still to choose")
    assert "(Evocation Savant), in `spellbook` (up to level 2);" in asked


async def test_a_wizard_copies_only_wizard_spells(player: Player) -> None:
    start = CLIMBS["wizard"][0]
    await player.begin(start)
    book = start["spellbook"]
    refused = await player.denied(
        "add_character", **start | {"spellbook": [*book, "cure wounds"]}, replaces="Vala"
    )
    assert "cure-wounds is on the " in refused
    await player.play("add_character", **start | {"spellbook": [*book, "jump"]}, replaces="Vala")


@pytest.mark.parametrize(
    ("class_name", "reached", "swaps", "reason"),
    [
        ("bard", 2, {"sleep": "shield"}, "not the Bard's."),
        ("cleric", 2, {"light": "fire bolt"}, "not the Cleric's."),
        ("warlock", 12, {"circle of death": "heal"}, "not the Warlock's."),
        ("bard", 7, {"fireball": "hex"}, "not the Cleric's, Druid's or Wizard's."),
    ],
)
async def test_a_swap_stays_on_the_list(
    player: Player, class_name: str, reached: int, swaps: dict[str, str], reason: str
) -> None:
    built, climb = CLIMBS[class_name]
    spells, choices = [*built["spells"]], [*built["choices"]]
    subclass = None
    for at in range(2, reached):
        spells += climb.get(at, {}).get("spells", [])
        choices += climb.get(at, {}).get("choices", [])
        subclass = climb.get(at, {}).get("subclass", subclass)
    levels = {class_name: reached - 1}
    await player.begin(
        built | {"class_levels": levels, "spells": spells, "choices": choices, "subclass": subclass}
    )
    picks = climb.get(reached, {})
    refused = await player.denied("level_up", character="Vala", swaps=swaps, **picks)
    assert reason in refused
    raised = await player.play(
        "level_up", character="Vala", swaps=swaps, house_rule=ANYTHING_GOES, **picks
    )
    (new,) = swaps.values()
    assert new.replace(" ", "-") in raised


async def test_a_swap_leaves_the_spells_of_another_class_alone(player: Player) -> None:
    """Magic Missile is this character's Sorcerer spell, and the level is a Bard's."""
    both = hero("bard", 1, class_levels={"bard": 1, "sorcerer": 1})
    await player.begin(both | {"spells": ["sleep", "magic missile"]})
    level = {"character": "Vala", "class_name": "bard", "spells": ["bane"]}
    refused = await player.denied("level_up", **level, swaps={"magic missile": "charm person"})
    assert "magic-missile is on the Sorcerer and Wizard spell lists, not the Bard's." in refused
    assert "a Bard level trades only Bard spells" in refused
    raised = await player.play("level_up", **level, swaps={"sleep": "charm person"})
    assert {"magic-missile", "charm-person"} <= {*line(raised, "Spells").split(", ")}


async def test_a_swap_that_a_house_rule_allows_is_kept_with_the_rulings(player: Player) -> None:
    await player.begin(hero("bard", 1, spells=["sleep"]))
    level = {"character": "Vala", "spells": ["bane"], "swaps": {"sleep": "fire shield"}}
    assert "wrong level" in await player.denied("level_up", **level, house_rule=ANYTHING_GOES)
    level["swaps"] = {"sleep": "shield"}
    raised = await player.play("level_up", **level, house_rule=ANYTHING_GOES)
    assert "shield at level 2 Bard" in raised
    assert ANYTHING_GOES in await player.play("get_campaign")


async def test_a_magic_initiate_swap_stays_on_the_list_of_the_feat(player: Player) -> None:
    initiate = "magic-initiate:cleric:wis:guidance,sacred-flame:guiding-bolt"
    choices = [*BROM["choices"], "magic-initiate", initiate]
    await player.begin(BROM | {"class_levels": {"fighter": 6}, "choices": choices})
    level = {"character": "Brom", "choices": ["archery"]}
    refused = await player.denied("level_up", **level, swaps={"guiding bolt": "sleep"})
    assert "sleep is on the Bard, Sorcerer and Wizard spell lists, not the Cleric's." in refused
    await player.play("level_up", **level, swaps={"guiding bolt": "bless"})


async def test_each_of_two_magic_initiates_keeps_its_own_list(player: Player) -> None:
    choices = [
        "magic-initiate:cleric:wis:guidance,sacred-flame:bless",
        "magic-initiate:wizard:int:fire-bolt,light:sleep",
        "feat:fighter:4:magic-initiate",
        "feat:fighter:6:magic-initiate",
    ]
    await player.begin(BROM | {"class_levels": {"fighter": 6}, "choices": choices})
    level = {"character": "Brom"}
    refused = await player.denied("level_up", **level, swaps={"sleep": "guiding bolt"})
    assert "guiding-bolt is on the Cleric spell list, not the Wizard's." in refused
    refused = await player.denied("level_up", **level, swaps={"bless": "shield"})
    assert "shield is on the Sorcerer and Wizard spell lists, not the Cleric's." in refused


async def test_magical_secrets_are_no_cantrips(player: Player) -> None:
    await player.begin(hero("bard", 10, subclass="lore", spells=["light", "sleep"]))
    refused = await player.denied(
        "level_up", character="Vala", swaps={"light": "fire bolt"}, spells=["heal"]
    )
    assert "fire-bolt is on the Sorcerer and Wizard spell lists, not the Bard's." in refused


async def test_a_bard_with_magical_secrets_trades_for_the_other_lists(player: Player) -> None:
    await player.begin(hero("bard", 10, subclass="lore", spells=["sleep", "fear"]))
    raised = await player.play(
        "level_up", character="Vala", swaps={"sleep": "fireball"}, spells=["heal"]
    )
    assert "fireball" in line(raised, "Spells")


async def test_a_character_saved_before_the_lists_keeps_its_spells(
    player: Player, database: Path
) -> None:
    """Older versions took any spell. The place it was chosen for stays taken."""
    start, climb = CLIMBS["cleric"]
    await player.begin(start)
    store = Store(database)
    row = store.load(player.code)
    vala = row.campaign.characters[0]
    vala.spells = ["fire-bolt" if s == "light" else s for s in vala.spells]
    vala.spells = ["sleep" if s == "bane" else s for s in vala.spells]
    store.save(row)
    shown = await player.play("get_campaign")
    assert "sleep" in line(shown, "Spells")
    assert "for Cleric" not in line(shown, "Still to choose")
    raised = await player.play("level_up", character="Vala", **climb[2])
    assert {"sleep", "fire-bolt", "healing-word"} <= {*line(raised, "Spells").split(", ")}
    assert "for Cleric" not in line(raised, "Still to choose")


async def test_a_class_lists_its_spells_and_a_spell_its_classes(player: Player) -> None:
    text = await player.call("get_srd_entry", name="paladin")
    assert "Level 5 Paladin spells: banishing-smite" not in text
    for level in range(1, 6):
        (row,) = re.findall(rf"^Level {level} Paladin spells: (.*)$", text, re.MULTILINE)
        assert {*row.split(", ")} == on_the_lists({"paladin"}, range(level, level + 1))
    assert "Paladin cantrips" not in text
    assert "spells: " not in await player.call("get_srd_entry", name="fighter")
    text = await player.call("get_srd_entry", name="fireball")
    assert "Level 3, Evocation (Sorcerer, Wizard)" in text


async def test_with_two_classes_each_has_its_own_list(player: Player) -> None:
    """A Druid of level 1 prepares four spells, and the Cleric's five can't take a fifth."""
    await player.begin()
    druids = ["entangle", "faerie fire", "goodberry", "jump"]
    both = hero("cleric", 2, class_levels={"cleric": 2, "druid": 1})
    await player.play("add_character", **both, spells=[*druids, "bless", "cure wounds"])
    refused = await player.denied(
        "add_character", **both, spells=[*druids, "longstrider"], replaces="Vala"
    )
    assert "no room for longstrider. longstrider is on the " in refused
    assert "not the Cleric's." in refused
    levels = {"character": "Vala", "class_name": "druid"}
    refused = await player.denied("level_up", **levels, spells=["guiding bolt"])
    assert "guiding-bolt is on the Cleric spell list, not the Druid's." in refused
