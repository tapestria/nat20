"""What an app sees of the server, over each way of reaching it."""

from __future__ import annotations

import gc
import logging
import re
import socket
import sqlite3
import subprocess
import sys
import time
import tracemalloc
from collections.abc import Iterator
from contextlib import closing
from importlib.metadata import requires, version
from pathlib import Path
from typing import Any

import httpx2
import pytest
from mcp import Client, StdioServerParameters

from glitnir_mcp import picks, srd
from glitnir_mcp.limits import Limits
from glitnir_mcp.map_server import MapServer
from glitnir_mcp.server import create_server
from glitnir_mcp.store import Store, code_key
from tests.conftest import BROM, MIRA, Player

_RUN = "from glitnir_mcp.cli import main; main()"


async def test_the_tools_say_what_they_are(player: Player) -> None:
    tools = {tool.name: tool for tool in (await player.client.list_tools()).tools}
    assert set(tools) == {
        "start_campaign",
        "get_campaign",
        "add_character",
        "level_up",
        "search_srd",
        "get_srd_entry",
        "roll_dice",
        "make_check",
        "cast_or_use",
        "change_inventory",
        "create_item",
        "remove_creation",
        "save_npc",
        "find_items",
        "create_monster",
        "find_monsters",
        "change_hp",
        "take_rest",
        "start_fight",
        "fight_action",
        "end_fight",
        "make_ruling",
    }
    for tool in tools.values():
        assert tool.title
        assert tool.description
        assert tool.annotations is not None
        assert tool.annotations.open_world_hint is False
    looks = {name for name, tool in tools.items() if tool.annotations.read_only_hint}
    assert looks == {
        "get_campaign",
        "search_srd",
        "get_srd_entry",
        "find_items",
        "find_monsters",
        "roll_dice",
        "make_check",
    }


async def test_the_same_call_again_changes_nothing_where_the_tool_says_so(player: Player) -> None:
    await player.begin(BROM)
    await player.play("start_fight", monsters=["ogre"], distance_ft=60)
    calls: dict[str, dict[str, Any]] = {
        "end_fight": {},
        "create_item": {
            "name": "Ember",
            "description": "It is warm to the touch.",
            "kind": "weapon",
            "rarity": "uncommon",
            "base": "longsword",
            "bonus": 1,
        },
        "create_monster": {"name": "Frost Wolf", "description": "White.", "based_on": "wolf"},
        "save_npc": {"name": "Vero", "stat_block": "guard", "secrets": "Takes bribes."},
    }
    tools = (await player.client.list_tools()).tools
    assert calls.keys() == {t.name for t in tools if t.annotations.idempotent_hint}
    for tool, arguments in calls.items():
        await player.play(tool, **arguments)
        after = await player.play("get_campaign")
        await player.client.call_tool(tool, {"campaign": player.code, **arguments})
        assert await player.play("get_campaign") == after


