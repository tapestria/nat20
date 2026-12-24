"""The rules lookups and the dice, which need no campaign."""

from __future__ import annotations

import asyncio
import re
from fractions import Fraction

import pytest

from glitnir_mcp import search, srd
from tests.conftest import Player


@pytest.mark.parametrize(
    ("name", "category", "says"),
    [
        ("Fireball", None, ["Level 3, Evocation", "8d6"]),
        ("ogre", None, ["AC 11", "+6", "2d8+4"]),
        ("Grappled", "conditions", ["Speed"]),
        ("longsword", None, ["1d8", "1d10", "slashing"]),
        ("shield", "spells", ["+5"]),
        ("shield", "items", ["+2"]),
    ],
)
async def test_an_entry_reads_as_the_srd_prints_it(
    player: Player, name: str, category: str | None, says: list[str]
) -> None:
    text = await player.call("get_srd_entry", name=name, category=category)
    for part in says:
        assert part in text.replace("2d8 + 4", "2d8+4"), text
    assert "CC-BY-4.0" in text


@pytest.mark.parametrize(
    ("name", "says"),
    [
        ("dagger", "; finesse, light, thrown; "),
        ("halberd", "; heavy, reach, two handed; "),
        ("hand crossbow", "; ammunition, light, loading; "),
        ("heavy crossbow", "; ammunition, heavy, loading, two handed; "),
        ("fighter", "saving throws Strength, Constitution\n"),
        ("wizard", "saving throws Intelligence, Wisdom\n"),
        ("soldier", ": strength, dexterity, constitution\n"),
        ("acolyte", ": intelligence, wisdom, charisma\n"),
    ],
)
async def test_an_entry_reads_the_same_each_time_the_server_starts(
    player: Player, name: str, says: str
) -> None:
    assert says in await player.call("get_srd_entry", name=name)


async def test_every_entry_can_be_read(player: Player) -> None:
    for category, slug, _ in srd.index():
        text = await player.call("get_srd_entry", name=slug, category=category)
        assert "[[" not in text, slug
        assert "@UUID" not in text, slug


async def test_search_leads_to_an_entry(player: Player) -> None:
    text = await player.call("search_srd", query="goblin", category="monsters")
    assert "goblin-warrior" in text
    assert "fireball" in await player.refused("get_srd_entry", name="firebal")


def found(text: str) -> list[str]:
    """The slugs a search lists, in order."""
    return re.findall(r"^- .+? \(\w+\): ([a-z0-9-]+)", text, re.MULTILINE)


@pytest.mark.parametrize(
    ("query", "first"),
    [
        ("undead that drains life", {"wight", "wraith", "specter"}),
        ("fire resistance ring", {"ring-of-resistance"}),
        ("monsters vulnerable to fire", {"awakened-shrub", "awakened-tree"}),
        ("finesse weapon", {"scimitar", "shortsword", "rapier", "dagger"}),
        ("water breathing", {"water-breathing"}),
        ("regenerating trolls", {"troll"}),
        ("long sword", {"longsword"}),
        ("gobblin", {"goblin-warrior", "goblin-minion", "goblin-boss"}),
        ("petrify", {"petrified"}),
        ("wolves", {"wolf"}),
    ],
)
async def test_search_finds_an_entry_by_what_it_is(
    player: Player, query: str, first: set[str]
) -> None:
    text = await player.call("search_srd", query=query)
    assert found(text)[0] in first, text


@pytest.mark.parametrize(
    ("query", "read", "first"),
    [
        ("rouge", "rogue", "rogue"),
        ("sorceror", "sorcerer", "sorcerer"),
        ("exhaustoin", "exhaustion", "exhaustion"),
        ("scorpoin", "scorpion", "scorpion"),
        ("gahst", "ghast", "ghast"),
        ("giant hsark", "shark", "giant-shark"),
        ("fïreball", "fireball", "fireball"),
    ],
)
async def test_a_misspelled_name_is_put_right_and_the_search_says_so(
    player: Player, query: str, read: str, first: str
) -> None:
    text = await player.call("search_srd", query=query)
    assert text.startswith(f"Read {query.split()[-1]!r} as {read!r}."), text
    assert found(text)[0] == first, text


