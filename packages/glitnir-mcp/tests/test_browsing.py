"""find_items and find_monsters by what a query says of a thing, not only by its name."""

from __future__ import annotations

import asyncio
import re
import threading
from collections.abc import AsyncIterator, Callable, Sequence
from pathlib import Path

import pytest

from glitnir_mcp import meaning, srd
from glitnir_mcp.handling import handling
from glitnir_mcp.meaning import Meaning, Vectors
from glitnir_mcp.search import Homebrew
from glitnir_mcp.server import create_server
from glitnir_mcp.store import Store
from tests.conftest import Player, playing
from tests.test_search_by_meaning import read_as, real_meaning  # noqa: F401  # a fixture

CONCH = {
    "name": "Tidecaller",
    "description": "A conch that pulls fishing boats safely to shore.",
    "kind": "wondrous",
    "rarity": "rare",
}
STAG = {
    "name": "Gloam Stag",
    "description": "Antlers of living shadow. Lamps gutter and die as it passes.",
    "based_on": "elk",
}
UNNAMED = "that fits has this name. These come nearest"


def listed(text: str) -> list[str]:
    """The names in a list, in its order, without the homebrew mark."""
    return re.findall(r"^- (.+?)(?: \(homebrew\))?: ", text, re.M)


def meant_as(slug: str, *names: str) -> Callable[[str], Vectors]:
    """Reads every query, and the homebrew of these names, as if it said what the SRD's
    monster ``slug`` says. Other homebrew says the opposite."""
    vector = read_as("monsters", slug)("")
    ask = meaning._ASK
    return lambda text: vector if text.startswith((ask, *names)) else -vector


@pytest.fixture
async def seeker(database: Path, real_meaning: Meaning) -> AsyncIterator[Player]:  # noqa: F811
    async with playing(create_server(Store(database), meaning=real_meaning)) as player:
        await player.begin()
        yield player


# ── by words ─────────────────────────────────────────────────────────────────


async def test_a_thing_is_found_by_the_words_of_its_description(player: Player) -> None:
    await player.begin()
    text = await player.play("find_items", query="necklace that explodes")
    assert text.startswith(f"No item {UNNAMED}")
    assert "Necklace of Fireballs" in listed(text)
    assert "create_item" not in text, "it would invite homebrew for what the SRD has"
    text = await player.play("find_monsters", query="petrifying gaze")
    assert text.startswith(f"No monster {UNNAMED}")
    assert {"Basilisk", "Medusa"} <= set(listed(text)[:5]), text


@pytest.mark.parametrize(
    ("query", "right"),
    [
        ("long weapon to hit enemies from behind my friends", {"Glaive", "Halberd", "Pike"}),
        ("two light weapons, one for each hand", {"Shortsword", "Scimitar"}),
        ("small weapon thrown with one hand", {"Dagger", "Handaxe"}),
        ("quiet armor for sneaking", {"Leather Armor", "Studded Leather Armor"}),
    ],
)
async def test_a_weapon_or_armor_is_found_by_how_it_handles(
    player: Player, query: str, right: set[str]
) -> None:
    await player.begin()
    text = await player.play("find_items", query=query)
    assert right & set(listed(text)), text


async def test_no_reader_sees_the_words_for_the_search(player: Player) -> None:
    await player.begin()
    said = handling("items", "rapier")
    assert "Rogue" in said
    assert said not in await player.play("find_items", query="rapier")
    assert said not in await player.call("get_srd_entry", name="rapier")


async def test_the_filters_hold_for_what_a_query_describes(player: Player) -> None:
    await player.begin()
    text = await player.play("find_items", query="protects from fire", kind="ring", rarity="rare")
    assert listed(text)
    assert all(": ring, rare" in line for line in text.splitlines() if line.startswith("- "))
    text = await player.play("find_items", query="burns", max_price_gp=1)
    assert "Torch" in listed(text)
    assert "Flame Tongue" not in listed(text)
    text = await player.play(
        "find_monsters", query="breathes fire", creature_type="dragon", max_cr=5
    )
    assert "Red Dragon Wyrmling" in listed(text)
    assert all(": dragon, CR " in line for line in text.splitlines() if line.startswith("- "))
    assert "Adult Red Dragon" not in text
    none = await player.play("find_monsters", query="ogre", creature_type="ooze", max_cr=0)
    assert none.startswith("No monster fits.")


