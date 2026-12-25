"""Who may see the page of a fight: its owner, signed in, and others once the owner shares it."""

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import threading
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import closing
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest

from glitnir_mcp import pages
from glitnir_mcp.limits import Viewers
from glitnir_mcp.pages import PATH
from glitnir_mcp.store import Store
from tests.conftest import BROM, MIRA
from tests.page_server import (
    CLIENT_ID,
    SHARE,
    UNSHARE,
    Browser,
    Watched,
    form_of,
    link_in,
    page_server,
    sign_in_address,
    watching,
)
from tests.sign_in_service import SignInService, new_key
from tests.test_accounts import Glitnir, _cli, _free_port, _sign_in_service

_TITLE = "<h1>This map is private</h1>"
_FAILED = "<h1>The sign-in didn&#x27;t work</h1>"
_COOKIE, _BEGUN = "glitnir", "glitnir-sign-in"


@pytest.fixture(scope="module")
def service() -> Iterator[SignInService]:
    with _sign_in_service(f"http://127.0.0.1:{_free_port()}/mcp") as service:
        yield service


@pytest.fixture
def sign_ins() -> Viewers:
    return Viewers()


@pytest.fixture
async def watched(
    database: Path, service: SignInService, sign_ins: Viewers
) -> AsyncIterator[Watched]:
    with page_server(database, service, sign_ins=sign_ins) as site:
        async with watching(site, database, service) as watched:
            yield watched
    service.declines = False
    service.wrong = {}


@pytest.fixture
async def private(watched: Watched) -> Watched:
    """With a fight that nobody shared, and nobody signed in."""
    await watched.player.begin(BROM)
    await watched.fight_in_private(monsters=["zombie"], distance_ft=30)
    return watched


@pytest.fixture
async def stranger(service: SignInService) -> AsyncIterator[Browser]:
    async with httpx2.AsyncClient(timeout=30) as http:
        yield Browser(http, service)


def _read(watched: Watched, sql: str) -> list[Any]:
    with closing(sqlite3.connect(watched.database)) as db:
        return db.execute(sql).fetchall()


def _write(watched: Watched, sql: str) -> None:
    with closing(sqlite3.connect(watched.database, autocommit=True)) as db:
        db.execute(sql)


# ── what each visitor gets ───────────────────────────────────────────────────


async def test_a_private_page_is_the_same_for_every_campaign(watched: Watched) -> None:
    async def seen() -> list[tuple[int, dict[str, str], str]]:
        found = []
        for more in ("", "/now"):
            answer = await watched.get(more, if_none_match=owners)
            headers = {k: v for k, v in answer.headers.items() if k != "date"}
            found.append((answer.status_code, headers, answer.text.replace(_code(watched), "")))
        return found

    await watched.player.begin(BROM)
    await watched.fight_in_private(monsters=["zombie"])
    # The owner has looked, so its drawing is there to be found.
    owners = (await watched.owner.sign_in(watched.link, watched.player.account)).headers["etag"]
    fighting = await seen()
    await watched.player.play("end_fight")
    over = await seen()
    await watched.player.begin(MIRA)
    await watched.fight_in_private(monsters=["wolf"])
    assert fighting == over == await seen()
    for status, headers, text in fighting:
        assert status == 403
        assert "etag" not in headers
        assert headers["cache-control"] == "no-store"
        assert _TITLE in text
        assert not re.search("Sunken|Brom|ombie|Round|fight is over", text)


async def test_the_owner_shares_the_page_and_takes_it_back(
    private: Watched, stranger: Browser
) -> None:
    link, owner = private.link, private.owner
    page = await owner.sign_in(link, private.player.account)
    assert str(page.url) == link
    assert "Zombie 1" in page.text
    assert "Only you can see this page." in page.text
    assert "It is private" in await private.player.play("get_campaign")
    # Somebody else's account opens it no more than none.
    other = await stranger.sign_in(link, "user_other")
    assert (other.status_code, _TITLE in other.text) == (403, True)
    assert "on another account" in other.text
    assert SHARE not in re.sub("“.*?”", "", other.text)
    version = _read(private, "SELECT version FROM campaigns")

    answer = await owner.press(link, SHARE)
    assert (answer.status_code, f"{link}/share") == (303, str(answer.url))
    assert link.endswith(answer.headers["location"])
    page = await owner.http.get(link)
    assert "Anyone with the link can watch." in page.text
    assert UNSHARE in page.text
    for http in (private.http, stranger.http):
        seen = await http.get(link)
        assert (seen.status_code, "Zombie 1" in seen.text) == (200, True)
        assert "<button>Let" not in seen.text
        assert UNSHARE not in seen.text
        old = {"if-none-match": seen.headers["etag"]}
        assert (await http.get(f"{link}/now", headers=old)).status_code == 304
    assert "Anyone with the link can watch." in await private.player.play("get_campaign")

    await owner.press(link, UNSHARE)
    assert "Zombie 1" in (await owner.http.get(link)).text
    for http in (private.http, stranger.http):
        for more in ("", "/now"):
            assert (await http.get(f"{link}{more}", headers=old)).status_code == 403
    # No call of a tool that was under way is refused for it.
    assert _read(private, "SELECT version FROM campaigns") == version


