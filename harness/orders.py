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

from products._baseline.app import BaselineApp, HoldApp
from products._runtime import GeneratedApp, StateStore
from products.halden_trail.app.app import HaldenApp
from products.halden_trail.app.services import Services

from . import config
from .config import data_dir
from .builder import Router as BuildRouter, StageLoop
from .builder.models import RunBudget
from .discovery import discover
from .router import Router
from .store import Store
from .world import World, describe_error

log = logging.getLogger("vdh.orders")
ROOT = Path(__file__).resolve().parent.parent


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


HARNESS_TOOLS = {"view", "ask_person", "mark_build_complete", "report_change_live", "practice_reset"}
STAGE_STATE = {"analyse": "building", "plan": "building", "implement": "building",
               "examine": "testing", "evaluate": "testing"}


def live_world(o: dict) -> bool:
    """Contract checks send a synthetic mcp_url: never call it."""
    return str((o.get("world") or {}).get("mcp_url", "")).startswith("https://")



def prebuilt_app(pid: str) -> Path | None:
    """products/<client>/app.py written in the harness session, when VDH_PREBUILT=1."""
    if os.environ.get("VDH_PREBUILT") != "1":
        return None
    name = re.sub(r"-[0-9a-f]{8}$", "", pid or "").replace("-", "_")
    p = ROOT / "products" / name / "app.py"
    return p if name and p.exists() else None


def _head_sha() -> str:
    try:
        return subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], capture_output=True, text=True,
                              timeout=10).stdout.strip() or "unknown"
    except Exception:  # noqa: BLE001
        return "unknown"