async def test_a_character_takes_no_long_search(
    player: Player, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every question of a new character is worked out for the suggestions, and each looks up
    many names. Others wait meanwhile, so no name is read twice."""
    wizard = {**MIRA, "class_levels": {"wizard": 9}, "spells": [], "spellbook": []}
    await player.begin(wizard)
    read = 0
    normalize = srd.unicodedata.normalize

    def counting(form: Any, text: str) -> str:
        nonlocal read
        read += 1
        return normalize(form, text)

    monkeypatch.setattr(srd.unicodedata, "normalize", counting)
    await player.play("add_character", **{**wizard, "name": "Ada"})
    assert read < 100


async def test_add_character_names_every_kind_of_pick(player: Player) -> None:
    tools = {tool.name: tool for tool in (await player.client.list_tools()).tools}
    fields = tools["add_character"].input_schema["properties"]
    for kind in picks.TITLES:
        assert f"`{kind}:" in fields["choices"]["description"]
    assert "Mystic Arcanum" in fields["spells"]["description"]


async def test_no_argument_spells_out_that_it_may_be_null(player: Player) -> None:
    """Every chat pays for the lists of the tools: over 6,000 characters of "or null"."""
    schemas = str([tool.input_schema for tool in (await player.client.list_tools()).tools])
    assert "'type': 'null'" not in schemas
    assert "'default': None" not in schemas
    await player.begin(BROM)
    text = await player.play("change_hp", character="Brom", kind="damage", amount="1", **_NONE)
    assert "Brom takes 1 damage" in text


_NONE: dict[str, Any] = {"damage_type": None}


def _without_limit(schema: dict[str, Any], defs: dict[str, Any], path: str) -> Iterator[str]:
    """The texts, numbers, lists and objects in a tool's arguments that may be of any size."""
    schema = defs[schema["$ref"].rpartition("/")[2]] if "$ref" in schema else schema
    for option in schema.get("anyOf", ()):
        yield from _without_limit(option, defs, path)
    for name, part in schema.get("properties", {}).items():
        yield from _without_limit(part, defs, f"{path}.{name}")
    kind = schema.get("type")
    if kind == "string" and not schema.keys() & {"maxLength", "enum", "const"}:
        yield path
    if kind in ("integer", "number") and not schema.keys() & {"maximum", "enum"}:
        yield path
    if kind == "array":
        if "maxItems" not in schema:
            yield path
        yield from _without_limit(schema["items"], defs, f"{path}[]")
    if isinstance(values := schema.get("additionalProperties"), dict):
        if "maxProperties" not in schema:
            yield path
        names = {"type": "string"} | schema.get("propertyNames", {})
        yield from _without_limit(names, defs, f"{path} key")
        yield from _without_limit(values, defs, f"{path} value")


async def test_every_argument_has_a_size_limit(database: Path) -> None:
    # A server with a map server has a start_fight of its own. Nothing answers at this address.
    maps = MapServer("http://127.0.0.1:9/mcp", "k" * 32)
    for beside in (None, maps):
        async with Client(create_server(Store(database), accounts=True, maps=beside)) as client:
            tools = (await client.list_tools()).tools
        schemas = {tool.name: tool.input_schema for tool in tools}
        assert len(schemas) == 24
        unlimited = [
            path
            for name, schema in schemas.items()
            for path in _without_limit(schema, schema.get("$defs", {}), name)
            # add_character refuses a score that isn't 3 to 20 itself.
            if ".ability_scores." not in path
        ]
        assert unlimited == []


async def test_refused_calls_leave_nothing_in_memory(player: Player) -> None:
    """They aren't counted, so whatever stays of one stays of thousands."""
    await player.begin(BROM)
    tracemalloc.start()
    try:
        before, _ = tracemalloc.get_traced_memory()
        for n in range(8):
            text = await player.denied("add_character", score_method=f"{n}" + "\ufdfa" * 40_000)
            assert "score_method" in text
            srd.key(f"{n}" + "\ufdfa" * 40_000)  # as for the name of a map
        gc.collect()
        after, _ = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert after - before < 1_000_000


async def test_the_instructions_credit_the_srd(player: Player) -> None:
    assert "Creative\nCommons Attribution 4.0" in (player.client.instructions or "")


async def test_the_log_never_holds_a_code(player: Player, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger="glitnir_mcp"):
        await player.begin(BROM)
        await player.denied("make_check", character="Zed", kind="skill", name="stealth")
    lines = [r.getMessage() for r in caplog.records if r.name == "glitnir_mcp"]
    assert [line.split()[:2] for line in lines] == [
        ["tool=start_campaign", "outcome=ok"],
        ["tool=add_character", "outcome=ok"],
        ["tool=make_check", "outcome=refused"],
    ]
    assert lines[-1].endswith(f"campaign={code_key(player.code)[:8]}")
    assert player.code not in "".join(lines)
    assert "Zed" not in "".join(lines)


async def test_a_crash_is_logged_without_what_the_campaign_says(
    player: Player, database: Path, caplog: pytest.LogCaptureFixture
) -> None:
    await player.begin(BROM)
    with closing(sqlite3.connect(database, autocommit=True)) as db:
        # As a later version would find it, had a character's build changed shape.
        db.execute("UPDATE campaigns SET state = json_remove(state, '$.characters[0].build')")
    result = await player.client.call_tool("get_campaign", {"campaign": player.code})
    assert result.is_error
    assert "Something went wrong in the server" in result.content[0].text
    logged = "\n".join(logging.Formatter().format(record) for record in caplog.records)
    assert "tool=get_campaign crashed: ValidationError at " in logged
    assert "Brom" not in logged


async def test_a_public_server_limits_each_campaign_and_new_ones(database: Path) -> None:
    now = [0.0]
    limits = Limits(calls_per_minute=3, campaigns_per_minute=2, clock=lambda: now[0])
    async with Client(create_server(Store(database), limits)) as client:
        one, two = Player(client), Player(client)
        await one.begin()
        await two.begin()
        assert "Too many new campaigns" in await one.refused("start_campaign", name="Third")
        for _ in range(3):
            await one.play("get_campaign")
        assert "Too many calls" in await one.denied("get_campaign")
        await two.play("get_campaign")
        now[0] = 61.0
        await one.play("get_campaign")
        await one.call("start_campaign", name="Third")


async def test_over_stdio_a_campaign_outlives_the_process(tmp_path: Path) -> None:
    server = StdioServerParameters(
        command=sys.executable, args=["-c", _RUN, "--data-dir", str(tmp_path)]
    )
    async with Client(server) as client:
        first = Player(client)
        await first.begin(BROM)
        await first.play("start_fight", monsters=["ogre"])
    async with Client(server) as client:
        second = Player(client)
        second.code = first.code
        assert "A fight is running" in await second.play("get_campaign")


@pytest.fixture
def http_server(tmp_path: Path) -> Iterator[str]:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    process = subprocess.Popen(
        [sys.executable, "-c", _RUN, "--http", "--port", str(port), "--data-dir", str(tmp_path)]
    )
    try:
        for _ in range(200):
            with socket.socket() as probe:
                if probe.connect_ex(("127.0.0.1", port)) == 0:
                    break
            time.sleep(0.1)
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        process.terminate()
        process.wait(timeout=10)


async def test_over_http_two_apps_share_a_campaign(http_server: str) -> None:
    async with Client(http_server) as one, Client(http_server) as two:
        first, second = Player(one), Player(two)
        await first.begin(BROM)
        second.code = first.code
        await second.play("change_hp", character="Brom", kind="damage", amount="3")
        assert await first.hp("Brom") == await second.hp("Brom")


async def test_over_http_a_huge_request_is_refused(http_server: str) -> None:
    async with httpx2.AsyncClient() as web:
        answer = await web.post(http_server, content=b" " * 300_000)
    assert answer.status_code == 413


@pytest.mark.parametrize("package", ["glitnir-mcp", "nat20-bridge", "dnd5e-engine"])
def test_a_package_asks_for_the_minor_of_its_neighbors_it_was_written_with(package: str) -> None:
    ours = "dnd5e-engine|dnd5e-srd-data|nat20-bridge"
    floors = re.findall(rf"^({ours})>=(\d+\.\d+)", "\n".join(requires(package) or []), re.M)
    assert floors
    assert floors == [(name, version(name).rpartition(".")[0]) for name, _ in floors]
