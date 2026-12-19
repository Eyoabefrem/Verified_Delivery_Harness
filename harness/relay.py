"""Relay transport: connect OUT to Sim Hours, no public address needed.

  python -m harness.relay

Loop per poller: endpoint_inbox_next -> endpoint_inbox_ack -> handle -> endpoint_reply.
Item kinds: call (one of our four tools), health, probe, webhook (world events
such as approval.decided). The same tool functions, traffic channel, store
and pipeline as the HTTPS server are used, so behaviour is identical.

Env (.env): SIMHOURS_RELAY_KEY (swrelay.v1....), SIMHOURS_RELAY_URL.
Nothing is Standard-Webhooks signed over the relay: the relay key is the auth.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from pathlib import Path
from typing import Any

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from . import config
from .config import data_dir
from .mcpconn import SharedSession
from .world import unwrap_envelope

config.load()  # apply .env before the server module reads settings
os.environ["VDH_PUBLIC_URL"] = ""   # over relay: no webhook_url / endpoints in releases
config._PROCESS_ENV.add("VDH_PUBLIC_URL")  # keep it empty when .env is re-read
from . import server  # noqa: E402  (tools, CHANNEL, STORE, RUNNER)

log = logging.getLogger("vdh.relay")
DEFAULT_URL = "https://simhours.10academy.org/api/mcp/relay"
POLLERS = 3                       # Sim Hours allows at most 4 concurrent polls

TOOLS = {
    "describe": server.describe,
    "submit_order": server.submit_order,
    "order_status": server.order_status,
    "deliver": server.deliver,
}


def _first(d: dict, *keys, default=None):
    for k in keys:
        if isinstance(d, dict) and d.get(k) not in (None, ""):
            return d[k]
    return default


def _log_item(item: dict) -> None:
    try:
        item_log = data_dir() / "relay_items.log"
        item_log.parent.mkdir(parents=True, exist_ok=True)
        with item_log.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"at": time.time(), "item": item}, default=str)[:20000] + "\n")
    except OSError:
        pass


def _call_parts(item: dict) -> tuple[str | None, dict]:
    """Find the tool name and arguments, whichever shape the item uses."""
    for src in (item, item.get("call") or {}, item.get("payload") or {}, item.get("request") or {},
                item.get("body") or {}):
        if not isinstance(src, dict):
            continue
        params = src.get("params") if isinstance(src.get("params"), dict) else {}
        name = _first(src, "tool", "tool_name", "name") or _first(params, "name")
        args = _first(src, "arguments", "input", "args") or _first(params, "arguments")
        if name:
            return str(name), (args if isinstance(args, dict) else {})
    return None, {}


REPLY_MARGIN_S = 8                # time kept for endpoint_reply to reach Sim Hours


def _time_left(item: dict) -> float | None:
    """Seconds until the item's deadline, less the reply margin (None if unknown)."""
    ms = item.get("deadline_ms")
    if isinstance(ms, (int, float)) and ms > 0:
        return ms / 1000 - time.time() - REPLY_MARGIN_S
    return None


async def _call_tool(name: str, args: dict, within_s: float | None = None) -> dict:
    if name == "deliver":   # deadline-aware: answer "deferred" before the item expires
        return await server.CHANNEL.deliver(
            dict(product_id=args.get("product_id"), request_id=args.get("request_id"),
                 kind=args.get("kind"), virtual_now=args.get("virtual_now"),
                 payload=args.get("payload") or {}), answer_within_s=within_s)
    fn = TOOLS.get(name)
    if fn is None:
        raise KeyError(f"unknown tool {name}")
    import inspect
    allowed = set(inspect.signature(fn).parameters)
    return await fn(**{k: v for k, v in args.items() if k in allowed})


async def _webhook(item: dict, within_s: float | None = None) -> dict:
    """World event (approval.decided, refund.settled) delivered through the relay."""
    body = _first(item, "args", "payload", "body", "webhook", "data", default={}) or {}
    if isinstance(body, str):
        try:
            body = json.loads(body)
        except ValueError:
            body = {}
    if isinstance(body.get("body"), (dict, str)) and "type" not in body:   # nested raw webhook body
        inner = body["body"]
        body = {**body, **(json.loads(inner) if isinstance(inner, str) else inner)}
    env = body if "type" in body else {**body, "type": _first(item, "event", "tool", default="")}
    etype = env.get("type", "")
    data = env.get("data") if isinstance(env.get("data"), dict) else {}
    wid = str(_first(item, "webhook_id", "message_id", "id", default="") or
              _first(body, "webhook_id", "id", default=""))
    run_id = _first(item, "run_id", default=None) or _first(body, "run_id", default=None)
    pid = _first(item, "product_id", default=None) or (server.STORE.product_for_run(run_id) if run_id else None)
    if etype != "approval.decided":
        return {"ok": True, "ignored": etype}
    if not pid:
        log.warning("webhook %s for unknown run %s", wid, run_id)
        return {"ok": False, "error": "unknown run"}
    out = await server.CHANNEL.deliver({
        "product_id": pid, "request_id": f"wh:{_first(body, 'webhook_id', default=wid)}",
        "kind": "approval.decided", "virtual_now": env.get("timestamp"),
        "payload": {**data, "event_id": data.get("event_id") or wid}}, answer_within_s=within_s)
    log.info("webhook %s approval.decided -> %s %s", wid, out.get("status"), out.get("summary", "")[:120])
    return {"ok": True, "status": out.get("status")}