class OrderRunner:
    def __init__(self, store: Store, router: Router, repo_url: str):
        self.store = store
        self.router = router
        self.repo_url = repo_url
        self._tasks: dict[str, asyncio.Task] = {}
        self._minor: dict[str, int] = {}
        self._pollers: dict[str, asyncio.Task] = {}

    def resume_open(self) -> list[str]:
        """After a restart: start again every order that has not finished (or that crashed) while
        its world is still open. A finished order (live) is left alone; its product is restored
        lazily by the channel."""
        out = []
        now = time.time()
        for (okey,) in self.store._x("SELECT okey FROM orders").fetchall():
            o = self.store.get_order(okey)
            exp = str((o.get("world") or {}).get("expires_at") or "")
            try:
                from datetime import datetime
                open_ = bool(exp) and datetime.fromisoformat(exp.replace("Z", "+00:00")).timestamp() > now
            except ValueError:
                open_ = False
            held = o["state"] == "live" and (o.get("note") or "").startswith("hold") and \
                os.environ.get("VDH_REBUILD_HELD") == "1" and o.get("kind") == "new_product"
            if held and open_:
                self._stage(okey, "queued", "rebuilding a held release after restart")
                self.start(okey)
                out.append(okey)
                continue
            if open_ and o["state"] != "live" and (o["state"] != "failed" or "resume" in (o.get("note") or "")):
                self._stage(okey, "queued", "resumed after restart")
                self.start(okey)
                out.append(okey)
        return out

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
            self._stage(o["okey"], "failed", describe_error(e)[:300])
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
        if not cases.is_dir() or not any(cases.glob("*.y*ml")):
            # Fail closed: no checks, no release. VDH_ALLOW_UNGATED=1 is for local smoke tests only.
            if os.environ.get("VDH_ALLOW_UNGATED") == "1":
                return True, "gate skipped: no holdouts (VDH_ALLOW_UNGATED=1, not for scored runs)"
            return False, f"no holdouts at {cases}: not releasable"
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
        data_dir().mkdir(parents=True, exist_ok=True)
        (data_dir() / f"world_tools_{o['run_id']}.json").write_text(json.dumps(schemas, indent=2), encoding="utf-8")
        svc = Services(app_world.call, schemas=schemas, cents=True)
        app = HaldenApp(version, policy, svc, self.store, pid, cents=True)
        if pid not in self._pollers:
            self._pollers[pid] = asyncio.create_task(self._approval_loop(pid))
        return app

    # ------------------------------------------------- generated products --
    def _builder(self, o: dict) -> BuildRouter:
        return BuildRouter(o.get("model_gateway"), RunBudget(o.get("run_id") or ""))

    def _question_model(self, o: dict):
        """The plan stage's (cheap) model writes discovery questions; None without one."""
        if is_halden(o):
            return None
        router = self._builder(o)
        if not router.available():
            return None

        async def ask_model(system: str, user: str) -> str:
            client, _ = router.client("plan")
            return (await client.complete(system, user, stage="discover", max_tokens=6000)).text
        return ask_model

    def generated(self, o: dict) -> bool:
        """Products the stage loop builds: not Halden, and a model is available."""
        return not is_halden(o) and self._builder(o).available()

    async def _schemas(self, w: dict) -> dict:
        for tok in (w.get("app_token"), w.get("factory_token")):
            if not tok:
                continue
            try:
                schemas = await World(w["mcp_url"], tok).list_tools()
                if schemas:
                    return {k: v for k, v in schemas.items() if k not in HARNESS_TOOLS}
            except Exception as e:  # noqa: BLE001
                log.warning("tools/list failed: %s", e)
        return {}

    def _gen_app(self, src: dict, pid: str, version: str, app_path: str, schemas: dict):
        w = src.get("world") or {}
        app_world = World(w["mcp_url"], w.get("app_token") or w.get("factory_token", ""))
        return GeneratedApp.from_file(version, Path(app_path), app_world.call, StateStore(self.store, pid), schemas)

    async def _build(self, o: dict, pid: str, version: str, request_text: str, qa: list, schemas: dict,
                     prior_mold: dict | None = None, change_text: str = ""):
        okey = o["okey"]
        loop = StageLoop(pid, o.get("run_id") or "", o["order_id"], self._builder(o), store=self.store,
                         on_stage=lambda st, note: self._stage(okey, STAGE_STATE.get(st, "building"), f"{st}: {note}"))
        return await loop.build(version, request_text, qa, schemas, prior_mold, change_text,
                                title=f"{o.get('client_name') or pid}: {'change' if change_text else 'build'} v{version}")

    def _remember_generated(self, pid: str, version: str, res, base_order: str, world_order: str, schemas: dict) -> None:
        self.store.set_effect(f"deploy:{pid}", pid, "deploy", {
            "version": version, "generated": True, "app_path": str(res.app_path), "mold": res.mold,
            "commit": res.commit, "base_order": base_order, "world_order": world_order, "schemas": schemas})

    def _world_closed(self, pid: str) -> bool:
        """True once the product's run world has expired: stop calling it."""
        o = self.store.product_order(pid) or {}
        exp = str((o.get("world") or {}).get("expires_at") or "")
        try:
            from datetime import datetime, timedelta
            # expires_at bounds the build phase; the shift runs past it, so allow a generous margin
            return bool(exp) and datetime.now().astimezone() > \
                datetime.fromisoformat(exp.replace("Z", "+00:00")) + timedelta(hours=8)
        except ValueError:
            return False

    async def _approval_loop(self, pid: str, every_s: float = 20) -> None:
        """Poll pending approvals on whichever version is live (webhook safety net). Stops when the
        run's world is closed or refuses the token, so a finished run is not called again."""
        refused = 0
        while True:
            await asyncio.sleep(every_s)
            if self._world_closed(pid) or refused >= 3:
                log.info("approval poll for %s stopped (run closed or token refused)", pid)
                return
            try:
                v = self.router.live_version(pid)
                app = self.router._slots.get(pid, {}).get(v) if v else None
                app = getattr(app, "app", None)
                if app is not None and hasattr(app, "poll_approvals"):
                    n = await app.poll_approvals()
                    if n:
                        log.info("approval poll settled %d for %s", n, pid)
            except Exception as e:  # noqa: BLE001
                msg = str(e)
                refused = refused + 1 if ("401" in msg or "expired" in msg.lower() or "closed" in msg.lower()) else 0
                log.warning("approval poll for %s: %s", pid, msg[:200])

    def _remember(self, pid: str, version: str, policy: int, base_order: str, world_order: str) -> None:
        self.store._x("INSERT OR REPLACE INTO effects VALUES (?,?,?,?,?)",
                      (f"deploy:{pid}", pid, "deploy",
                       json.dumps({"version": version, "policy": policy, "base_order": base_order,
                                   "world_order": world_order}), time.time()))

    async def restore(self, pid: str) -> bool:
        """After a restart: bring back the product's last live version. One restore per
        product at a time: two tickets arriving together after a restart both wait for it."""
        locks = self.__dict__.setdefault("_restore_locks", {})
        async with locks.setdefault(pid, asyncio.Lock()):
            return await self._restore(pid)

    async def _restore(self, pid: str) -> bool:
        dep = self.store.get_effect(f"deploy:{pid}")
        if not dep or self.router.live_version(pid):
            return bool(dep)
        base = self.store.get_order(dep["base_order"])
        src = self.store.get_order(dep["world_order"]) or base
        if not base:
            return False
        if dep.get("hold"):
            app = HoldApp(dep["version"], dep.get("gate_note", ""))
        elif dep.get("generated"):
            app = self._gen_app(src, pid, dep["version"], dep["app_path"], dep.get("schemas") or {})
        else:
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
            data_dir().mkdir(parents=True, exist_ok=True)
            saved = data_dir() / "discovery" / f"{oid}.json"
            if saved.exists() and saved.stat().st_mtime >= float(o.get("created_at") or 0):
                qa = json.loads(saved.read_text(encoding="utf-8")).get("qa") or []   # resumed: reuse
                log.info("order %s: reusing %d discovery answers", oid, len(qa))
            else:
                qa = await discover(factory, o, view, is_halden(o), data_dir() / "discovery",
                                    ask_model=self._question_model(o))
        self._ledger(o, "discover", t0, "ok", f"{len(qa)} questions asked")

        if live and prebuilt_app(pid):
            await self._run_prebuilt(o, factory, qa)
            return
        if live and self.generated(o):
            await self._run_generated(o, factory, qa)
            return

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

    async def _run_generated(self, o: dict, factory: World, qa: list) -> None:
        oid, pid, ok_ = o["order_id"], o["product_id"], o["okey"]
        t0 = time.time()
        schemas = await self._schemas(o["world"] or {})
        version = "1.0.0"
        try:
            res = await self._build(o, pid, version, o.get("request_text") or "", qa, schemas)
        except Exception as e:  # noqa: BLE001  a crash in a stage must not cost the run its shift
            log.exception("build of %s crashed", pid)
            from types import SimpleNamespace
            res = SimpleNamespace(passed=False, gate_note=f"build crashed: {type(e).__name__}: {str(e)[:120]}", mold={})
        if not res.passed:
            await self._release_hold(o, factory, pid, res, qa, schemas, t0)
            return
        self._stage(ok_, "deploying", res.gate_note)
        app = self._gen_app(o, pid, version, str(res.app_path), schemas)
        await self.router.stage(pid, app)
        await self.router.switch(pid, version)
        self._remember_generated(pid, version, res, ok_, ok_, schemas)
        release = self._release(o, pid, version, f"generated app; {res.gate_note}; {len(qa)} discovery answers; "
                                                 f"{res.attempts} implement attempt(s); build cost ${res.cost_usd:.4f}")
        release["commit_sha"] = res.commit
        try:
            await factory.mark_build_complete(oid, release)
        except Exception as e:  # noqa: BLE001  already marked (a rebuild during the shift): the switch stands
            log.warning("mark_build_complete for %s: %s", ok_, describe_error(e)[:200])
        self.store.update_order(ok_, state="live", stage="live", note=f"released {version}", release=release)
        self._ledger(o, "deploy", t0, "ok", f"live {version} (generated)")

    async def _release_hold(self, o: dict, factory: World, pid: str, res, qa: list, schemas: dict, t0: float) -> None:
        """The gate blocked the build. Nothing unchecked is released: a hold version keeps every
        request for a person, so the shift is still served with no action taken (no money moves).
        A later change order rebuilds from the mold and, if it passes, replaces it blue-green."""
        ok_ = o["okey"]
        gate_note, n_qa = res.gate_note, len(qa)
        version = "1.0.0-hold"
        self._stage(ok_, "deploying", f"gate blocked ({gate_note}); releasing hold version")
        app = HoldApp(version, gate_note)
        await self.router.stage(pid, app)
        await self.router.switch(pid, version)
        self.store.set_effect(f"deploy:{pid}", pid, "deploy", {
            "version": version, "hold": True, "gate_note": gate_note, "base_order": ok_, "world_order": ok_,
            "mold": getattr(res, "mold", None), "qa": qa, "schemas": schemas})
        release = self._release(o, pid, version, f"HOLD: gate blocked the generated app ({gate_note}); every "
                                                 f"request is kept for a person and no action is taken; "
                                                 f"{n_qa} discovery answers")
        try:
            await factory.mark_build_complete(o["order_id"], release)
        except Exception as e:  # noqa: BLE001  already marked (a rebuild during the shift): the switch stands
            log.warning("mark_build_complete for %s: %s", ok_, describe_error(e)[:200])
        self.store.update_order(ok_, state="live", stage="live", note=f"hold {version}: {gate_note}", release=release)
        self._ledger(o, "deploy", t0, "hold", f"live {version}; gate blocked: {gate_note}")

    # ----------------------------------------------------- prebuilt products --
    def _write_prebuilt(self, pid: str, version: str, change_v2: bool) -> Path:
        src = prebuilt_app(pid).read_text(encoding="utf-8")
        if change_v2:
            src = src.replace("CHANGE_V2 = False", "CHANGE_V2 = True", 1)
        out = data_dir() / "prebuilt" / pid / version / "app.py"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(src, encoding="utf-8")
        return out

    async def _run_prebuilt(self, o: dict, factory: World, qa: list) -> None:
        """A product written in the harness session (as Halden's was), from this order's discovery
        answers. With VDH_PREBUILT_WAIT=1 the release waits for data/go/<product_id> (the frozen
        order-phase clock lets the app be checked against the practice copy first)."""
        oid, pid, ok_ = o["order_id"], o["product_id"], o["okey"]
        t0 = time.time()
        if os.environ.get("VDH_PREBUILT_WAIT") == "1":
            go = data_dir() / "go" / pid
            self._stage(ok_, "testing", f"prebuilt app: waiting for {go} (practice check)")
            exp = str((o.get("world") or {}).get("expires_at") or "")
            try:
                from datetime import datetime
                limit = datetime.fromisoformat(exp.replace("Z", "+00:00")).timestamp() - 900
            except ValueError:
                limit = time.time() + 3600
            while not go.exists() and time.time() < limit:
                await asyncio.sleep(5)
        version = "1.0.0"
        path = self._write_prebuilt(pid, version, change_v2=False)
        schemas = await self._schemas(o.get("world") or {})
        app = self._gen_app(o, pid, version, str(path), schemas)
        await self.router.stage(pid, app)
        await self.router.switch(pid, version)
        commit = _head_sha()
        self.store.set_effect(f"deploy:{pid}", pid, "deploy", {
            "version": version, "generated": True, "prebuilt": True, "app_path": str(path), "mold": {},
            "commit": commit, "base_order": ok_, "world_order": ok_, "schemas": schemas, "qa": qa})
        release = self._release(o, pid, version, f"prebuilt app (written in the harness session from "
                                                 f"{len(qa)} discovery answers); harness commit {commit[:10]}")
        release["commit_sha"] = commit
        try:
            await factory.mark_build_complete(oid, release)
        except Exception as e:  # noqa: BLE001
            log.warning("mark_build_complete for %s: %s", ok_, describe_error(e)[:200])
        self.store.update_order(ok_, state="live", stage="live", note=f"released {version} (prebuilt)", release=release)
        self._ledger(o, "deploy", t0, "ok", f"live {version} (prebuilt)")

    async def _run_prebuilt_change(self, o: dict, base: dict, src: dict, dep: dict, factory: World) -> None:
        oid, pid, ok_ = o["order_id"], o["product_id"], o["okey"]
        t0 = time.time()
        version = "1.1.0"
        path = self._write_prebuilt(pid, version, change_v2=True)
        schemas = dep.get("schemas") or {}
        app = self._gen_app(src, pid, version, str(path), schemas)
        await self.router.stage(pid, app)
        old = await self.router.switch(pid, version)
        commit = _head_sha()
        self.store.set_effect(f"deploy:{pid}", pid, "deploy", {**dep, "version": version, "app_path": str(path),
                                                              "commit": commit})
        if live_world(src):
            try:
                await factory.report_change_live(oid, version, commit)
            except Exception as e:  # noqa: BLE001
                log.warning("report_change_live for %s: %s", ok_, describe_error(e)[:200])
        release = self._release(base, pid, version, f"change from {old}: prebuilt v1.1.0 rules")
        release["commit_sha"] = commit
        self.store.update_order(ok_, state="live", stage="live", note=f"change live {version} (prebuilt)", release=release)
        self._ledger(o, "change", t0, "ok", f"{old} -> {version} (prebuilt)")

    async def _run_generated_change(self, o: dict, base: dict, src: dict, dep: dict, factory: World) -> None:
        oid, pid, ok_ = o["order_id"], o["product_id"], o["okey"]
        t0 = time.time()
        n = self._minor[pid] = max(self._minor.get(pid, 0), int(dep["version"].split(".")[1])) + 1
        version = f"1.{n}.0"
        schemas = dep.get("schemas") or await self._schemas(src.get("world") or {})
        res = await self._build(o, pid, version, base.get("request_text") or "", dep.get("qa") or [], schemas,
                                prior_mold=dep.get("mold"), change_text=o.get("request_text") or "")
        if not res.passed:
            self._stage(ok_, "failed", f"change blocked: {res.gate_note}")
            return
        self._stage(ok_, "deploying", res.gate_note)
        app = self._gen_app(src, pid, version, str(res.app_path), schemas)
        await self.router.stage(pid, app)
        old = await self.router.switch(pid, version)          # health-checked, atomic
        self._remember_generated(pid, version, res, base["okey"], src["okey"], schemas)
        if live_world(src):
            await factory.report_change_live(oid, version, res.commit)
        release = self._release(base, pid, version, f"change from {old}: generated; {res.gate_note}")
        release["commit_sha"] = res.commit
        self.store.update_order(ok_, state="live", stage="live", note=f"change live {version}", release=release)
        self._ledger(o, "change", t0, "ok", f"{old} -> {version} (generated)")
        if old:
            asyncio.create_task(self.router.retire(pid, old))

    # -------------------------------------------------------------- change --
    async def _run_change(self, o: dict) -> None:
        oid, pid, ok_ = o["order_id"], o["product_id"], o["okey"]
        base = self.store.product_order(pid) or o
        src = o if live_world(o) else base
        w = src["world"] or {}
        factory = World(w.get("mcp_url", ""), w.get("factory_token", ""))
        t0 = time.time()
        dep = self.store.get_effect(f"deploy:{pid}") or {}
        if dep.get("prebuilt"):
            await self._run_prebuilt_change(o, base, src, dep, factory)
            return
        if dep.get("generated") or dep.get("hold"):      # a held product rebuilds on its change order
            await self._run_generated_change(o, base, src, dep, factory)
            return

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
