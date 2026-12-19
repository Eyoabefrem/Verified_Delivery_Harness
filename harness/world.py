"""MCP client for the Sim Hours world (view, ask_person, mark_build_complete,
report_change_live, and the scenario services).

TODO(verify on first contract-check run): how the token is presented. We send
it as a Bearer header; adjust if `view` returns 401.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from typing import Any

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from .mcpconn import SharedSession

log = logging.getLogger("vdh.world")
RETRY_BUDGET_S = 40
BUSY = re.compile(r"\b(503|502|504|429|unavailable|service_unavailable|overloaded|timeout|timed out|"
                  r"rate.?limit|try again|temporarily)\b", re.I)
READ_TOOL = re.compile(r"(^|_)(get|list|view|read|search|find|lookup|check|status|describe)(_|$)")


def _retryable(tool: str, args: dict, e: Exception) -> bool:
    """Busy answers mean nothing happened, so any call may repeat. A broken connection may
    have applied the call, so only reads and idempotent (keyed) calls repeat."""
    if isinstance(e, WorldToolError):
        return bool(BUSY.search(e.code)) or bool(BUSY.search(str(e.detail or "")))
    if isinstance(e, RuntimeError) and str(e).startswith("world tool "):
        return bool(BUSY.search(str(e)))
    return bool(READ_TOOL.search(tool)) or "idempotency_key" in args


class World:
    def __init__(self, mcp_url: str, token: str):
        self.mcp_url = mcp_url
        self.token = token
        # one session reused by every call (a new session per call was the
        # main cause of the run-2 timeouts)
        self._conn = SharedSession(mcp_url, {"Authorization": f"Bearer {token}"}, call_timeout_s=30)

    async def call(self, tool: str, args: dict[str, Any] | None = None) -> Any:
        """One world call, retried with growing waits (2, 4, 8 s, Sim Hours' advice) when
        repeating is safe: the service said it was busy, or the connection broke on a read
        or on a call carrying an idempotency key. Stops retrying after ~40 s so a ticket
        still answers inside its 60 s deadline."""
        args = args or {}
        t0 = time.monotonic()
        for wait in (2, 4, 8, None):
            try:
                return await self._call_once(tool, args)
            except Exception as e:  # noqa: BLE001
                if wait is None or time.monotonic() - t0 + wait > RETRY_BUDGET_S or not _retryable(tool, args, e):
                    raise
                log.info("world %s failed (%s); retrying in %ss", tool, describe_error(e)[:120], wait)
                await asyncio.sleep(wait)

    async def _call_once(self, tool: str, args: dict[str, Any]) -> Any:
        res = await self._conn.call_tool(tool, args)
        if res.isError:
            raise RuntimeError(f"world tool {tool} failed: {_text(res)}")
        out = getattr(res, "structuredContent", None)
        if not out:
            txt = _text(res)
            try:
                out = json.loads(txt)
            except (ValueError, TypeError):
                return txt
        return unwrap_envelope(tool, out)

    async def list_tools(self) -> dict[str, dict]:
        """{tool name: inputSchema} as this token sees them."""
        headers = {"Authorization": f"Bearer {self.token}"}
        async with streamablehttp_client(self.mcp_url, headers=headers) as (r, w, _):
            async with ClientSession(r, w) as s:
                await s.initialize()
                res = await s.list_tools()
        out = {}
        for t in res.tools:
            schema = dict(t.inputSchema or {})
            if getattr(t, "outputSchema", None):
                schema["x-output"] = t.outputSchema       # result shape, for the builder's mold
            out[t.name] = schema
        return out

    async def view(self, tries: int = 4) -> Any:
        """Read-only, so safe to repeat: a brief Sim Hours blip must not fail the order
        (contract check 01a28e1e failed on one)."""
        for i in range(tries):
            try:
                return await self.call("view")
            except Exception as e:  # noqa: BLE001
                if i == tries - 1:
                    raise RuntimeError(f"view failed {tries} times: {describe_error(e)}") from e
                await asyncio.sleep((2, 5, 10)[min(i, 2)])

    async def ask_person(self, persona_id: str, question: str) -> Any:
        return await self.call("ask_person", {"persona_id": persona_id, "question": question[:500]})

    async def mark_build_complete(self, order_id: str, release: dict) -> Any:
        return await self.call("mark_build_complete", {"order_id": order_id, "release": release})

    async def report_change_live(self, order_id: str, version: str, commit_sha: str) -> Any:
        return await self.call("report_change_live",
                               {"order_id": order_id, "version": version, "commit_sha": commit_sha})


def describe_error(e: BaseException) -> str:
    """The innermost causes of an anyio ExceptionGroup, not just 'unhandled errors in a TaskGroup'."""
    subs = getattr(e, "exceptions", None)
    if subs:
        return "; ".join(describe_error(x) for x in subs)
    return f"{type(e).__name__}: {e}"


class WorldToolError(RuntimeError):
    def __init__(self, tool: str, code: str, detail: Any = None):
        super().__init__(f"{tool}: {code} {json.dumps(detail, default=str)[:300] if detail else ''}")
        self.tool, self.code, self.detail = tool, code, detail


def unwrap_envelope(tool: str, out: Any) -> Any:
    """World answers {"ok", "data": {"status", "replayed", "response"}, "error"}.
    Return the response; raise WorldToolError when either level reports an error
    (the message carries the code, e.g. 503/unavailable/out_of_stock)."""
    if not (isinstance(out, dict) and "data" in out and ("ok" in out or "error" in out)):
        return out
    if out.get("ok") is False or out.get("error"):
        err = out.get("error")
        code = err.get("code") if isinstance(err, dict) else str(err or "error")
        raise WorldToolError(tool, str(code), err)
    data = out.get("data")
    if isinstance(data, dict) and "response" in data:
        resp = data.get("response")
        if str(data.get("status", "ok")).lower() == "error" or (isinstance(resp, dict) and "error" in resp
                                                                and len(resp) <= 3):
            code = resp.get("error") if isinstance(resp, dict) else "error"
            raise WorldToolError(tool, str(code), resp)
        return resp
    return data


def _text(res) -> str:
    return "".join(getattr(c, "text", "") for c in res.content or [])
