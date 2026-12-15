"""Front-door authentication: Bearer secret + X-SimHours-Signature HMAC.

Header: X-SimHours-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256(secret, "<t>.<raw body>")>

Implemented as pure ASGI middleware so we hash the *exact* raw bytes, then
replay them to the MCP app unchanged.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import logging
import time
from typing import Callable

log = logging.getLogger("vdh.auth")
OPEN_PATHS = {"/healthz"}
OPEN_PREFIXES = ("/hooks/",)   # verified per run with world.webhook_secret (server.py)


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


def _sw_key(secret: str) -> bytes:
    """Standard Webhooks: 'whsec_<base64>' -> raw key bytes; anything else -> utf-8."""
    if secret.startswith("whsec_"):
        try:
            return base64.b64decode(secret[len("whsec_"):])
        except (binascii.Error, ValueError):
            pass
    return secret.encode()


def sign_standard(secret: str, msg_id: str, t: int, body: bytes) -> str:
    mac = hmac.new(_sw_key(secret), f"{msg_id}.{t}.".encode() + body, hashlib.sha256).digest()
    return "v1," + base64.b64encode(mac).decode()


def verify_standard(secret: str, auth_header: str | None, msg_id: str | None, ts: str | None,
                    sig_header: str | None, body: bytes, tolerance: int,
                    now: float | None = None) -> str | None:
    """Standard Webhooks (webhook-id / webhook-timestamp / webhook-signature).
    A Bearer header, when sent, must also match the secret."""
    if not secret:
        return "server secret not configured"
    if auth_header and not hmac.compare_digest(auth_header.encode(), f"Bearer {secret}".encode()):
        return "bad bearer"
    if not (msg_id and ts and sig_header):
        return "missing signature"
    try:
        t = int(ts)
    except ValueError:
        return "malformed signature"
    now = time.time() if now is None else now
    if abs(now - t) > tolerance:
        return "stale signature"
    want = sign_standard(secret, msg_id, t, body).split(",", 1)[1]
    for part in sig_header.split():
        ver, _, sig = part.partition(",")
        if ver == "v1" and hmac.compare_digest(want.encode(), sig.encode()):
            return None
    return "bad signature"


def verify_request(secret: str, headers: dict[str, str], body: bytes, tolerance: int,
                   now: float | None = None) -> str | None:
    """Accept the brief's X-SimHours-Signature, or Standard Webhooks headers."""
    if "x-simhours-signature" in headers or "webhook-signature" not in headers:
        return verify(secret, headers.get("authorization"), headers.get("x-simhours-signature"),
                      body, tolerance, now)
    return verify_standard(secret, headers.get("authorization"), headers.get("webhook-id"),
                           headers.get("webhook-timestamp"), headers.get("webhook-signature"),
                           body, tolerance, now)


class SimHoursAuthMiddleware:
    def __init__(self, app, get_settings: Callable):
        self.app = app
        self.get_settings = get_settings

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] in OPEN_PATHS or scope["path"].startswith(OPEN_PREFIXES):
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
        reason = verify_request(s.secret, headers, body, s.sig_tolerance)
        if reason:
            log.warning("401 %s %s (headers: %s)", scope["path"], reason,
                        sorted(h for h in headers if h.startswith(("x-", "webhook-", "authorization"))))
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