async def test_a_word_the_rules_do_not_have_brings_close_names(player: Player) -> None:
    text = await player.call("search_srd", query="werewolf")
    assert "Nothing in SRD 5.2 matches 'werewolf'" in text
    assert re.search(r"Close names: .*\bdire-wolf\b.*\bwereboar\b", text), text

    # A guess at one word can be wrong, so the names like the whole query come too.
    text = await player.call("search_srd", query="gahst")
    assert re.search(r"Close names: .*\bghost\b", text.splitlines()[0]), text
    text = await player.call("search_srd", query="gahst", category="spells")
    assert "ghost" not in text

    text = await player.call("search_srd", query="fireball xyzzy")
    assert "No entry has the word 'xyzzy'." in text
    assert found(text)[0] == "fireball"
    assert "Close names" not in await player.call("search_srd", query="fireball")


@pytest.mark.parametrize("category", ["monsters", "spells", "classes", "species", "conditions"])
async def test_two_swapped_letters_still_lead_to_the_name(player: Player, category: str) -> None:
    for kind, slug, name in srd.index():
        middle = len(name) // 2  # shorter names turn into other words: cat, act
        letters = name[middle - 1 : middle + 1]
        if kind == category and len(name) > 3 and letters.isalpha():
            swapped = f"{name[: middle - 1]}{letters[::-1]}{name[middle + 1 :]}"
            text = await player.call("search_srd", query=swapped, category=category)
            assert re.search(rf"(?<![\w-]){slug}(?![\w-])", text), f"{swapped}: {text}"


@pytest.mark.parametrize(
    ("query", "category", "finds"),
    [
        ("counter", None, {"counterspell"}),
        ("were", "monsters", {"werebear", "wereboar", "wererat", "weretiger"}),
        ("telekin", None, {"telekinesis"}),
        ("necro", "spells", {"spare-the-dying"}),
        ("plate", None, {"plate-armor", "breastplate"}),
        ("axe", "items", {"berserker-axe", "greataxe", "handaxe"}),
        ("alert", None, {"alert", "rod-of-alertness"}),
        ("alertness", None, {"alert", "rod-of-alertness"}),
    ],
)
async def test_part_of_a_word_finds_the_entry(
    player: Player, query: str, category: str | None, finds: set[str]
) -> None:
    text = await player.call("search_srd", query=query, category=category)
    assert finds <= set(found(text)), text


async def test_the_start_of_every_name_finds_it(player: Player) -> None:
    for category, slug, name in srd.index():
        if category in ("monsters", "spells") and len(name.split()[0]) > 6:
            text = await player.call("search_srd", query=name[:6], category=category)
            assert slug in found(text), f"{name}: {text}"


async def test_a_whole_word_counts_for_more_than_part_of_one(player: Player) -> None:
    text = await player.call("search_srd", query="plate", category="items")
    assert found(text).index("half-plate-armor") < found(text).index("breastplate")
    assert "hallow" not in found(await player.call("search_srd", query="low level undead"))


async def test_a_challenge_rating_is_not_mistaken_for_hit_points(player: Player) -> None:
    text = await player.call("search_srd", query="CR 5 monster")
    listed = re.findall(r", CR ([\d/]+), \d+ HP$", text, re.MULTILINE)
    assert listed[:7] == ["5"] * 7, text


async def test_a_flying_monster_flies(player: Player) -> None:
    text = await player.call("search_srd", query="flying monster", category="monsters")
    assert len(found(text)) == 20
    for slug in found(text):
        assert re.search(r"Speed .*fly \d+ ft", await player.call("get_srd_entry", name=slug)), slug


async def test_a_name_finds_its_own_entry_first(player: Player) -> None:
    for category, slug, name in srd.index():
        text = await player.call("search_srd", query=name, category=category)
        same = [s for c, s, n in srd.index() if (c, n) == (category, name)]
        assert found(text)[0] in same, f"{name}: {text}"
        assert slug in found(text)


async def test_monsters_are_filtered_by_type_and_challenge_rating(player: Player) -> None:
    text = await player.call("search_srd", creature_type="undead", min_cr=0.25, max_cr=3)
    crs = re.findall(r" undead, CR ([\d/]+), ", text)
    assert crs == sorted(crs, key=lambda cr: float(Fraction(cr)))
    assert (crs[0], crs[-1]) == ("1/4", "3")
    assert len(crs) == len(found(text))
    assert {"skeleton", "wight"} <= set(found(text))

    fliers = found(await player.call("search_srd", query="fly", creature_type="undead", min_cr=4))
    assert {"ghost", "wraith"} <= set(fliers)
    assert not {"specter", "mummy-lord"} & set(fliers)


