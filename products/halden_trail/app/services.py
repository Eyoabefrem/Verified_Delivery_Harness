"""The client's systems (help desk, payments, team chat), behind one `call`.

Live: calls the world's MCP tools with the app token. Gate: calls the fake
world. Transient failures (503) are retried with backoff; anything that
changes state always carries an idempotency_key (Sam's rule).
"""
from __future__ import annotations

import asyncio
from typing import Any, Awaitable, Callable

MUTATING = {
    "helpdesk_reply", "helpdesk_note", "helpdesk_set_status",
    "payments_refund", "payments_credit", "payments_exchange", "payments_replacement",
    "payments_label", "teamchat_request_approval", "teamchat_post",
}


class ServiceUnavailable(Exception):
    """A 503 or similar transient failure."""


def _transient(e: Exception) -> bool:
    s = str(e).lower()
    return isinstance(e, (ServiceUnavailable, TimeoutError, ConnectionError)) or \
        "503" in s or "unavailable" in s or "timeout" in s


class Services:
    def __init__(self, call_fn: Callable[[str, dict], Awaitable[Any]],
                 retries: int = 5, base_delay: float = 0.3):
        self._call = call_fn
        self.retries = retries
        self.base_delay = base_delay

    async def call(self, tool: str, **args: Any) -> Any:
        if tool in MUTATING and not args.get("idempotency_key"):
            raise ValueError(f"{tool} needs an idempotency_key")
        for attempt in range(self.retries):
            try:
                return await self._call(tool, args)
            except Exception as e:
                if not _transient(e) or attempt == self.retries - 1:
                    raise
                await asyncio.sleep(self.base_delay * 2 ** attempt)
