"""An account's homebrew in all its campaigns, over real HTTP: who sees it, and what a change
in one campaign does to the others."""

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import threading
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from glitnir_mcp.campaign import Campaign
from glitnir_mcp.errors import GameError
from glitnir_mcp.homebrew import add_monster
from glitnir_mcp.monsters import CustomMonster
from glitnir_mcp.store import Store
from tests.conftest import BROM, MIRA, Player, code_in
from tests.test_accounts import (  # noqa: F401  # two are fixtures
    Glitnir,
    _cli,
    _free_port,
    _sign_in_service,
    glitnir,
    service,
)
from tests.test_items import EMBERFANG, armor_class
from tests.test_monsters import FROST_WOLF

_SRD = "Source: System Reference Document 5.2"
_REST = "What isn't marked homebrew is from the System Reference Document 5.2"
_BELL = {"description": "It rings.", "kind": "gear", "rarity": "common"}
_MAIL = {
    "name": "Dusk Mail",
    "description": "Black.",
    "kind": "armor",
    "rarity": "rare",
    "base": "chain mail",
}
# Makes the database one of the version that kept no homebrew on accounts, and had no pages.
_BEFORE_LIBRARIES = """
DROP TABLE homebrew;
DROP INDEX campaigns_by_page;
ALTER TABLE campaigns DROP COLUMN page;
ALTER TABLE campaigns DROP COLUMN shared;
DROP TABLE sessions;
PRAGMA user_version = 1;
"""


async def _another_story(player: Player, name: str, *characters: dict[str, Any]) -> str:
    """Begin a campaign beside the one there is, and go on in it."""
    player.code = code_in(await player.call("start_campaign", name=name))
    for character in characters:
        await player.play("add_character", **character)
    return player.code


# ── who sees it ──────────────────────────────────────────────────────────────


async def test_homebrew_works_in_every_campaign_of_its_account(glitnir: Glitnir) -> None:  # noqa: F811
    async with glitnir.player("user_shares") as player:
        await player.begin()
        made = await player.play("create_item", **EMBERFANG)
        assert made.endswith("kept on the player's account too: their other campaigns can use it.")
        await player.play("create_monster", **FROST_WOLF, hit_points=50)

        await _another_story(player, "Second", BROM)
        assert "Homebrew" not in await player.play("get_campaign")
        read = await player.play("find_items", query="emberfang")
        assert "Homebrew: the player's own, not from the SRD." in read
        assert "from another of the player's campaigns. change_inventory brings it" in read
        assert "start_fight brings it" in await player.play("find_monsters", query="Frost Wolf")

        # A check uses it and changes nothing.
        checked = await player.play(
            "make_check", character="frost wolf", kind="skill", name="stealth", dc=10
        )
        assert "Frost Wolf is homebrew, from another of the player's campaigns." in checked
        assert "Homebrew" not in await player.play("get_campaign")

        gained = await player.play(
            "change_inventory",
            character="Brom",
            gain={"Emberfang (homebrew, another campaign)": 1},
        )
        assert "emberfang (homebrew)" in gained
        assert "Emberfang comes from another of the player's campaigns" in gained
        text = await player.play("start_fight", monsters=["frost wolf"])
        assert "Frost Wolf comes from another of the player's campaigns" in text
        await player.play("end_fight")
        # From now on it is this campaign's own.
        text = await player.play("start_fight", monsters=["frost wolf"])
        assert "another of the player's campaigns" not in text
        shown = await player.play("get_campaign")
        assert "Homebrew items (read one with find_items): Emberfang." in shown
        assert "Homebrew monsters (read one with find_monsters): Frost Wolf." in shown
        assert "Frost Wolf 1" in shown
        assert "another" not in await player.play("find_items", query="emberfang")

        await _another_story(player, "Third")
        ready = BROM | {"equipment": ["emberfang", "chain mail"]}
        text = await player.sheet(**ready)
        assert "emberfang (homebrew)" in text
        assert "Ask the player whether it belongs in this story." in text