async def test_names_come_before_descriptions(player: Player) -> None:
    await player.begin()
    text = await player.play("find_monsters", query="goblin")
    names, _, others = text.partition("\nNot in the name, but in the text:\n")
    assert all("oblin" in name for name in listed(names))
    assert "Worg" in listed(others)
    assert not [name for name in listed(others) if "oblin" in name]

    # One alone is still shown in full.
    text = await player.play("find_monsters", query="invisible")
    assert text.startswith("Invisible Stalker (monsters, invisible-stalker)\n")
    assert re.search(r"\nIn the text of: .*\bImp\b", text)


async def test_a_misspelled_name_is_read_right(player: Player) -> None:
    await player.begin()
    text = await player.play("find_items", query="longsward")
    assert text.startswith("Read 'longsward' as 'longsword'.\nLongsword (longsword)\n")
    # A small word is left out, which is no misreading.
    text = await player.play("find_items", query="the longsword")
    assert text.startswith("Longsword (longsword)\n")
    text = await player.play("find_monsters", query="gobblin")
    assert text.startswith("Read 'gobblin' as 'goblin'.\n- ")
    assert "Goblin Boss" in listed(text)


@pytest.mark.parametrize(
    ("tool", "query", "title"),
    [
        ("find_monsters", "a wolf", "Wolf (monsters, wolf)"),
        ("find_monsters", "a roc", "Roc (monsters, roc)"),
        ("find_monsters", "a priest", "Priest (monsters, priest)"),
        ("find_monsters", "an eagle", "Eagle (monsters, eagle)"),
        ("find_items", "a trident", "Trident (trident)"),
        ("find_items", "a lock", "Lock (lock)"),
        ("find_items", "my bag of holding", "Bag of Holding (bag-of-holding)"),
        ("find_items", "long sword", "Longsword (longsword)"),
        ("find_monsters", "harpies", "Harpy (monsters, harpy)"),
    ],
)
async def test_a_name_gives_its_entry_whatever_small_words_stand_around_it(
    player: Player, tool: str, query: str, title: str
) -> None:
    await player.begin()
    text = await player.play(tool, query=query)
    assert text.startswith(f"{title}\n"), text
    if query == "a wolf":
        assert re.search(r"\nAlso found: .*\bDire Wolf\b", text), text


async def test_whole_words_of_a_name_come_before_parts_of_words(player: Player) -> None:
    await player.begin()
    text = await player.play("find_items", query="an axe")
    axes = ["Berserker Axe", "Battleaxe", "Greataxe", "Handaxe"]
    assert listed(text)[:4] == axes, text
    text = await player.play("find_items", query="rings")
    assert all("Ring" in name.split() for name in listed(text)[:20]), text
    assert "Ball Bearings" not in text


async def test_a_mere_part_of_a_name_is_not_given_as_the_answer(player: Player) -> None:
    await player.begin()
    for query in ("a gun", "guns"):
        text = await player.play("find_items", query=query)
        assert text.startswith(f"No item {UNNAMED}"), text
        assert {"Blowgun", "Pistol", "Musket"} <= set(listed(text)), text
    text = await player.play("find_items", query="longsw")
    assert text.startswith(f"No item {UNNAMED}"), text
    assert listed(text)[0] == "Longsword"


async def test_each_form_of_a_word_finds_the_name(player: Player) -> None:
    await player.begin()
    text = await player.play("find_monsters", query="zombies")
    assert listed(text)[:2] == ["Ogre Zombie", "Zombie"]
    assert UNNAMED not in text
    text = await player.play("find_items", query="staves")
    assert "Staff of Fire" in listed(text)
    assert "Read" not in text
    text = await player.call("search_srd", query="zombies", category="monsters")
    assert "- Zombie (monsters)" in text


