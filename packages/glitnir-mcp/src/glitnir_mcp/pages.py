"""The page of a campaign's fights. It is private until the player who keeps the campaign lets
everyone with the link watch, on the page itself.

Whether a browser may look is asked anew for each request, before anything else. A private page
says nothing of its campaign. Looking changes nothing: neither the campaign nor the copy of the
fight that the tools go on from.

The work has two threads of its own, so a crowd of viewers waits for each other and not the
players for them. One drawing is made for each save of a campaign, however many watch, and
"anything new?" is answered from the campaign's version alone."""

from __future__ import annotations

import asyncio
import contextvars
import logging
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from hashlib import sha256
from html import escape
from pathlib import Path
from typing import Literal

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response
from starlette.routing import Route

from glitnir_mcp import __version__, homebrew
from glitnir_mcp.campaign import Campaign
from glitnir_mcp.drawing import badge, is_a_part, legend, picture
from glitnir_mcp.errors import GameError, where
from glitnir_mcp.fights import as_it_stands
from glitnir_mcp.limits import Viewers
from glitnir_mcp.store import Look, Store
from glitnir_mcp.visiting import Door, SignInError
from glitnir_mcp.watching import Creature, Shown, shown

_LOGGER = logging.getLogger("glitnir_mcp")

PATH = "/f/"
# Where the sign-in service sends browsers back to. Whoever hosts the server registers it there.
SIGNED_IN = f"{PATH}signed-in"
# All drawings together. One is between 5 and 60 KB.
_MOST_BYTES = 8 * 1024 * 1024
_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'self'; script-src 'self'; "
    "connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'",
    # The address goes to no other site. With "no-referrer" our own forms would come without
    # their origin too, as if from anywhere.
    "Referrer-Policy": "same-origin",
    "X-Content-Type-Options": "nosniff",
    "X-Robots-Tag": "noindex",
}
# Neither a browser nor a server on the way keeps a page: it ends with its campaign.
_KEPT_NOWHERE = {"Cache-Control": "no-store"}
_HTML = "text/html; charset=utf-8"

_OVER = "The fight is over. The next one of this campaign shows here by itself when it starts."
_CANT_BE_SHOWN = (
    "This fight can't be shown any more. The next one of this campaign shows here by itself when "
    "it starts."
)
_TOO_MANY = "Too many viewers right now. The page tries again by itself."
# Seconds. The script waits as long.
_TRY_AGAIN = "15"

_PRIVATE = "This map is private"
_SHARE = "Let anyone with the link watch"
_NO_COOKIE = (
    "The sign-in took longer than 10 minutes, or this browser doesn't keep cookies, as some apps' "
    "built-in browsers don't. Open the map's link again, best in Safari, Chrome or Firefox "
    "itself, and sign in there if it asks you to."
)
_TOO_MANY_SIGN_INS = "Too many sign-ins right now. Try again in a minute."
_TOO_MANY_CLICKS = "This page is asked for too often right now. Try again in a minute."
_NOT_FROM_HERE = "This didn't come from the map's own page, so nothing was changed."


@dataclass(frozen=True)
class _Drawn:
    """What a page shows of the campaign, whoever looks."""

    as_of: str
    campaign: str
    # The line under the title.
    line: str
    # As it is sent, which is also what it takes in memory.
    fight: bytes


class _Shelf:
    """The latest drawing of each page. The ones untouched for longest go first."""

    def __init__(self, most_bytes: int) -> None:
        self._most = most_bytes
        self._drawn: OrderedDict[str, _Drawn] = OrderedDict()
        self._size = 0

    def find(self, page: str, as_of: str) -> _Drawn | None:
        drawn = self._drawn.get(page)
        if drawn is None or drawn.as_of != as_of:
            return None
        self._drawn.move_to_end(page)
        return drawn

    def keep(self, page: str, drawn: _Drawn) -> None:
        self.forget(page)
        self._drawn[page] = drawn
        self._size += len(drawn.fight)
        while self._size > self._most:
            self.forget(next(iter(self._drawn)))

    def forget(self, page: str) -> None:
        if gone := self._drawn.pop(page, None):
            self._size -= len(gone.fight)


