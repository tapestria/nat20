"""The rules lookups and the dice, which need no campaign."""

from __future__ import annotations

import re

import pytest

from glitnir_mcp import srd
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


async def test_every_entry_can_be_read(player: Player) -> None:
    for category, slug, _ in srd._index():
        text = await player.call("get_srd_entry", name=slug, category=category)
        assert "[[" not in text, slug
        assert "@UUID" not in text, slug


async def test_search_leads_to_an_entry(player: Player) -> None:
    text = await player.call("search_srd", query="goblin", category="monsters")
    assert "goblin-warrior" in text
    assert "fireball" in await player.refused("get_srd_entry", name="firebal")


async def test_dice_add_up(player: Player) -> None:
    for _ in range(20):
        text = await player.call("roll_dice", dice="4d6kh3+2", reason="Strength")
        found = re.fullmatch(r"Strength: (\d+) = 4d6kh3 \(([\d, ]+)\) ?\+ ?2", text)
        assert found, text
        rolled = sorted(int(n) for n in found[2].split(","))
        assert len(rolled) == 4
        assert int(found[1]) == sum(rolled[1:]) + 2


@pytest.mark.parametrize("dice", ["", "banana", "101d6", "2d1001", "0d6", "2d6kh3", "d" * 500])
async def test_impossible_dice_are_refused(player: Player, dice: str) -> None:
    await player.refused("roll_dice", dice=dice)