async def test_nobody_else_sees_homebrew(glitnir: Glitnir) -> None:  # noqa: F811
    async with glitnir.player("user_makes") as maker, glitnir.player("user_looks") as other:
        await maker.begin()
        await maker.play("create_item", **EMBERFANG)
        await maker.play("create_monster", **FROST_WOLF)
        await other.begin(BROM)
        answers = [
            await other.play("get_campaign"),
            *[await other.play("find_items", query=q) for q in ("emberfang", "warm to the touch")],
            await other.play("find_items", source="homebrew"),
            await other.play("find_items", kind="weapon"),
            await other.play("find_monsters", query="frost wolf"),
            await other.play("find_monsters", source="homebrew"),
            await other.denied("change_inventory", character="Brom", gain={"emberfang": 1}),
            await other.denied("add_character", **MIRA | {"equipment": ["emberfang"]}),
            await other.denied("start_fight", monsters=["frost wolf"]),
            await other.denied(
                "make_check", character="frost wolf", kind="skill", name="stealth", dc=10
            ),
            await other.denied("remove_creation", kind="item", name="emberfang"),
            await other.denied("remove_creation", kind="monster", name="frost wolf"),
            await other.call("search_srd", query="emberfang"),
            await maker.call("search_srd", query="emberfang"),
            await maker.refused("get_srd_entry", name="frost wolf"),
        ]
        for text in answers:
            assert "Emberfang" not in text
            assert "Frost Wolf" not in text
            assert "(homebrew" not in text
        # The same names are free for the other account, and stay two things.
        assert (await other.play("create_item", **EMBERFANG | {"bonus": 3})).startswith("Made")
        assert "+1 to attack" in await maker.play("find_items", query="emberfang")
        assert "Removed" in await other.play("remove_creation", kind="item", name="emberfang")
        kept = json.loads(_cli(glitnir.data, "--export-account", "user_makes").stdout)["homebrew"]
        assert [made["name"] for made in kept["items"]] == ["Emberfang"]


async def test_lists_tell_homebrew_from_the_srd(glitnir: Glitnir) -> None:  # noqa: F811
    async with glitnir.player("user_lists") as player:
        await player.begin()
        await player.play("create_item", **EMBERFANG)
        await _another_story(player, "Second")
        only_srd = await player.play("find_items", query="dagger")
        assert _SRD in only_srd
        assert _REST not in only_srd
        await player.play("create_item", **EMBERFANG | {"name": "Frostfang"})

        every = await player.play("find_items", kind="weapon")
        assert every.startswith("- Frostfang (homebrew): weapon, rare")
        assert "Among them, from the player's other campaigns: Emberfang.\n" in every
        assert _REST in every
        fangs = await player.play("find_items", query="fang")
        assert "- Emberfang (homebrew, another campaign): weapon, rare" in fangs
        assert _SRD not in fangs

        srd_alone = await player.play("find_items", kind="weapon", source="srd")
        assert "fang" not in srd_alone
        assert _SRD in srd_alone
        made_alone = await player.play("find_items", source="homebrew")
        assert re.findall(r"^- (\w+)", made_alone, re.M) == ["Frostfang", "Emberfang"]
        assert "Reference Document" not in made_alone
        assert "Homebrew" not in await player.play("find_monsters", source="srd", query="wolf")


async def test_other_stories_take_no_place_from_the_srd(glitnir: Glitnir) -> None:  # noqa: F811
    async with glitnir.player("user_seeks") as player:
        await player.begin()
        burning = {"description": "A blade that burns with fire.", "extra_damage": "1d6 fire"}
        for name in ("Emberblade", "Fire Sword", "Ash Edge", "Cinder", "Scorch"):
            await player.play("create_item", **EMBERFANG | burning | {"name": name})
        first = player.code
        await _another_story(player, "Second")
        for query in ("burning blade", "a blade that burns", "fire sword that glows", "sword"):
            srd_alone = await player.play("find_items", query=query, source="srd")
            every = await player.play("find_items", query=query)
            assert every.startswith(f"{srd_alone}\nFrom the player's other campaigns:\n- ")
            assert "(homebrew, another campaign): weapon" in every.removeprefix(srd_alone)
        # The best few alone, or all that have the name.
        every = await player.play("find_items", query="a blade that burns")
        assert every.count("another campaign)") == 3
        every = await player.play("find_items", query="emberblde")
        assert every.count("another campaign)") == 1
        assert "- Emberblade (homebrew, another campaign)" in every
        assert "other campaigns" not in await player.play("find_items", query="healing potion")
        # Where they were made, they stand in one order with the SRD's.
        player.code = first
        assert "other campaigns" not in await player.play("find_items", query="burning blade")