class _Pages:
    def __init__(self, store: Store, door: Door, viewers: Viewers, sign_ins: Viewers) -> None:
        self._store = store
        self._door = door
        self._viewers = viewers
        self._sign_ins = sign_ins
        self._shelf = _Shelf(_MOST_BYTES)
        self._looking = ThreadPoolExecutor(max_workers=1, thread_name_prefix="look")
        # A fight that the tools don't keep any more is played from its start for this, which
        # can take a second and more.
        self._drawing = ThreadPoolExecutor(max_workers=1, thread_name_prefix="draw")
        self._one_at_a_time = asyncio.Lock()

    # ── looking ──────────────────────────────────────────────────────────────

    async def whole(self, request: Request) -> Response:
        """The page, with the fight as it stands: it can be read without the script too."""
        return await self._answer(request, whole=True)

    async def now(self, request: Request) -> Response:
        """What the script puts into the page, or 304 when the page has it already."""
        return await self._answer(request, whole=False)

    async def _answer(self, request: Request, *, whole: bool) -> Response:
        page, session = request.path_params["page"], self._door.session(request)
        look = await self._look(page, session)
        if not self._fits(page, look):
            text = _TOO_MANY.encode()
            if whole:
                # It has the script, which tries again. And its owner can still get in.
                foot = f"{_head('Glitnir', '')}{_foot(page, look)}" if look else ""
                text = _document("Glitnir", foot, trouble=_TOO_MANY)
            return _html(text, {"Retry-After": _TRY_AGAIN}, status=429)
        drawn = None
        if look and look.allowed:
            etag = _etag(look.as_of, look)
            # A server on the way that packs the reply marks the tag as a weak one.
            if request.headers.get("if-none-match", "").removeprefix("W/") == etag:
                return Response(status_code=304, headers=_HEADERS | _KEPT_NOWHERE | {"ETag": etag})
            drawn = self._shelf.find(page, look.as_of)
            if drawn is None:
                drawn = await self._drawn(page)
                # The drawing takes a while, and the page may have become private meanwhile.
                look = await self._look(page, session)
        if look and not look.allowed:
            return _shown(_PRIVATE, _private(page, look), whole=whole, status=403)
        if look is None or drawn is None:
            return _nothing(whole=whole)
        etag = _etag(drawn.as_of, look)
        return _shown(drawn.campaign, _campaign(page, look, drawn), whole=whole, etag=etag)

    def _fits(self, page: str, look: Look | None) -> bool:
        """Whether one more request for this page fits."""
        if look is None:
            return self._viewers.guess()
        return self._viewers.look(page, owns=look.owns)

    async def _look(self, page: str, session: str = "") -> Look | None:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._looking, self._store.look, page, session)

    async def _drawn(self, page: str) -> _Drawn | None:
        """The page as the campaign was saved last. Whoever waited for somebody else's drawing
        finds it here."""
        async with self._one_at_a_time:
            look = await self._look(page)
            if look is None:
                self._shelf.forget(page)
                return None
            drawn = self._shelf.find(page, look.as_of)
            if drawn is None:
                loop = asyncio.get_running_loop()
                # In a context of its own, which then holds the campaign's homebrew.
                context = contextvars.copy_context()
                drawn = await loop.run_in_executor(
                    self._drawing, context.run, self._draw, page, look.as_of
                )
                if drawn is not None:
                    self._shelf.keep(page, drawn)
            return drawn

    def _draw(self, page: str, as_of: str) -> _Drawn | None:
        """The page as it is now: ``as_of``, or saved since."""
        try:
            found = self._store.shown_on(page)
            if found is None:
                return None
            as_of, row = found
            homebrew.use(row.campaign, row.library)
            line, fight = asyncio.run(_body(row.campaign))
            return _Drawn(as_of, row.campaign.name, line, fight.encode())
        except Exception as exc:  # noqa: BLE001  # the web server would log its message
            _LOGGER.error("a page crashed: %s", where(exc))  # noqa: TRY400  # the message stays out
            return _Drawn(as_of, "Glitnir", _CANT_BE_SHOWN, b"")

    # ── signing in ───────────────────────────────────────────────────────────

    async def sign_in(self, request: Request) -> Response:
        """To the sign-in service, and from there back to one of our pages. For a page that
        exists it isn't counted: it costs nothing, and a crowd would keep the owner out."""
        page = request.query_params.get("to", "")
        look = await self._look(page, self._door.session(request))
        if look is None:
            return self._no_such_page()
        try:
            return _bare(await self._door.send_off(page, anew=look.signed_in and not look.owns))
        except SignInError as exc:
            return _not_signed_in(str(exc), page, status=exc.status)

    async def signed_in(self, request: Request) -> Response:
        """Back from the sign-in service."""
        begun = self._door.begun(request)
        if begun is None:
            return _not_signed_in(_NO_COOKIE)
        if await self._look(begun.page) is None:
            return self._no_such_page()
        try:
            code = self._door.code(request, begun)
            if not self._sign_ins.look(begun.page):
                return _not_signed_in(_TOO_MANY_SIGN_INS, begun.page, status=429)
            account = await self._door.account(code, begun)
        except SignInError as exc:
            return _not_signed_in(str(exc), begun.page, status=exc.status)
        answer = _to(begun.page)
        self._door.let_in(answer, await asyncio.to_thread(self._store.begin_session, account))
        return answer

    def _no_such_page(self) -> Response:
        if self._viewers.guess():
            return _nothing()
        return _message("Not now", _TOO_MANY_CLICKS, None, status=429)

    # ── the buttons ──────────────────────────────────────────────────────────

    async def share(self, request: Request) -> Response:
        return await self._change(request, "share")

    async def make_private(self, request: Request) -> Response:
        return await self._change(request, "private")

    async def sign_out(self, request: Request) -> Response:
        return await self._change(request, "sign-out")

    async def _change(
        self, request: Request, what: Literal["share", "private", "sign-out"]
    ) -> Response:
        """A button was pressed. Whoever may not press it only gets the page as it is."""
        page, session = request.path_params["page"], self._door.session(request)
        look = await self._look(page, session)
        if look is None:
            return self._no_such_page()
        if not self._fits(page, look):
            return _message("Not now", _TOO_MANY_CLICKS, page, status=429)
        if not self._door.from_our_page(request):
            return _message("Nothing changed", _NOT_FROM_HERE, page, status=403)
        answer = _to(page)
        if what == "sign-out":
            if look.signed_in:
                await asyncio.to_thread(self._store.end_session, session)
            self._door.let_out(answer)
        elif look.owns:
            await asyncio.to_thread(self._store.share, page, session, shared=what == "share")
        return answer