async def test_a_name_in_a_script_without_spaces_is_found_by_a_part(player: Player) -> None:
    await player.begin()
    await player.play("create_item", **CONCH | {"name": "霜の剣"})
    assert listed(await player.play("find_items", query="剣"))[0] == "霜の剣"


async def test_many_names_are_cut_short(player: Player) -> None:
    await player.begin()
    text = await player.play("find_items", query="a potion")
    assert len(listed(text)) == 25
    assert re.search(r"^\d+ more fit\. Narrow it down with a filter\.$", text, re.M)
    text = await player.play("find_monsters", creature_type="beast", max_cr=0)
    assert "\n1 more fits. Narrow it down with a filter." in text
    text = await player.call("search_srd", query="clothes")
    assert "\n1 more matches. Add a word or a filter to narrow it down." in text


async def test_the_only_one_that_fits_the_filters_is_shown_in_full(player: Player) -> None:
    await player.begin()
    text = await player.play("find_items", kind="potion", rarity="legendary")
    assert text.startswith("Potion of "), text
    text = await player.play("find_monsters", creature_type="ooze", max_cr=0.5)
    assert text.startswith("Gray Ooze (monsters, gray-ooze)\n"), text


async def test_the_reply_leaves_open_that_the_srd_lacks_it(player: Player) -> None:
    """Each word is in the SRD's texts, so only the reader can tell that none of these fits."""
    await player.begin()
    for query in ("wine", "cursed doll", "ring of teleportation"):
        text = await player.play("find_items", query=query)
        head = text.partition("\n- ")[0]
        assert "what was asked for may not be there" in head, text


@pytest.mark.parametrize(
    ("tool", "query"),
    [
        ("find_items", "jetpack"),
        ("find_items", "laser that heals"),
        ("find_monsters", "beholder"),
        ("find_monsters", "flying saucer"),
    ],
)
async def test_what_is_not_there_is_said_before_making_one_is_suggested(
    player: Player, tool: str, query: str
) -> None:
    await player.begin()
    text = await player.play(tool, query=query)
    thing = tool.removeprefix("find_").rstrip("s")
    assert text.startswith(f"No {thing} fits"), text
    assert f"make one with create_{thing}" in text
    assert len(listed(text)) <= 5
    assert not listed(text) or "only guesses" in text


# ── homebrew ─────────────────────────────────────────────────────────────────


async def test_homebrew_is_found_by_its_own_words_and_only_in_its_campaign(
    player: Player,
) -> None:
    await player.begin()
    await player.play("create_item", **CONCH)
    await player.play("create_monster", **STAG)

    async def looked() -> list[str]:
        return [
            await player.play("find_items", query="pulls boats to shore"),
            await player.play("find_items", query="tidecaler"),
            await player.play("find_monsters", query="lamps gutter"),
        ]

    boats, misspelled, lamps = await looked()
    assert listed(boats)[0] == "Tidecaller"
    assert "- Tidecaller (homebrew): wondrous, rare" in boats
    assert "Read 'tidecaler' as 'tidecaller'.\nTidecaller (tidecaller)" in misspelled
    assert listed(lamps)[0] == "Gloam Stag"
    assert "- Gloam Stag (homebrew): " in lamps
    # The filters go for homebrew too.
    ring = await player.play("find_items", query="pulls boats to shore", kind="ring")
    assert "Tidecaller" not in ring
    for query in ("pulls boats to shore", "tidecaller", "lamps gutter", "gloam stag"):
        text = await player.call("search_srd", query=query)
        assert "- Tidecaller" not in text
        assert "- Gloam Stag" not in text

    await player.begin()
    assert not [text for text in await looked() if "- Tidecaller" in text or "Gloam" in text]