class Relay:
    def __init__(self, url: str, key: str):
        self.url, self.key = url, key
        self.done: dict[str, dict] = {}      # message_id -> reply already sent (re-offers)
        self.tasks: set[asyncio.Task] = set()
        # replies go on their own session, never queued behind a 20 s long-poll
        self.reply_conn = SharedSession(url, {"Authorization": f"Bearer {key}"})

    async def handle(self, s: ClientSession, item: dict) -> None:
        mid = str(_first(item, "message_id", "id"))
        kind = str(_first(item, "kind", "type", default="call")).lower()
        if mid in self.done:                       # re-offered after we already answered
            await self._reply(s, mid, self.done[mid])
            return
        try:
            if kind in ("health", "probe"):
                name, args = _call_parts(item)
                out = await _call_tool(name, args) if name in TOOLS else await server.describe()
            elif kind == "webhook":
                out = await _webhook(item, _time_left(item))
            else:
                name, args = _call_parts(item)
                if not name:
                    raise ValueError(f"no tool in item kind={kind}")
                out = await _call_tool(name, args, _time_left(item))
            reply = {"output": out}
        except Exception as e:  # noqa: BLE001
            log.exception("relay item %s (%s) failed", mid, kind)
            reply = {"error": {"code": type(e).__name__, "message": str(e)[:500]}}
        self.done[mid] = reply
        await self._reply(s, mid, reply)

    async def _reply(self, s: ClientSession, mid: str, reply: dict) -> None:
        args = {"message_id": mid, **reply}
        try:   # the dedicated reply session (falls back to a fresh one by itself)
            status = _result(await self.reply_conn.call_tool("endpoint_reply", args))
        except Exception as e:  # noqa: BLE001  last resort: the poller's session
            log.warning("reply %s failed (%s); retrying on the poller session", mid, e)
            status = _result(await s.call_tool("endpoint_reply", args))
        log.info("reply %s -> %s", mid, status.get("status") if isinstance(status, dict) else status)

    async def poller(self, n: int) -> None:
        headers = {"Authorization": f"Bearer {self.key}"}
        backoff = 1.0
        while True:
            try:
                async with streamablehttp_client(self.url, headers=headers, timeout=60,
                                                 sse_read_timeout=120) as (r, w, _):
                    async with ClientSession(r, w) as s:
                        await s.initialize()
                        log.info("poller %d connected to %s", n, self.url)
                        backoff = 1.0
                        while True:
                            # a connection the server dropped can hang a call forever (seen in a
                            # live run: socket in CLOSE_WAIT, pollers silent); cap it and reconnect
                            res = _result(await asyncio.wait_for(
                                s.call_tool("endpoint_inbox_next", {"wait_s": 20}), POLL_CAP_S))
                            item = res.get("item") if isinstance(res, dict) else None
                            if not item:
                                continue
                            _log_item(item)
                            mid = str(_first(item, "message_id", "id"))
                            log.info("poller %d got %s %s", n, _first(item, "kind", "type"),
                                     _call_parts(item)[0] or "")
                            # start work at once; the ack runs alongside (handling is
                            # idempotent, so a re-offer is harmless)
                            t = asyncio.create_task(self.handle(s, item))
                            self.tasks.add(t)
                            t.add_done_callback(self.tasks.discard)
                            await asyncio.wait_for(s.call_tool("endpoint_inbox_ack", {"message_id": mid}), 30)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001  (TimeoutError included: a dead connection)
                log.warning("poller %d disconnected: %s; retrying in %.0fs", n, type(e).__name__ + ": " + str(e)[:120], backoff)
                import random
                await asyncio.sleep(backoff * (0.5 + random.random()))   # jitter: no lockstep retries
                backoff = min(backoff * 2, 30)


POLL_CAP_S = 45.0       # endpoint_inbox_next waits at most 20 s on the server


def _result(res) -> Any:
    if getattr(res, "isError", False):
        raise RuntimeError("".join(getattr(c, "text", "") for c in res.content or []))
    out = getattr(res, "structuredContent", None)
    if not out:
        txt = "".join(getattr(c, "text", "") for c in res.content or [])
        try:
            out = json.loads(txt)
        except (ValueError, TypeError):
            return txt
    return unwrap_envelope("relay", out) if isinstance(out, dict) and "data" in out and "ok" in out else out


async def main() -> None:
    key = os.environ.get("SIMHOURS_RELAY_KEY", "")
    url = os.environ.get("SIMHOURS_RELAY_URL", DEFAULT_URL)
    if not key.startswith("swrelay."):
        raise SystemExit("SIMHOURS_RELAY_KEY missing or not a swrelay key (.env)")
    relay = Relay(url, key)
    log.info("relay worker starting: %d pollers -> %s", POLLERS, url)
    from .server import RUNNER
    resumed = RUNNER.resume_open()
    if resumed:
        log.warning("resumed %d unfinished order(s): %s", len(resumed), resumed)
    await asyncio.gather(*(relay.poller(i + 1) for i in range(POLLERS)))


if __name__ == "__main__":
    asyncio.run(main())
