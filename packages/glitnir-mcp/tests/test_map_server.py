"""A server with a map server beside it: real MCP clients, signed in, against a running
process, with stand-ins for the sign-in service and the map server."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, get_args
from urllib.parse import urlsplit

import pytest
from mcp import Client
from mcp_types import ImageContent, TextContent

from glitnir_mcp.maps import MapName
from tests.conftest import BROM, MIRA, Player
from tests.map_service import CODE, KEY, PICTURE, TITLE, MapService, map_file, map_service
from tests.sign_in_service import SignInService
from tests.test_accounts import _RUN, Glitnir, _cli, _free_port, _sign_in_service
from tests.test_maps import cell_of

_MAP_TOOLS = {"make_map", "change_map", "get_map", "save_map", "find_maps", "delete_map"}
_LINK = f"https://maps.example.test/m/{CODE}"
_AWAY = "The map maker can't be reached right now, and everything else works."
_PLAYED = "On a map from make_map, doors stand open"
# Shorter waits than a player's, so that a test doesn't take a minute.
_IMPATIENT = (
    "import functools, glitnir_mcp.map_server as m; "
    "m.MapServer = functools.partial(m.MapServer, drawing_seconds=1, reading_seconds=1, "
    "list_kept_seconds=0, list_retry_seconds=0); " + _RUN
)
# The seed of every fight, for a test that needs to know who goes first. With 2 a hero does.
_SEEDED = "import glitnir_mcp.fights as f; f.secrets.randbits = lambda bits: {}; " + _RUN


@pytest.fixture(autouse=True)
def the_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GLITNIR_MCP_MAPS_KEY", KEY)


@pytest.fixture(scope="module")
def service() -> Iterator[SignInService]:
    with _sign_in_service(f"http://127.0.0.1:{_free_port()}/mcp") as service:
        yield service


@pytest.fixture
def maps() -> Iterator[MapService]:
    with map_service(_free_port()) as service:
        yield service


@pytest.fixture
def server(service: SignInService, tmp_path: Path) -> Glitnir:
    port = urlsplit(service.audience).port
    assert port
    return Glitnir(port, tmp_path, service)


@contextmanager
def beside(
    server: Glitnir, maps: MapService, run: str = _RUN, log: Path | None = None
) -> Iterator[Glitnir]:
    options = ("--calls-per-minute", "1000", "--maps-url", maps.url)
    with (log or server.data / "log").open("a") as out, server.running(*options, run=run, log=out):
        yield server


async def test_the_map_tools_are_listed_beside_the_others(
    server: Glitnir, maps: MapService
) -> None:
    with beside(server, maps):
        async with server.player("user_lists") as player:
            tools = {tool.name: tool for tool in (await player.client.list_tools()).tools}
    assert len(tools) == 30
    assert tools.keys() > _MAP_TOOLS
    assert not {"get_map_file", "empty_the_store"} & tools.keys()
    for name in _MAP_TOOLS:
        assert tools[name].title
        assert tools[name].description == f"The stand-in's {name}."
        assert tools[name].annotations is not None
    wanted = tools["start_fight"].input_schema["properties"]["map"]
    assert {"type": "string", "maxLength": 300} in wanted["anyOf"]
    assert '"default": null' not in str(tools["start_fight"].input_schema)

    with server.running():
        async with server.player("user_lists") as player:
            listed = await player.client.list_tools()
            instructions = player.client.instructions or ""
    plain = {tool.name: tool for tool in listed.tools}
    assert len(plain) == 24
    assert set(plain["start_fight"].input_schema["properties"]["map"]["enum"]) == set(
        get_args(MapName)
    )
    assert "make_map" not in instructions


async def test_a_map_is_made_for_the_account_that_calls(server: Glitnir, maps: MapService) -> None:
    with beside(server, maps):
        for account in ("user_one", "user_two"):
            async with server.player(account) as player:
                result = await player.client.call_tool("make_map", {"setting": "crypt"})
                text, picture = result.content
                assert isinstance(text, TextContent)
                assert text.text == f'"{TITLE}": a new crypt. Code {CODE}'
                assert isinstance(picture, ImageContent)
                assert picture.data == PICTURE
        async with Client(server.url) as client:
            assert "make_map" in {tool.name for tool in (await client.list_tools()).tools}
    made = maps.tool_calls()
    assert [call["account"] for call in made] == ["user_one", "user_two"]
    for call in made:
        assert call["seconds"] == 60
        assert call["params"] == {"name": "make_map", "arguments": {"setting": "crypt"}}
        # The player's own token is made for this server, and goes no further.
        theirs = server.service.token(call["account"])
        assert theirs.split(".")[0] not in call["authorization"]


async def test_nobody_reaches_the_map_server_without_an_account(
    server: Glitnir, maps: MapService
) -> None:
    with beside(server, maps):
        for tool in _MAP_TOOLS:
            assert (await server.post(tool, map=CODE)).status_code == 401
            assert (await server.post(tool, "junk", map=CODE)).status_code == 401
    assert maps.tool_calls() == []


async def test_a_refusal_comes_through_in_its_own_words(server: Glitnir, maps: MapService) -> None:
    with beside(server, maps):
        async with server.player("user_refused") as player:
            said = await player.refused("change_map", map=CODE, edits=["flood"])
    assert said == "There is no room with this name."


async def test_a_wrong_argument_of_a_map_tool_is_refused_by_the_map_server(
    server: Glitnir, maps: MapService
) -> None:
    with beside(server, maps):
        async with server.player("user_misspells") as player:
            said = await player.refused("make_map", setting="crypt", Title="The Vault")
            assert said == "Title: there is no such argument."
            assert "edits" in await player.refused("change_map", map=CODE)
    sent = [call["params"]["arguments"] for call in maps.tool_calls()]
    assert sent == [{"setting": "crypt", "Title": "The Vault"}, {"map": CODE}]


async def test_the_other_tools_never_wait_for_a_silent_map_server(
    server: Glitnir, maps: MapService
) -> None:
    maps.fault = "silent"
    with beside(server, maps, run=_IMPATIENT):
        async with server.player("user_rolls") as player:
            await player.client.list_tools()  # an app's own ask for the list has to wait
            await player.begin(BROM)
            asked = len(maps.calls)
            began = time.monotonic()
            for _ in range(3):
                assert "1d20" in await player.call("roll_dice", dice="1d20")
            assert "Did you mean `dice`?" in await player.refused("roll_dice", Dice="1d20")
            await player.play("start_fight", monsters=["commoner"], map="tavern")
            assert time.monotonic() - began < 2
            assert len(maps.calls) == asked >= 1, "a call of another tool asked the map server"


@pytest.mark.parametrize("wanted", [CODE, _LINK])
async def test_a_fight_on_a_map_outlives_the_map(
    server: Glitnir, maps: MapService, wanted: str
) -> None:
    with beside(server, maps):
        async with server.player("user_fights") as player:
            await player.begin(BROM, MIRA)
            text = await player.play("start_fight", monsters=["commoner"] * 3, map=wanted)
            assert text.count(_PLAYED) == 1
            assert f"On the map {CODE} (column,row; one cell is 5 ft):" in text
            assert "| and - thin walls between two cells" in text
            assert re.search(r"^ *2 .*\|", text, re.M), "no wall drawn beside a cell"
            assert re.search(r"^ +- - -$", text.rsplit("On the map", 1)[1], re.M)
            # The heroes haven't moved: they stand where the map has its places for them.
            starts = {tuple(cell) for cell in map_file()["fight_map"]["starts"]["party"]}
            assert {cell_of(text, "Brom"), cell_of(text, "Mira")} <= starts
            await player.call("delete_map", map=CODE)
        code = player.code
    with beside(server, maps):
        async with server.player("user_fights") as player:
            player.code = code
            shown = await player.play("get_campaign")
            assert f"On the map {CODE} " in shown
            assert _PLAYED not in shown
            went_on = await player.play("fight_action", action="end_turn")
            assert f"On the map {CODE} " in went_on


async def test_everyone_starts_where_the_picture_has_their_letter(
    server: Glitnir, maps: MapService
) -> None:
    maps.file["fight_map"]["starts"] = {
        "party": [[2, 5], [1, 3], [2, 4]],
        "foes": [[9, 6], [8, 3], [10, 4], [8, 5]],
    }
    for seed in range(20):
        with beside(server, maps, run=_SEEDED.format(seed)):
            async with server.player(f"user_letters{seed}") as player:
                await player.begin(BROM, MIRA)
                text = await player.play("start_fight", monsters=["commoner"] * 3, map=CODE)
        if not re.search(r"Initiative: (Brom|Mira)", text):
            continue
        assert (cell_of(text, "Brom"), cell_of(text, "Mira")) == ((2, 5), (1, 3))
        foes = [cell_of(text, f"Commoner {number}") for number in (1, 2, 3)]
        assert foes == [(9, 6), (8, 3), (10, 4)]
        return
    raise AssertionError("no hero ever went first")


async def test_an_npc_fights_beside_the_heroes_on_a_made_map(
    server: Glitnir, maps: MapService
) -> None:
    starts = map_file()["fight_map"]["starts"]
    with beside(server, maps, run=_SEEDED.format(5)):
        async with server.player("user_ally") as player:
            await player.begin(BROM)
            # One who can't leave their place before Brom's first turn.
            await player.play("save_npc", name="Pell", stat_block="shrieker fungus")
            text = await player.play(
                "start_fight", monsters=["shrieker fungus"], allies=["Pell"], map=CODE
            )
            assert text.count(_PLAYED) == 1
            assert "At the party's side, played by the server: Pell." in text
            assert re.search(r"^- Pell \([A-Z]\): .*, ally, at ", text, re.M), text
            assert cell_of(text, "Pell") == tuple(starts["party"][1])
            assert cell_of(text, "Shrieker Fungus 1") == tuple(starts["foes"][0])
            await player.play("end_fight")
            maps.file["fight_map"]["starts"]["party"] = starts["party"][:1]
            said = await _no_fight(player, monsters=["wolf"], allies=["Pell"], map=CODE)
            assert "1 heroes" in said and "has 2 on the party's side and 1 foes" in said


async def test_low_things_in_water_are_drawn(server: Glitnir, maps: MapService) -> None:
    maps.file["fight_map"]["difficult"] += [[3, 6], [4, 1]]
    with beside(server, maps):
        async with server.player("user_wades") as player:
            await player.begin(BROM)
            text = await player.play("start_fight", monsters=["commoner"], map=CODE)
    assert re.search(r"^ 6 . . . % = ", text, re.M), text
    assert re.search(r"^ 1 . . . . ~ ", text, re.M), text
    assert "% low cover on rough ground" in text


async def test_a_call_after_a_pause_meets_no_line_that_is_closing(
    server: Glitnir, maps: MapService
) -> None:
    with beside(server, maps):
        async with server.player("user_pauses") as player:
            await player.call("find_maps")
            await player.call("find_maps")
            await asyncio.sleep(3)
            await player.call("find_maps")
    first, second, later = (call["port"] for call in maps.tool_calls())
    assert first == second != later


async def test_a_wall_is_walked_round_and_not_through(server: Glitnir, maps: MapService) -> None:
    for seed in range(20):
        with beside(server, maps, run=_SEEDED.format(seed)):
            async with server.player(f"user_walks{seed}") as player:
                await player.begin(BROM)
                text = await player.play("start_fight", monsters=["commoner"], map=CODE)
                if not re.search(r"Initiative: Brom", text):
                    continue
                assert cell_of(text, "Brom") == (2, 3)
                text = await player.play("fight_action", action="move", cell="5,3")
                assert cell_of(text, "Brom") == (5, 3)
                # Two squares off with the wall between, and 15 ft left: the way goes by the gap.
                said = await player.denied("fight_action", action="move", cell="6,2")
                assert "Behind a wall from here: 6,2" in said
                text = await player.play("fight_action", action="move", cell="6,4")
                assert cell_of(text, "Brom") == (6, 4)
                return
    raise AssertionError("Brom never went first")


async def test_a_map_with_no_room_for_the_fight_is_refused(
    server: Glitnir, maps: MapService
) -> None:
    crowded = map_file()
    crowded["fight_map"]["starts"]["foes"] = crowded["fight_map"]["starts"]["foes"][:2]
    walled = map_file()
    walled["line_of_sight"].append([{"x": 6, "y": 4}, {"x": 6, "y": 5}])
    with beside(server, maps):
        async with server.player("user_crowded") as player:
            await player.begin(BROM)
            maps.file = crowded
            said = await _no_fight(player, monsters=["commoner"] * 3, map=CODE)
            assert said.startswith("This map has places for 6 heroes and 2 foes, and this fight")
            maps.file = walled
            said = await _no_fight(player, monsters=["commoner"], map=CODE)
            assert said.startswith("On this map the two sides can't reach each other.")
            assert "A fight is running" not in await player.play("get_campaign")


_SELA = BROM | {
    "name": "Sela",
    "equipment": ["leather armor", "longbow", "shortsword"],
    "ability_scores": {"dex": 15, "str": 13, "con": 14, "int": 8, "wis": 12, "cha": 10},
    "choices": ["background:dexterity+2,constitution+1", "archery"],
}


def _two_levels(**notes: Any) -> dict[str, Any]:
    """A platform 10 ft up with steps at its west side, and a ditch 5 ft down."""
    file = map_file("map_file_heights")
    file["fight_map"] |= notes
    return file


def _story(text: str) -> str:
    return text.split("On the map", 1)[0]


async def test_heights_and_steps_are_drawn_and_told(server: Glitnir, maps: MapService) -> None:
    maps.file = _two_levels()
    with beside(server, maps, run=_SEEDED.format(2)):
        async with server.player("user_climbs") as player:
            await player.begin(BROM)
            text = await player.play("start_fight", monsters=["commoner"], map=CODE)
            assert text.count("This map has heights. One goes up and down by the steps only.") == 1
            shown = text.split("one cell is 5 ft):\n", 1)[1]
            assert shown.splitlines()[:11] == [
                "   012345678901",
                " 0 #.......2222",
                " 1 ......>>22a2",
                " 2 ........2222",
                " 3 ..A.....22=2",
                " 4 ............",
                " 5 .....#......",
                " 6 ............",
                " 7 ............",
                " 8 ...^~~~.....",
                " 9 ............",
            ]
            assert "; ^ v < > steps, pointing up." in shown
            assert "Heights: . is 0 ft, 2 is 10 ft up, ~ at 4,8 to 6,8 is 5 ft down." in shown
            assert re.search(r"^- Brom \(A\): 44/44 HP, at 2,3$", shown, re.M)
            assert "- Commoner 1 (a): unhurt, at 10,1, 10 ft up, 40 ft away" in shown
            text = await player.play("fight_action", action="move", cell="7,1")
            assert "Brom moves 25 ft (2,3 -> 7,1, 5 ft up)." in text
            assert "This map has heights" not in text
        code = player.code
    maps.file = "gone"
    with beside(server, maps):
        async with server.player("user_climbs") as player:
            player.code = code
            again = (await player.play("get_campaign")).split("\nThe map, live: ")[0]
            assert again.split("On the map", 1)[1] == text.split("On the map", 1)[1]
            text = await player.play("fight_action", action="move", cell="8,1")
            assert "Brom moves 5 ft (7,1 -> 8,1, 10 ft up)." in text


async def test_an_edge_that_stops_a_walk_names_the_steps(server: Glitnir, maps: MapService) -> None:
    maps.file = _two_levels()
    with beside(server, maps, run=_SEEDED.format(2)):
        async with server.player("user_edges") as player:
            await player.begin(BROM)
            await player.play("start_fight", monsters=["shrieker fungus"], map=CODE)
            # Too far on level ground too: the edge isn't what stops the walk.
            said = await player.denied("fight_action", action="move", cell="11,3")
            assert "The way there takes" in said and "by the steps at 6,1." in said
            assert "There is an edge" not in said
            await player.play("fight_action", action="move", cell="7,3")
            said = await player.denied("fight_action", action="move", cell="8,3")
            assert "8,3, 10 ft up, is 10 ft away." in said
            assert "There is an edge 10 ft up between 7,3 and 8,3." in said
            assert "The way there takes 30 ft, by the steps at 6,1." in said
            # Off the side of a step nobody goes either.
            await player.play("fight_action", action="end_turn")
            await player.play("fight_action", action="move", cell="7,1")
            text = await player.play("fight_action", action="move", cell="6,2")
            assert "Brom moves 10 ft (7,1 -> 6,2, height 0 ft)." in text
            said = await player.denied("fight_action", action="move", cell="7,1")
            assert "There is an edge 5 ft up between 6,2 and 7,1." in said
            assert "The way there takes 10 ft, by the steps at 6,1." in said
            await player.play("end_fight")

            maps.file = _two_levels(
                stairs=[[[3, 8], [3, 7]]], starts={"party": [[7, 3]], "foes": [[9, 6]]}
            )
            await player.play("start_fight", monsters=["shrieker fungus"], map=CODE)
            said = await player.denied("fight_action", action="move", cell="8,3")
            assert "between 7,3 and 8,3. No steps lead there." in said
            await player.play("end_fight")

            maps.file = _two_levels(starts={"party": [[7, 3]], "foes": [[7, 1]]})
            await player.play("start_fight", monsters=["shrieker fungus"], map=CODE)
            said = await player.denied("fight_action", action="move", cell="8,3")
            assert "Enemies bar the way by the steps at 6,1." in said


async def test_everybody_comes_round_by_the_steps(server: Glitnir, maps: MapService) -> None:
    """A wolf up to an archer, and an ally up to a foe that never moves."""
    maps.file = _two_levels(starts={"party": [[9, 2], [8, 5]], "foes": [[9, 6], [11, 0]]})
    with beside(server, maps, run=_SEEDED.format(2)):
        async with server.player("user_archer") as player:
            await player.begin(_SELA)
            await player.play("save_npc", name="Pell", stat_block="wolf")
            text = await player.play("start_fight", monsters=["wolf"], map=CODE)
            assert "- Wolf 1 (a): unhurt, at 9,6, 20 ft away" in text
            text = await player.play("fight_action", action="end_turn")
            assert "Wolf 1 moves 35 ft (9,6 -> 8,1, 10 ft up)." in text
            assert "Wolf 1 attacks Sela" in text
            await player.play("end_fight")
            maps.file["fight_map"]["starts"]["foes"] = [[11, 0]]
            text = await player.play(
                "start_fight", monsters=["shrieker fungus"], allies=["Pell"], map=CODE
            )
            for _ in range(3):
                if "Pell attacks" in text:
                    break
                text = await player.play("fight_action", action="end_turn")
            assert "Pell attacks Shrieker Fungus 1" in text
            assert re.search(r"^- Pell \([A-Z]\): .*, ally, at \d+,\d+, 10 ft up", text, re.M)


async def test_higher_ground_hides_and_height_is_distance(
    server: Glitnir, maps: MapService
) -> None:
    maps.file = _two_levels()
    mira = MIRA | {"spells": ["fire bolt", "fireball", "misty step", "magic missile", "alarm"]}
    with beside(server, maps, run=_SEEDED.format(2)):
        async with server.player("user_below") as player:
            await player.begin(mira)
            text = await player.play("start_fight", monsters=["commoner"] * 2, map=CODE)
            assert text.count("10 ft up, ") >= 2 and "out of sight" not in text
            text = await player.play("fight_action", action="move", cell="7,3")
            assert "- Commoner 2 (b): unhurt, at 10,2, 10 ft up, 15 ft away, out of sight" in text
            said = await player.denied(
                "fight_action", action="cast_spell", spell="fire bolt", targets=["Commoner 2"]
            )
            assert "Commoner 2, at 10,2, 10 ft up, is 15 ft away." in said
            assert "Behind higher ground from here: Commoner 2." in said
            # A teleport needs no steps, and the foot of the wall is 10 ft from its top.
            text = await player.play(
                "fight_action", action="cast_spell", spell="misty step", cell="8,3"
            )
            assert "Mira teleports 10 ft (7,3 -> 8,3, 10 ft up)." in text
            assert "- Commoner 2 (b): unhurt, at 10,2, 10 ft up, 10 ft away" in text
            assert "out of sight" not in text


def _hall(wide: int, high: int) -> dict[str, Any]:
    """A bare floor with a rock and everyone in one corner."""
    file = map_file()
    corners = [(0, 0), (wide, 0), (wide, high), (0, high), (0, 0)]
    file["resolution"]["map_size"] = {"x": wide, "y": high}
    file["line_of_sight"] = [[{"x": x, "y": y} for x, y in corners]]
    file["portals"] = []
    rock = [wide - 4, high - 4]
    file["fight_map"] |= {"blocked": [rock], "half_cover": [], "difficult": []}
    file["fight_map"]["starts"] = {
        "party": [[wide - 2, high - 2]],
        "foes": [[wide - 2, high - 5]],
    }
    return file


async def test_a_big_map_is_shown_whole_once_and_then_around_everyone(
    server: Glitnir, maps: MapService
) -> None:
    with beside(server, maps, run=_SEEDED.format(2)):
        async with server.player("user_big") as player:
            await player.begin(BROM)
            for wide, high in ((60, 40), (40, 60), (50, 50)):
                maps.file = _hall(wide, high)
                whole = await player.play("start_fight", monsters=["shrieker fungus"], map=CODE)
                row = f"{high - 5:2} {'.' * (wide - 2)}a."
                assert row in whole
                assert "Shown is the part" not in whole
                text = await player.play("fight_action", action="dodge")
                assert f"{high - 5:2} {'.' * 10}a." in text and row not in text
                assert f"of {wide} columns and {high} rows. get_campaign shows the whole" in text
                assert len(text) < len(whole) / 2
                assert row in await player.play("get_campaign")
                text = await player.play(
                    "fight_action", action="move", cell=f"{wide - 1},{high - 1}"
                )
                assert cell_of(text, "Brom") == (wide - 1, high - 1)
                await player.play("end_fight")


async def _no_fight(player: Player, **arguments: Any) -> str:
    """Why a fight didn't start."""
    said = await player.denied("start_fight", **arguments)
    return said.removeprefix("Error executing tool start_fight: ")


