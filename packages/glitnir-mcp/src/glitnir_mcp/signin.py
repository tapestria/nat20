"""Sign-in for a public server: which calls need an account, and whose token is good.

The SDK's own sign-in locks every tool. Here the rules and the dice stay open, so a gate
in front of the server reads each call and asks for an account only when its tool needs one.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

import jwt
from mcp.server.auth.middleware.auth_context import AuthContextMiddleware
from mcp.server.auth.middleware.bearer_auth import (
    AuthenticatedUser,
    BearerAuthBackend,
    RequireAuthMiddleware,
)
from mcp.server.auth.provider import AccessToken, TokenVerifier
from mcp.server.auth.routes import (
    build_resource_metadata_url,
    create_protected_resource_routes,
    validate_issuer_url,
)
from mcp.server.transport_security import RequestBodyLimitMiddleware
from pydantic import AnyHttpUrl, ConfigDict, TypeAdapter
from starlette.applications import Starlette
from starlette.authentication import AuthenticationError
from starlette.datastructures import Headers
from starlette.middleware.authentication import AuthenticationMiddleware
from starlette.requests import HTTPConnection
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

_LOGGER = logging.getLogger("glitnir_mcp")

# Every other tool needs an account, also one added later.
OPEN_TOOLS = frozenset({"search_srd", "get_srd_entry", "roll_dice"})
# The account's id and nothing else. An app that is told no permission may ask for them all.
_PERMISSIONS = ["openid"]
# RFC 9068. An ID token has the same issuer and signature, but it isn't a key to anything.
_TOKEN_TYPES = frozenset({"at+jwt", "application/at+jwt"})
_CLOCK_DRIFT_SECONDS = 30
# After the issuer's keys couldn't be fetched, nobody asks for them again for this long.
_PAUSE_SECONDS = 5
_UNAVAILABLE = (jwt.PyJWKClientConnectionError, jwt.PyJWKSetError, ValueError)
# By default pydantic ends an address without a path in a slash, and an app then takes the
# issuer for a different one.
_URL = TypeAdapter(AnyHttpUrl, config=ConfigDict(url_preserve_empty_path=True))


class Issuer:
    """The sign-in service, known by its address ``url``: which tokens it really made."""

    def __init__(self, url: AnyHttpUrl) -> None:
        self.url = str(url)
        self.metadata_begins = f"{self.url.rstrip('/')}/.well-known/"
        self._keys = jwt.PyJWKClient(f"{self.metadata_begins}jwks.json", timeout=5)
        self._fetching = asyncio.Lock()
        self._paused_until = 0.0

    async def claims(
        self, token: str, audience: str, *, types: frozenset[str] | None = None
    ) -> dict[str, Any] | None:
        """What a token made for ``audience`` states, or None if it isn't a good one.
        ``types``: the ones it can have, or any."""
        try:
            checked = self._checked(token, await self._key(token), audience)
            if types and str(checked["header"].get("typ")).lower() not in types:
                raise jwt.InvalidTokenError("another type of token")
        except _UNAVAILABLE as exc:
            _LOGGER.warning("sign-in keys unavailable: %s", type(exc).__name__)
            raise AuthenticationError("Sign-in is unavailable. Try again shortly.") from exc
        except (jwt.PyJWTError, RecursionError) as exc:
            _LOGGER.info("token refused: %s", type(exc).__name__)
            return None
        claims: dict[str, Any] = checked["payload"]
        return claims

    async def _key(self, token: str) -> jwt.PyJWK:
        key_id = jwt.get_unverified_header(token).get("kid", "")
        kept = self._kept_key(key_id)
        if kept is not None:
            return kept
        # Only calls whose key isn't kept wait here, and one of them at a time asks the
        # service: a token with a made-up key id holds up nobody who is signed in.
        async with self._fetching:
            if time.monotonic() < self._paused_until:
                raise jwt.PyJWKClientConnectionError("the last fetch failed a moment ago")
            try:
                return await asyncio.to_thread(self._keys.get_signing_key, key_id)
            except _UNAVAILABLE:
                self._paused_until = time.monotonic() + _PAUSE_SECONDS
                raise

    def _kept_key(self, key_id: str) -> jwt.PyJWK | None:
        """The signing key with this id, if it was fetched in the last few minutes."""
        kept = self._keys.jwk_set_cache.get() if self._keys.jwk_set_cache else None
        for key in kept.keys if kept else ():
            if key.key_id == key_id and key.public_key_use in ("sig", None):
                return key
        return None

    def _checked(self, token: str, key: jwt.PyJWK, audience: str) -> dict[str, Any]:
        checked = jwt.decode_complete(
            token,
            key,
            algorithms=["RS256"],
            issuer=self.url,
            audience=audience,
            leeway=_CLOCK_DRIFT_SECONDS,
            options={"require": ["exp", "iss", "sub", "aud"]},
        )
        if not checked["payload"]["sub"]:
            raise jwt.InvalidTokenError("no account")
        return checked


class _Verifier(TokenVerifier):
    """Accepts the access tokens that ``issuer`` made for ``audience``."""

    def __init__(self, issuer: Issuer, audience: str) -> None:
        self._issuer = issuer
        self._audience = audience

    async def verify_token(self, token: str) -> AccessToken | None:
        claims = await self._issuer.claims(token, self._audience, types=_TOKEN_TYPES)
        if claims is None:
            return None
        return AccessToken(
            token=token,
            client_id=str(claims.get("client_id", "")),
            scopes=str(claims.get("scope", "")).split(),
            subject=claims["sub"],
        )


def _needs_account(body: bytes) -> bool:
    try:
        message = json.loads(body)
    except (ValueError, RecursionError):
        return False  # the SDK refuses it, and a list of calls too
    if not isinstance(message, dict) or message.get("method") != "tools/call":
        return False
    params = message.get("params")
    name = params.get("name") if isinstance(params, dict) else None
    return not (isinstance(name, str) and name in OPEN_TOOLS)


class _Gate:
    """Answers 401 to a call that needs an account and has none, and to any bad token.

    It stands behind ``RequestBodyLimitMiddleware``, which hands the whole body over as
    one message."""

    def __init__(self, app: ASGIApp, metadata_url: AnyHttpUrl) -> None:
        self._app = app
        self._signed_in_only = RequireAuthMiddleware(
            app, [], metadata_url, scopes_supported=_PERMISSIONS
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        signed_in = isinstance(scope.get("user"), AuthenticatedUser)
        if scope["type"] != "http" or scope["method"] != "POST" or signed_in:
            await self._app(scope, receive, send)
            return
        first = await receive()
        unread = [first]

        async def replay() -> Message:
            return unread.pop() if unread else await receive()

        bad_token = Headers(scope=scope).get("authorization", "").lower().startswith("bearer ")
        refused = bad_token or _needs_account(first.get("body", b""))
        await (self._signed_in_only if refused else self._app)(scope, replay, send)


def _unavailable(_conn: HTTPConnection, exc: AuthenticationError) -> PlainTextResponse:
    return PlainTextResponse(str(exc), status_code=503, headers={"Retry-After": "30"})


def address(text: str) -> AnyHttpUrl:
    """An https address, or an http one on this machine."""
    url = _URL.validate_python(text)
    validate_issuer_url(url)
    return url


def add_sign_in(
    app: Starlette, *, issuer: Issuer, public_url: AnyHttpUrl, max_body_size: int
) -> None:
    """Put the gate in front of ``app``. ``issuer`` keeps the accounts and signs their
    tokens, and players reach the server at ``public_url``."""
    app.router.routes.extend(
        create_protected_resource_routes(
            public_url,
            [address(issuer.url)],
            scopes_supported=_PERMISSIONS,
            resource_name="Glitnir",
        )
    )
    # The last one added runs first.
    app.add_middleware(_Gate, metadata_url=build_resource_metadata_url(public_url))
    app.add_middleware(RequestBodyLimitMiddleware, max_body_size=max_body_size)
    app.add_middleware(AuthContextMiddleware)
    app.add_middleware(
        AuthenticationMiddleware,
        backend=BearerAuthBackend(_Verifier(issuer, str(public_url))),
        on_error=_unavailable,
    )


__all__ = ["OPEN_TOOLS", "Issuer", "add_sign_in", "address"]