async def test_a_wrong_name_leads_to_the_srd_first(glitnir: Glitnir) -> None:  # noqa: F811
    async with glitnir.player("user_guesses") as player:
        await player.begin(BROM)
        before = await player.denied("start_fight", monsters=["goblin"])
        meant = re.search(r"Did you mean (.+)\?", before)
        assert meant
        for letter in "abcdefgh":
            await player.play(
                "create_monster", **FROST_WOLF | {"name": f"Goblin {letter.upper()}{letter}"}
            )
        await _another_story(player, "Second", BROM)
        text = await player.denied("start_fight", monsters=["goblin"])
        assert f"Did you mean {meant[1]}, goblin-" in text
        assert text.count("(homebrew)") == 4


async def test_a_part_of_a_name_means_who_is_in_the_fight(glitnir: Glitnir) -> None:  # noqa: F811
    async with glitnir.player("user_short") as player:
        await player.begin()
        await player.play("create_monster", name="Captain", description="Old.", based_on="commoner")
        await _another_story(player, "Second", BROM)
        await player.play("start_fight", monsters=["bandit captain"])
        check = {"character": "captain", "kind": "ability", "name": "charisma", "dc": 10}
        text = await player.play("make_check", **check)
        assert "Bandit Captain 1" in text
        assert "stat block alone" not in text


async def test_a_name_is_found_as_the_lists_print_it(glitnir: Glitnir) -> None:  # noqa: F811
    async with glitnir.player("user_long") as player:
        await player.begin()
        longest = "Emberfang " * 8
        await player.play("create_item", **EMBERFANG | {"name": longest.strip()})
        await _another_story(player, "Second", BROM)
        listed = await player.play("find_items", source="homebrew", kind="weapon")
        name = f"{longest.strip()} (homebrew, another campaign)"
        assert longest.strip() in listed
        assert "It is from another" in await player.play("find_items", query=name)
        assert "gains" in await player.play("change_inventory", character="Brom", gain={name: 1})


# ── a change in one campaign ─────────────────────────────────────────────────


async def test_two_versions_of_one_thing_never_replace_each_other(glitnir: Glitnir) -> None:  # noqa: F811
    async with glitnir.player("user_drafts") as player:
        await player.begin(BROM)
        await player.play("create_item", **_MAIL, bonus=1)
        await player.play("create_monster", **FROST_WOLF, hit_points=50)
        first = player.code
        second = await _another_story(player, "Second", BROM)
        await player.play("change_inventory", character="Brom", gain={"dusk mail": 1})
        await player.play("start_fight", monsters=["frost wolf"])
        await player.play("end_fight")

        # The account follows the first campaign, and the second falls behind.
        player.code = first
        text = await player.play("create_item", **_MAIL, bonus=3)
        assert "It is changed on the player's account too." in text
        await player.play("create_monster", **FROST_WOLF, hit_points=70)
        player.code = second
        alone = "from another campaign, and keeps it. This one is for this campaign alone."
        text = await player.play("create_item", **_MAIL, bonus=2)
        assert f"The player's account has a different Dusk Mail, {alone}" in text
        text = await player.play("create_monster", **FROST_WOLF, hit_points=60)
        assert f"The player's account has a different Frost Wolf, {alone}" in text

        player.code = first
        await player.call("delete_campaign", campaign=first, name="The Sunken Keep")
        player.code = second
        await player.play("change_inventory", character="Brom", lose={"dusk mail": 1})
        text = await player.play("remove_creation", kind="item", name="dusk mail")
        assert "keeps a different Dusk Mail, from another campaign: find_items shows it" in text
        text = await player.play("remove_creation", kind="monster", name="frost wolf")
        assert "keeps a different Frost Wolf, from another campaign: find_monsters" in text
        assert "AC 19" in await player.play("find_items", query="dusk mail")
        assert "HP 70" in await player.play("find_monsters", query="frost wolf")

        # Once more takes the account's.
        for kind, name in (("item", "dusk mail"), ("monster", "frost wolf")):
            removed = await player.play("remove_creation", kind=kind, name=name)
            assert "from the player's account. This campaign didn't have it." in removed
        for tool in ("find_items", "find_monsters"):
            assert " fits. " in await player.play(tool, source="homebrew")


