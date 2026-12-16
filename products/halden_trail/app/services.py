"""The client's systems (help desk, payments, team chat), behind one `call`.

Live: calls the world's MCP tools with the app token. Gate: calls the fake
world. Transient failures (503) are retried with backoff; anything that
changes state always carries an idempotency_key (Sam's rule).

When the world's tool schemas are known (tools/list), argument names are
mapped onto the schema's own names (e.g. customer_email -> customer) and
money is converted to integer US cents when `cents=True`.
"""
from __future__ import annotations

import asyncio
import time
import logging
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Awaitable, Callable

log = logging.getLogger("halden.services")

MUTATING = {
    "helpdesk_reply", "helpdesk_note", "helpdesk_set_status",
    "payments_refund", "payments_credit", "payments_exchange", "payments_replacement",
    "payments_label", "teamchat_request_approval", "teamchat_post",
}

# Our logical argument name -> names a world schema might use instead.
SYNONYMS = {
    "customer_email": ["customer", "email", "customer_id", "customer_email", "query"],
    "order_id": ["order_id", "order", "id"],
    "line_id": ["line_id", "line", "item_id", "line_number", "sku"],
    "amount": ["amount_cents", "amount"],
    "body": ["text", "body", "message", "content"],
    "summary": ["subject", "summary", "text", "message", "reason", "description"],
    "ticket_id": ["ticket_id", "ticket", "id"],
    "free": ["free", "free_label", "prepaid", "waive_fee"],
    "days": ["days", "window_days", "last_days"],
    "status": ["status", "state"],
}
MONEY_ARGS = {"amount"}


class ServiceUnavailable(Exception):
    """A 503 or similar transient failure."""


def _transient(e: BaseException) -> bool:
    # MCP client errors (connection-level 503s) arrive wrapped in an ExceptionGroup.
    if isinstance(e, BaseExceptionGroup):
        return any(_transient(x) for x in e.exceptions)
    resp = getattr(e, "response", None)
    if resp is not None and getattr(resp, "status_code", 0) >= 500:
        return True
    if type(e).__name__ in ("ConnectError", "ReadTimeout", "ConnectTimeout", "RemoteProtocolError",
                            "ReadError", "WriteError", "PoolTimeout", "ClosedResourceError"):
        return True
    s = str(e).lower()
    return isinstance(e, (ServiceUnavailable, TimeoutError, ConnectionError)) or \
        any(w in s for w in ("503", "502", "504", "unavailable", "timeout", "timed out", "brownout",
                             "temporarily", "try again", "overloaded", "outage"))


def to_cents(x) -> int:
    return int((Decimal(str(x)) * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


class Services:
    def __init__(self, call_fn: Callable[[str, dict], Awaitable[Any]],
                 retries: int = 20, base_delay: float = 0.3, max_delay: float = 8.0,
                 retry_window_s: float = 150.0,
                 schemas: dict[str, dict] | None = None, cents: bool = False):
        self._call = call_fn
        self.retries = retries
        self.base_delay = base_delay
        # An outage can outlast a few quick retries (run 3: TK-122 gave up after
        # ~4.5 s of a help-desk 503). Keep trying for up to retry_window_s; the
        # channel answers "deferred" in time meanwhile.
        self.max_delay = max_delay
        self.retry_window_s = retry_window_s
        self.schemas = schemas or {}
        self.cents = cents

    def adapt(self, tool: str, args: dict) -> dict:
        args = {k: v for k, v in args.items() if v is not None}
        if self.cents:
            args = {k: (to_cents(v) if k in MONEY_ARGS else v) for k, v in args.items()}
        if isinstance(args.get("channel"), str):
            args["channel"] = args["channel"].lstrip("#")
        props = (self.schemas.get(tool) or {}).get("properties")
        if not props:
            return args
        out: dict[str, Any] = {}
        for k, v in args.items():
            if k in props:
                out[k] = v
                continue
            for alt in SYNONYMS.get(k, []):
                if alt in props and alt not in out and alt not in args:
                    out[alt] = v
                    break
            else:
                log.debug("dropping %s.%s (not in schema)", tool, k)
        return out

    async def call(self, tool: str, **args: Any) -> Any:
        if tool in MUTATING and not args.get("idempotency_key"):
            raise ValueError(f"{tool} needs an idempotency_key")
        sent = self.adapt(tool, args)
        start = time.monotonic()
        for attempt in range(self.retries):
            try:
                return await self._call(tool, sent)
            except Exception as e:
                out_of_time = time.monotonic() - start > self.retry_window_s
                if not _transient(e) or attempt == self.retries - 1 or out_of_time:
                    log.warning("%s failed: %s", tool, e)
                    raise
                log.info("%s transient error (%s); retry %d", tool, str(e)[:80], attempt + 1)
                await asyncio.sleep(min(self.max_delay, self.base_delay * 2 ** attempt))