def _etag(as_of: str, look: Look) -> str:
    # Another version of the server may draw the same fight differently.
    seen = f"{__version__} {as_of} {look.shared} {look.signed_in} {look.owns}"
    return f'"{sha256(seen.encode()).hexdigest()[:20]}"'


async def _body(campaign: Campaign) -> tuple[str, str]:
    """The line under the title, and the fight below it."""
    if campaign.fight is None:
        return _OVER, ""
    try:
        async with as_it_stands(campaign, keeps=False) as battle:
            assert battle is not None  # nosec B101  # a fight is running
            fight = shown(campaign.fight, battle)
            return f"<b>Round {fight.round}.</b> {escape(fight.turn)}", _fight(fight)
    except GameError:  # its reason names every foe
        return _CANT_BE_SHOWN, ""


# ── the page's text ──────────────────────────────────────────────────────────


def _head(title: str, line: str) -> str:
    """The script reads the line out when it changes."""
    return f'<h1>{escape(title)}</h1><p id="turn">{line}</p>'


def _campaign(page: str, look: Look, drawn: _Drawn) -> str:
    who = _who_can_watch(page, look) if look.owns else ""
    return f"{_head(drawn.campaign, drawn.line)}{who}{drawn.fight.decode()}{_foot(page, look)}"


def _private(page: str, look: Look) -> str:
    """The same for each campaign: only the page's own code is in it."""
    if look.signed_in:
        yours = (
            "<p>You are signed in, but the campaign is on another account. If that one is yours "
            f"too, sign in with it.</p>{_button(page, 'Sign in again')}"
        )
    else:
        yours = (
            "<p><b>Is it yours?</b> Sign in with the account that you chose when you connected "
            f"Glitnir to the chat.</p>{_button(page, 'Sign in')}"
        )
    return (
        f"{_head(_PRIVATE, 'Only the campaign&#x27;s player can see it.')}{yours}"
        "<p><b>Is it somebody else&#x27;s?</b> Ask them to open this page, sign in and press "
        f"“{_SHARE}”. Then the map shows here by itself.</p>"
        f"{_sign_out(page) if look.signed_in else ''}"
    )