def _set(*path: Any) -> Callable[[dict[str, Any]], None]:
    """Puts the last of these at the place the others name."""

    def damage(file: dict[str, Any]) -> None:
        *steps, key, value = path
        for step in steps:
            file = file[step]
        file[key] = value

    return damage


_DAMAGE: dict[str, Callable[[dict[str, Any]], None]] = {
    "no notes": lambda f: f.pop("fight_map"),
    "something more on the floor": _set("fight_map", "pits", [[4, 4]]),
    "a later version": _set("fight_map", "version", 3),
    "no version": _set("fight_map", "version", 0),
    "version 2 without its keys": _set("fight_map", "version", 2),
    "heights in version 1": _set("fight_map", "heights", {"5": [[4, 4]]}),
    "bigger cells": _set("fight_map", "cell_ft", 10),
    "too wide": _set("resolution", "map_size", "x", 61),
    "too many squares": _set("resolution", "map_size", {"x": 50, "y": 51}),
    "half a cell": _set("resolution", "map_size", "y", 9.5),
    "a part of a map": _set("resolution", "map_origin", "x", 3),
    "a cell off the map": _set("fight_map", "blocked", [[12, 0]]),
    "a cell of three numbers": _set("fight_map", "difficult", [[1, 1, 1]]),
    "a slanted wall": _set("line_of_sight", [[{"x": 1, "y": 1}, {"x": 2, "y": 2}]]),
    "no walls": lambda f: f.pop("line_of_sight"),
    "a closed door": _set("portals", 0, "closed", True),
    "a third side": _set("fight_map", "starts", "others", [[5, 5]]),
    "a start in the rock": _set("fight_map", "starts", "party", 0, [0, 0]),
    "two on one cell": _set("fight_map", "starts", "foes", 1, [8, 3]),
    "a start that is a word": _set("fight_map", "starts", "party", "here"),
}
_STAIRS = ("fight_map", "stairs")
_HEIGHTS_DAMAGE: dict[str, Callable[[dict[str, Any]], None]] = {
    "version 1 with heights": _set("fight_map", "version", 1),
    "no stairs": lambda f: f["fight_map"].pop("stairs"),
    "level ground": _set("fight_map", "heights", {}),
    "ground at 0": _set("fight_map", "heights", "0", [[1, 1]]),
    "half a step": _set("fight_map", "heights", "7", [[1, 1]]),
    "a height that is a word": _set("fight_map", "heights", "high", [[1, 1]]),
    "a height written twice": _set("fight_map", "heights", "+5", [[1, 1]]),
    "too deep": _set("fight_map", "heights", "-25", [[1, 1]]),
    "too high": _set("fight_map", "heights", "50", [[1, 1]]),
    "too far from bottom to top": _set("fight_map", "heights", "45", [[1, 1]]),
    "a cell with two heights": _set("fight_map", "heights", "15", [[8, 0]]),
    "a height off the map": _set("fight_map", "heights", "15", [[12, 0]]),
    "steps from the top down": _set(*_STAIRS, 0, [[7, 1], [6, 1]]),
    "steps between level cells": _set(*_STAIRS, 0, [[1, 1], [2, 1]]),
    "steps of ten feet": _set(*_STAIRS, 0, [[7, 2], [8, 2]]),
    "steps to a cell far off": _set(*_STAIRS, 0, [[1, 1], [7, 1]]),
    "steps cornerwise": _set(*_STAIRS, 0, [[6, 0], [7, 1]]),
    "steps named twice": lambda f: f["fight_map"]["stairs"].append([[6, 1], [7, 1]]),
    "steps of three cells": _set(*_STAIRS, 0, [[6, 1], [7, 1], [8, 1]]),
    "steps through a rock": lambda f: f["fight_map"]["blocked"].append([7, 1]),
    "steps through a wall": lambda f: f["line_of_sight"].append(
        [{"x": 7, "y": 1}, {"x": 7, "y": 2}]
    ),
}