async def test_a_version_from_the_account_is_taken_over_by_making_it_again(
    glitnir: Glitnir,  # noqa: F811
) -> None:
    async with glitnir.player("user_takes") as player:
        await player.begin()
        first = player.code
        await player.play("create_item", **EMBERFANG)
        second = await _another_story(player, "Second", BROM)
        await player.play("change_inventory", character="Brom", gain={"emberfang": 1})
        player.code = first
        await player.play("create_item", **EMBERFANG | {"bonus": 2})
        player.code = second
        text = await player.play("create_item", **EMBERFANG | {"bonus": 2})
        assert "It is changed on the player's account too." in text
        # They are one again, so the account follows this campaign too.
        text = await player.play("create_item", **EMBERFANG | {"bonus": 3})
        assert "It is changed on the player's account too." in text


async def test_an_item_and_a_monster_may_share_a_name(glitnir: Glitnir) -> None:  # noqa: F811
    async with glitnir.player("user_shares_a_name") as player:
        await player.begin()
        await player.play("create_item", **EMBERFANG)
        await player.play("create_monster", **FROST_WOLF | {"name": "Emberfang"})
        await player.play("remove_creation", kind="item", name="emberfang")
        await _another_story(player, "Second")
        assert "Emberfang" in await player.play("find_monsters", source="homebrew")
        assert "No item fits" in await player.play("find_items", source="homebrew")
        await player.play("remove_creation", kind="monster", name="emberfang")
        assert "No monster fits" in await player.play("find_monsters", source="homebrew")


async def test_armor_in_the_pack_is_owned_too(glitnir: Glitnir) -> None:  # noqa: F811
    async with glitnir.player("user_packs") as player:
        await player.begin()
        await player.play("create_item", **_MAIL)
        first = player.code
        second = await _another_story(player, "Second", BROM)
        await player.play("change_inventory", character="Brom", gain={"dusk mail": 1})
        player.code = first
        await player.play("remove_creation", kind="item", name="dusk mail")
        player.code = second
        assert "Brom has Dusk Mail" in await player.denied(
            "remove_creation", kind="item", name="dusk mail"
        )
        worn = await player.play("change_inventory", character="Brom", wear=["dusk mail"])
        assert "puts on dusk-mail (homebrew)" in worn


async def test_what_the_srd_lost_keeps_no_name_from_the_player(glitnir: Glitnir) -> None:  # noqa: F811
    async with glitnir.player("user_lost") as player:
        await player.begin()
        await player.play("create_item", **EMBERFANG)
        await player.play("create_monster", **FROST_WOLF)
        with closing(sqlite3.connect(glitnir.data / "campaigns.db", autocommit=True)) as db:
            db.execute(
                "UPDATE homebrew SET state = json_set(state, "
                "iif(kind = 'items', '$.base', '$.based_on'), 'lost-one') "
                "WHERE owner = 'user_lost'"
            )
        await _another_story(player, "Second")
        for tool, made in (("create_item", EMBERFANG), ("create_monster", FROST_WOLF)):
            text = await player.play(tool, **made)
            assert text.startswith("Made")
            assert "kept on the player's account too" in text
        await _another_story(player, "Third")
        assert "+1 to attack" in await player.play("find_items", query="emberfang")


async def test_a_change_elsewhere_leaves_a_hero_and_a_fight_as_they_were(tmp_path: Path) -> None:
    port = _free_port()
    with _sign_in_service(f"http://127.0.0.1:{port}/mcp") as accounts:
        server = Glitnir(port, tmp_path, accounts)
        with server.running():
            async with server.player("user_a") as player:
                await player.begin()
                first = player.code
                await player.play("create_item", **_MAIL, bonus=1)
                await player.play("create_monster", **FROST_WOLF, hit_points=500)

                second = await _another_story(player, "Second", BROM)
                await player.play(
                    "change_inventory",
                    character="Brom",
                    gain={"dusk mail": 1},
                    wear=["dusk mail"],
                )
                await player.play("start_fight", monsters=["frost wolf"])
                before = await player.play("get_campaign")
                assert armor_class(before) == 20

                player.code = first
                changed = await player.play("create_item", **_MAIL, bonus=3)
                assert changed.startswith("Changed")
                assert "Another campaign that has it keeps it as it was." in changed
                await player.play("create_monster", **FROST_WOLF, hit_points=7)
                player.code = second
                assert await player.play("get_campaign") == before

                player.code = first
                await player.play("remove_creation", kind="item", name="dusk mail")
                removed = await player.play("remove_creation", kind="monster", name="frost wolf")
                assert "Another campaign that has it keeps it." in removed
                assert "No item fits" in await player.play("find_items", source="homebrew")
        with server.running():
            async with server.player("user_a") as player:
                player.code = second
                assert await player.play("get_campaign") == before
                played = await player.play("fight_action", action="end_turn")
                assert "Frost Wolf 1's turn begins" in played