async def test_an_open_page_of_the_owner_follows_the_other_device(private: Watched) -> None:
    link, owner = private.link, private.owner
    old = await owner.sign_in(link, private.player.account)
    asked = {"if-none-match": old.headers["etag"]}
    assert (await owner.http.get(f"{link}/now", headers=asked)).status_code == 304
    share = form_of(old.text, SHARE)
    await owner.send(link, share)
    assert UNSHARE in (await owner.http.get(f"{link}/now", headers=asked)).text
    # The old button still does what it says.
    await owner.send(link, share)
    assert (await private.get()).status_code == 200


async def test_a_page_made_private_while_it_is_drawn_is_not_sent(
    private: Watched, monkeypatch: pytest.MonkeyPatch
) -> None:
    drawing, drawn = threading.Event(), threading.Event()
    body = pages._body

    async def slowly(campaign: Any) -> tuple[str, str]:
        drawing.set()
        await asyncio.to_thread(drawn.wait, 20)
        return await body(campaign)

    monkeypatch.setattr(pages, "_body", slowly)
    await private.share()
    waiting = asyncio.create_task(private.get())
    await asyncio.to_thread(drawing.wait, 20)
    await private.owner.send(private.link, f"{PATH}{_code(private)}/private")
    drawn.set()
    assert (await waiting).status_code == 403


# ── who may press the buttons ────────────────────────────────────────────────


@pytest.mark.parametrize(
    "headers",
    [
        {"origin": "null"},
        {"origin": "https://elsewhere.example"},
        {"accept": "*/*"},
        {"origin": "null", "sec_fetch_site": "cross-site"},
        {"sec_fetch_site": "none"},
    ],
)
async def test_a_button_on_another_site_does_nothing(
    private: Watched, headers: dict[str, str]
) -> None:
    link, owner = private.link, private.owner
    page = await owner.sign_in(link, private.player.account)
    for form in (form_of(page.text, SHARE), form_of(page.text, "Sign out")):
        answer = await owner.send(link, form, **headers)
        assert answer.status_code == 403
        assert "nothing was changed" in answer.text
        assert f'<a href="{PATH}{_code(private)}">Back to the map</a>' in answer.text
    assert (await private.get()).status_code == 403
    assert (await owner.http.get(link)).status_code == 200


async def test_a_browser_that_says_the_form_is_ours_is_believed(private: Watched) -> None:
    await private.owner.sign_in(private.link, private.player.account)
    await private.owner.press(private.link, SHARE, sec_fetch_site="same-origin")
    assert (await private.get()).status_code == 200


async def test_only_the_owner_can_share(private: Watched, stranger: Browser) -> None:
    share = f"{PATH}{_code(private)}/share"
    assert (await stranger.send(private.link, share)).status_code == 303
    await stranger.sign_in(private.link, "user_other")
    assert (await stranger.send(private.link, share)).status_code == 303
    assert (await private.get()).status_code == 403
    gone = f"{PATH}{'2' * 20}/share"
    assert (await stranger.send(private.link, gone)).status_code == 404
    # A page for reading has no such address.
    assert (await private.get("/share")).status_code == 404


# ── signing in ───────────────────────────────────────────────────────────────


