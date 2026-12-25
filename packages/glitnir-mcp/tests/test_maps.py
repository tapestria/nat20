"""Fights on the maps of the library, played through the tools."""

from __future__ import annotations

import re
from collections.abc import Callable
from itertools import cycle
from typing import get_args

import pytest
from dnd5e_engine import cell_id
from dnd5e_engine.spatial import GridTopology

from glitnir_mcp.maps import MapName, battle_map
from tests.conftest import BROM, MIRA, Player
from tests.test_fights import fight_on, foes, turn

Dice = Callable[[int], None]
MAPS = [name for name in get_args(MapName) if name != "open-field"]
CHAMPION = BROM | {"class_levels": {"fighter": 20}}
# How many heroes, and whom they meet: one that hits hard, archers and those who close in, a crowd.
SIDES = [
    (1, ["ogre"]),
    (3, ["scout", "scout", "goblin warrior", "goblin warrior", "wolf", "ogre"]),
    (6, [*["skeleton"] * 4, *["wolf"] * 4]),
]


def drawing(text: str) -> list[str]:
    """The rows of the last map shown, without their numbers."""
    return re.findall(r"^ *\d+ ([.#=~%^v<>\dA-Za-z?]+)$", text.rsplit("On the map", 1)[-1], re.M)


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


@pytest.mark.parametrize(("name", "sides"), [*zip(MAPS, cycle(SIDES), strict=False)])
async def test_a_fight_is_played_to_its_end_on_every_map(
    player: Player, dice: Dice, name: str, sides: tuple[int, list[str]]
) -> None:
    dice(7)
    heroes, monsters = sides
    party = [BROM, MIRA] * 3
    await player.begin(
        *[who | {"name": f"{who['name']} {n}"} for n, who in enumerate(party[:heroes])]
    )
    text = await player.play("start_fight", monsters=monsters, map=name)
    # Whoever acts first doesn't decide it: the first hero to act finds everybody standing.
    assert "dying" not in text
    text = await fight_on(player, text)
    assert "every foe is down" in text or "the whole party is down" in text


@pytest.mark.parametrize("name", MAPS)
async def test_a_full_fight_fits_the_map(player: Player, name: str) -> None:
    heroes = [MIRA | {"name": f"Mira {n}"} for n in "abcdef"]
    await player.begin(*heroes)
    text = await player.play("start_fight", monsters=["commoner"] * 12, map=name)
    rows = drawing(text)
    assert len({len(row) for row in rows}) == 1
    shown = "".join(rows).replace("v", "^")  # steps, no foe
    assert len(re.findall("[A-Z]", shown)) == 6
    assert len(re.findall("[a-z]", shown)) == len(foes(text))
    for hero in heroes:
        column, row = cell_of(text, hero["name"])
        assert rows[row][column].isupper()
    # Everyone can walk to everyone else, by the steps where there are heights.
    ground = GridTopology(battle_map(name, distance_ft=30).scene)
    names = [hero["name"] for hero in heroes] + [foe for _, foe in foes(text)]
    places = {cell_id(*cell_of(text, rf"{who} \(")) for who in names}
    assert len(places) == len(names)
    assert places <= ground.reachable_cells(min(places), 1000).keys()


async def test_the_reply_names_the_maps_there_are(player: Player) -> None:
    """An app may show the assistant an older list."""
    await player.begin(BROM)
    refusal = await player.denied("start_fight", monsters=["commoner"], map="moon")
    text = await player.play("start_fight", monsters=["commoner"])
    for name in MAPS:
        assert f"'{name}'" in refusal
        assert name in text
    await player.play("end_fight")
    assert "arena" not in await player.play("start_fight", monsters=["commoner"], map="crypt")


async def test_a_gorge_is_seen_across_and_not_entered(player: Player, dice: Dice) -> None:
    dice(1)
    await player.begin(BROM)
    text = await player.play(
        "start_fight", monsters=["commoner"], map="gorge-bridge", surprised="foes"
    )
    assert "This map has heights." in text
    assert drawing(text)[0] == "...#....~~~~~~..#..."
    assert "Heights: . is 0 ft, ~ at 8,0 to 13,1 is 20 ft down," in text
    assert "out of sight" not in text
    await player.play("fight_action", action="move", cell="6,5")
    assert "7,5" in await player.denied("fight_action", action="move", cell="7,5")


@pytest.mark.parametrize("guards", [0, 1, 4, 11])
async def test_the_foe_named_first_has_the_throne(player: Player, dice: Dice, guards: int) -> None:
    dice(1)
    await player.begin(CHAMPION)
    text = await player.play(
        "start_fight",
        monsters=["commoner", *["guard"] * guards],
        map="throne-room",
        surprised="foes",
    )
    assert re.search(r"- Commoner 1 \(a\): unhurt, at 9,1, 10 ft up", text), text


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