async def test_a_name_from_another_campaign_is_not_overwritten(glitnir: Glitnir) -> None:  # noqa: F811
    async with glitnir.player("user_twice") as player:
        await player.begin()
        await player.play("create_item", **EMBERFANG)
        await player.play("create_monster", **FROST_WOLF, hit_points=50)
        first = player.code
        await _another_story(player, "Second", BROM)
        cold = EMBERFANG | {"extra_damage": "2d8 cold"}
        text = await player.denied("create_item", **cold)
        assert "already has a homebrew item called Emberfang, from another campaign" in text
        assert "To use it here, call change_inventory." in text
        text = await player.denied("create_monster", **FROST_WOLF)
        assert "To use it here, call start_fight." in text
        assert "1d6 fire" in await player.play("find_items", query="emberfang")

        await player.play("remove_creation", kind="item", name="emberfang")
        assert "no item called" in await player.denied(
            "change_inventory", character="Brom", gain={"emberfang": 1}
        )
        assert (await player.play("create_item", **cold)).startswith("Made")
        # The first campaign still has its own.
        player.code = first
        assert "1d6 fire" in await player.play("find_items", query="emberfang")


async def test_homebrew_outlives_its_campaign(glitnir: Glitnir) -> None:  # noqa: F811
    async with glitnir.player("user_ends") as player:
        await player.begin()
        await player.play("create_item", **EMBERFANG)
        text = await player.play("delete_campaign", name="The Sunken Keep")
        assert "Homebrew stays on the player's account" in text
        await player.begin(BROM)
        await player.play("change_inventory", character="Brom", gain={"emberfang": 1})
        # The dead still have what they had.
        await player.play("change_hp", character="Brom", kind="damage", amount="500")
        assert "Brom has Emberfang" in await player.denied(
            "remove_creation", kind="item", name="emberfang"
        )


async def test_an_account_and_a_campaign_keep_a_hundred_items(glitnir: Glitnir) -> None:  # noqa: F811
    async with glitnir.player("user_smith") as player:
        await player.begin()
        for number in range(60):
            await player.play("create_item", name=f"Bell {number}", **_BELL)
        first = player.code
        second = await _another_story(player, "Second", BROM)
        await player.play("create_item", name="Bell 60", **_BELL)
        token = glitnir.service.token("user_smith")
        rest = await asyncio.gather(
            *(
                glitnir.post(
                    "create_item", token, campaign=player.code, name=f"Bell {number}", **_BELL
                )
                for number in range(61, 103)
            )
        )
        texts = [answer.json()["result"]["content"][0]["text"] for answer in rest]
        assert sum(text.startswith("Made") for text in texts) == 39
        full = [text for text in texts if "Nothing was made" in text]
        assert len(full) == 3
        assert "This account has 100 homebrew items, and the most is 100." in full[0]
        assert "find_items with source homebrew lists them, and remove_creation removes" in full[0]

        listed = await player.play("find_items", source="homebrew")
        assert "75 more fit" in listed
        assert re.search(r"from the player's other campaigns: (Bell \d+, ){24}Bell \d+ and", listed)
        # Changing one is no new one, and a monster takes none of their places.
        changed = await player.play("create_item", **_BELL | {"rarity": "rare"}, name="Bell 60")
        assert changed.startswith("Changed")
        await player.play("create_monster", **FROST_WOLF)
        await player.play("remove_creation", kind="item", name="Bell 0")
        await player.play("create_item", name="Gong", **_BELL)

        # The second campaign takes in the 59 bells of the first that are left, and is full.
        for some in (range(1, 30), range(30, 60)):
            gain = {f"Bell {number}": 1 for number in some}
            await player.play("change_inventory", character="Brom", gain=gain)
        player.code = first
        await player.play("remove_creation", kind="item", name="Bell 1")
        await player.play("create_item", name="Tocsin", **_BELL)
        player.code = second
        denied = await player.denied("change_inventory", character="Brom", gain={"Tocsin": 1})
        assert "Nothing was changed. A campaign holds 100 homebrew items." in denied
        assert "tocsin" not in await player.play("get_campaign")