async def test_the_service_is_asked_for_nothing_but_who_it_is(private: Watched) -> None:
    service = private.owner.service
    service.asked.clear()
    away = await private.owner.http.get(sign_in_address(private.link))
    assert away.headers["location"].startswith(f"{service.url}/authorize?")
    assert _code(private) not in away.headers["location"]
    assert away.headers["referrer-policy"] == "same-origin"
    assert away.headers["cache-control"] == "no-store"
    asked = parse_qs(urlsplit(away.headers["location"]).query)
    assert asked.keys() == {
        "response_type", "client_id", "redirect_uri", "scope", "state", "code_challenge",
        "code_challenge_method",
    }  # fmt: skip
    assert asked["scope"] == ["openid"]
    assert asked["client_id"] == [CLIENT_ID]
    assert asked["code_challenge_method"] == ["S256"]
    assert asked["redirect_uri"] == [private.link.replace(_code(private), "signed-in")]


@pytest.mark.parametrize(
    "to", ["https://elsewhere.example/", "//elsewhere.example", "../mcp", "", "2" * 20]
)
async def test_a_sign_in_leads_back_only_to_a_page_of_ours(private: Watched, to: str) -> None:
    http, link = private.http, private.link
    site = link.split(PATH)[0]
    answer = await http.get(f"{site}{PATH}sign-in", params={"to": to})
    assert (answer.status_code, "location" in answer.headers) == (404, False)
    assert "set-cookie" not in answer.headers
    # Nor when a browser says that it was sent off for there.
    cookies = {"cookie": f"{_BEGUN}=state.verifier.{to}"}
    answer = await http.get(f"{site}{PATH}signed-in?state=state&code=x", headers=cookies)
    assert answer.status_code in {400, 404}
    assert "location" not in answer.headers


async def _come_back(browser: Browser, link: str) -> str:
    """Where the service sends the browser after it asked who it is."""
    away = await browser.http.get(sign_in_address(link))
    return (await browser.http.get(away.headers["location"])).headers["location"]


async def _not_in(private: Watched, answer: httpx2.Response, status: int, reason: str) -> None:
    assert answer.status_code == status
    assert _FAILED in answer.text
    assert reason in answer.text
    assert "page.js" not in answer.text
    assert answer.headers["cache-control"] == "no-store"
    assert not _read(private, "SELECT * FROM sessions")
    assert (await private.owner.http.get(private.link)).status_code == 403


async def test_a_sign_in_that_is_declined(private: Watched) -> None:
    private.owner.service.declines = True
    answer = await private.owner.sign_in(private.link, private.player.account)
    await _not_in(private, answer, 400, "The sign-in was canceled")
    again = f'<a class="button" href="{urlsplit(sign_in_address(private.link)).path}'
    assert again in answer.text


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (lambda back: re.sub("state=[^&]+", "state=other", back), "the last sign-in"),
        (lambda back: re.sub("state=[^&]+", "", back), "the last sign-in"),
        (lambda back: re.sub("code=[^&]+", "code=made-up", back), "may have expired"),
        (lambda back: re.sub("code=[^&]+", "", back), "may have expired"),
        (lambda back: re.sub("code=[^&]+", "error=<b>odd</b>", back), "may have expired"),
        (lambda back: re.sub("iss=[^&]+", "iss=https://other.example", back), "may have expired"),
    ],
)
async def test_an_address_that_was_tampered_with(
    private: Watched, change: Any, reason: str
) -> None:
    back = await _come_back(private.owner, private.link)
    answer = await private.owner.http.get(change(back))
    await _not_in(private, answer, 400, reason)
    assert "Try again" in answer.text
    assert "<b>odd" not in answer.text


async def test_a_code_is_good_once_and_in_its_own_browser(
    private: Watched, stranger: Browser
) -> None:
    private.owner.service.visitor = private.player.account
    back = await _come_back(private.owner, private.link)
    # Another browser, or one that keeps no cookies.
    answer = await stranger.http.get(back)
    await _not_in(private, answer, 400, "doesn&#x27;t keep cookies")
    assert (await private.owner.http.get(back)).status_code == 303
    # A second time, by a browser that is signed in.
    answer = await private.owner.http.get(back)
    assert (answer.status_code, _FAILED in answer.text) == (400, True)
    assert "opened a second time" in answer.text
    assert "Back to the map" in answer.text
    assert (await private.owner.http.get(private.link)).status_code == 200
    assert len(_read(private, "SELECT * FROM sessions")) == 1


