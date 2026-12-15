"""MCP client for the Sim Hours world (view, ask_person, mark_build_complete,
report_change_live, and the scenario services).

TODO(verify on first contract-check run): how the token is presented. We send
it as a Bearer header; adjust if `view` returns 401.
"""
from __future__ import annotations

import json
from typing import Any

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client


class World:
    def __init__(self, mcp_url: str, token: str):
        self.mcp_url = mcp_url
        self.token = token

    async def call(self, tool: str, args: dict[str, Any] | None = None) -> Any:
        headers = {"Authorization": f"Bearer {self.token}"}
        async with streamablehttp_client(self.mcp_url, headers=headers) as (r, w, _):
            async with ClientSession(r, w) as s:
                await s.initialize()
                res = await s.call_tool(tool, args or {})
        if res.isError:
            raise RuntimeError(f"world tool {tool} failed: {_text(res)}")
        if getattr(res, "structuredContent", None):
            return res.structuredContent
        txt = _text(res)
        try:
            return json.loads(txt)
        except (ValueError, TypeError):
            return txt

    async def list_tools(self) -> dict[str, dict]:
        """{tool name: inputSchema} as this token sees them."""
        headers = {"Authorization": f"Bearer {self.token}"}
        async with streamablehttp_client(self.mcp_url, headers=headers) as (r, w, _):
            async with ClientSession(r, w) as s:
                await s.initialize()
                res = await s.list_tools()
        return {t.name: (t.inputSchema or {}) for t in res.tools}

    async def view(self) -> Any:
        return await self.call("view")

    async def ask_person(self, persona_id: str, question: str) -> Any:
        return await self.call("ask_person", {"persona_id": persona_id, "question": question[:500]})

    async def mark_build_complete(self, order_id: str, release: dict) -> Any:
        return await self.call("mark_build_complete", {"order_id": order_id, "release": release})

    async def report_change_live(self, order_id: str, version: str, commit_sha: str) -> Any:
        return await self.call("report_change_live",
                               {"order_id": order_id, "version": version, "commit_sha": commit_sha})


def _text(res) -> str:
    return "".join(getattr(c, "text", "") for c in res.content or [])