async def test_a_campaign_without_an_account_keeps_a_hundred_of_each(player: Player) -> None:
    await player.begin()
    for number in range(100):
        await player.play("create_item", name=f"Bell {number}", **_BELL)
        await player.play("create_monster", **FROST_WOLF | {"name": f"Wolf {number}"})
    text = await player.denied("create_item", name="Gong", **_BELL)
    assert "A campaign holds 100 homebrew items." in text
    text = await player.denied("create_monster", **FROST_WOLF)
    assert "A campaign holds 100 homebrew monsters." in text
    assert (await player.play("create_item", name="Bell 7", **_BELL)).startswith("Changed")


async def test_a_fight_brings_no_monster_into_a_full_campaign(glitnir: Glitnir) -> None:  # noqa: F811
    async with glitnir.player("user_zoo") as player:
        await player.begin()
        for number in range(100):
            await player.play("create_monster", **FROST_WOLF | {"name": f"Wolf {number}"})
        first = player.code
        second = await _another_story(player, "Second", BROM)
        for start in range(0, 100, 8):
            foes = [f"wolf {number}" for number in range(start, min(start + 8, 100))]
            await player.play("start_fight", monsters=foes, distance_ft=60)
            await player.play("end_fight")
        player.code = first
        await player.play("remove_creation", kind="monster", name="wolf 0")
        await player.play("create_monster", **FROST_WOLF)
        player.code = second
        text = await player.denied("start_fight", monsters=["frost wolf"])
        assert "Nothing was changed. A campaign holds 100 homebrew monsters." in text


def test_the_slower_of_two_calls_leaves_the_account_alone(database: Path) -> None:
    """Two servers on one file, as each has a store of its own."""
    one, two = Store(database), Store(database)
    code = one.create(Campaign(name="Race"), "user_race")
    fast, slow = one.load(code, "user_race"), two.load(code, "user_race")
    one.save(fast)
    wolf = CustomMonster(slug="frost-wolf", name="Frost Wolf", description="", based_on="wolf")
    add_monster(slow.campaign, slow.library, wolf)
    with pytest.raises(GameError, match="Another call changed this campaign first"):
        two.save(slow, made=wolf)
    assert json.loads(one.export_account("user_race"))["homebrew"]["monsters"] == []


# ── a file from before ───────────────────────────────────────────────────────