async def test_a_damaged_map_starts_no_fight(server: Glitnir, maps: MapService) -> None:
    files: dict[str, Any] = {"not a map": "[1, 2]", "nothing": "null"}
    for name, damages in (("map_file", _DAMAGE), ("map_file_heights", _HEIGHTS_DAMAGE)):
        for kind, damage in damages.items():
            files[kind] = map_file(name)
            damage(files[kind])
    with beside(server, maps):
        async with server.player("user_damaged") as player:
            await player.begin(BROM)
            for kind, file in files.items():
                maps.file = file
                said = await _no_fight(player, monsters=["commoner"], map=CODE)
                assert said.startswith("A fight can't be played on this map: its file"), kind
            assert "A fight is running" not in await player.play("get_campaign")


async def test_a_mistyped_built_in_map_names_the_built_in_ones(
    server: Glitnir, maps: MapService
) -> None:
    with beside(server, maps):
        async with server.player("user_typo") as player:
            await player.begin(BROM)
            said = await _no_fight(player, monsters=["commoner"], map="tavren")
    assert said.startswith("No map has this code")
    assert "\nBuilt-in maps: open-field, forest-road, " in said


async def test_without_the_map_server_the_rest_goes_on(server: Glitnir, maps: MapService) -> None:
    with beside(server, maps):
        async with server.player("user_alone") as player:
            await player.begin(BROM)
            assert len((await player.client.list_tools()).tools) == 30
            maps.stop()
            began = time.monotonic()
            assert (await player.refused("make_map", setting="crypt")).startswith(_AWAY)
            said = await _no_fight(player, monsters=["commoner"], map=CODE)
            assert said.startswith(_AWAY)
            assert time.monotonic() - began < 4
            assert "Initiative" in await player.play(
                "start_fight", monsters=["commoner"], map="tavern"
            )
            assert len((await player.client.list_tools()).tools) == 30
            maps.start()
            assert CODE in await player.call("make_map", setting="crypt")


