"""Who looks at a page: a browser signs in here, and not with an app's token for ``/mcp``.

For this the server is a client of the sign-in service, a public one: it sends the browser there
and gets a code back, which it trades for an ID token (the authorization code flow, with PKCE). It
reads the account's id from that and drops it. From then on it knows the browser by a cookie."""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from base64 import urlsafe_b64encode
from dataclasses import dataclass
from hashlib import sha256
from typing import Any, Literal

import httpx2
from starlette.authentication import AuthenticationError
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response

from glitnir_mcp.signin import Issuer
from glitnir_mcp.store import SESSION_DAYS

_LOGGER = logging.getLogger("glitnir_mcp")

_TIMEOUT_SECONDS = 5
# How long the service's addresses are kept, and after how long they are asked for again when the
# service didn't answer.
_KEPT_SECONDS, _PAUSE_SECONDS = 3600, 5
_BEGUN_SECONDS = 600
_FAILURES = (httpx2.HTTPError, httpx2.InvalidURL, KeyError, TypeError, TimeoutError, ValueError)

_AWAY = "The sign-in service doesn't answer right now. Try again in a minute."
_CANCELED = "The sign-in was canceled."
_NOT_DONE = "It may have expired, or this address was opened a second time."
_OLDER = "This isn't the last sign-in that this browser began, and only the last one counts."


class SignInError(Exception):
    """Why nobody was signed in, in words for the page."""

    def __init__(self, words: str, *, status: int = 400) -> None:
        super().__init__(words)
        self.status = status


@dataclass(frozen=True)
class Begun:
    """A sign-in on its way, as the cookie of its browser has it."""

    state: str
    verifier: str
    page: str


@dataclass(frozen=True)
class _Service:
    """Where the service signs people in, and where it trades a code for tokens."""

    authorize: httpx2.URL
    token: httpx2.URL


def _cookie(request: Request, name: str) -> str:
    """The cookie of exactly this name. Starlette cuts more off a name than a browser does, such
    as a no-break space. So another host of our domain could pass one off as a ``__Host-`` one."""
    for part in request.headers.get("cookie", "").split(";"):
        key, _, value = part.partition("=")
        if key.strip(" \t") == name:
            return value.strip(" \t")
    return ""


