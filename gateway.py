"""Authenticate the entire ASGI app, including plugin routes, before dispatch."""

import asyncio
import re
import secrets
from http.cookies import CookieError, SimpleCookie

import jwt
from jwt import PyJWKClient


class Access:
    def __init__(self, app, *, issuer, audience, account, redirects=None):
        self.app = app
        self.redirects = {}
        for path, target in (redirects or {}).items():
            if (
                not re.fullmatch(r"/[a-zA-Z0-9_/-]+", path)
                or not re.fullmatch(r"/[a-zA-Z0-9_-][a-zA-Z0-9/_?&=.-]*", target)
                or ".." in target
            ):
                raise ValueError("Only local redirect paths are allowed")
            self.redirects[path] = target.encode("ascii")
        self.issuer = issuer.rstrip("/")
        if not re.fullmatch(r"https://[a-z0-9][a-z0-9-]*\.cloudflareaccess\.com", self.issuer):
            raise ValueError("Invalid Access issuer")
        if not isinstance(audience, str) or not audience.strip() or "@" not in account:
            raise ValueError("Missing identity policy")
        self.audience = audience.strip()
        self.account = account.strip().casefold().encode()
        self.keys = PyJWKClient(self.issuer + "/cdn-cgi/access/certs", timeout=5)

    def verify(self, token):
        if not token or len(token) > 16384:
            return False
        key = self.keys.get_signing_key_from_jwt(token).key
        claims = jwt.decode(
            token,
            key,
            algorithms=["RS256"],
            issuer=self.issuer,
            audience=self.audience,
            options={"require": ["exp", "iat", "aud", "iss", "email"]},
            leeway=15,
        )
        return secrets.compare_digest(claims["email"].strip().casefold().encode(), self.account)

    @staticmethod
    def token(headers):
        signed = [v for k, v in headers if k.lower() == b"cf-access-jwt-assertion"]
        if signed:
            return signed[0].decode("ascii") if len(signed) == 1 else ""
        cookies = SimpleCookie()
        for key, value in headers:
            if key.lower() == b"cookie" and len(value) <= 32768:
                cookies.load(value.decode("latin1"))
        return cookies["CF_Authorization"].value if "CF_Authorization" in cookies else ""

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            return await self.app(scope, receive, send)
        if scope["type"] != "http":
            return await send({"type": "websocket.close", "code": 1008})
        try:
            token = self.token(scope["headers"])
            valid = bool(token) and await asyncio.to_thread(self.verify, token)
        except (
            jwt.PyJWTError,
            ValueError,
            TypeError,
            AttributeError,
            KeyError,
            CookieError,
            OSError,
        ):
            valid = False
        if not valid:
            await send(
                {
                    "type": "http.response.start",
                    "status": 403,
                    "headers": [(b"cache-control", b"no-store"), (b"content-type", b"text/plain")],
                }
            )
            return await send({"type": "http.response.body", "body": b"Access denied"})
        if scope["method"] in {"GET", "HEAD"} and scope["path"] in self.redirects:
            await send(
                {
                    "type": "http.response.start",
                    "status": 302,
                    "headers": [
                        (b"location", self.redirects[scope["path"]]),
                        (b"cache-control", b"private, no-store"),
                    ],
                }
            )
            return await send({"type": "http.response.body", "body": b""})
        headers = []
        for k, v in scope["headers"]:
            if k.lower().startswith(b"cf-access-") or k.lower() in (
                b"authorization",
                b"proxy-authorization",
            ):
                continue
            if k.lower() == b"cookie":
                v = b"; ".join(
                    p.strip()
                    for p in v.split(b";")
                    if p.strip().startswith((b"ds_csrftoken=", b"ds_messages="))
                )
                if not v:
                    continue
            headers.append((k, v))

        async def private(message):
            if message["type"] == "http.response.start":
                filtered = [
                    (k, v)
                    for k, v in message.get("headers", [])
                    if k.lower() not in {b"cache-control", b"referrer-policy"}
                ]
                message = {
                    **message,
                    "headers": [
                        *filtered,
                        (b"cache-control", b"private, no-store"),
                        (b"referrer-policy", b"same-origin"),
                    ],
                }
            await send(message)

        return await self.app(
            {**scope, "headers": headers, "verified_viewer": True}, receive, private
        )