async def test_agreeing_once_more_leads_to_the_map_again(private: Watched) -> None:
    owner, link = private.owner, private.link
    owner.service.visitor = private.player.account
    away = (await owner.http.get(sign_in_address(link))).headers["location"]
    # The second time after the browser's way back from the map.
    for _ in range(2):
        page = await owner.http.get(away, follow_redirects=True)
        assert (str(page.url), page.status_code) == (link, 200)


async def test_an_older_sign_in_in_another_tab_is_told_as_such(private: Watched) -> None:
    owner, link = private.owner, private.link
    owner.service.visitor = private.player.account
    older = await _come_back(owner, link)
    assert (await owner.http.get(await _come_back(owner, link))).status_code == 303
    answer = await owner.http.get(older)
    assert (answer.status_code, "the last sign-in" in answer.text) == (400, True)
    assert "Back to the map" in answer.text
    assert (await owner.http.get(link)).status_code == 200


@pytest.mark.parametrize("shared", [False, True])
async def test_another_account_can_sign_in(private: Watched, shared: bool) -> None:
    if shared:
        await private.share()
    owner, link = private.owner, private.link
    owner.http.cookies.clear()
    page = await owner.sign_in(link, "user_other")
    assert "on another account" in page.text
    # The service still knows the browser, also after signing out here.
    await owner.press(link, "Sign out")
    page = await owner.sign_in(link, private.player.account)
    assert "on another account" in page.text
    assert f'href="{urlsplit(sign_in_address(link)).path}?to={_code(private)}"' in page.text
    page = await owner.sign_in(link, private.player.account)
    assert (UNSHARE if shared else SHARE) in page.text
    assert "on another account" not in page.text


@pytest.mark.parametrize(
    "wrong",
    [
        {"aud": "another-client"},
        {"aud": None},
        {"iss": "https://other.example.com"},
        {"exp": int(time.time()) - 60},
        {"sub": ""},
        {"key": new_key()},
    ],
)
async def test_an_id_token_that_is_not_for_us(private: Watched, wrong: dict[str, Any]) -> None:
    private.owner.service.wrong = wrong
    answer = await private.owner.sign_in(private.link, private.player.account)
    await _not_in(private, answer, 400, "may have expired")


async def test_a_silent_service_holds_up_nobody_else(private: Watched) -> None:
    service = private.owner.service
    back = await _come_back(private.owner, private.link)
    service.answering.clear()
    try:
        waiting = asyncio.create_task(private.owner.http.get(back))
        await asyncio.sleep(0.3)
        began = time.monotonic()
        assert (await private.get()).status_code == 403
        assert "Brom" in await private.player.play("get_campaign")
        assert time.monotonic() - began < 2
        assert not waiting.done()
        await _not_in(private, await waiting, 503, "service doesn&#x27;t answer")
        assert time.monotonic() - began < 8
    finally:
        service.answering.set()


async def test_a_service_that_is_away_is_told(tmp_path: Path) -> None:
    port = _free_port()
    with _sign_in_service(f"http://127.0.0.1:{port}/mcp") as service:
        token = service.token("user_a")
        with Glitnir(port, tmp_path, service).running("--pages-client-id", CLIENT_ID) as glitnir:
            link = await _a_fight(glitnir, token)
    with Glitnir(port, tmp_path, service).running("--pages-client-id", CLIENT_ID):
        async with httpx2.AsyncClient(timeout=30) as http:
            answer = await http.get(sign_in_address(link))
            assert (answer.status_code, _FAILED in answer.text) == (503, True)
            assert "Try again" in answer.text
            assert (await http.get(link)).status_code == 403


@pytest.mark.parametrize("sign_ins", [Viewers(of_a_page=2)])
async def test_a_crowd_of_sign_ins_closes_nothing_else(private: Watched) -> None:
    owner, crowded = private.owner, private.link
    # Neither the way there counts nor a way back that was made up.
    for _ in range(3):
        back = await _come_back(private.owner, crowded)
        assert (await owner.http.get(f"{back}&state=other")).status_code == 400
    for _ in range(2):
        assert (await owner.sign_in(crowded, private.player.account)).status_code == 200
    answer = await owner.sign_in(crowded, private.player.account)
    assert (answer.status_code, "Too many sign-ins" in answer.text) == (429, True)
    # Whoever is signed in goes on, and so does another campaign.
    assert (await owner.http.get(crowded)).status_code == 200
    await private.player.begin(MIRA)
    await private.fight_in_private(monsters=["wolf"])
    assert "Mira" in (await owner.sign_in(private.link, private.player.account)).text