class Door:
    """``origin`` is the public address of this server without a path, and ``back`` the path that
    the service sends browsers to."""

    def __init__(self, issuer: Issuer, client_id: str, origin: str, back: str) -> None:
        self._issuer = issuer
        self._client_id = client_id
        self._origin = origin
        self._back = f"{origin}{back}"
        self._secure = origin.startswith("https:")
        # A browser takes a cookie with this prefix from this host alone, and only over https.
        prefix = "__Host-" if self._secure else ""
        self._session, self._begun = f"{prefix}glitnir", f"{prefix}glitnir-sign-in"
        # Many servers hang up after 5 idle seconds, and a request just then would be lost.
        self._http = httpx2.AsyncClient(
            limits=httpx2.Limits(max_connections=40, keepalive_expiry=2)
        )
        self._asking = asyncio.Lock()
        self._service: _Service | None = None
        self._ask_again = 0.0

    # ── what a browser sends ─────────────────────────────────────────────────

    def session(self, request: Request) -> str:
        """What this browser got when it signed in, or nothing."""
        return _cookie(request, self._session)

    def begun(self, request: Request) -> Begun | None:
        parts = _cookie(request, self._begun).split(".")
        return Begun(*parts) if len(parts) == 3 else None

    def from_our_page(self, request: Request) -> bool:
        """Whether a form was sent from one of our own pages. Older browsers don't say so
        outright, but name the page's origin."""
        site = request.headers.get("sec-fetch-site")
        if site is not None:
            return site == "same-origin"
        return request.headers.get("origin") == self._origin

    # ── signing in and out ───────────────────────────────────────────────────

    async def send_off(self, page: str, *, anew: bool) -> Response:
        """To the sign-in service, which sends the browser back with a code. ``anew``: it asks
        who it is also when it knows the browser, so that another account can sign in."""
        service = await self._find_service()
        begun = Begun(secrets.token_urlsafe(24), secrets.token_urlsafe(48), page)
        proof = urlsafe_b64encode(sha256(begun.verifier.encode()).digest()).rstrip(b"=")
        # Without a `resource`: the access token that comes along opens nothing at /mcp.
        asked = {
            "response_type": "code",
            "client_id": self._client_id,
            "redirect_uri": self._back,
            "scope": "openid",
            "state": begun.state,
            "code_challenge": proof.decode(),
            "code_challenge_method": "S256",
        }
        if anew:
            asked["prompt"] = "login"
        answer = RedirectResponse(str(service.authorize.copy_merge_params(asked)), 303)
        value = f"{begun.state}.{begun.verifier}.{begun.page}"
        self._set(answer, self._begun, value, _BEGUN_SECONDS)
        return answer

    def code(self, request: Request, begun: Begun) -> str:
        """What the browser brings back from the service."""
        said = request.query_params
        if not secrets.compare_digest(said.get("state", "").encode(), begun.state.encode()):
            raise SignInError(_OLDER)
        if said.get("error") == "access_denied":
            raise SignInError(_CANCELED)
        code = said.get("code")
        if not code or said.get("iss", self._issuer.url) != self._issuer.url:
            raise SignInError(_NOT_DONE)
        return code

    async def account(self, code: str, begun: Begun) -> str:
        """The account that the service gave this code to."""
        id_token = await self._id_token(code, begun.verifier)
        try:
            claims = await self._issuer.claims(id_token, self._client_id)
        except AuthenticationError:
            raise SignInError(_AWAY, status=503) from None
        if claims is None:
            raise SignInError(_NOT_DONE)
        return str(claims["sub"])

    def let_in(self, answer: Response, session: str) -> None:
        """The cookie of the sign-in stays until its time is over: whoever goes back in the
        browser and agrees once more, or ends an older one in another tab, needs its page."""
        self._set(answer, self._session, session, SESSION_DAYS * 24 * 3600)

    def let_out(self, answer: Response) -> None:
        self._set(answer, self._session, "", 0)

    def _set(self, answer: Response, name: str, value: str, seconds: int) -> None:
        # Lax, and not strict: people open the link in a chat, which is another site.
        answer.set_cookie(
            name, value, max_age=seconds, secure=self._secure, httponly=True, samesite="lax"
        )

    # ── asking the service ───────────────────────────────────────────────────

    async def _find_service(self) -> _Service:
        """One visitor at a time asks, and the others wait for that answer."""
        async with self._asking:
            if time.monotonic() >= self._ask_again:
                wait = _PAUSE_SECONDS
                try:
                    found = await self._ask(
                        "GET", f"{self._issuer.metadata_begins}openid-configuration"
                    )
                    if found["issuer"] != self._issuer.url:
                        raise ValueError("another issuer")
                    self._service = _Service(
                        httpx2.URL(found["authorization_endpoint"]),
                        httpx2.URL(found["token_endpoint"]),
                    )
                    wait = _KEPT_SECONDS
                except _FAILURES as exc:
                    _LOGGER.warning("sign-in for a page: %s", type(exc).__name__)
                self._ask_again = time.monotonic() + wait
        if self._service is None:
            raise SignInError(_AWAY, status=503)
        return self._service

    async def _id_token(self, code: str, verifier: str) -> str:
        service = await self._find_service()
        form = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": self._back,
            "client_id": self._client_id,
            "code_verifier": verifier,
        }
        try:
            return str((await self._ask("POST", service.token, form))["id_token"])
        except httpx2.HTTPStatusError as exc:
            _LOGGER.warning("sign-in for a page: status %s", exc.response.status_code)
            if exc.response.status_code in (400, 401):
                raise SignInError(_NOT_DONE) from None
        except _FAILURES as exc:
            _LOGGER.warning("sign-in for a page: %s", type(exc).__name__)
        raise SignInError(_AWAY, status=503)

    async def _ask(
        self, method: Literal["GET", "POST"], url: httpx2.URL | str, form: Any = None
    ) -> Any:
        async with asyncio.timeout(_TIMEOUT_SECONDS):
            answer = await self._http.request(method, url, data=form)
        return answer.raise_for_status().json()


__all__ = ["Begun", "Door", "SignInError"]
