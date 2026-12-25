"""Belongings, the items that exist and the ones made up for a campaign."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from dnd5e_srd_data import BundledAssetLoader
from mcp import Client

from glitnir_mcp import srd
from glitnir_mcp.server import create_server
from glitnir_mcp.store import Store

from .conftest import BROM, MIRA, Player

EMBERFANG: dict[str, Any] = {
    "name": "Emberfang",
    "description": "A black blade, warm to the touch.",
    "kind": "weapon",
    "rarity": "rare",
    "base": "longsword",
    "bonus": 1,
    "extra_damage": "1d6 fire",
}


def armor_class(text: str) -> int:
    found = re.search(r"AC (\d+)", text)
    assert found, text
    return int(found[1])


# ── belongings ───────────────────────────────────────────────────────────────


async def test_loot_leaves_hit_points_and_slots_alone(player: Player) -> None:
    await player.begin(MIRA)
    await player.play("change_hp", character="Mira", kind="damage", amount="5")
    await player.play("cast_or_use", character="Mira", spell="alarm")

    text = await player.play(
        "change_inventory", character="Mira", gain={"rope": 1, "potion of healing": 2}, gold=25.5
    )

    assert "27/32 HP" in text
    assert "level 1: 3/4" in text
    assert "potion-of-healing x2" in text
    assert "Money: 25.50 GP" in await player.play("get_campaign")


async def test_paying_and_losing_stop_at_what_is_there(player: Player) -> None:
    await player.begin(BROM)
    await player.play("change_inventory", character="Brom", gold=10)

    assert "not enough" in await player.denied("change_inventory", character="Brom", gold=-10.01)
    denied = await player.denied("change_inventory", character="Brom", lose={"javelin": 2})
    assert "has 1 javelin" in denied
    assert "Say what changes" in await player.denied("change_inventory", character="Brom")

    text = await player.play("change_inventory", character="Brom", gold=-10, lose={"javelin": 1})
    assert "javelin" not in text.splitlines()[2]
    assert "Money: 0 GP" in text


async def test_armor_put_on_at_once_is_not_said_to_be_in_the_pack(player: Player) -> None:
    await player.begin(BROM)
    new = {"gain": {"plate armor": 1}, "wear": ["plate armor"]}
    text = await player.play("change_inventory", character="Brom", **new)
    assert "Brom: gains plate-armor; puts on plate-armor in place of chain-mail" in text


async def test_a_refused_change_changes_nothing(player: Player) -> None:
    await player.begin(BROM)
    before = await player.play("get_campaign")

    await player.denied(
        "change_inventory", character="Brom", gain={"torch": 3}, gold=5, wear=["plate armor"]
    )

    assert await player.play("get_campaign") == before


async def test_found_armor_is_carried_until_it_is_worn(player: Player) -> None:
    await player.begin(BROM)
    assert armor_class(await player.play("get_campaign")) == 19

    found = await player.play("change_inventory", character="Brom", gain={"plate armor": 1})
    assert armor_class(found) == 19
    assert "not worn: plate-armor" in found

    worn = await player.play("change_inventory", character="Brom", wear=["plate armor"])
    assert armor_class(worn) == 21
    assert "not worn: chain-mail" in worn

    bare = await player.play(
        "change_inventory", character="Brom", take_off=["plate armor", "shield"]
    )
    assert armor_class(bare) == 11


async def test_armor_without_training_is_pointed_out(player: Player) -> None:
    await player.begin(MIRA)
    text = await player.play(
        "change_inventory", character="Mira", gain={"plate armor": 1}, wear=["plate armor"]
    )
    assert "without training" in text


async def test_nothing_changes_hands_in_a_fight(player: Player) -> None:
    await player.begin(BROM)
    await player.play("start_fight", monsters=["goblin warrior"])
    denied = await player.denied("change_inventory", character="Brom", gain={"torch": 1})
    assert "when it is over" in denied


async def test_a_character_added_again_keeps_what_they_own(player: Player) -> None:
    await player.begin(BROM)
    await player.play(
        "change_inventory", character="Brom", gain={"plate armor": 1, "rope": 1}, gold=40
    )
    level_six = {k: v for k, v in BROM.items() if k != "equipment"} | {
        "class_levels": {"fighter": 6},
        "replaces": "Brom",
    }

    sheet = await player.sheet(**level_six)

    assert "rope" in sheet
    assert "not worn: plate-armor" in sheet
    assert "Money: 40 GP" in sheet


# ── magic items at work ──────────────────────────────────────────────────────


async def test_a_worn_magic_item_counts_once_attuned(player: Player) -> None:
    await player.begin(BROM)
    held = await player.play(
        "change_inventory",
        character="Brom",
        gain={"ring of protection": 1, "amulet of health": 1},
    )
    assert armor_class(held) == 19

    attuned = await player.play(
        "change_inventory",
        character="Brom",
        attuned_items=["ring of protection", "amulet of health"],
    )
    assert armor_class(attuned) == 20
    # Constitution 15 becomes 19: two more Hit Points for each of 5 levels.
    assert "44/54 HP" in attuned
    save = await player.play("make_check", character="Brom", kind="saving_throw", name="wisdom")
    assert re.search(r"d20 \d+ \+2\b", save)  # Wisdom +1, the ring +1

    gone = await player.play(
        "change_inventory", character="Brom", lose={"ring of protection": 1, "amulet of health": 1}
    )
    assert armor_class(gone) == 19
    assert "44/44 HP" in gone
    assert "Attuned" not in gone


async def test_attunement_has_the_rules_limits(player: Player) -> None:
    await player.begin(BROM)
    rings = ["ring of protection", "cloak of protection", "amulet of health", "luckstone"]
    rings[3] = "stone of good luck luckstone"
    await player.play("change_inventory", character="Brom", gain=dict.fromkeys(rings, 1))

    assert "no more than 3" in await player.denied(
        "change_inventory", character="Brom", attuned_items=rings
    )
    assert "does not require attunement" in await player.denied(
        "change_inventory", character="Brom", attuned_items=["longsword"]
    )


async def test_bracers_of_defense_need_no_armor(player: Player) -> None:
    await player.begin(BROM)
    text = await player.play(
        "change_inventory",
        character="Brom",
        gain={"bracers of defense": 1},
        attuned_items=["bracers of defense"],
    )
    assert armor_class(text) == 19
    bare = await player.play(
        "change_inventory", character="Brom", take_off=["chain mail", "shield"]
    )
    assert armor_class(bare) == 13


async def test_an_item_that_leaves_a_choice_open_says_so(player: Player) -> None:
    await player.begin(BROM)
    text = await player.play("change_inventory", character="Brom", gain={"ring of resistance": 1})
    assert "not all of it is applied for you" in text
    assert "Resistant" not in await player.play("get_campaign")


# ── the items there are ──────────────────────────────────────────────────────


async def test_browsing_by_kind_rarity_and_price(player: Player) -> None:
    await player.begin()
    text = await player.play("find_items", kind="potion", max_price_gp=50)
    assert "Potion of Healing: potion, common" in text
    assert "Greater" not in text

    assert "Staff of Fire" in await player.play("find_items", kind="staff")
    assert "Spell Scroll" in await player.play("find_items", kind="scroll")
    assert "more fit" in await player.play("find_items", kind="wondrous")
    assert "You regain 2d4 + 2" in await player.play("find_items", query="Potion of Healing")
    assert "No item fits" in await player.play("find_items", query="lightsaber")


async def test_every_srd_item_can_be_read_and_carried(player: Player) -> None:
    slugs = BundledAssetLoader().list_slugs("items")
    for start in range(0, len(slugs), 30):
        some = dict.fromkeys(slugs[start : start + 30], 1)
        await player.begin(BROM | {"equipment": []})
        text = await player.play("change_inventory", character="Brom", gain=some)
        assert not [slug for slug in some if srd.shown(slug) not in text]
        await player.play("start_fight", monsters=["goblin warrior"])
        await player.play("end_fight")
    for slug in slugs:
        assert f"({srd.shown(slug)})" in await player.play("find_items", query=slug)


# ── items made for a campaign ────────────────────────────────────────────────


async def test_a_made_weapon_rolls_its_own_dice_and_survives_a_restart(
    player: Player, database: Path, dice: Callable[[int], None]
) -> None:
    await player.begin(BROM)
    made = await player.play("create_item", **EMBERFANG)
    assert "1d8 slashing plus 1d6 fire" in made
    assert "4,015 GP" in made
    assert "not from the SRD" in made
    await player.play("change_inventory", character="Brom", gain={"emberfang": 1})

    dice(4)
    await player.play("start_fight", monsters=["ogre"], distance_ft=5)
    story = ""
    async with Client(create_server(Store(database))) as client:
        later = Player(client)
        later.code = player.code
        for _ in range(4):
            story += await later.play(
                "fight_action",
                action="attack",
                character="Brom",
                weapon="Emberfang",
                targets=["Ogre 1"],
            )
            if "fire" in story:
                break
    assert re.search(r"takes \d+ slashing damage", story)
    assert re.search(r"takes \d+ fire damage|\d+ fire", story)


async def test_an_item_is_named_in_any_language(player: Player) -> None:
    await player.begin(BROM)
    for name in ("Poção Ácida", "Poção Ácido", "霜の剣"):
        made = await player.play("create_item", **EMBERFANG | {"name": name})
        assert made.startswith(f"Made: {name} (")
        gained = await player.play("change_inventory", character="Brom", gain={name: 1})
        assert f"{name.casefold().replace(' ', '-')} (homebrew)" in gained


async def test_a_made_ring_changes_the_sheet_and_the_fight(player: Player) -> None:
    await player.begin(BROM)
    await player.play(
        "create_item",
        name="Ogre's Ring",
        description="Iron, and too big.",
        kind="ring",
        rarity="uncommon",
        ability_scores={"str": 21},
        ac_bonus=1,
        resistances=["Fire"],
    )
    text = await player.play("change_inventory", character="Brom", gain={"Ogre's Ring": 1})
    assert armor_class(text) == 20

    sheet = await player.play("get_campaign")
    assert "Strength 21 (+5)" in sheet
    assert "Resistant to: fire" in sheet
    assert "read one with find_items): Ogre's Ring" in sheet
    hurt = await player.play(
        "change_hp", character="Brom", kind="damage", amount="10", damage_type="fire"
    )
    assert "takes 5 fire" in hurt


async def test_a_made_potion_heals_and_is_gone(player: Player) -> None:
    await player.begin(BROM)
    await player.play(
        "create_item",
        name="Red Tonic",
        description="Smells of rust.",
        kind="potion",
        rarity="uncommon",
        heals="4d4 + 4",
        single_use=True,
    )
    await player.play("change_inventory", character="Brom", gain={"red tonic": 2})
    await player.play("change_hp", character="Brom", kind="damage", amount="40")

    await player.play("start_fight", monsters=["zombie"], distance_ft=60)
    drunk = await player.play("fight_action", action="use_item", character="Brom", item="red tonic")
    assert re.search(r"Brom regains \d+ HP|heals", drunk), drunk
    ended = await player.play("end_fight")
    assert "Used up: red-tonic" in ended

    text = await player.play("cast_or_use", character="Brom", item="Red Tonic")
    assert "Regain 4d4+4" in text
    assert "red-tonic" not in await player.play("get_campaign")


async def test_a_made_rod_casts_and_recharges_at_dawn(
    player: Player, dice: Callable[[int], None]
) -> None:
    dice(1)
    await player.begin(BROM)
    await player.play(
        "create_item",
        name="Storm Rod",
        description="It hums.",
        kind="rod",
        rarity="rare",
        casts="fireball",
        charges=1,
    )
    await player.play("change_inventory", character="Brom", gain={"storm rod": 1})
    await player.play("start_fight", monsters=["ogre"], distance_ft=60, surprised="foes")
    text = await player.play(
        "fight_action",
        action="use_item",
        character="Brom",
        item="storm rod",
        targets=["Ogre 1"],
    )
    assert "vs DC 15" in text
    await player.play("end_fight")

    assert "no uses left" in await player.denied("cast_or_use", character="Brom", item="storm rod")
    await player.play("take_rest", kind="long")
    assert "0 left" in await player.play("cast_or_use", character="Brom", item="storm rod")


async def test_a_spell_bonus_reaches_the_save_dc(player: Player) -> None:
    await player.begin(MIRA)
    await player.play(
        "create_item",
        name="Glass Eye",
        description="It blinks.",
        kind="wondrous",
        rarity="rare",
        spell_bonus=2,
    )
    await player.play("change_inventory", character="Mira", gain={"glass eye": 1})
    await player.play("start_fight", monsters=["ogre"], distance_ft=60, surprised="foes")
    text = await player.play(
        "fight_action",
        action="cast_spell",
        character="Mira",
        spell="fireball",
        targets=["Ogre 1"],
    )
    assert "vs DC 16" in text  # 8, Proficiency Bonus 3, Intelligence 3, the eye 2


async def test_two_campaigns_keep_their_items_apart(player: Player) -> None:
    await player.begin(BROM)
    await player.play("create_item", **EMBERFANG)
    first = player.code
    await player.begin(BROM)
    assert "no item called" in await player.denied(
        "change_inventory", character="Brom", gain={"emberfang": 1}
    )
    await player.play("create_item", **EMBERFANG | {"extra_damage": "2d8 cold"})
    assert "2d8 cold" in await player.play("find_items", query="emberfang")
    player.code = first
    assert "1d6 fire" in await player.play("find_items", query="emberfang")
    assert "no entry called" in await player.refused(
        "get_srd_entry", name="emberfang", category="items"
    )


async def test_an_item_nobody_has_can_be_removed(player: Player) -> None:
    await player.begin(BROM)
    await player.play("create_item", **EMBERFANG)
    await player.play("change_inventory", character="Brom", gain={"emberfang": 1})
    denied = await player.denied("remove_creation", kind="item", name="Emberfang")
    assert "Brom has Emberfang. Take it from them with change_inventory first" in denied
    await player.play("change_inventory", character="Brom", lose={"emberfang": 1})
    removed = await player.play("remove_creation", kind="item", name="Emberfang (homebrew)")
    assert removed == "Removed Emberfang from this campaign."
    assert "no item called" in await player.denied("remove_creation", kind="item", name="emberfang")
    assert "Longsword is an SRD item" in await player.denied(
        "remove_creation", kind="item", name="longsword"
    )
    assert "Homebrew" not in await player.play("get_campaign")


async def test_the_same_name_corrects_an_item(player: Player) -> None:
    await player.begin(BROM)
    armor = {"name": "Dusk Mail", "description": "Black.", "kind": "armor", "rarity": "rare"}
    await player.play("create_item", **armor, base="chain mail", bonus=1)
    await player.play(
        "change_inventory", character="Brom", gain={"dusk mail": 1}, wear=["dusk mail"]
    )
    assert armor_class(await player.play("get_campaign")) == 20

    changed = await player.play("create_item", **armor, base="chain mail", bonus=3)
    assert changed.startswith("Changed")
    assert armor_class(await player.play("get_campaign")) == 22

    await player.play("start_fight", monsters=["goblin warrior"])
    denied = await player.denied("create_item", **armor, base="chain mail")
    assert "during a fight" in denied


@pytest.mark.parametrize(
    ("choices", "reason"),
    [
        ({"name": "Longsword"}, "an SRD item already"),
        *(
            ({"name": name}, "an SRD item already")
            for name in (
                "Spellbook",
                "Arcane Focus (Crystal)",
                "Druidic Focus (Quarterstaff)",
                "Holy Symbol (Amulet)",
                "Handaxes",
                "Javelins",
                "Arrow",
                "Artisan's Tools",
                "Musical Instrument",
                "Gaming Set",
            )
        ),
        ({"name": "???"}, "letters"),
        ({"name": "\u0338 \u0338"}, "letters"),
        ({"base": None}, "Name the ordinary weapon"),
        ({"base": "flame tongue"}, "not an ordinary weapon"),
        ({"base": "chain mail"}, "not an ordinary weapon"),
        ({"base": "weapon +1, +2, or +3"}, "SRD has no item|not an ordinary"),
        ({"extra_damage": "lots"}, "such as 1d6 fire"),
        ({"extra_damage": "1d6 sparkly"}, "no damage type"),
        ({"resistances": ["sadness"]}, "no damage type"),
        ({"ability_scores": {"luck": 20}}, "no ability"),
        ({"heals": "all"}, "such as 2d4"),
        ({"heals": "2d4"}, "how often"),
        ({"heals": "2d4", "casts": "light", "charges": 1}, "not both"),
        ({"single_use": True, "charges": 3}, "no charges"),
        ({"single_use": True, "ac_bonus": 1}, "lasting bonus"),
        ({"kind": "ring"}, "Leave it out"),
        ({"kind": "ring", "base": None}, "is for a weapon or armor"),
        ({"kind": "ring", "base": None, "bonus": 0}, "is for a weapon"),
    ],
)
async def test_an_item_that_makes_no_sense_is_refused(
    player: Player, choices: dict[str, Any], reason: str
) -> None:
    await player.begin()
    arguments = {k: v for k, v in (EMBERFANG | choices).items() if v is not None}
    assert re.search(reason, await player.denied("create_item", **arguments))
