"""Order pipeline, run in the background after submit_order returns.

new_product: discovering -> building -> testing -> deploying -> live (mark_build_complete)
change:      building -> testing -> deploying -> live (blue-green switch, report_change_live)

Stages are stubs for now: they deploy the baseline app so the contract check
can pass end to end. Real discovery/build/gate plug in at the TODOs.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import subprocess
import time

from products._baseline.app import BaselineApp

from .router import Router
from .store import Store
from .world import World

log = logging.getLogger("vdh.orders")


def new_product_id(order: dict) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (order.get("client_name") or "product").lower()).strip("-")[:24]
    return f"{slug or 'product'}-{hashlib.sha1(order['order_id'].encode()).hexdigest()[:8]}"


def current_commit() -> str:
    try:
        return subprocess.check_output(["git", "rev-parse", "HEAD"], text=True, timeout=5).strip()
    except Exception:
        return "0" * 40


class OrderRunner:
    def __init__(self, store: Store, router: Router, repo_url: str):
        self.store = store
        self.router = router
        self.repo_url = repo_url
        self._tasks: dict[str, asyncio.Task] = {}

    def start(self, order_id: str) -> None:
        if order_id in self._tasks:
            return
        t = asyncio.create_task(self._run(order_id), name=f"order:{order_id}")
        self._tasks[order_id] = t

    def _stage(self, order_id: str, state: str, note: str = "") -> None:
        self.store.update_order(order_id, state=state, stage=state, note=note)
        log.info("order %s -> %s %s", order_id, state, note)

    async def _run(self, order_id: str) -> None:
        o = self.store.get_order(order_id)
        world = World(o["world"].get("mcp_url", ""), o["world"].get("factory_token", ""))
        t0 = time.time()
        try:
            if o["kind"] == "change":
                await self._run_change(o, world)
            else:
                await self._run_new(o, world)
            outcome = "ok"
        except Exception as e:  # surface in order_status, never crash the server
            log.exception("order %s failed", order_id)
            self._stage(order_id, "failed", f"{type(e).__name__}: {e}"[:300])
            outcome = "failed"
        self.store.ledger(product_id=o["product_id"], order_id=order_id, stage="pipeline",
                          harness="stub", model="none", tokens_in=0, tokens_out=0, cost_usd=0.0,
                          started_at=t0, ended_at=time.time(), outcome=outcome,
                          commit_sha=current_commit(), note=o["kind"])

    async def _run_new(self, o: dict, world: World) -> None:
        oid, pid = o["order_id"], o["product_id"]
        self._stage(oid, "discovering")   # TODO: ask_person loop -> mold
        self._stage(oid, "building")      # TODO: stage loop (analyse/plan/implement)
        self._stage(oid, "testing")       # TODO: gate on holdouts
        self._stage(oid, "deploying")
        app = BaselineApp("0.0.1-baseline")
        await self.router.stage(pid, app)
        await self.router.switch(pid, app.version)
        release = {"product_id": pid, "version": app.version, "repo_url": self.repo_url,
                   "commit_sha": current_commit(), "notes": "baseline release (scaffold)"}
        await world.mark_build_complete(oid, release)
        self.store.update_order(oid, state="live", stage="live", note="released", release=release)

    async def _run_change(self, o: dict, world: World) -> None:
        oid, pid = o["order_id"], o["product_id"]
        prev = self.router.live_version(pid)
        self._stage(oid, "building")      # TODO: mold v(n+1) from change text
        self._stage(oid, "testing")       # TODO: gate on holdouts for new policy
        self._stage(oid, "deploying")
        app = BaselineApp(f"0.0.{self.router.next_release_number(pid)}-baseline")
        await self.router.stage(pid, app)
        old = await self.router.switch(pid, app.version)
        sha = current_commit()
        await world.report_change_live(oid, app.version, sha)
        release = {"product_id": pid, "version": app.version, "repo_url": self.repo_url,
                   "commit_sha": sha, "notes": f"change from {old}"}
        self.store.update_order(oid, state="live", stage="live", note="change live", release=release)
        if old:
            asyncio.create_task(self.router.retire(pid, old))
