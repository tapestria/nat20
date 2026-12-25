"""A server with pages and accounts in this process, so that a test can fix its dice, the player
who keeps the campaigns, and the browsers that look."""

from __future__ import annotations

import re
import threading
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx2
import uvicorn
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from glitnir_mcp.limits import Viewers
from glitnir_mcp.pages import PATH, SIGNED_IN, add_pages
from glitnir_mcp.server import create_server
from glitnir_mcp.signin import Issuer, add_sign_in, address
from glitnir_mcp.store import Store
from glitnir_mcp.visiting import Door
from tests.conftest import BROM, Player, playing
from tests.sign_in_service import SignInService
from tests.test_accounts import _wait_for

CLIENT_ID = "pages-1"
SHARE = "Let anyone with the link watch"
UNSHARE = "Make it private again"


@contextmanager
def page_server(
    database: Path,
    service: SignInService,
    viewers: Viewers | None = None,
    sign_ins: Viewers | None = None,
    *,
    origin: str | None = None,
) -> Iterator[str]:
    """Its address. ``origin``: the public one, when that is another."""
    here = service.audience.removesuffix("/mcp")
    public = origin or here
    store = Store(database)
    server = create_server(store, accounts=True, pages=f"{public}{PATH}")
    app = server.streamable_http_app(stateless_http=True, json_response=True)
    issuer = Issuer(address(service.url))
    add_pages(app, store, Door(issuer, CLIENT_ID, public, SIGNED_IN), viewers, sign_ins)
    add_sign_in(app, issuer=issuer, public_url=address(service.audience), max_body_size=256 * 1024)
    port = urlsplit(here).port
    assert port
    running = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_config=None))
    thread = threading.Thread(target=running.run)
    thread.start()
    _wait_for(port)
    try:
        yield here
    finally:
        running.should_exit = True
        thread.join(timeout=10)


class Host(Player):
    """The player who keeps the campaigns. Each is on an account of its own: an account has only
    one of a name."""

    def __init__(self, client: Client, http: httpx2.AsyncClient, service: SignInService) -> None:
        super().__init__(client)
        self._http = http
        self._service = service
        self.account = ""
        self.accounts = 0

    def use(self, account: str) -> None:
        self.account = account
        self._http.headers["authorization"] = f"Bearer {self._service.token(account)}"

    async def begin(self, *characters: dict[str, Any]) -> None:
        self.accounts += 1
        self.use(f"user_host_{self.accounts}")
        await super().begin(*characters)


class Browser:
    """One browser, with the cookies it was given."""

    def __init__(self, http: httpx2.AsyncClient, service: SignInService) -> None:
        self.http = http
        self.service = service

    async def sign_in(self, link: str, account: str) -> httpx2.Response:
        """From the page to the sign-in service and back. Returns where it ends."""
        self.service.visitor = account
        return await self.http.get(sign_in_address(link), follow_redirects=True)

    async def press(self, link: str, button: str, **headers: str) -> httpx2.Response:
        """Press a button that the page has, as a browser does it."""
        page = await self.http.get(link)
        return await self.send(link, form_of(page.text, button), **headers)

    async def send(self, link: str, form: str, **headers: str) -> httpx2.Response:
        """``headers``: instead of the page's origin, which all browsers send."""
        site = "{0.scheme}://{0.netloc}".format(urlsplit(link))
        named = {name.replace("_", "-"): value for name, value in headers.items()}
        return await self.http.post(f"{site}{form}", headers=named or {"origin": site})


def sign_in_address(link: str) -> str:
    site, code = link.split(PATH)
    return f"{site}{PATH}sign-in?to={code}"


def form_of(page: str, button: str) -> str:
    """Where a button's form goes."""
    found = re.search(rf'<form [^>]*action="([^"]+)">(?:(?!</form>).)*<button>{button}<', page)
    assert found, page
    return found[1]


class Watched:
    """A player at the tools, whose own browser shares each campaign's page, and ``http``, a
    browser of somebody else."""

    def __init__(
        self, player: Host, http: httpx2.AsyncClient, owner: Browser, database: Path
    ) -> None:
        self.player = player
        self.http = http
        self.owner = owner
        self.database = database
        self.link = ""

    async def start(self, *characters: dict[str, Any], **fight: Any) -> str:
        await self.player.begin(*(characters or (BROM,)))
        return await self.fight(**fight)

    async def fight(self, **fight: Any) -> str:
        """A fight whose page everyone may see."""
        text = await self.fight_in_private(**fight)
        await self.share()
        return text

    async def fight_in_private(self, **fight: Any) -> str:
        text = await self.player.play("start_fight", **fight)
        self.link = link_in(text)
        return text

    async def share(self) -> None:
        self.owner.http.cookies.clear()
        self.owner.service.visitor = self.player.account
        # Not on to the page itself, which counts as one more viewer.
        there = await self.owner.http.get(sign_in_address(self.link))
        back = await self.owner.http.get(there.headers["location"])
        await self.owner.http.get(back.headers["location"])
        code = self.link.split(PATH)[1]
        answer = await self.owner.send(self.link, f"{PATH}{code}/share")
        assert answer.headers["location"] == f"{PATH}{code}"

    async def get(self, more: str = "", **headers: str) -> httpx2.Response:
        named = {name.replace("_", "-"): value for name, value in headers.items()}
        return await self.http.get(f"{self.link}{more}", headers=named)

    async def page(self) -> str:
        answer = await self.get()
        assert answer.status_code == 200
        return answer.text


@asynccontextmanager
async def watching(site: str, database: Path, service: SignInService) -> AsyncIterator[Watched]:
    async with (
        httpx2.AsyncClient(timeout=30) as signed_in,
        playing(streamable_http_client(f"{site}/mcp", http_client=signed_in)) as app,
        httpx2.AsyncClient(timeout=30) as owner,
        httpx2.AsyncClient(timeout=30) as http,
    ):
        host = Host(app.client, signed_in, service)
        yield Watched(host, http, Browser(owner, service), database)


def link_in(text: str) -> str:
    found = re.search(r"\nThe map, live: (http\S+)\nGive the players? this link", text)
    assert found, text
    return found[1]
