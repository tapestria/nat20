"""A stand-in for the sign-in service, an outside system: it keeps the accounts, shows its
keys and signs its own tokens."""

from __future__ import annotations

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


def new_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


class SignInService:
    """Whoever arrives at its sign-in page is ``visitor``."""

    def __init__(self, port: int, audience: str) -> None:
        self.url = f"http://127.0.0.1:{port}"
        self.audience = audience
        self.visitor = "user_visitor"
        self.asked: list[dict[str, str]] = []
        # While this is clear, a request for the keys gets no answer.
        self.answering = threading.Event()
        self.answering.set()
        self._key = new_key()
        self._codes: dict[str, dict[str, str]] = {}
        self.app = Starlette(
            routes=[
                Route("/.well-known/oauth-authorization-server", self._metadata),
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
        self.asked.append(asked)
        code = secrets.token_hex(8)
        self._codes[code] = asked
        back = urlencode({"code": code, "state": asked["state"]})
        return RedirectResponse(f"{asked['redirect_uri']}?{back}")

    async def _token(self, request: Request) -> JSONResponse:
        form = await request.form()
        asked = self._codes.pop(str(form["code"]))
        proof = hashlib.sha256(str(form["code_verifier"]).encode()).digest()
        assert base64.urlsafe_b64encode(proof).rstrip(b"=").decode() == asked["code_challenge"]
        token = self.token(self.visitor, aud=asked["resource"], scope=asked["scope"])
        return JSONResponse({"access_token": token, "token_type": "Bearer", "expires_in": 300})