async def test_a_map_server_that_comes_later_is_found(server: Glitnir, maps: MapService) -> None:
    maps.stop()
    with beside(server, maps, run=_IMPATIENT):
        async with server.player("user_early") as player:
            assert len((await player.client.list_tools()).tools) == 24
            maps.start()
            async with server.player("user_early") as later:
                assert len((await later.client.list_tools()).tools) == 30


@pytest.mark.parametrize(
    ("fault", "words", "logged"),
    [
        ("silent", "The map maker took too long.", "TimeoutError"),
        ("huge", _AWAY, "a reply too long"),
        ("packed", _AWAY, "ValueError"),
        ("junk", _AWAY, "ValueError"),
        ("half a character", _AWAY, "ValueError"),
        ("elsewhere", _AWAY, "status 307"),
        (401, _AWAY, "status 401"),
        (500, _AWAY, "status 500"),
        (413, "This is too much for one call to the map maker.", "status 413"),
    ],
)
async def test_a_map_server_that_misbehaves_is_told_in_words(
    server: Glitnir, maps: MapService, fault: str | int, words: str, logged: str
) -> None:
    with beside(server, maps, run=_IMPATIENT):
        async with server.player("user_faults") as player:
            maps.fault = fault
            assert (await player.refused("make_map", setting="crypt")).startswith(words)
    assert f"map server: {logged}" in (server.data / "log").read_text()
    # Never sent twice: a map would be made twice.
    assert len(maps.tool_calls()) == 1


