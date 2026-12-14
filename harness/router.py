"""Traffic channel: product -> live app version, with blue-green switching.

Every delivery is pinned to the version that was live when it was dispatched,
and that version is kept alive until its in-flight count drains to zero, so a
switch never drops or double-serves a delivery.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Protocol


class ProductApp(Protocol):
    version: str

    async def health(self) -> bool: ...
    async def handle(self, delivery: dict) -> dict: ...  # -> {status, summary}


@dataclass
class _Slot:
    app: ProductApp
    in_flight: int = 0
    drained: asyncio.Event = field(default_factory=asyncio.Event)


class Router:
    def __init__(self) -> None:
        self._slots: dict[str, dict[str, _Slot]] = {}   # product -> version -> slot
        self._live: dict[str, str] = {}                 # product -> live version
        self._lock = asyncio.Lock()
        self._releases: dict[str, int] = {}

    def next_release_number(self, product_id: str) -> int:
        self._releases[product_id] = self._releases.get(product_id, 1) + 1
        return self._releases[product_id]

    def live_version(self, product_id: str) -> str | None:
        return self._live.get(product_id)

    async def stage(self, product_id: str, app: ProductApp) -> None:
        async with self._lock:
            self._slots.setdefault(product_id, {})[app.version] = _Slot(app)

    async def switch(self, product_id: str, version: str) -> str | None:
        """Health-check the staged version, then atomically point traffic at it.
        Returns the previous version (still serving its in-flight work)."""
        slot = self._slots.get(product_id, {}).get(version)
        if slot is None:
            raise KeyError(f"{product_id}@{version} not staged")
        if not await slot.app.health():
            raise RuntimeError(f"{product_id}@{version} failed health check")
        async with self._lock:
            prev = self._live.get(product_id)
            self._live[product_id] = version
        return prev

    async def retire(self, product_id: str, version: str, timeout: float = 300) -> None:
        slot = self._slots.get(product_id, {}).get(version)
        if not slot or self._live.get(product_id) == version:
            return
        if slot.in_flight:
            await asyncio.wait_for(slot.drained.wait(), timeout)
        self._slots[product_id].pop(version, None)

    async def dispatch(self, delivery: dict) -> dict:
        pid = delivery["product_id"]
        async with self._lock:
            version = self._live.get(pid)
            if version is None:
                return {"status": "rejected", "served_by_version": None,
                        "summary": f"no live version for product {pid}"}
            slot = self._slots[pid][version]
            slot.in_flight += 1
            slot.drained.clear()
        try:
            out = await slot.app.handle(delivery)
            return {**out, "served_by_version": version}
        finally:
            slot.in_flight -= 1
            if slot.in_flight == 0:
                slot.drained.set()
