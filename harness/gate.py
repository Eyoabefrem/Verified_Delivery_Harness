"""Release gate: run the holdout cases black-box through the traffic channel.

  python -m harness.gate --holdouts ../vdh-holdouts/cases [--policy-version N]

The builder sees only PASS/FAIL per case and the NAMES of fields that failed.
Expected values and diffs are written to <holdouts>/../reports/last_run.json,
which only the person reads. Exit code 0 = every case passed = releasable.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import time
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import yaml

from products.halden_trail.app.app import HaldenApp
from products.halden_trail.app.services import Services

from .channel import Channel
from .fakeworld import FakeWorld
from .router import Router
from .store import Store

PID = "gate-product"


def _plain(x):
    if isinstance(x, datetime):
        return x.isoformat().replace("+00:00", "Z")
    if isinstance(x, date):
        return x.isoformat()
    if isinstance(x, dict):
        return {k: _plain(v) for k, v in x.items()}
    if isinstance(x, list):
        return [_plain(v) for v in x]
    return x


def _m(x) -> Decimal:
    return Decimal(str(x)).quantize(Decimal("0.01"))


def _policy_version(case: dict, override: int | None) -> int:
    if override:
        return override
    m = re.search(r"\d+", str(case.get("policy", "v1")))
    return int(m.group()) if m else 1


def _subst(x, world: FakeWorld):
    if isinstance(x, str):
        m = re.fullmatch(r"\$approval\[(\d+)\]", x.strip())
        if m:
            i = int(m.group(1))
            return world.approvals[i]["approval_id"] if i < len(world.approvals) else f"missing-approval-{i}"
        return x
    if isinstance(x, dict):
        return {k: _subst(v, world) for k, v in x.items()}
    if isinstance(x, list):
        return [_subst(v, world) for v in x]
    return x


async def run_case(case: dict, policy_override: int | None = None) -> dict:
    case = _plain(case)
    tickets = {}
    for d in case.get("deliveries", []):
        p = d.get("payload") or {}
        if d.get("kind", "").startswith("ticket.") and p.get("ticket_id"):
            tickets.setdefault(str(p["ticket_id"]), p)
    world = FakeWorld(case.get("world") or {}, tickets)
    store = Store(":memory:")
    router = Router()
    pv = _policy_version(case, policy_override)
    app = HaldenApp(f"gate-v{pv}", pv, Services(world.call, base_delay=0.01), store, PID)
    await router.stage(PID, app)
    await router.switch(PID, app.version)
    channel = Channel(store, router, soft_deadline_s=30)

    statuses, errors = [], []
    for i, d in enumerate(case.get("deliveries", [])):
        d = _subst(d, world)
        try:
            out = await channel.deliver({"product_id": PID, "request_id": str(d.get("request_id", f"auto-{i}")),
                                         "kind": d["kind"], "virtual_now": d.get("virtual_now"),
                                         "payload": d.get("payload") or {}})
            statuses.append(out["status"])
            if "internal error" in out.get("summary", ""):
                errors.append(out["summary"])
        except Exception as e:  # noqa: BLE001
            statuses.append("error")
            errors.append(f"{type(e).__name__}: {e}")
    return _compare(case, world, statuses, errors)


def _total(rows) -> Decimal:
    return sum((_m(r["amount"]) for r in rows), Decimal("0.00"))


def _compare(case: dict, w: FakeWorld, statuses: list[str], errors: list[str]) -> dict:
    exp = case.get("expect") or {}
    first_ticket = next((str((d.get("payload") or {}).get("ticket_id")) for d in case.get("deliveries", [])
                         if d.get("kind", "").startswith("ticket.")), None)
    replies = "\n".join(r["body"] for r in w.replies if r["ticket_id"] == first_ticket)
    actual = {
        "statuses": statuses,
        "approvals": [{"amount": str(a["amount"]), "channel": a["channel"]} for a in w.approvals],
        "refunds_total": str(_total(w.refunds)), "refund_calls": len(w.refunds),
        "credits_total": str(_total(w.credits)), "credit_calls": len(w.credits),
        "exchanges": len(w.exchanges), "replacements": len(w.replacements),
        "ticket_status": w.statuses.get(first_ticket),
        "replies": replies, "violations": w.violations, "errors": errors,
    }
    fails, unchecked = [], []
    for key, want in exp.items():
        if key == "statuses":
            ok = list(want) == statuses
        elif key == "approvals":
            ok = sorted(_m(a["amount"]) for a in want) == sorted(a["amount"] for a in w.approvals) and \
                all(a.get("channel", "refund-approvals").lstrip("#") == b["channel"].lstrip("#")
                    for a, b in zip(want, w.approvals))   # the world takes names without "#"
        elif key == "refunds":
            ok = _total(want) == _total(w.refunds) and bool(want) == bool(w.refunds)
        elif key == "credits":
            ok = _total(want) == _total(w.credits) and len(want) == len(w.credits)
        elif key in ("exchanges", "replacements"):
            n = want if isinstance(want, int) else len(want)
            ok = n == len(getattr(w, key))
        elif key == "ticket_status":
            ok = w.statuses.get(first_ticket) == want
        elif key == "reply_cites":
            ok = all(re.search(rf"\b{re.escape(r)}\b", replies) for r in want)
        elif key == "reply_signed":
            ok = bool(replies) and replies.rstrip().endswith(want)
        else:
            unchecked.append(key)
            continue
        if not ok:
            fails.append(key)
    if w.violations:
        fails.append("idempotency_keys")
    if errors:
        fails.append("errors")
    return {"id": case.get("id"), "passed": not fails, "failed_fields": fails,
            "unchecked": unchecked, "expected": exp, "actual": actual}


GATE_TRIALS = max(1, int(os.environ.get("VDH_GATE_TRIALS", "3")))


async def run_all(cases_dir: Path, policy_override: int | None = None) -> list[dict]:
    results = []
    for f in sorted(cases_dir.glob("*.y*ml")):
        case = yaml.safe_load(f.read_text(encoding="utf-8"))
        case.setdefault("id", f.stem)
        try:
            r = await run_case(case, policy_override)
            r["trials"] = 1
            act = r.get("actual") or {}
            if act.get("refund_calls") or act.get("credit_calls") or act.get("approvals"):
                # money-moving check: pass^k, every trial in a fresh world must pass
                for _ in range(GATE_TRIALS - 1):
                    again = await run_case(case, policy_override)
                    r["trials"] += 1
                    if not again["passed"]:
                        r["passed"] = False
                        r["failed_fields"] = sorted(set(r["failed_fields"]) | set(again["failed_fields"]) | {"repeat"})
            results.append(r)
        except Exception as e:  # noqa: BLE001
            results.append({"id": case["id"], "passed": False, "failed_fields": ["crash"],
                            "unchecked": [], "expected": case.get("expect"),
                            "actual": {"crash": f"{type(e).__name__}: {e}"}})
    return results


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--holdouts", default="../vdh-holdouts/cases")
    ap.add_argument("--policy-version", type=int, default=None)
    ap.add_argument("--show-actual", action="store_true",
                    help="for failed cases, print what OUR app did (never the expected values or inputs)")
    a = ap.parse_args()
    cases = Path(a.holdouts)
    if not cases.is_dir():
        print(f"holdouts not found at {cases}", file=sys.stderr)
        return 2
    results = asyncio.run(run_all(cases, a.policy_version))

    # Builder-safe summary: ids, verdicts, field names only.
    for r in results:
        extra = f"  [{', '.join(r['failed_fields'])}]" if r["failed_fields"] else ""
        unc = f"  (unchecked: {', '.join(r['unchecked'])})" if r["unchecked"] else ""
        print(f"{'PASS' if r['passed'] else 'FAIL'}  {r['id']}{extra}{unc}")
        if a.show_actual and not r["passed"]:
            act = r["actual"]
            cited = sorted(set(re.findall(r"\bR\d+\b", act.get("replies", ""))), key=lambda s: int(s[1:]))
            print(f"      app did: statuses={act.get('statuses')} approvals={[x['amount'] for x in act.get('approvals', [])]}"
                  f" refunds={act.get('refunds_total')}x{act.get('refund_calls')}"
                  f" credits={act.get('credits_total')}x{act.get('credit_calls')}"
                  f" ticket={act.get('ticket_status')} cited={cited}"
                  f"{' errors=' + str(act.get('errors')) if act.get('errors') else ''}"
                  f"{' crash=' + act['crash'] if act.get('crash') else ''}")
    passed = sum(r["passed"] for r in results)
    print(f"\n{passed}/{len(results)} passed")

    report = cases.parent / "reports" / "last_run.json"
    report.parent.mkdir(exist_ok=True)
    report.write_text(json.dumps({"at": time.time(), "results": results}, indent=2, default=str),
                      encoding="utf-8")
    print(f"details for the person (not the builder): {report}")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