async def test_what_was_made_before_goes_on_its_owners_account(tmp_path: Path) -> None:
    port = _free_port()
    file = tmp_path / "campaigns.db"
    with _sign_in_service(f"http://127.0.0.1:{port}/mcp") as accounts:
        server = Glitnir(port, tmp_path, accounts)
        with server.running():
            async with server.player("user_a") as player, server.player("user_b") as other:
                old = await _another_story(player, "Old", BROM)
                await player.play("create_item", **_MAIL, bonus=1)
                await player.play("create_monster", **FROST_WOLF, hit_points=500)
                await player.play(
                    "change_inventory",
                    character="Brom",
                    gain={"dusk mail": 1},
                    wear=["dusk mail"],
                )
                await player.play("start_fight", monsters=["frost wolf"])
                # The version before had no pages.
                before = (await player.play("get_campaign")).split("\nThe map, live: ")[0]
                await asyncio.sleep(1.1)  # a campaign's time is kept to the second
                new = await _another_story(player, "New")
                await other.begin()
        with closing(sqlite3.connect(file, autocommit=True)) as db:
            # As the version before saved it: no libraries, and an item for each campaign.
            db.executescript(_BEFORE_LIBRARIES)
            [(state,)] = db.execute("SELECT state FROM campaigns WHERE code = ?", (old,))
            [mail] = json.loads(state)["items"]
            db.execute(
                "UPDATE campaigns SET state = json_set(state, '$.items', json(?)) WHERE code = ?",
                (json.dumps([mail | {"bonus": 2}]), new),
            )
            db.execute(
                "INSERT INTO campaigns (key, version, state) VALUES ('x', 1, ?)",
                (state.replace("Dusk Mail", "Nobody's Mail").replace("dusk-mail", "nobodys"),),
            )
            campaigns = "SELECT * FROM campaigns ORDER BY key"
            as_saved = db.execute(campaigns).fetchall()

            await asyncio.gather(*(asyncio.to_thread(Store, file) for _ in range(8)))
            # The last columns are their page, which each gets with its next fight, and that it is
            # private.
            assert db.execute(campaigns).fetchall() == [(*row, None, 0) for row in as_saved]
            kept = db.execute("SELECT owner, kind, slug FROM homebrew ORDER BY slug").fetchall()
            assert kept == [("user_a", "items", "dusk-mail"), ("user_a", "monsters", "frost-wolf")]
        with server.running():
            async with server.player("user_a") as player, server.player("user_b") as other:
                player.code = old
                assert await player.play("get_campaign") == before
                assert "AC 17" in await player.play("find_items", query="dusk mail")
                await player.play("fight_action", action="end_turn")
                # Elsewhere it is the one of the campaign that was played last.
                await _another_story(player, "Third", MIRA)
                assert "AC 18" in await player.play("find_items", query="dusk mail")
                assert "Frost Wolf" in await player.play("start_fight", monsters=["frost wolf"])
                await _another_story(other, "Second")
                assert "No item fits" in await other.play("find_items", source="homebrew")


async def test_an_account_begins_with_its_newest_hundred(tmp_path: Path) -> None:
    port = _free_port()
    file = tmp_path / "campaigns.db"
    with _sign_in_service(f"http://127.0.0.1:{port}/mcp") as accounts:
        server = Glitnir(port, tmp_path, accounts)
        with server.running():
            async with server.player("user_a") as player:
                await player.begin()
                old = player.code
                await player.play("create_item", name="Bell 0", **_BELL)
                await player.play("create_monster", **FROST_WOLF)
                await asyncio.sleep(1.1)  # a campaign's time is kept to the second
                new = await _another_story(player, "New")
        with closing(sqlite3.connect(file, autocommit=True)) as db:
            db.executescript(_BEFORE_LIBRARIES)
            [(state,)] = db.execute("SELECT state FROM campaigns WHERE code = ?", (old,))
            [bell] = json.loads(state)["items"]
            for code, name, count in ((old, "Bell", 100), (new, "Gong", 60)):
                made = [
                    bell | {"name": f"{name} {n}", "slug": f"{name.lower()}-{n}"}
                    for n in range(count)
                ]
                db.execute(
                    "UPDATE campaigns SET state = json_set(state, '$.items', json(?)) "
                    "WHERE code = ?",
                    (json.dumps(made), code),
                )
        with server.running():
            async with server.player("user_a") as player:
                kept = json.loads(_cli(tmp_path, "--export-account", "user_a").stdout)["homebrew"]
                assert {item["name"] for item in kept["items"]} == {
                    *(f"Gong {n}" for n in range(60)),
                    *(f"Bell {n}" for n in range(60, 100)),
                }
                assert len(kept["monsters"]) == 1
                # The rest works where it is, and can be corrected there.
                player.code = old
                assert "- Bell 0 (homebrew): " in await player.play("find_items", rarity="common")
                changed = await player.play(
                    "create_item", **_BELL | {"description": "Cracked."}, name="Bell 0"
                )
                assert "The player's account is full, so it is changed in this campaign" in changed
                removed = await player.play("remove_creation", kind="item", name="Bell 0")
                assert removed == "Removed Bell 0 from this campaign."


def test_a_store_waits_for_another_one_that_writes(database: Path) -> None:
    """In a file that isn't in write-ahead mode yet, as from a version before it."""
    with closing(sqlite3.connect(database, autocommit=True, check_same_thread=False)) as db:
        db.execute("CREATE TABLE other (value)")
        db.execute("BEGIN IMMEDIATE")
        done = threading.Timer(0.3, db.execute, ["COMMIT"])
        done.start()
        Store(database)
        done.join()