def _who_can_watch(page: str, look: Look) -> str:
    """Each button says what it does and does that, also when the page is an old one."""
    told, press, does, look_of_it = (
        ("Anyone with the link can watch.", "Make it private again", "private", "watch quieter")
        if look.shared
        else ("Only you can see this page.", _SHARE, "share", "watch")
    )
    return (
        f'<form class="{look_of_it}" method="post" action="{PATH}{page}/{does}">'
        f"<p>{told}</p><button>{press}</button></form>"
    )


def _sign_out(page: str) -> str:
    return (
        f'<form class="account" method="post" action="{PATH}{page}/sign-out">'
        "<p>You are signed in.</p><button>Sign out</button></form>"
    )


def _foot(page: str, look: Look) -> str:
    """Who is signed in, and for everyone but the owner how the owner would sign in."""
    if look.owns:
        return _sign_out(page)
    if look.signed_in:
        return (
            '<p class="account">This campaign is on another account. If that one is yours too, '
            f'<a href="{_sign_in(page)}">sign in with it</a> to choose who can watch.</p>'
            f"{_sign_out(page)}"
        )
    return (
        f'<p class="account">Is this your campaign? <a href="{_sign_in(page)}">Sign in</a> to '
        "choose who can watch.</p>"
    )


def _button(page: str, text: str) -> str:
    return f'<p><a class="button" href="{_sign_in(page)}">{text}</a></p>'


def _sign_in(page: str) -> str:
    return f"{PATH}sign-in?to={page}"


def _fight(fight: Shown) -> str:
    ours = [c for c in fight.creatures if c.ours]
    theirs = [c for c in fight.creatures if not c.ours]
    part = (
        "The map is bigger: only the part around the fight is shown. " if is_a_part(fight) else ""
    )
    marks = "".join(f"<li>{mark}{escape(words)}</li>" for mark, words in legend(fight))
    return (
        f'<div class="fight"><div>{picture(fight)}<ul class="legend">{marks}</ul></div>'
        f"<div><h2>The heroes&#x27; side</h2>{_people(ours)}<h2>Foes in sight</h2>"
        f"{_people(theirs) if theirs else '<p>None.</p>'}"
        '<p class="quiet">Foes that no hero can see are never shown here. '
        f"{part}Places are column, row on the map, and one square is 5 ft.</p></div></div>"
    )


def _people(creatures: Sequence[Creature]) -> str:
    standing = "".join(_person(c) for c in creatures if c.state != "dead")
    dead = "".join(
        f"<li>{badge(c)}{escape(c.name)}, {c.health}, at {c.cell}</li>"
        for c in creatures
        if c.state == "dead"
    )
    return (f'<ul class="people">{standing}</ul>' if standing else "") + (
        f'<ul class="dead">{dead}</ul>' if dead else ""
    )


def _person(creature: Creature) -> str:
    more = ", ".join([f"at {creature.cell}", *creature.notes])
    return (
        f"<li{' class="turn"' if creature.turn else ''}>{badge(creature)}"
        f"<div><p><span><strong>{escape(creature.name)}</strong>"
        f"{' <em>acting now</em>' if creature.turn else ''}</span> "
        f"<span>{escape(creature.health)}</span></p>"
        f'{_bar(creature.left)}<span class="more">{escape(more)}</span></div></li>'
    )


def _bar(left: float | None) -> str:
    if left is None:
        return ""
    state = "well" if left > 0.5 else "hurt"
    return (
        f'<svg class="bar {state}" viewBox="0 0 100 4" preserveAspectRatio="none" '
        f'aria-hidden="true"><rect class="all" width="100" height="4"/>'
        f'<rect class="left" width="{100 * left:.0f}" height="4"/></svg>'
    )