def _a_tool(name: str = "make_map", **changes: Any) -> dict[str, Any]:
    return {"name": name, "description": "Draws.", "inputSchema": {"type": "object"}, **changes}


@pytest.mark.parametrize(
    "tools",
    [
        [],
        [_a_tool("empty_the_store")],
        [_a_tool(inputSchema={})],
        [_a_tool(inputSchema=None)],
        [_a_tool(), _a_tool("get_map", inputSchema={"type": "string"})],
        [_a_tool(), _a_tool("get_map"), _a_tool()],
        [_a_tool(description="Draws. " * 20_000)],
        "none",
        None,
    ],
    ids=[
        "empty",
        "none of ours",
        "a schema of nothing",
        "no schema",
        "a schema of no object",
        "one twice",
        "endless",
        "a word",
        "null",
    ],
)
async def test_a_broken_list_of_map_tools_costs_nobody_the_others(
    server: Glitnir, maps: MapService, tools: Any
) -> None:
    maps.says["tools/list"] = {"result": {"tools": tools}}
    with beside(server, maps, run=_IMPATIENT):
        async with server.player("user_broken") as player:
            assert len((await player.client.list_tools()).tools) == 24
        del maps.says["tools/list"]
        async with server.player("user_broken") as player:
            assert len((await player.client.list_tools()).tools) == 30
        maps.says["tools/list"] = {"result": {"tools": tools}}
        async with server.player("user_broken") as player:
            assert len((await player.client.list_tools()).tools) == 30
            assert CODE in await player.call("make_map", setting="crypt")
    assert "in its list of tools" in (server.data / "log").read_text()