async def test_a_name_copied_with_its_homebrew_mark_is_exact(player: Player) -> None:
    await player.begin()
    await player.play("create_monster", **STAG)
    await player.play("create_monster", **STAG | {"name": "Gloam Stag King"})
    text = await player.play("find_monsters", query="Gloam Stag (homebrew)")
    assert text.startswith("Gloam Stag"), text
    assert text.endswith("Also found: Gloam Stag King (homebrew)."), text


async def test_a_homebrew_weapon_handles_like_its_base(player: Player) -> None:
    await player.begin()
    await player.play(
        "create_item",
        name="Whisper",
        description="Black glass.",
        kind="weapon",
        rarity="uncommon",
        base="dagger",
    )
    text = await player.play("find_items", query="light weapon for a rogue", rarity="uncommon")
    assert listed(text)[0] == "Whisper", text


EMBERFANG = {
    "name": "Emberfang",
    "description": "It glows in the dark.",
    "kind": "weapon",
    "rarity": "rare",
    "base": "longsword",
    "extra_damage": "1d6 fire",
}


async def test_the_campaigns_own_magic_sword_is_among_the_magic_swords(player: Player) -> None:
    await player.begin()
    await player.play("create_item", **EMBERFANG)
    band = {"name": "Band of Dusk", "description": "Very dark.", "kind": "ring"}
    await player.play("create_item", **band, rarity="rare", ac_bonus=1)
    for query, own in (
        ("magic sword", "Emberfang"),
        ("magic longsword", "Emberfang"),
        ("magic ring", "Band of Dusk"),
    ):
        names = listed(await player.play("find_items", query=query))
        assert own in names, query
        assert len(names) == 10
        assert own in await player.play("find_items", query=query, source="homebrew")
    # What it isn't doesn't lead to it.
    assert "Emberfang" not in await player.play("find_items", query="magic axe")
    # Its entry says what it is, as the SRD's do.
    assert "Weapon (Longsword)" in await player.play("find_items", query="Emberfang")


async def test_the_srds_own_name_leaves_the_homebrew_in_sight(player: Player) -> None:
    await player.begin()
    await player.play("create_item", **EMBERFANG)
    text = await player.play("find_items", query="longsword")
    assert "Homebrew with these words in its text: Emberfang (homebrew)." in text
    assert "with these words" not in await player.play("find_items", query="greataxe")
    assert "with these words" not in await player.play("find_items", query="emberfang")


async def test_homebrew_that_is_left_out_is_counted(player: Player) -> None:
    await player.begin()
    for number in range(12):
        await player.play("create_item", **EMBERFANG | {"name": f"Ember {number}"})
    for query in ("magic longsword", "longsword"):
        text = await player.play("find_items", query=query)
        shown = text.count("Ember ")
        assert 5 <= shown <= 10
        assert f"{12 - shown} more of the homebrew have these words too." in text
        # The way it names shows them all.
        text = await player.play("find_items", query=query, source="homebrew")
        assert all(f"Ember {number}" in text for number in range(12))
        assert "more of the homebrew" not in text


@pytest.mark.parametrize(
    ("name", "filters", "bases"),
    [
        (
            "Vorpal Sword",
            {"rarity": "legendary"},
            "Glaive, Greatsword, Longsword, or Scimitar",
        ),
        (
            "Holy Avenger",
            {"rarity": "legendary"},
            "any Simple or Martial weapon; +3 to attack and damage rolls",
        ),
        ("Flame Tongue", {"rarity": "rare"}, "any Melee weapon"),
        ("Oathbow", {"rarity": "very_rare"}, "Longbow or Shortbow"),
        ("Staff of the Python", {"kind": "staff"}, "Quarterstaff"),
    ],
)
async def test_a_list_says_that_a_magic_weapon_needs_a_base(
    player: Player, name: str, filters: dict[str, str], bases: str
) -> None:
    await player.begin()
    text = await player.play("find_items", **{"kind": "weapon", **filters})
    [line] = [line for line in text.splitlines() if line.startswith(f"- {name}: ")]
    assert line.endswith(f"; base weapon to choose: {bases}"), line
    assert "damage none" not in text
    # The entry in full says the same, and what to do.
    entry = await player.play("find_items", query=name)
    assert f"; base weapon to choose: {bases}" in entry
    assert "make it with create_item on that `base`" in entry
    assert "damage none" not in entry
    assert "Simple melee" not in entry


