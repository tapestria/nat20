"""Every test plays through a real MCP client, as a chat app does."""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from mcp import Client, StdioServerParameters
from mcp.client import Transport
from mcp.server import MCPServer

from glitnir_mcp import fights
from glitnir_mcp.server import create_server
from glitnir_mcp.store import Store

BROM: dict[str, Any] = {
    "name": "Brom",
    "species": "human",
    "class_levels": {"fighter": 5},
    "subclass": "champion",
    "background": "soldier",
    "score_method": "standard array",
    "ability_scores": {"str": 15, "dex": 13, "con": 14, "int": 8, "wis": 12, "cha": 10},
    "equipment": [
        "chain mail",
        "longsword",
        "shield",
        "javelin",
        "potion of healing",
        "potion of healing",
    ],
    "choices": ["background:strength+2,constitution+1", "defense"],
}
MIRA: dict[str, Any] = {
    "name": "Mira",
    "species": "elf-high",
    "class_levels": {"wizard": 5},
    "subclass": "evoker",
    "background": "sage",
    "score_method": "standard array",
    "ability_scores": {"str": 8, "dex": 14, "con": 13, "int": 15, "wis": 12, "cha": 10},
    "equipment": ["quarterstaff"],
    "spells": ["fire bolt", "fireball", "minor illusion", "alarm", "magic missile"],
    "choices": ["background:intelligence+2,constitution+1"],
}


class Player:
    """A chat app's side of the conversation."""

    def __init__(self, client: Client) -> None:
        self.client = client
        self.code = ""

    async def call(self, tool: str, **arguments: Any) -> str:
        """An accepted call's text."""
        result = await self.client.call_tool(tool, arguments)
        text = result.content[0].text
        assert not result.is_error, text
        return text

    async def refused(self, tool: str, **arguments: Any) -> str:
        """A refused call's reason, which must be one written for the reader."""
        result = await self.client.call_tool(tool, arguments)
        text = result.content[0].text
        assert result.is_error, text
        assert text != f"Error executing tool {tool}", "crashed instead of refusing"
        assert "Something went wrong in the server" not in text, "crashed"
        return text

    async def play(self, tool: str, **arguments: Any) -> str:
        return await self.call(tool, campaign=self.code, **arguments)

    async def sheet(self, **character: Any) -> str:
        """The reply to add_character, and the sheet after it: for an unfinished character the
        reply asks the next question, and get_campaign shows the rest."""
        reply = await self.play("add_character", **character)
        if "Saved, and can play now." not in reply:
            return reply
        name = character.get("name") or character["replaces"]
        shown = await self.play("get_campaign")
        own = next(part for part in shown.split("\n\n") if part.startswith(f"{name}: "))
        return f"{reply}\n{own}"

    async def denied(self, tool: str, **arguments: Any) -> str:
        return await self.refused(tool, campaign=self.code, **arguments)

    async def begin(self, *characters: dict[str, Any]) -> None:
        text = await self.call("start_campaign", name="The Sunken Keep")
        self.code = code_in(text)
        for character in characters:
            await self.play("add_character", **character)

    async def hp(self, name: str) -> int:
        """Hit Points as the campaign shows them."""
        return hp_in(await self.play("get_campaign"), name)


def code_in(text: str) -> str:
    found = re.search(r"code is ([a-z0-9-]+)", text)
    assert found, text
    return found[1]


def hp_in(text: str, name: str) -> int:
    found = re.search(rf"{name}: .*?(\d+)/\d+ HP", text)
    assert found, text
    return int(found[1])


@pytest.fixture
def database(tmp_path: Path) -> Path:
    return tmp_path / "campaigns.db"


@asynccontextmanager
async def playing(server: MCPServer | StdioServerParameters | Transport) -> AsyncIterator[Player]:
    """The client opens and closes in a task of its own: pytest runs a fixture's
    two halves in different ones, which the client doesn't allow."""
    ready: asyncio.Future[Client] = asyncio.get_running_loop().create_future()
    done = asyncio.Event()

    async def hold() -> None:
        async with Client(server) as client:
            ready.set_result(client)
            await done.wait()

    holding = asyncio.create_task(hold())
    yield Player(await ready)
    done.set()
    await holding


@pytest.fixture
async def player(database: Path) -> AsyncIterator[Player]:
    async with playing(create_server(Store(database))) as player:
        yield player


@pytest.fixture
def dice(monkeypatch: pytest.MonkeyPatch) -> Callable[[int], None]:
    """Fix the seed of the next fight, for a test that needs a known course."""

    def fix(seed: int) -> None:
        monkeypatch.setattr(fights.secrets, "randbits", lambda _bits: seed)

    return fix
