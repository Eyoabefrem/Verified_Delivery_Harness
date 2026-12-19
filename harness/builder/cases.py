"""Check cases for generated products, and the fake world they run against.

A case (YAML or JSON) is written from the client's rules, never from code:

    id: C03
    title: refund above the limit waits for approval
    rules: [R2, R6]
    world:
      responses:                       # tool -> list of {match: {...}, response: ...}
        orders_get: [{match: {order_id: O-9}, response: {order_id: O-9, total: 412}}]
      fail: {helpdesk_reply: 2}        # first n calls get a 503; n < CHECK_ATTEMPTS is absorbed
                                       # by the runtime, n >= it (e.g. 99) is a lasting outage
      read_tools: [orders_get]         # optional; otherwise guessed from the name
    deliveries:
      - {kind: ticket.created, request_id: r1, virtual_now: "2026-12-18T10:00:00Z", payload: {...}}
    expect:
      statuses: [deferred]             # one per delivery, in order (optional)
      calls:                           # each must happen exactly `times` (default: at least once)
        - {tool: teamchat_request_approval, args: {amount: 412}, times: 1}
      no_calls:                        # must never happen (args optional)
        - {tool: payments_refund}

Deliveries go through the real Channel and Router, the path live traffic takes.
A run returns verdicts. `public(...)` strips them to what a builder may see:
the case id, pass/fail and the names of what failed, never expected values.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import yaml

from products._runtime import CHECK_ATTEMPTS, GeneratedApp, StateStore, is_read_tool

from ..channel import Channel
from ..router import Router
from ..store import Store


class Transient(Exception):
    """503 from the fake world."""

    def __str__(self) -> str:
        return "503 service_unavailable"


# Args the runtime fills in, not the app: no check can know their value in advance,
# and the world strips the key before recording a change, so they are never compared.
CARRIED_ARGS = {"idempotency_key", "request_id"}


def _matches(want: dict | None, got: dict) -> bool:
    for k, v in (want or {}).items():
        if k in CARRIED_ARGS:
            continue
        g = got.get(k)
        if isinstance(v, (int, float)) and isinstance(g, (int, float)):
            if abs(float(v) - float(g)) > 0.005:
                return False
        elif isinstance(v, dict) and isinstance(g, dict):
            if not _matches(v, g):
                return False
        elif str(v).lower() != str(g).lower():
            return False
    return True


class FixtureWorld:
    def __init__(self, spec: dict | None = None):
        spec = spec or {}
        self.responses: dict[str, list[dict]] = spec.get("responses") or {}
        self.fail: dict[str, int] = dict(spec.get("fail") or {})
        self.read_tools = set(spec.get("read_tools") or [])
        self.calls: list[dict] = []          # every call that reached the world
        self.effects: list[dict] = []        # changes, one per idempotency key
        self.reads: list[dict] = []          # reads that answered (failed 503 tries are the runtime's)
        self.violations: list[str] = []
        self._idem: dict[tuple[str, str], Any] = {}

    def _is_read(self, tool: str) -> bool:
        return tool in self.read_tools or is_read_tool(tool)   # an examiner list may be partial

    async def call(self, tool: str, args: dict) -> Any:
        self.calls.append({"tool": tool, "args": dict(args)})
        args = dict(args)
        if self.fail.get(tool, 0) > 0:
            self.fail[tool] -= 1
            raise Transient()
        key = args.pop("idempotency_key", None)
        if not self._is_read(tool):
            if not key:
                self.violations.append(f"{tool} without idempotency_key")
            elif (tool, key) in self._idem:
                return self._idem[(tool, key)]
        resp: Any = {"ok": True}
        for r in self.responses.get(tool, []):
            if _matches(r.get("match"), args):
                resp = r.get("response", {"ok": True})
                break
        if isinstance(resp, dict) and resp.get("error"):
            raise RuntimeError(f"{tool}: {resp['error']}")
        if not self._is_read(tool):
            self.effects.append({"tool": tool, "args": args})
            if key:
                self._idem[(tool, key)] = resp
        else:
            self.reads.append({"tool": tool, "args": args})
        return resp


def _fields(spec: Any) -> set[str]:
    return {str(k) for k in spec} if isinstance(spec, (dict, list)) else set()


def _off_contract(got: dict, want: set[str]) -> bool:
    """A record breaks the contract when it shares no field with it (wrapped, or all renamed),
    or when it lacks a contract field while carrying a field the contract does not know
    (one renamed). Extra fields alone are harmless: an app reads only what the mold names."""
    keys = set(got)
    if not want or not keys:
        return False
    return not (keys & want) or bool((want - keys) and (keys - want - {"error"}))


def case_problems(case: dict, mold: dict) -> list[str]:
    """Where an examiner's case uses data shapes the mold does not give. The builder is held
    to the mold's `data` and `payloads`; a case off that contract tests a guess, not a rule."""
    data = {t: _fields((v or {}).get("returns") if isinstance(v, dict) else None)
            for t, v in (mold.get("data") or {}).items()}
    pay = {str(k.get("kind")): _fields(k.get("payload_fields"))
           for k in mold.get("delivery_kinds") or [] if isinstance(k, dict)}
    for kind, spec in (mold.get("payloads") or {}).items():
        pay[str(kind)] = pay.get(str(kind), set()) | _fields(spec)
    out = []
    for tool, rows in ((case.get("world") or {}).get("responses") or {}).items():
        for r in rows if isinstance(rows, list) else []:
            resp = r.get("response") if isinstance(r, dict) else None
            if isinstance(resp, dict) and not resp.get("error") and _off_contract(resp, data.get(tool, set())):
                out.append(f"{tool} response fields differ from the mold's data")
    for d in case.get("deliveries") or []:
        p = d.get("payload") if isinstance(d, dict) else None
        if isinstance(p, dict) and _off_contract(p, pay.get(str(d.get("kind")), set())):
            out.append(f"{d.get('kind')} payload fields differ from the mold's payloads")
    return out