# ── the session ──────────────────────────────────────────────────────────────


async def test_the_cookie_of_a_public_address(database: Path, service: SignInService) -> None:
    public = "https://rules.example.com"
    with page_server(database, service, origin=public) as site:
        async with watching(site, database, service) as watched:
            await watched.player.begin(BROM)
            text = await watched.player.play("start_fight", monsters=["zombie"])
            link = link_in(text)
            assert link.startswith(f"{public}{PATH}")
            http = watched.http
            service.visitor = watched.player.account
            away = await http.get(sign_in_address(link.replace(public, site)))
            begun = away.headers["set-cookie"]
            back = (await http.get(away.headers["location"])).headers["location"]
            assert back.startswith(f"{public}{PATH}signed-in?")
            kept = {"cookie": begun.split(";")[0]}
            session = (await http.get(back.replace(public, site), headers=kept)).headers[
                "set-cookie"
            ]
            # Another host of the domain can set a cookie whose name only looks like ours.
            ours = session.split(";")[0]
            false = ours.replace("__Host-", "\xa0__Host-").encode("latin-1")
            assert false != ours.encode()
            for sent, status in ((false, 403), (ours.encode(), 200)):
                page = await http.get(link.replace(public, site), headers={b"cookie": sent})
                assert page.status_code == status
    for cookie, name in ((begun, _BEGUN), (session, _COOKIE)):
        assert cookie.startswith(f"__Host-{name}=")
        assert {"HttpOnly", "Secure", "SameSite=lax", "Path=/"} <= set(cookie.split("; "))
        assert "Domain" not in cookie
    assert "Max-Age=600" in begun
    assert "Max-Age=2592000" in session


async def test_only_the_hash_of_a_session_is_kept(private: Watched) -> None:
    await private.owner.sign_in(private.link, private.player.account)
    session = private.owner.http.cookies[_COOKIE]
    kept = b"".join(file.read_bytes() for file in private.database.parent.glob("campaigns.db*"))
    assert session.encode() not in kept
    account, days = _read(
        private, "SELECT owner, julianday(ends_at) - julianday('now') FROM sessions"
    )[0]
    assert account == private.player.account
    assert 29.9 < days <= 30


async def test_signing_out_ends_the_session_itself(private: Watched) -> None:
    owner, link = private.owner, private.link
    await owner.sign_in(link, private.player.account)
    copied = {"cookie": f"{_COOKIE}={owner.http.cookies[_COOKIE]}"}
    assert (await private.http.get(link, headers=copied)).status_code == 200
    await owner.press(link, "Sign out")
    assert _COOKIE not in owner.http.cookies
    assert (await owner.http.get(link)).status_code == 403
    assert (await private.http.get(link, headers=copied)).status_code == 403


async def test_a_session_ends_after_its_time(private: Watched) -> None:
    owner, link = private.owner, private.link
    await owner.sign_in(link, private.player.account)
    _write(private, "UPDATE sessions SET ends_at = datetime('now', '-1 second')")
    assert (await owner.http.get(link)).status_code == 403
    # Its button does nothing any more, and the page says how to sign in.
    answer = await owner.send(link, f"{PATH}{_code(private)}/share")
    assert answer.status_code == 303
    assert (await private.get()).status_code == 403
    # The next one that begins, on any account, clears it away.
    owner.http.cookies.clear()
    await owner.sign_in(link, "user_next")
    assert _read(private, "SELECT owner FROM sessions") == [("user_next",)]


async def test_an_account_has_twenty_sessions_at_most(private: Watched) -> None:
    owner, link = private.owner, private.link
    await owner.sign_in(link, private.player.account)
    first = {"cookie": f"{_COOKIE}={owner.http.cookies[_COOKIE]}"}
    store = Store(private.database)
    store.begin_session("user_other")
    for _ in range(19):
        store.begin_session(private.player.account)
    assert (await private.http.get(link, headers=first)).status_code == 200
    await owner.sign_in(link, private.player.account)
    assert (await private.http.get(link, headers=first)).status_code == 403
    assert (await owner.http.get(link)).status_code == 200
    counted = "SELECT owner, count(*) FROM sessions GROUP BY owner"
    assert dict(_read(private, counted)) == {private.player.account: 20, "user_other": 1}


