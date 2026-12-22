"""Fights on the maps of the library, played through the tools."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import get_args

import pytest

from glitnir_mcp.maps import MapName
from tests.conftest import BROM, MIRA, Player
from tests.test_fights import foes, turn

Dice = Callable[[int], None]
MAPS = [name for name in get_args(MapName) if name != "open-field"]
CHAMPION = BROM | {"class_levels": {"fighter": 20}}


def drawing(text: str) -> list[str]:
    """The rows of the last map shown, without their numbers."""
    return re.findall(r"^ *\d+ ([.#=~A-Za-z?]+)$", text.rsplit("On the map", 1)[-1], re.M)


def cell_of(text: str, name: str) -> tuple[int, int]:
    found = re.search(rf"- {name}.*? at (\d+),(\d+)", text.rsplit("On the map", 1)[-1])
    assert found, text
    return int(found[1]), int(found[2])


@pytest.mark.parametrize("name", MAPS)
async def test_a_hero_can_walk_up_to_every_foe(player: Player, dice: Dice, name: str) -> None:
    dice(3)
    await player.begin(CHAMPION)
    text = await player.play("start_fight", monsters=["goblin warrior", "ogre", "wolf"], map=name)
    for _ in range(80):
        if turn(text) is None:
            break
        away, foe = foes(text)[0]
        left = text.rsplit("turn: has", 1)[-1].splitlines()[0]
        if away <= 5 and (left.startswith(" action") or "more attack" in left):
            text = await player.play(
                "fight_action", action="attack", targets=[foe], weapon="longsword"
            )
        elif away > 5 and "30 ft of movement" in left:
            text = await player.play("fight_action", action="move", targets=[foe])
        else:
            text = await player.play("fight_action", action="end_turn")
    assert "every foe is down" in text


@pytest.mark.parametrize("name", MAPS)
async def test_a_full_fight_fits_the_map(player: Player, name: str) -> None:
    heroes = [MIRA | {"name": f"Mira {n}"} for n in "abcdef"]
    await player.begin(*heroes)
    text = await player.play("start_fight", monsters=["commoner"] * 12, map=name)
    rows = drawing(text)
    assert len({len(row) for row in rows}) == 1
    shown = "".join(rows)
    assert len(re.findall("[A-Z]", shown)) == 6
    assert len(re.findall("[a-z]", shown)) == len(foes(text))
    for hero in heroes:
        column, row = cell_of(text, hero["name"])
        assert rows[row][column].isupper()


async def test_a_wall_hides_a_foe(player: Player, dice: Dice) -> None:
    dice(1)
    await player.begin(MIRA)
    text = await player.play(
        "start_fight", monsters=["commoner"] * 12, map="dungeon-rooms", surprised="foes"
    )
    hidden = re.search(r"- (Commoner \d+).*out of sight", text)
    assert hidden, text
    refusal = await player.denied(
        "fight_action", action="cast_spell", spell="fire bolt", targets=[hidden[1]]
    )
    assert f"Behind a wall from here: {hidden[1]}." in refusal
    assert "wall" in await player.denied("fight_action", action="move", cell="0,0")


async def test_the_open_field_has_no_drawing(player: Player) -> None:
    await player.begin(BROM)
    text = await player.play("start_fight", monsters=["commoner"], distance_ft=60)
    assert drawing(text) == []
    assert "60 ft away" in text or "moves" in text


async def test_a_hero_hides_behind_a_wall(player: Player, dice: Dice) -> None:
    dice(1)
    await player.begin(MIRA)
    text = await player.play(
        "start_fight", monsters=["commoner"], map="dungeon-rooms", surprised="foes"
    )
    assert "out of sight" in text
    assert "(stealth) check" in await player.play("fight_action", action="hide")
    await player.play("fight_action", action="end_turn")


async def test_a_hero_in_plain_view_cannot_hide(player: Player, dice: Dice) -> None:
    dice(1)
    await player.begin(MIRA)
    await player.play("start_fight", monsters=["commoner"], map="dungeon-rooms", surprised="foes")
    text = await player.play("fight_action", action="move", cell="10,3")
    assert "out of sight" not in text
    assert "nothing was spent" in await player.denied("fight_action", action="hide")