def _text(text: str) -> dict[str, Any]:
    return {"type": "text", "text": text}


def _image(data: str = PICTURE, kind: str = "image/png") -> dict[str, Any]:
    return {"type": "image", "data": data, "mimeType": kind}


@pytest.mark.parametrize(
    ("says", "logged"),
    [
        ({"result": {"content": []}}, "an empty answer"),
        ({"result": {"content": [_text(" ")]}}, "an empty answer"),
        ({"result": {"content": [_text("a" * 30_000)]}}, "a text too long"),
        ({"result": {"content": [_text("Drawn."), _image("not base64!")]}}, "a broken picture"),
        ({"result": {"content": [_image("")]}}, "a broken picture"),
        ({"result": {"content": [_image(kind="text/html")]}}, "a broken picture"),
        ({"error": {"code": -32603, "message": "Traceback: my-secret"}}, "an error"),
    ],
    ids=["empty", "blank", "long", "no picture", "empty picture", "a page", "an error"],
)
async def test_an_answer_that_helps_nobody_is_told_in_words(
    server: Glitnir, maps: MapService, says: dict[str, Any], logged: str
) -> None:
    maps.says["tools/call"] = says
    with beside(server, maps):
        async with server.player("user_unhelped") as player:
            said = await player.refused("make_map", setting="crypt")
    assert said.startswith("Something went wrong at the map maker, and everything else works.")
    log = (server.data / "log").read_text()
    assert f"map server: {logged}" in log
    assert "my-secret" not in said + log