async def test_an_account_takes_its_sessions_along(private: Watched, stranger: Browser) -> None:
    account = private.player.account
    await private.owner.sign_in(private.link, account)
    await stranger.sign_in(private.link, "user_other")
    folder = private.database.parent
    kept = json.loads(_cli(folder, "--export-account", account).stdout)
    assert [one.keys() for one in kept["signed_in_browsers"]] == [{"session_sha256", "ends_at"}]
    assert kept["campaigns"][0]["page"] == _code(private)
    assert kept["campaigns"][0]["page_shared"] is False
    assert private.owner.http.cookies[_COOKIE] not in json.dumps(kept)
    assert _cli(folder, "--delete-account", account).returncode == 0
    assert (await private.owner.http.get(private.link)).status_code == 404
    assert _read(private, "SELECT owner FROM sessions") == [("user_other",)]


# ── on the server for everybody ──────────────────────────────────────────────


async def _a_fight(glitnir: Glitnir, token: str) -> str:
    """The reply that has the link to its page, if there is one."""
    started = await glitnir.post("start_campaign", token, name="Hush")
    found = re.search(r"code is ([a-z0-9-]+)", started.text)
    assert found
    await glitnir.post("add_character", token, campaign=found[1], **BROM)
    fight = await glitnir.post("start_fight", token, campaign=found[1], monsters=["zombie"])
    text: str = fight.json()["result"]["content"][0]["text"]
    return link_in(text) if "live:" in text else text


async def test_the_log_has_no_cookie_code_or_account(tmp_path: Path) -> None:
    port = _free_port()
    log = tmp_path / "log"
    with (
        _sign_in_service(f"http://127.0.0.1:{port}/mcp") as service,
        log.open("w") as written,
        Glitnir(port, tmp_path, service).running(
            "--pages-client-id", CLIENT_ID, log=written
        ) as glitnir,
    ):
        link = await _a_fight(glitnir, service.token("user_secret"))
        async with httpx2.AsyncClient(timeout=30) as http:
            browser = Browser(http, service)
            service.visitor = "user_secret"
            back = await _come_back(browser, link)
            begun = http.cookies[_BEGUN]
            await http.get(back)
            session = http.cookies[_COOKIE]
            page = await http.get(link)
            assert (page.status_code, "user_secret" in page.text) == (200, False)
            await browser.press(link, SHARE)
            used = {"cookie": f"{_BEGUN}={begun}"}
            assert (await http.get(back, headers=used)).status_code == 400
            service.wrong = {"aud": "another-client"}
            await browser.sign_in(link, "user_secret")
    lines = log.read_text()
    assert "sign-in for a page: status 400" in lines
    assert "token refused: InvalidAudienceError" in lines
    code = parse_qs(urlsplit(back).query)["code"][0]
    secrets = [*begun.split("."), session, code, link.split(PATH)[1], "user_secret"]
    assert [secret for secret in secrets if secret in lines] == []


async def test_without_a_client_there_are_no_pages(tmp_path: Path) -> None:
    port = _free_port()
    with _sign_in_service(f"http://127.0.0.1:{port}/mcp") as service:
        server = Glitnir(port, tmp_path, service)
        with server.running() as glitnir:
            text = await _a_fight(glitnir, service.token("user_a"))
            async with httpx2.AsyncClient() as http:
                site = service.audience.removesuffix("/mcp")
                for path in ("x", "sign-in", "page.css", "signed-in"):
                    answer = await http.get(f"{site}{PATH}{path}")
                    assert (answer.status_code, answer.text) == (404, "Not Found")
        assert "live:" not in text
        with closing(sqlite3.connect(tmp_path / "campaigns.db")) as db:
            assert db.execute("SELECT page FROM campaigns").fetchall() == [(None,)]


@pytest.mark.parametrize(
    "options",
    [
        ["--http", "--pages-client-id", CLIENT_ID],
        [
            "--http",
            "--pages-client-id",
            "",
            "--sign-in-issuer",
            "https://id.example.com",
            "--public-url",
            "https://rules.example.com/mcp",
        ],
    ],
)
def test_pages_half_set_never_start(tmp_path: Path, options: list[str]) -> None:
    stopped = _cli(tmp_path, *options)
    assert stopped.returncode == 2
    assert "--pages-client-id needs the client's id and --sign-in-issuer" in stopped.stderr


def _code(watched: Watched) -> str:
    return watched.link.split(PATH)[1]