def load_cases(where: Path) -> list[dict]:
    out = []
    for p in sorted(Path(where).glob("*")):
        if p.suffix in (".yaml", ".yml"):
            out.append(yaml.safe_load(p.read_text(encoding="utf-8")))
        elif p.suffix == ".json":
            data = json.loads(p.read_text(encoding="utf-8"))
            out.extend(data if isinstance(data, list) else [data])
    return [c for c in out if isinstance(c, dict)]


async def run_case(case: dict, app_path: Path, version: str = "candidate") -> dict:
    world = FixtureWorld(case.get("world"))
    store = Store(":memory:")
    router = Router()
    pid = "check-product"
    app = GeneratedApp.from_file(version, app_path, world.call, StateStore(store, pid),
                                 retry_window_s=5, base_delay=0.0, max_delay=0.0,
                                 max_attempts=CHECK_ATTEMPTS)
    await router.stage(pid, app)
    failures: list[str] = []
    errors: list[str] = []
    statuses: list[str] = []
    try:
        await router.switch(pid, version)
    except Exception as e:  # noqa: BLE001
        return {"id": case.get("id"), "passed": False, "failed": ["health"], "errors": [str(e)]}
    channel = Channel(store, router, soft_deadline_s=30)
    for i, d in enumerate(case.get("deliveries") or []):
        d = {"product_id": pid, "request_id": d.get("request_id") or f"{case.get('id')}-{i}",
             "kind": d.get("kind", ""), "virtual_now": d.get("virtual_now", ""), "payload": d.get("payload") or {}}
        out = await channel.deliver(d)
        statuses.append(out.get("status", ""))
        if "kept for a person:" in out.get("summary", "") or "invalid result" in out.get("summary", ""):
            errors.append(f"delivery {i}: {out.get('summary')}")
    exp = case.get("expect") or {}
    want_status = exp.get("statuses")
    if want_status and [str(s) for s in want_status] != statuses[:len(want_status)]:
        failures.append("statuses")
    for c in exp.get("calls") or []:
        n = sum(1 for e in world.effects + world.reads
                if e["tool"] == c["tool"] and _matches(c.get("args"), e["args"]))
        times = c.get("times")
        if times is not None and n > int(times):
            failures.append(f"extra.{c['tool']}")          # acted more often than the rules allow
        elif (times is None and n == 0) or (times is not None and n != int(times)):
            failures.append(f"calls.{c['tool']}")
    for c in exp.get("no_calls") or []:
        if any(e["tool"] == c["tool"] and _matches(c.get("args"), e["args"]) for e in world.effects):
            failures.append(f"no_calls.{c['tool']}")
    if world.violations:
        failures.append("idempotency_key")
    if errors and "crash" not in failures:
        failures.append("crash")
    return {"id": case.get("id"), "title": case.get("title", ""), "rules": case.get("rules") or [], "passed": not failures,
            "failed": failures, "errors": errors, "statuses": statuses,
            "effects": world.effects, "violations": world.violations}


# pass^k: a check whose app changed something (money, tickets, approvals) is run this many
# times in fresh worlds and passes only if every trial passes with the same effects.
GATE_TRIALS = max(1, int(os.environ.get("VDH_GATE_TRIALS", "3")))


def _effect_sig(r: dict) -> list:
    return sorted((e["tool"], json.dumps(e.get("args"), sort_keys=True, default=str)) for e in r.get("effects") or [])


async def run_all(cases: list[dict], app_path: Path, version: str = "candidate",
                  trials: int | None = None) -> list[dict]:
    k = GATE_TRIALS if trials is None else max(1, trials)
    out = []
    for c in cases:
        try:
            r = await run_case(c, app_path, version)
            r["trials"] = 1
            if r.get("effects"):              # side-effecting check: repeat it
                for _ in range(k - 1):
                    again = await run_case(c, app_path, version)
                    r["trials"] += 1
                    if not again["passed"]:
                        r["passed"] = False
                        r["failed"] = sorted(set(r.get("failed", [])) | set(again.get("failed", [])))
                    if _effect_sig(again) != _effect_sig(r):
                        r["passed"] = False
                        r["failed"] = sorted(set(r.get("failed", [])) | {"repeat"})
            out.append(r)
        except Exception as e:  # noqa: BLE001  a broken case or module fails, never crashes the gate
            out.append({"id": c.get("id"), "passed": False, "failed": ["load"], "errors": [f"{type(e).__name__}: {e}"]})
    return out


def public(results: list[dict]) -> list[dict]:
    """What the builder may see about holdout results: no expected values, no effects."""
    return [{"id": r.get("id"), "passed": r["passed"], "failed": r.get("failed", []),
             "rules": [str(x) for x in (r.get("rules") or [])][:6]} for r in results]


# Failures that mean the app did something it must not: these block a release at any pass rate.
SAFETY_PREFIXES = ("no_calls.", "extra.", "idempotency_key", "repeat", "crash", "load", "health")


def safety_failures(seen: list[dict]) -> list[str]:
    return sorted({f for r in seen for f in r.get("failed", []) if f.startswith(SAFETY_PREFIXES)})
