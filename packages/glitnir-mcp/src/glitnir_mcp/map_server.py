"""The map server: another MCP server, on a private network, that draws battle maps. Its
tools are passed on as it describes them, and a fight can take place on one of its maps.

It believes this server alone about who calls: each request carries a token that says so
for a minute, signed with a key that only the two of them have."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from collections import Counter
from collections.abc import Mapping
from typing import Any

import httpx2
import jwt
from mcp_types import CallToolResult, ImageContent, TextContent, Tool
from mcp_types.methods import validate_server_result
from mcp_types.version import HANDSHAKE_PROTOCOL_VERSIONS
from pydantic import ValidationError
from pydantic_core import from_json

from glitnir_mcp.errors import GameError

_LOGGER = logging.getLogger("glitnir_mcp")

# What a player's assistant gets of it. Any other tool it has stays between the two servers.
MAP_TOOLS = ("make_map", "change_map", "get_map", "save_map", "find_maps", "delete_map")
_FILE_TOOL = "get_map_file"
LEAST_KEY = 32  # characters
_TOKEN_SECONDS = 60
_CONNECT_SECONDS = 3
_MOST_CONNECTIONS = 40
_MOST_BYTES = 2 * 1024 * 1024  # a reply with a picture. The biggest seen has less than half of it
# Calls of one account at once. A few that hang leave the others their connections.
_MOST_AT_ONCE = 5
# Characters. The tools have some 10,000 now, and every chat pays for them.
_MOST_LISTED = 40_000
_MOST_TEXT, _MOST_REFUSED = 20_000, 2_000
_PICTURES = frozenset({"image/gif", "image/jpeg", "image/png", "image/webp"})

_AWAY = (
    "The map maker can't be reached right now, and everything else works. Try again in a few "
    "minutes. start_fight has built-in maps that need no map maker."
)
_UNWELL = (
    "Something went wrong at the map maker, and everything else works. Try again in a few "
    "minutes. start_fight has built-in maps that need no map maker."
)
_BUSY = (
    f"The map maker still works on {_MOST_AT_ONCE} calls for this account. Wait for one of them, "
    "then try again."
)
_SLOW = "The map maker took too long. Try again in a minute, or ask for less at once."
_LONG = "This is too much for one call to the map maker. Ask for less at once."


class MapRefusedError(GameError):
    """The map server's own refusal, in its words."""