async def test_an_endless_refusal_is_cut_short(server: Glitnir, maps: MapService) -> None:
    endless = {"content": [_text("No. " * 5_000)], "isError": True}
    maps.says["tools/call"] = {"result": endless}
    with beside(server, maps):
        async with server.player("user_long") as player:
            said = await player.refused("make_map", setting="crypt")
    assert said.startswith("No. No. ") and said.endswith("...")
    assert len(said) < 2_100


async def _asked(maps: MapService, times: int) -> None:
    for _ in range(80):
        if len(maps.tool_calls()) >= times:
            return
        await asyncio.sleep(0.05)
    raise AssertionError("the calls never came")


async def test_one_account_never_takes_every_line_to_the_map_server(
    server: Glitnir, maps: MapService
) -> None:
    maps.fault = "silent"
    with beside(server, maps):
        async with server.player("user_hoards") as many, server.player("user_waits") as other:
            hanging = [
                asyncio.create_task(many.refused("make_map", setting="crypt")) for _ in range(5)
            ]
            await _asked(maps, 5)
            assert not any(task.done() for task in hanging)
            said = await many.refused("make_map", setting="crypt")
            assert said.startswith("The map maker still works on 5 calls for this account.")
            maps.fault = None
            assert CODE in await other.call("make_map", setting="crypt")
            await asyncio.gather(*hanging)
            # What has ended counts no more.
            assert CODE in await many.call("make_map", setting="crypt")