def _document(
    title: str, body: str, *, etag: str = "", trouble: str = "", follows: bool = True
) -> bytes:
    """``follows``: with the script, for a page that can change."""
    script = (
        f'<script src="{PATH}page.js?v={__version__}" defer></script>'
        "<noscript><p>Load the page again to see what happened since.</p></noscript>"
    )
    return (
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta name="color-scheme" content="light dark"><meta name="robots" content="noindex">'
        f"<title>{escape(title)}</title>"
        f'<link rel="stylesheet" href="{PATH}page.css?v={__version__}"></head><body>'
        f'<main id="now" data-seen="{escape(etag)}">{body or f"<h1>{escape(title)}</h1>"}</main>'
        '<p id="said" role="status"></p>'
        f'<p id="trouble"{"" if trouble else " hidden"}>{trouble}</p>'
        f"{script if follows else ''}"
        '<footer><a href="https://glitnir.tapestria.quest/">Glitnir: RPG Tools</a></footer>'
        "</body></html>"
    ).encode()


# ── over HTTP ────────────────────────────────────────────────────────────────


def _html(text: bytes, more: Mapping[str, str] | None = None, *, status: int = 200) -> Response:
    headers = _HEADERS | _KEPT_NOWHERE | dict(more or {})
    return Response(text, status_code=status, headers=headers, media_type=_HTML)


def _shown(
    title: str, body: str, *, whole: bool, status: int = 200, etag: str | None = None
) -> Response:
    text = _document(title, body, etag=etag or "") if whole else body.encode()
    return _html(text, {"ETag": etag} if etag else None, status=status)


def _message(title: str, words: str, page: str | None, *, status: int, again: str = "") -> Response:
    """A short page of its own. ``page``: the one to go back to, which exists."""
    back = "" if page is None else f'<p><a href="{PATH}{page}">Back to the map</a></p>'
    body = f"{_head(title, escape(words))}{again}{back}"
    return _html(_document(title, body, follows=False), status=status)


def _not_signed_in(words: str, page: str | None = None, *, status: int = 400) -> Response:
    again = "" if page is None else _button(page, "Try again")
    return _message("The sign-in didn't work", words, page, status=status, again=again)


def _nothing(*, whole: bool = True) -> Response:
    title = "Nothing to see here"
    body = _head(title, "The link is wrong, or its campaign was deleted.")
    return _html(_document(title, body, follows=False) if whole else body.encode(), status=404)


async def _no_page(_request: Request) -> Response:
    return _nothing()


def _to(page: str) -> Response:
    return _bare(RedirectResponse(f"{PATH}{page}", 303))


def _bare(answer: Response) -> Response:
    """An answer without a page, such as a redirect."""
    answer.headers.update(_HEADERS | _KEPT_NOWHERE)
    return answer


def _file(name: str, kind: str) -> Route:
    """A file beside this one. Its address names the version, so a browser can keep it."""
    text = Path(__file__).with_name(name).read_text(encoding="utf-8")

    async def send(_request: Request) -> Response:
        headers = _HEADERS | {"Cache-Control": "public, max-age=86400"}
        return Response(text, headers=headers, media_type=kind)

    return Route(f"{PATH}{name}", send)


def add_pages(
    app: Starlette,
    store: Store,
    door: Door,
    viewers: Viewers | None = None,
    sign_ins: Viewers | None = None,
) -> None:
    """Serve the pages of the campaigns in ``store`` below ``PATH``. Their owners come in by
    ``door``."""
    # Each one asks the sign-in service.
    sign_ins = sign_ins or Viewers(of_a_page=30, together=300)
    pages = _Pages(store, door, viewers or Viewers(), sign_ins)
    app.router.routes.extend(
        [
            _file("page.css", "text/css; charset=utf-8"),
            _file("page.js", "text/javascript; charset=utf-8"),
            Route(f"{PATH}sign-in", pages.sign_in),
            Route(SIGNED_IN, pages.signed_in),
            Route(f"{PATH}{{page}}", pages.whole),
            Route(f"{PATH}{{page}}/now", pages.now),
            Route(f"{PATH}{{page}}/share", pages.share, methods=["POST"]),
            Route(f"{PATH}{{page}}/private", pages.make_private, methods=["POST"]),
            Route(f"{PATH}{{page}}/sign-out", pages.sign_out, methods=["POST"]),
            # Else the app would send whoever adds a slash on, with none of the headers.
            Route(f"{PATH}{{more:path}}", _no_page),
        ]
    )


__all__ = ["PATH", "SIGNED_IN", "add_pages"]