# ── by meaning ───────────────────────────────────────────────────────────────


async def test_meaning_finds_a_thing_and_homebrew_where_no_word_does(database: Path) -> None:
    server = create_server(Store(database), meaning=Meaning(meant_as("green-hag", "Gloam")))
    async with playing(server) as player:
        await player.begin()
        text = await player.play("find_monsters", query="leaky waterskin")
        assert "Green Hag" in listed(text)[:5], text
        await player.play("create_monster", **STAG)
        await player.play("create_monster", **STAG | {"name": "Other Stag"})
        text = await player.play("find_monsters", query="leaky waterskin")
        # What it means puts it next to the hag, not its words and not that it is homebrew.
        assert set(listed(text)[:2]) == {"Green Hag", "Gloam Stag"}, text
        assert "Other Stag" not in listed(text)

        await player.begin()
        text = await player.play("find_monsters", query="leaky waterskin")
        assert "Stag" not in text
        assert "Stag" not in await player.call("search_srd", query="leaky waterskin")


async def test_homebrew_is_encoded_once_and_again_when_it_changes(database: Path) -> None:
    read = meant_as("green-hag")
    encoded: list[str] = []

    def counting(text: str) -> Vectors:
        if not text.startswith(meaning._ASK):
            encoded.append(text)
        return read(text)

    async with playing(create_server(Store(database), meaning=Meaning(counting))) as player:
        await player.begin()
        await player.play("create_item", **CONCH)
        await player.play("find_items", query="tidecaller")
        await player.play("find_items", kind="wondrous")
        assert not encoded, "a name or a filter alone needs no model"
        await player.play("find_items", query="brings ships home")
        assert encoded
        assert len(set(encoded)) == len(encoded)
        before = len(encoded)
        await player.play("find_items", query="calms the sea")
        assert len(encoded) == before
        await player.play("create_item", **CONCH | {"description": "A cracked conch."})
        await player.play("find_items", query="calms the sea")
        assert any("A cracked conch." in text for text in encoded[before:])


async def test_searches_at_the_same_time_read_homebrew_once(database: Path) -> None:
    read = meant_as("green-hag")
    encoded: list[str] = []
    looked: list[int] = []
    all_looked = threading.Event()

    class Watched(Meaning):
        def unread(self, homebrew: Sequence[Homebrew]) -> list[Homebrew]:
            unread = super().unread(homebrew)
            looked.append(len(unread))
            if len(looked) == 3:
                all_looked.set()
            return unread

    def slowly(text: str) -> Vectors:
        if not text.startswith(meaning._ASK):
            assert all_looked.wait(timeout=20)
            encoded.append(text)
        return read(text)

    async with playing(create_server(Store(database), meaning=Watched(slowly))) as player:
        await player.begin()
        await player.play("create_item", **CONCH)
        await player.play("create_item", **CONCH | {"name": "Stormcaller"})
        await asyncio.gather(
            *(player.play("find_items", query=f"calms the {sea}") for sea in ("sea", "bay", "gulf"))
        )
    assert looked == [2, 2, 2], "they did not come at the same time"
    assert encoded
    assert len(set(encoded)) == len(encoded)


