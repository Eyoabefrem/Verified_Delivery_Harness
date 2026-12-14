"""Front-door authentication: Bearer secret + X-SimHours-Signature HMAC.

Header: X-SimHours-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256(secret, "<t>.<raw body>")>

Implemented as pure ASGI middleware so we hash the *exact* raw bytes, then
replay them to the MCP app unchanged.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import time
from typing import Callable

OPEN_PATHS = {"/healthz"}


def sign(secret: str, t: int, body: bytes) -> str:
    mac = hmac.new(secret.encode(), f"{t}.".encode() + body, hashlib.sha256)
    return f"t={t},v1={mac.hexdigest()}"


def parse_sig_header(value: str) -> tuple[int, list[str]] | None:
    t, v1s = None, []
    for part in value.split(","):
        k, _, v = part.strip().partition("=")
        if k == "t":
            try:
                t = int(v)
            except ValueError:
                return None
        elif k == "v1" and v:
            v1s.append(v.lower())
    if t is None or not v1s:
        return None
    return t, v1s


def verify(secret: str, auth_header: str | None, sig_header: str | None,
           body: bytes, tolerance: int, now: float | None = None) -> str | None:
    """Return None if valid, else a short reason string."""
    if not secret:
        return "server secret not configured"
    expected_bearer = f"Bearer {secret}"
    if not auth_header or not hmac.compare_digest(auth_header.encode(), expected_bearer.encode()):
        return "bad bearer"
    if not sig_header:
        return "missing signature"
    parsed = parse_sig_header(sig_header)
    if not parsed:
        return "malformed signature"
    t, v1s = parsed
    now = time.time() if now is None else now
    if abs(now - t) > tolerance:
        return "stale signature"
    want = hmac.new(secret.encode(), f"{t}.".encode() + body, hashlib.sha256).hexdigest()
    if not any(hmac.compare_digest(want, v) for v in v1s):
        return "bad signature"
    return None


class SimHoursAuthMiddleware:
    def __init__(self, app, get_settings: Callable):
        self.app = app
        self.get_settings = get_settings

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] in OPEN_PATHS:
            return await self.app(scope, receive, send)
        s = self.get_settings()
        if s.auth_disabled:
            return await self.app(scope, receive, send)

        # Buffer the raw body exactly as sent.
        chunks, more = [], True
        while more:
            msg = await receive()
            if msg["type"] == "http.disconnect":
                return
            chunks.append(msg.get("body", b""))
            more = msg.get("more_body", False)
        body = b"".join(chunks)

        headers = {k.decode().lower(): v.decode() for k, v in scope["headers"]}
        reason = verify(s.secret, headers.get("authorization"),
                        headers.get("x-simhours-signature"), body, s.sig_tolerance)
        if reason:
            payload = json.dumps({"error": "unauthorized", "reason": reason}).encode()
            await send({"type": "http.response.start", "status": 401,
                        "headers": [(b"content-type", b"application/json")]})
            await send({"type": "http.response.body", "body": payload})
            return

        replayed = False

        async def replay():
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()  # subsequent calls: wait for disconnect

        await self.app(scope, replay, send)
