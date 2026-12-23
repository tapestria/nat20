"""What an app sees of the server, over each way of reaching it."""

from __future__ import annotations

import logging
import socket
import sqlite3
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest
from mcp import Client, StdioServerParameters

from glitnir_mcp.limits import Limits
from glitnir_mcp.server import create_server
from glitnir_mcp.store import Store, code_key
from tests.conftest import BROM, Player

_RUN = "from glitnir_mcp.cli import main; main()"


async def test_the_tools_say_what_they_are(player: Player) -> None:
    tools = {tool.name: tool for tool in (await player.client.list_tools()).tools}
    assert set(tools) == {
        "start_campaign",
        "get_campaign",
        "add_character",
        "search_srd",
        "get_srd_entry",
        "roll_dice",
        "make_check",
        "cast_or_use",
        "change_inventory",
        "create_item",
        "find_items",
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
        "roll_dice",
        "make_check",
    }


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
        for _ in range(100):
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
