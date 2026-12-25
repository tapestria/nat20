"""A stand-in for the sign-in service, an outside system: it keeps the accounts, shows its
keys and signs its own tokens."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import secrets
import threading
import time
from typing import Any
from urllib.parse import urlencode

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse
from starlette.routing import Route

_KEY_ID = "key-1"
_KNOWN = "known-to-the-service"


def new_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


class SignInService:
    """Whoever signs in there is ``visitor``, and agrees unless ``declines``. It knows the browser
    by a cookie from then on, and asks who it is only with ``prompt=login``."""

    def __init__(self, port: int, audience: str) -> None:
        self.url = f"http://127.0.0.1:{port}"
        self.audience = audience
        self.visitor = "user_visitor"
        self.declines = False
        # What its ID tokens state otherwise than they should, and their key.
        self.wrong: dict[str, Any] = {}
        self.asked: list[dict[str, str]] = []
        # While this is clear, a request for the keys or a token gets no answer.
        self.answering = threading.Event()
        self.answering.set()
        self._key = new_key()
        self._codes: dict[str, dict[str, str]] = {}
        self.app = Starlette(
            routes=[
                Route("/.well-known/oauth-authorization-server", self._metadata),
                Route("/.well-known/openid-configuration", self._metadata),
                Route("/.well-known/jwks.json", self._keys),
                Route("/register", self._register, methods=["POST"]),
                Route("/authorize", self._authorize),
                Route("/token", self._token, methods=["POST"]),
            ]
        )

    def token(
        self,
        account: str,
        *,
        key: rsa.RSAPrivateKey | None = None,
        key_id: str = _KEY_ID,
        kind: str | None = "at+jwt",
        **claims: Any,
    ) -> str:
        now = int(time.time())
        stated = {
            "iss": self.url,
            "sub": account,
            "aud": self.audience,
            "client_id": "app-1",
            "scope": "openid",
            "iat": now,
            "exp": now + 300,
        }
        kept = {name: value for name, value in (stated | claims).items() if value is not None}
        return jwt.encode(
            kept, key or self._key, algorithm="RS256", headers={"kid": key_id, "typ": kind}
        )

    async def _metadata(self, _request: Request) -> JSONResponse:
        return JSONResponse(
            {
                "issuer": self.url,
                "authorization_endpoint": f"{self.url}/authorize",
                "token_endpoint": f"{self.url}/token",
                "registration_endpoint": f"{self.url}/register",
                "response_types_supported": ["code"],
                "grant_types_supported": ["authorization_code", "refresh_token"],
                "token_endpoint_auth_methods_supported": ["none"],
                "code_challenge_methods_supported": ["S256"],
                "scopes_supported": ["openid", "email", "profile"],
                "authorization_response_iss_parameter_supported": True,
            }
        )

    def _keys(self, _request: Request) -> JSONResponse:
        self.answering.wait()
        public = json.loads(RSAAlgorithm.to_jwk(self._key.public_key()))
        return JSONResponse({"keys": [public | {"kid": _KEY_ID, "alg": "RS256", "use": "sig"}]})

    async def _register(self, request: Request) -> JSONResponse:
        return JSONResponse(await request.json() | {"client_id": "app-1"}, 201)

    async def _authorize(self, request: Request) -> RedirectResponse:
        asked = dict(request.query_params)
        self.asked.append(dict(asked))
        known = None if asked.get("prompt") == "login" else request.cookies.get(_KNOWN)
        asked["account"] = known or self.visitor
        back = {"state": asked["state"], "iss": self.url}
        if self.declines:
            back["error"] = "access_denied"
        else:
            back["code"] = secrets.token_hex(8)
            self._codes[back["code"]] = asked
        answer = RedirectResponse(f"{asked['redirect_uri']}?{urlencode(back)}")
        answer.set_cookie(_KNOWN, asked["account"])
        return answer

    async def _token(self, request: Request) -> JSONResponse:
        await asyncio.to_thread(self.answering.wait)
        form = await request.form()
        # A code is good once.
        asked = self._codes.pop(str(form["code"]), None)
        proof = hashlib.sha256(str(form["code_verifier"]).encode()).digest()
        challenge = base64.urlsafe_b64encode(proof).rstrip(b"=").decode()
        if asked is None or challenge != asked["code_challenge"]:
            return JSONResponse({"error": "invalid_grant"}, 400)
        assert (form["client_id"], form["redirect_uri"]) == (
            asked["client_id"],
            asked["redirect_uri"],
        )
        token = self.token(asked["account"], aud=asked.get("resource"), scope=asked["scope"])
        stated = {"aud": asked["client_id"], "client_id": None, "scope": None} | self.wrong
        return JSONResponse(
            {
                "access_token": token,
                "id_token": self.token(asked["account"], kind="JWT", **stated),
                "token_type": "Bearer",
                "expires_in": 300,
            }
        )