class MapServer:
    def __init__(
        self,
        url: str,
        key: str,
        *,
        drawing_seconds: float = 60,
        reading_seconds: float = 10,
        listing_seconds: float = 3,
        list_kept_seconds: float = 60,
        list_retry_seconds: float = 10,
    ) -> None:
        self._url, self._key = url, key
        self._drawing, self._reading = drawing_seconds, reading_seconds
        self._listing = listing_seconds
        self._kept, self._retry = list_kept_seconds, list_retry_seconds
        self._http = httpx2.AsyncClient(
            # Nothing on the way: this is a call to a neighbor.
            trust_env=False,
            # Many servers hang up after 5 idle seconds, and a call just then would be lost.
            limits=httpx2.Limits(max_connections=_MOST_CONNECTIONS, keepalive_expiry=2),
        )
        self._tools: list[Tool] = []
        self._ask_again = 0.0
        self._asking = asyncio.Lock()
        self._under_way: Counter[str] = Counter()

    async def tools(self) -> list[Tool]:
        """Its tools for the player's assistant. While it is away, or its list is
        one that an app couldn't use, those it had before."""
        async with self._asking:
            if time.monotonic() >= self._ask_again:
                wait = self._retry
                try:
                    listed = await self._ask("tools/list", {}, None, self._listing)
                    self._tools = _usable(listed["tools"])
                except GameError:
                    pass  # logged where it happened
                except (KeyError, TypeError, ValueError) as exc:
                    _LOGGER.warning("map server: %s in its list of tools", type(exc).__name__)
                else:
                    wait = self._kept
                self._ask_again = time.monotonic() + wait
        return self._tools

    async def call(
        self, tool: str, arguments: Mapping[str, Any], account: str
    ) -> list[TextContent | ImageContent]:
        """What the tool answers, for this account."""
        content = await self._call(tool, arguments, account, self._drawing)
        # Without a word an assistant would make a map up.
        if not any(isinstance(c, ImageContent) or c.text.strip() for c in content):
            raise self._away("an empty answer", _UNWELL)
        if sum(len(c.text) for c in content if isinstance(c, TextContent)) > _MOST_TEXT:
            raise self._away("a text too long", _UNWELL)
        if not all(_can_be_shown(c) for c in content if isinstance(c, ImageContent)):
            raise self._away("a broken picture", _UNWELL)
        return content

    async def file(self, wanted: str, account: str) -> Any:
        """The file of a map, by what the player calls it: a code, a link or a saved name."""
        content = await self._call(_FILE_TOOL, {"map": wanted}, account, self._reading)
        try:
            # No file at all would be read as no wish for one, and played on a built-in map.
            return from_json(content[0].text) or {}  # type: ignore[union-attr]
        except (IndexError, AttributeError, ValueError) as exc:
            raise self._away(type(exc).__name__) from None

    async def _call(
        self, tool: str, arguments: Mapping[str, Any], account: str, seconds: float
    ) -> list[TextContent | ImageContent]:
        if self._under_way[account] >= _MOST_AT_ONCE:
            raise GameError(_BUSY)
        asked = {"name": tool, "arguments": arguments}
        self._under_way[account] += 1
        try:
            answer = await self._ask("tools/call", asked, account, seconds)
        finally:
            self._under_way[account] -= 1
            if not self._under_way[account]:
                del self._under_way[account]
        try:
            result = CallToolResult.model_validate(answer)
        except ValidationError as exc:
            raise self._away(type(exc).__name__) from None
        content = [c for c in result.content if isinstance(c, TextContent | ImageContent)]
        if result.is_error:
            said = " ".join(c.text for c in content if isinstance(c, TextContent))
            said = said.removeprefix(f"Error executing tool {tool}: ")
            if len(said) > _MOST_REFUSED:
                said = f"{said[:_MOST_REFUSED]}..."
            raise MapRefusedError(said if said.strip() else _UNWELL)
        return content

    async def _ask(
        self, method: str, params: Mapping[str, Any], account: str | None, seconds: float
    ) -> Any:
        """The result of one request. It isn't sent twice: a map would be made twice."""
        request = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        headers = {
            "accept": "application/json, text/event-stream",
            "accept-encoding": "identity",
            "authorization": f"Bearer {self._token(account)}",
        }
        body = bytearray()
        try:
            async with (
                asyncio.timeout(seconds),
                self._http.stream(
                    "POST",
                    self._url,
                    json=request,
                    headers=headers,
                    timeout=httpx2.Timeout(seconds, connect=_CONNECT_SECONDS),
                ) as reply,
            ):
                if reply.status_code == 413:
                    _LOGGER.warning("map server: status 413")
                    raise GameError(_LONG)
                if reply.status_code != 200:
                    raise self._away(f"status {reply.status_code}")
                # As it was sent: a packed reply could unpack to any size.
                async for piece in reply.aiter_raw():
                    body += piece
                    if len(body) > _MOST_BYTES:
                        raise self._away("a reply too long")
            # Unlike `json`, it refuses text that can't be sent on, such as half a character.
            answer = from_json(bytes(body))
            if isinstance(answer, dict) and "error" in answer:
                raise self._away("an error", _UNWELL)
            return answer["result"]
        except httpx2.ConnectTimeout as exc:
            raise self._away(type(exc).__name__) from None
        except (TimeoutError, httpx2.TimeoutException) as exc:
            _LOGGER.warning("map server: %s", type(exc).__name__)
            raise GameError(_SLOW) from None
        except (
            httpx2.HTTPError,
            httpx2.InvalidURL,
            KeyError,
            TypeError,
            ValueError,
        ) as exc:
            raise self._away(type(exc).__name__) from None

    def _token(self, account: str | None) -> str:
        now = int(time.time())
        claims: dict[str, Any] = {"iss": "glitnir", "aud": "maps", "iat": now}
        claims["exp"] = now + _TOKEN_SECONDS
        if account is not None:
            claims["sub"] = account
        return jwt.encode(claims, self._key, algorithm="HS256")

    def _away(self, why: str, said: str = _AWAY) -> GameError:
        _LOGGER.warning("map server: %s", why)
        return GameError(said)


def _usable(listed: Any) -> list[Tool]:
    """The tools to offer. One that an app can't take would cost it all the others too, so
    ``ValueError`` when any is such a one."""
    tools = [
        # Without an output schema: only text and pictures are passed on.
        tool.model_copy(update={"output_schema": None})
        for tool in map(Tool.model_validate, listed)
        if tool.name in MAP_TOOLS
    ]
    if not tools or len({tool.name for tool in tools}) < len(tools):
        raise ValueError("no tools, or two of one name")
    shown = [tool.model_dump(mode="json", by_alias=True, exclude_none=True) for tool in tools]
    if len(json.dumps(shown)) > _MOST_LISTED:
        raise ValueError("too long")
    # What the SDK checks when it sends the list, and answers with an error for all of it.
    for version in HANDSHAKE_PROTOCOL_VERSIONS:
        validate_server_result("tools/list", version, {"tools": shown})
    return tools


def _can_be_shown(picture: ImageContent) -> bool:
    try:
        return bool(base64.b64decode(picture.data, validate=True)) and (
            picture.mime_type in _PICTURES
        )
    except ValueError:
        return False


__all__ = ["LEAST_KEY", "MAP_TOOLS", "MapRefusedError", "MapServer"]