async def test_only_so_many_homebrew_entries_are_kept(
    database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(meaning, "_MOST_HOMEBREW", 3)
    meant = Meaning(meant_as("green-hag", "Conch"))
    async with playing(create_server(Store(database), meaning=meant)) as player:
        await player.begin()
        for number in range(5):
            await player.play("create_item", **CONCH | {"name": f"Conch {number}"})
        for _ in range(2):
            text = await player.play("find_items", query="brings ships home")
            assert len([name for name in listed(text) if name.startswith("Conch")]) == 5
        assert len(meant._homebrew) == 3


async def test_reading_homebrew_holds_up_no_other_call(database: Path) -> None:
    reading, others_answered = threading.Event(), threading.Event()
    in_time: list[bool] = []
    read = meant_as("green-hag")

    def slowly(text: str) -> Vectors:
        if not text.startswith(meaning._ASK) and not in_time:
            reading.set()
            in_time.append(others_answered.wait(timeout=5))
        return read(text)

    async with playing(create_server(Store(database), meaning=Meaning(slowly))) as player:
        await player.begin()
        await player.play("create_item", **CONCH)
        search = asyncio.create_task(player.play("find_items", query="brings ships home"))
        assert await asyncio.to_thread(reading.wait, 20)
        await player.call("search_srd", query="fireball")
        await player.play("find_monsters", query="drains life")
        others_answered.set()
        await search
    assert in_time == [True]


# ── with the real model ──────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("tool", "query", "right"),
    [
        ("find_items", "a blade that burns", "Flame Tongue"),
        ("find_items", "magic arrows for killing dragons", "Ammunition of Slaying"),
        ("find_items", "sneaky one-handed weapon for a rogue", "Shortsword"),
        ("find_items", "item that makes me smarter", "Headband of Intellect"),
        ("find_monsters", "something that turns people to stone with its gaze", "Medusa"),
        ("find_monsters", "living slime that dissolves people", "Gelatinous Cube"),
    ],
)
async def test_a_players_own_words_find_the_srds_thing(
    seeker: Player, tool: str, query: str, right: str
) -> None:
    text = await seeker.play(tool, query=query)
    assert right in listed(text), text
    assert "create_" not in text


@pytest.mark.parametrize("query", ["mind flayer", "alien with a ray gun", "beholder"])
async def test_the_model_makes_no_match_of_what_is_not_there(seeker: Player, query: str) -> None:
    text = await seeker.play("find_monsters", query=query)
    assert "No monster fits, as far as this search can tell." in text
    assert "only guesses" in text


async def test_homebrew_neither_always_wins_nor_always_loses(seeker: Player) -> None:
    """The small model reads homebrew and a large one read the SRD, yet one ranking has both."""
    await seeker.play("create_item", **CONCH)
    await seeker.play("create_monster", **STAG)
    text = await seeker.play("find_items", query="something that brings ships home")
    assert "Tidecaller" in listed(text)[:3], text
    text = await seeker.play("find_monsters", query="beast that puts out lanterns")
    assert "Gloam Stag" in listed(text)[:5], text
    for query in ("a blade that burns", "see invisible enemies", "make me fly", "heals wounds"):
        assert "Tidecaller" not in listed(await seeker.play("find_items", query=query))
    for query in ("old witch in a swamp", "undead wizard", "three heads", "breathes fire"):
        assert "Gloam Stag" not in listed(await seeker.play("find_monsters", query=query))


async def test_the_campaigns_own_magic_sword_is_among_those_the_model_finds(
    seeker: Player,
) -> None:
    await seeker.play("create_item", **EMBERFANG)
    assert "Emberfang" in listed(await seeker.play("find_items", query="magic sword"))
    assert "Emberfang" in listed(await seeker.play("find_items", query="a sword of fire"))


async def test_a_long_description_is_read_too(seeker: Player) -> None:
    await seeker.play("create_item", **CONCH | {"description": "霜の剣 " * 240})
    assert listed(await seeker.play("find_items", query="something made of frost"))


def test_the_words_for_the_search_say_what_the_data_says() -> None:
    assert handling("items", "greataxe").startswith("A big, heavy martial melee weapon for both")
    assert "up to 60 feet" in handling("items", "dagger")
    assert "noisy" in handling("items", "plate-armor")
    # The data calls this one light armor, and it is plate.
    assert srd.lookup("items", "dwarven-plate").armor_category == "light"
    assert handling("items", "dwarven-plate") == ""


async def test_a_word_of_its_own_is_not_read_as_another(player: Player) -> None:
    await player.begin()
    assert "'being'" not in await player.play("find_items", query="stops the bleeding")
