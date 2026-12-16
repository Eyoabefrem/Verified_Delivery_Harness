"""A long-lived MCP client session, shared by concurrent callers.

Opening a new Streamable HTTP session per call costs an initialize handshake
and a teardown on every tool call; in Halden run 2 that made tickets take
26-132 s against a 60 s deadline. One session, held open by a background
task, serves many concurrent call_tool requests. If it breaks, the next call
reconnects; a caller can always fall back to a one-off session.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

log = logging.getLogger("vdh.mcpconn")


class SharedSession:
    def __init__(self, url: str, headers: dict[str, str], call_timeout_s: float = 90):
        self.url, self.headers, self.call_timeout_s = url, headers, call_timeout_s
        self._session: ClientSession | None = None
        self._holder: asyncio.Task | None = None
        self._stop: asyncio.Event | None = None
        self._lock = asyncio.Lock()

    async def _hold(self, ready: asyncio.Future) -> None:
        try:
            async with streamablehttp_client(self.url, headers=self.headers, timeout=30,
                                             sse_read_timeout=300) as (r, w, _):
                async with ClientSession(r, w) as s:
                    await s.initialize()
                    self._session = s
                    if not ready.done():
                        ready.set_result(s)
                    await self._stop.wait()
        except BaseException as e:  # noqa: BLE001  (includes ExceptionGroup from anyio)
            if not ready.done():
                ready.set_exception(e if isinstance(e, Exception) else RuntimeError(repr(e)))
            else:
                log.info("shared session to %s closed: %s", self.url, type(e).__name__)
        finally:
            self._session = None

    async def session(self) -> ClientSession:
        if self._session is not None and self._holder and not self._holder.done():
            return self._session
        async with self._lock:
            if self._session is not None and self._holder and not self._holder.done():
                return self._session
            self._stop = asyncio.Event()
            ready: asyncio.Future = asyncio.get_running_loop().create_future()
            self._holder = asyncio.create_task(self._hold(ready))
            return await asyncio.wait_for(ready, 30)

    def reset(self) -> None:
        if self._stop is not None:
            self._stop.set()
        self._session = None

    async def call_tool(self, name: str, args: dict[str, Any]) -> Any:
        """call_tool on the shared session; on a transport failure reset and use a
        one-off session once, so a broken connection never loses the call."""
        try:
            s = await self.session()
            return await asyncio.wait_for(s.call_tool(name, args), self.call_timeout_s)
        except BaseException as e:  # noqa: BLE001
            if isinstance(e, asyncio.CancelledError):
                raise
            log.warning("shared session call %s failed (%s); retrying on a fresh session",
                        name, type(e).__name__)
            self.reset()
            async with streamablehttp_client(self.url, headers=self.headers) as (r, w, _):
                async with ClientSession(r, w) as s2:
                    await s2.initialize()
                    return await s2.call_tool(name, args)

    async def close(self) -> None:
        self.reset()
        if self._holder:
            try:
                await asyncio.wait_for(self._holder, 5)
            except BaseException:  # noqa: BLE001
                pass
