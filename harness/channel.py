"""Traffic channel: deliver -> live version, idempotent on request_id.

Shared by the MCP front door and the gate, so the gate tests the exact path
live traffic takes.
"""
from __future__ import annotations

import asyncio
import logging
import time

from .router import Router
from .store import Store

log = logging.getLogger("vdh.channel")


class Channel:
    def __init__(self, store: Store, router: Router, soft_deadline_s: float = 40, restore=None):
        self.store = store
        self.restore = restore          # async (product_id) -> bool, rebuilds after a restart
        self.router = router
        self.soft_deadline_s = soft_deadline_s
        self._inflight: dict[str, asyncio.Future] = {}

    async def deliver(self, d: dict, answer_within_s: float | None = None) -> dict:
        """answer_within_s: time left before the caller's deadline (the relay knows
        it from the item); the answer falls back to "deferred" before then."""
        rid = d["request_id"]
        key = (d.get("product_id") or "", rid)
        prior = self.store.get_delivery_result(rid, key[0])
        if prior is not None:
            return prior
        fut = self._inflight.get(key)
        if fut is None:
            fut = asyncio.get_running_loop().create_future()
            self._inflight[key] = fut
            asyncio.create_task(self._process(fut, d))
        try:
            limit = self.soft_deadline_s if answer_within_s is None else \
                max(2.0, min(self.soft_deadline_s, answer_within_s))
            return await asyncio.wait_for(asyncio.shield(fut), limit)
        except asyncio.TimeoutError:
            # Work continues; a retry with the same request_id gets the stored result.
            return {"request_id": rid, "status": "deferred",
                    "served_by_version": self.router.live_version(d["product_id"]),
                    "summary": "still processing; accepted"}

    async def _process(self, fut: asyncio.Future, d: dict) -> None:
        received = time.time()
        try:
            if self.restore and self.router.live_version(d["product_id"]) is None:
                await self.restore(d["product_id"])
            out = await self.router.dispatch(d)
        except Exception as e:
            log.exception("deliver %s failed", d["request_id"])
            out = {"status": "deferred", "served_by_version": self.router.live_version(d["product_id"]),
                   "summary": f"internal error, kept for a person: {type(e).__name__}"}
        result = {"request_id": d["request_id"], "status": out.get("status", "handled"),
                  "served_by_version": out.get("served_by_version"),
                  "summary": out.get("summary", "")}
        try:
            self.store.record_delivery(d, result, received)
        finally:
            self._inflight.pop((d.get("product_id") or "", d["request_id"]), None)
            if not fut.done():
                fut.set_result(result)