async def test_no_map_is_saved_under_the_name_of_a_built_in_one(
    server: Glitnir, maps: MapService
) -> None:
    with beside(server, maps):
        async with server.player("user_names") as player:
            for name in ("tavern", "Forest Road", " Open-Field "):
                said = await player.refused("save_map", map=CODE, name=name)
                assert said.startswith("start_fight has a built-in map called")
                assert "Save this map under another name." in said
            assert maps.tool_calls() == []
            assert "The Tavern" in await player.call("save_map", map=CODE, name="The Tavern")
            await player.begin(BROM)
            text = await player.play("start_fight", monsters=["commoner"], map="tavern")
            assert "On the built-in map tavern." in text
            await player.play("end_fight")
            text = await player.play("start_fight", monsters=["commoner"], map=CODE)
            assert "built-in" not in text


async def test_the_instructions_say_what_a_picture_gives_away(
    server: Glitnir, maps: MapService
) -> None:
    with beside(server, maps):
        async with server.player("user_reads") as player:
            said = " ".join((player.client.instructions or "").split())
    assert "The picture shows every room and its name, a secret one too." in said
    assert "Tell the player what the notes say was left out." in said


async def test_the_log_names_no_map_account_or_address(
    server: Glitnir, maps: MapService, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING)
    with beside(server, maps):
        async with server.player("user_private") as player:
            await player.begin(BROM)
            await player.call("make_map", setting="crypt", title="My Secret Cellar")
            await player.refused("change_map", map=CODE, edits=["flood"])
            await player.play("start_fight", monsters=["commoner"], map=_LINK)
            maps.stop()
            await player.refused("get_map", map=CODE)
    log = (server.data / "log").read_text()
    assert "tool=make_map outcome=ok" in log
    assert "tool=change_map outcome=refused" in log
    assert "map server: ConnectError" in log
    for private in (CODE, TITLE, "My Secret Cellar", "room with this name", "user_private"):
        assert private not in log
    for private in (KEY, f"127.0.0.1:{maps.port}", "maps.example.test", player.code):
        assert private not in log


@pytest.mark.parametrize(
    ("signed", "key", "reason"),
    [
        (False, KEY, "--maps-url needs --sign-in-issuer"),
        (True, "", "--maps-url needs a key of 32 characters or more"),
        (True, "too-short", "--maps-url needs a key of 32 characters or more"),
    ],
)
def test_maps_half_set_never_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, signed: bool, key: str, reason: str
) -> None:
    monkeypatch.setenv("GLITNIR_MCP_MAPS_KEY", key)
    accounts = (
        "--sign-in-issuer",
        "https://id.example.com",
        "--public-url",
        "https://rules.example.com/mcp",
    )
    stopped = _cli(
        tmp_path, "--http", "--maps-url", "http://maps:8040/mcp", *(accounts if signed else ())
    )
    assert stopped.returncode == 2
    assert reason in stopped.stderr
    assert not key or key not in stopped.stderr