async def test_a_list_by_filters_alone_names_every_monster(player: Player) -> None:
    text = await player.call("search_srd", creature_type="beast")
    rest = re.search(r"^(\d+) more: (.+)\.$", text, re.MULTILINE)
    assert rest, text
    others = rest[2].split(", ")
    assert len(others) == int(rest[1])
    beasts = [
        slug
        for category, slug, _ in srd.index()
        if category == "monsters" and srd.lookup(category, slug).creature_type == "beast"
    ]
    assert sorted([*found(text), *others]) == sorted(beasts)


async def test_a_search_for_nothing_says_what_to_change(player: Player) -> None:
    assert "Give a word" in await player.refused("search_srd")
    assert "Give a word" in await player.refused("search_srd", query="?!", category="spells")
    assert "Swap them" in await player.refused("search_srd", min_cr=5, max_cr=2)
    assert "are for monsters" in await player.refused(
        "search_srd", query="ring", category="items", max_cr=2
    )
    for unknown in ("xyzzy", "霜の剣"):
        assert "Try other words" in await player.call("search_srd", query=unknown)
    assert "Widen the filters" in await player.call("search_srd", creature_type="ooze", min_cr=20)


@pytest.mark.parametrize("category", [None, "monsters"])
async def test_a_homebrew_name_is_pointed_to_its_own_tools(
    player: Player, category: str | None
) -> None:
    await player.begin()
    await player.play("create_monster", name="Frost Wolf", description="Cold.", based_on="wolf")
    text = await player.refused("get_srd_entry", name="Frost Wolf", category=category)
    assert "Did you mean" in text
    assert "own items and monsters are in find_items and find_monsters" in text


async def test_dice_add_up(player: Player) -> None:
    for _ in range(20):
        text = await player.call("roll_dice", dice="4d6kh3+2", reason="Strength")
        found = re.fullmatch(r"Strength: (\d+) = 4d6kh3 \(([\d, ]+)\) ?\+ ?2", text)
        assert found, text
        rolled = sorted(int(n) for n in found[2].split(","))
        assert len(rolled) == 4
        assert int(found[1]) == sum(rolled[1:]) + 2


@pytest.mark.parametrize(
    "dice", ["", "banana", "101d6", "2d1001", "0d6", "2d6kh3", "d" * 500, "1+" * 150 + "1"]
)
async def test_impossible_dice_are_refused(player: Player, dice: str) -> None:
    await player.refused("roll_dice", dice=dice)


@pytest.mark.parametrize(
    ("query", "says"),
    [
        ("silvery barbs", "No entry has all of these words. The SRD may not have"),
        ("displacer beast", "No entry has all of these words. The SRD may not have"),
        ("mind sliver", "No entry has all of these words. The SRD may not have"),
        ("death knight", "No entry has all of these words in its name."),
        ("shadow blade", "No entry has all of these words in its name."),
    ],
)
async def test_a_search_for_what_the_srd_lacks_says_so(
    player: Player, query: str, says: str
) -> None:
    """Each word alone finds something, and the list would pass for an answer."""
    text = await player.call("search_srd", query=query)
    assert says in text.splitlines()[0], text
    assert found(text), text


async def test_a_search_for_what_the_srd_has_raises_no_doubt(player: Player) -> None:
    for category, slug, name in srd.index()[::3]:
        text = await player.call("search_srd", query=name[:80], category=category)
        assert "No entry has all" not in text, f"{slug}: {text}"
    assert "No entry" not in await player.call("search_srd", query="undead that drains life")


async def test_searches_that_come_at_once_build_the_index_once(
    player: Player, monkeypatch: pytest.MonkeyPatch
) -> None:
    read = []
    entry_text = srd.full_text

    def counted(category: srd.Category, slug: str) -> str:
        read.append(slug)
        return entry_text(category, slug)

    monkeypatch.setattr(srd, "full_text", counted)
    search._built.cache_clear()
    texts = await asyncio.gather(
        *(player.call("search_srd", query="fireball") for _ in range(8)),
        *(asyncio.to_thread(search.search, "fireball") for _ in range(8)),
    )
    assert {found(text)[0] for text in texts} == {"fireball"}
    assert len(read) == len(srd.index())
