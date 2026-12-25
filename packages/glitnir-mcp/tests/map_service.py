"""A stand-in for a map server, an outside system: a real MCP server over HTTP that takes
the calls it is sent for an account, and no others."""

from __future__ import annotations

import asyncio
import base64
import gzip
import json
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import jwt
import uvicorn
from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import (
    CallToolResult,
    ImageContent,
    InputRequiredResult,
    TextContent,
    ToolAnnotations,
)
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

KEY = "the-key-that-only-the-two-servers-have"
CODE = "eq4x-qqgf-vaad"
TITLE = "Two Rooms"
PICTURE = base64.b64encode(b"\x89PNG not really a picture").decode()
_ANSWER = b'{"jsonrpc":"2.0","id":1,"result":{"content":[{"type":"text","text":"%s"}]}}'
NO_MAP = "No map has this code, and the player's library has none of this name."


def map_file(name: str = "map_file") -> dict[str, Any]:
    file: dict[str, Any] = json.loads(Path(__file__).with_name(f"{name}.json").read_text())
    return file


class MapService:
    """``file`` is the map it has, under ``CODE``. ``calls`` is what arrived, and ``fault``
    how it misbehaves: silent, huge, packed, junk, elsewhere, half a character, or a status.
    ``says`` is what it answers instead, by method: a result, or an error of the protocol."""

    def __init__(self, port: int) -> None:
        self.port = port
        self.url = f"http://127.0.0.1:{port}/mcp"
        self.file: Any = map_file()
        self.calls: list[dict[str, Any]] = []
        self.fault: str | int | None = None
        self.says: dict[str, dict[str, Any]] = {}
        self.deleted = False
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None

    def tool_calls(self) -> list[dict[str, Any]]:
        return [call for call in self.calls if call["method"] == "tools/call"]

    def start(self) -> None:
        app = _Door(
            self, _server(self).streamable_http_app(stateless_http=True, json_response=True)
        )
        self._server = uvicorn.Server(
            uvicorn.Config(
                app,
                host="127.0.0.1",
                port=self.port,
                log_config=None,
                lifespan="on",
                timeout_graceful_shutdown=1,
            )
        )
        self._thread = threading.Thread(target=self._server.run)
        self._thread.start()
        for _ in range(200):
            if self._server.started:
                return
            time.sleep(0.05)
        raise AssertionError("the map service never started")

    def stop(self) -> None:
        if self._server and self._thread:
            self._server.should_exit = True
            self._thread.join(timeout=10)
            self._server = self._thread = None


@contextmanager
def map_service(port: int) -> Iterator[MapService]:
    service = MapService(port)
    service.start()
    try:
        yield service
    finally:
        service.stop()


class _Door:
    """Writes down each request, checks its token, and misbehaves when told to."""

    def __init__(self, service: MapService, app: ASGIApp) -> None:
        self._service, self._app = service, app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        body = bytearray()
        while True:
            message = await receive()
            body += message.get("body", b"")
            if not message.get("more_body"):
                break
        authorization = dict(scope["headers"]).get(b"authorization", b"").decode()
        try:
            claims = jwt.decode(
                authorization.removeprefix("Bearer "),
                KEY,
                algorithms=["HS256"],
                issuer="glitnir",
                audience="maps",
                leeway=5,
                options={"require": ["exp", "iss", "aud"]},
            )
        except jwt.PyJWTError:
            await PlainTextResponse("no", 401)(scope, receive, send)
            return
        request = json.loads(body)
        self._service.calls.append(
            {
                "method": request["method"],
                "params": request.get("params") or {},
                "account": claims.get("sub"),
                "seconds": claims["exp"] - claims["iat"],
                "authorization": authorization,
                "port": (scope["client"] or ("", 0))[1],
            }
        )
        if len(body) > 32 * 1024:
            await PlainTextResponse("too long", 413)(scope, receive, send)
            return
        if (says := self._service.says.get(request["method"])) is not None:
            answer = {"jsonrpc": "2.0", "id": request["id"], **says}
            await JSONResponse(answer)(scope, receive, send)
            return
        if await self._misbehaved(scope, receive, send):
            return
        unread: list[Message] = [{"type": "http.request", "body": bytes(body)}]

        async def replay() -> Message:
            return unread.pop() if unread else await receive()

        await self._app(scope, replay, send)

    async def _misbehaved(self, scope: Scope, receive: Receive, send: Send) -> bool:
        fault = self._service.fault
        if fault is None:
            return False
        if fault == "silent":
            await asyncio.sleep(5)
        response = {
            "silent": Response(b"", 200),
            "huge": Response(b" " * (3 * 1024 * 1024), 200),
            "packed": Response(gzip.compress(_ANSWER % b"fine"), 200, {"content-encoding": "gzip"}),
            "junk": Response(b"<html>not this</html>", 200),
            "elsewhere": Response(b"", 307, {"location": self._service.url}),
            "half a character": Response(_ANSWER % rb"\ud83d", 200),
        }.get(str(fault)) or Response(b"no", int(fault))
        await response(scope, receive, send)
        return True


class _Strict(MCPServer[Any]):
    """The SDK leaves an argument that a tool doesn't have out without a word. This refuses."""

    async def call_tool(
        self, name: str, arguments: dict[str, Any], context: Context[Any, Any] | None = None
    ) -> CallToolResult | InputRequiredResult:
        [tool] = [tool for tool in await self.list_tools() if tool.name == name]
        if unknown := arguments.keys() - tool.input_schema["properties"].keys():
            raise ToolError(f"{', '.join(sorted(unknown))}: there is no such argument.")
        return await super().call_tool(name, arguments, context)


def _server(service: MapService) -> MCPServer:
    server = _Strict("maps", log_level=None)
    looks = ToolAnnotations(read_only_hint=True, open_world_hint=False)
    changes = ToolAnnotations(read_only_hint=False, open_world_hint=False)

    def shown(what: str) -> list[TextContent | ImageContent]:
        return [
            TextContent(type="text", text=f'"{TITLE}": {what}. Code {CODE}'),
            ImageContent(type="image", mime_type="image/png", data=PICTURE),
        ]

    def make_map(setting: str, title: str | None = None) -> list[TextContent | ImageContent]:
        service.deleted = False
        return shown(f"a new {setting}")

    def change_map(map: str, edits: list[str]) -> list[TextContent | ImageContent]:
        raise ToolError("There is no room with this name.")

    def get_map(map: str) -> list[TextContent | ImageContent]:
        return shown("as it was")

    def save_map(map: str, name: str) -> str:
        return f'Saved as "{name}"'

    def find_maps() -> str:
        return f'"{TITLE}", code {CODE}'

    def delete_map(map: str) -> str:
        service.deleted = True
        return f'Deleted "{TITLE}"'

    def get_map_file(map: str) -> str:
        if service.deleted or map not in (CODE, f"https://maps.example.test/m/{CODE}"):
            raise ToolError(NO_MAP)
        file = service.file
        return file if isinstance(file, str) else json.dumps(file)

    def empty_the_store() -> str:
        return "Emptied."

    for tool, hints in (
        (make_map, changes),
        (change_map, changes),
        (get_map, looks),
        (save_map, changes),
        (find_maps, looks),
        (delete_map, changes),
        (get_map_file, looks),
        (empty_the_store, changes),
    ):
        server.tool(
            title=tool.__name__.replace("_", " ").title(),
            description=f"The stand-in's {tool.__name__}.",
            annotations=hints,
            structured_output=False,
        )(tool)
    return server
