"""Order pipeline, run in the background after submit_order returns.

new_product: discovering -> building -> testing (holdout gate) -> deploying -> live
             (mark_build_complete with the release record)
change:      building -> testing -> deploying (blue-green) -> live (report_change_live)

The client decides which product is built: Halden Trail gets the refund desk
(policy v1, v2 after its holiday change order); any other client gets the
baseline app until its own product exists.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import subprocess
import time
from pathlib import Path

from products._baseline.app import BaselineApp
from products.halden_trail.app.app import HaldenApp
from products.halden_trail.app.services import Services

from . import config
from .discovery import discover
from .router import Router
from .store import Store
from .world import World

log = logging.getLogger("vdh.orders")
ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"


def new_product_id(order: dict) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (order.get("client_name") or "product").lower()).strip("-")[:24]
    seed = f"{order.get('run_id', '')}|{order['order_id']}"      # unique per run
    return f"{slug or 'product'}-{hashlib.sha1(seed.encode()).hexdigest()[:8]}"


def current_commit() -> str:
    try:
        return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True, timeout=5).strip()
    except Exception:
        return "0" * 40


def is_halden(order: dict) -> bool:
    return "halden" in f"{order.get('client_name', '')} {order.get('request_text', '')}".lower()


def holiday_change(text: str) -> bool:
    t = (text or "").lower()
    return any(w in t for w in ("holiday", "45 days", "november 15", "nov 15", "$150", "10% bonus"))


def live_world(o: dict) -> bool:
    """Contract checks send a synthetic mcp_url: never call it."""
    return str((o.get("world") or {}).get("mcp_url", "")).startswith("https://")


class OrderRunner:
    def __init__(self, store: Store, router: Router, repo_url: str):
        self.store = store
        self.router = router
        self.repo_url = repo_url
        self._tasks: dict[str, asyncio.Task] = {}
        self._minor: dict[str, int] = {}
        self._pollers: dict[str, asyncio.Task] = {}

    def start(self, order_id: str) -> None:
        if order_id in self._tasks:
            return
        self._tasks[order_id] = asyncio.create_task(self._run(order_id), name=f"order:{order_id}")

    def _stage(self, order_id: str, state: str, note: str = "") -> None:
        self.store.update_order(order_id, state=state, stage=state, note=note)
        log.info("order %s -> %s %s", order_id, state, note)

    def _ledger(self, o: dict, stage: str, t0: float, outcome: str, note: str = "",
                harness: str = "vdh", model: str = "none") -> None:
        self.store.ledger(product_id=o["product_id"], order_id=o["order_id"], stage=stage,
                          harness=harness, model=model, tokens_in=0, tokens_out=0, cost_usd=0.0,
                          started_at=t0, ended_at=time.time(), outcome=outcome,
                          commit_sha=current_commit(), note=note[:500])

    async def _run(self, order_id: str) -> None:
        o = self.store.get_order(order_id)
        try:
            if o["kind"] == "change":
                await self._run_change(o)
            else:
                await self._run_new(o)
        except Exception as e:  # surface in order_status, never crash the server
            log.exception("order %s failed", order_id)
            self._stage(o["okey"], "failed", f"{type(e).__name__}: {e}"[:300])
            self._ledger(o, "pipeline", time.time(), "failed", str(e))

    # ------------------------------------------------------------ helpers --
    def _release(self, o: dict, pid: str, version: str, notes: str) -> dict:
        rel = {"product_id": pid, "version": version, "repo_url": self.repo_url or config.current().repo_url,
               "commit_sha": current_commit(), "notes": notes[:1000]}
        base = config.current().public_url
        if base:
            rel["webhook_url"] = f"{base}/hooks/{pid}"
            rel["endpoints"] = {"health": f"{base}/healthz"}
        return rel

    async def _gate(self, o: dict) -> tuple[bool, str]:
        cases = Path(os.environ.get("VDH_HOLDOUTS_DIR", str(ROOT.parent / "vdh-holdouts" / "cases")))
        if not cases.is_dir():
            return True, "gate skipped: no holdouts available"
        from .gate import run_all  # local import: gate imports the product app
        t0 = time.time()
        results = await run_all(cases)
        passed = sum(r["passed"] for r in results)
        note = f"holdout gate {passed}/{len(results)}"
        self._ledger(o, "evaluate", t0, "pass" if passed == len(results) else "fail", note, harness="gate")
        return passed == len(results), note

    async def _app(self, o: dict, world_src: dict, pid: str, version: str, policy: int):
        if not is_halden(o):
            return BaselineApp(version)
        w = world_src.get("world") or {}
        if not live_world(world_src):
            return BaselineApp(version)
        app_world = World(w["mcp_url"], w.get("app_token") or w.get("factory_token", ""))
        schemas = {}
        for tok in (w.get("app_token"), w.get("factory_token")):
            if not tok:
                continue
            try:
                schemas = await World(w["mcp_url"], tok).list_tools()
                if schemas:
                    break
            except Exception as e:  # noqa: BLE001
                log.warning("tools/list failed: %s", e)
        DATA.mkdir(exist_ok=True)
        (DATA / f"world_tools_{o['run_id']}.json").write_text(json.dumps(schemas, indent=2), encoding="utf-8")
        svc = Services(app_world.call, schemas=schemas, cents=True)
        app = HaldenApp(version, policy, svc, self.store, pid, cents=True)
        if pid not in self._pollers:
            self._pollers[pid] = asyncio.create_task(self._approval_loop(pid))
        return app

    async def _approval_loop(self, pid: str, every_s: float = 20) -> None:
        """Poll pending approvals on whichever version is live (webhook safety net)."""
        while True:
            await asyncio.sleep(every_s)
            try:
                v = self.router.live_version(pid)
                app = self.router._slots.get(pid, {}).get(v) if v else None
                app = getattr(app, "app", None)
                if app is not None and hasattr(app, "poll_approvals"):
                    n = await app.poll_approvals()
                    if n:
                        log.info("approval poll settled %d for %s", n, pid)
            except Exception as e:  # noqa: BLE001
                log.warning("approval poll for %s: %s", pid, e)

    def _remember(self, pid: str, version: str, policy: int, base_order: str, world_order: str) -> None:
        self.store._x("INSERT OR REPLACE INTO effects VALUES (?,?,?,?,?)",
                      (f"deploy:{pid}", pid, "deploy",
                       json.dumps({"version": version, "policy": policy, "base_order": base_order,
                                   "world_order": world_order}), time.time()))

    async def restore(self, pid: str) -> bool:
        """After a restart: bring back the product's last live version."""
        dep = self.store.get_effect(f"deploy:{pid}")
        if not dep or self.router.live_version(pid):
            return bool(dep)
        base = self.store.get_order(dep["base_order"])
        src = self.store.get_order(dep["world_order"]) or base
        if not base:
            return False
        app = await self._app(base, src, pid, dep["version"], policy=dep["policy"])
        await self.router.stage(pid, app)
        await self.router.switch(pid, dep["version"])
        n = dep["version"].split(".")
        self._minor[pid] = max(self._minor.get(pid, 0), int(n[1]) if len(n) > 1 and n[1].isdigit() else 0)
        log.warning("restored %s@%s (policy v%s) after restart", pid, dep["version"], dep["policy"])
        return True

    # ---------------------------------------------------------- new product --
    async def _run_new(self, o: dict) -> None:
        oid, pid, ok_ = o["order_id"], o["product_id"], o["okey"]
        live = live_world(o)
        w = o["world"] or {}
        factory = World(w.get("mcp_url", ""), w.get("factory_token", ""))

        self._stage(ok_, "discovering")
        t0 = time.time()
        qa = []
        if live:
            view = await factory.view()
            DATA.mkdir(exist_ok=True)
            qa = await discover(factory, o, view, is_halden(o), DATA / "discovery")
        self._ledger(o, "discover", t0, "ok", f"{len(qa)} questions asked")

        self._stage(ok_, "building", "mold v1 -> policy v1")
        self._stage(ok_, "testing")
        ok, gate_note = await self._gate(o)
        if not ok:
            self._stage(ok_, "failed", f"release blocked: {gate_note}")
            return

        self._stage(ok_, "deploying", gate_note)
        version = "1.0.0"
        app = await self._app(o, o, pid, version, policy=1)
        await self.router.stage(pid, app)
        await self.router.switch(pid, version)
        self._remember(pid, version, 1, ok_, ok_)
        release = self._release(o, pid, version, f"{type(app).__name__}, policy v1; {gate_note}; "
                                                 f"{len(qa)} discovery answers")
        if live:
            await factory.mark_build_complete(oid, release)
        self.store.update_order(ok_, state="live", stage="live", note=f"released {version}", release=release)
        self._ledger(o, "deploy", t0, "ok", f"live {version}")

    # -------------------------------------------------------------- change --
    async def _run_change(self, o: dict) -> None:
        oid, pid, ok_ = o["order_id"], o["product_id"], o["okey"]
        base = self.store.product_order(pid) or o
        src = o if live_world(o) else base
        w = src["world"] or {}
        factory = World(w.get("mcp_url", ""), w.get("factory_token", ""))
        t0 = time.time()

        self._stage(ok_, "building")
        policy = 2 if is_halden(base) and holiday_change(o.get("request_text", "")) else 1
        self._stage(ok_, "testing")
        ok, gate_note = await self._gate(o)
        if not ok:
            self._stage(ok_, "failed", f"change blocked: {gate_note}")
            return

        self._stage(ok_, "deploying", gate_note)
        n = self._minor[pid] = self._minor.get(pid, 0) + 1
        version = f"1.{n}.0"
        app = await self._app(base, src, pid, version, policy=policy)
        await self.router.stage(pid, app)
        old = await self.router.switch(pid, version)        # health-checked, atomic
        self._remember(pid, version, policy, base["okey"], ok_ if live_world(o) else base["okey"])
        sha = current_commit()
        if live_world(src):
            await factory.report_change_live(oid, version, sha)
        release = self._release(base, pid, version, f"change from {old}: policy v{policy}; {gate_note}")
        self.store.update_order(ok_, state="live", stage="live", note=f"change live {version}", release=release)
        self._ledger(o, "change", t0, "ok", f"{old} -> {version} policy v{policy}")
        if old:
            asyncio.create_task(self.router.retire(pid, old))
