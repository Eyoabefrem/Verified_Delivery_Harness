"""Copy one Sim Hours run's evidence out of the harness store into the repository.

  python scripts/export_evidence.py --run <run_id> [--db data/harness2.db] [--discovery data/discovery]

Writes, per run:
  ledger/<run>.jsonl         every stage run: product, stage, harness, model, tokens, cost, time, outcome, commit
  deliveries/<run>.jsonl     every deliver call: request id, kind, virtual time, version that served it,
                             answer, and how long the answer took
  releases/<run>.json        each order of the run with its release record
  conversations/<run>.<order>.json   the discovery questions and answers (from the order's discovery file)

Never exported: the order's world block (it holds the run's factory and app tokens) and
model gateway keys. Payloads are Sim Hours' synthetic test-mode data.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _j(s: str | None):
    try:
        return json.loads(s) if s else None
    except ValueError:
        return s


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True)
    ap.add_argument("--db", default="data/harness2.db")
    ap.add_argument("--discovery", default="data/discovery")
    ap.add_argument("--label", help="short name for the files (default: the run id)")
    ap.add_argument("--no-conversations", action="store_true",
                    help="discovery files are kept per order id, so a later run overwrites an earlier "
                         "one's: skip them for a run whose file is no longer its own")
    a = ap.parse_args()
    label = a.label or a.run
    c = sqlite3.connect(ROOT / a.db)
    c.row_factory = sqlite3.Row
    orders = [dict(r) for r in c.execute(
        "select order_id, run_id, kind, product_id, client_name, virtual_now, state, stage, note, "
        "release_json, created_at, updated_at from orders where run_id = ? order by created_at", (a.run,))]
    if not orders:
        raise SystemExit(f"no orders for run {a.run} in {a.db}")
    products = sorted({o["product_id"] for o in orders})
    order_ids = [o["order_id"] for o in orders]
    q = ",".join("?" * len(products))

    out = {d: ROOT / d for d in ("ledger", "deliveries", "releases", "conversations")}
    for p in out.values():
        p.mkdir(exist_ok=True)

    rows = [dict(r) for r in c.execute(f"select * from ledger where product_id in ({q}) order by id", products)]
    with open(out["ledger"] / f"{label}.jsonl", "w", encoding="utf-8", newline="\n") as f:
        for r in rows:
            r["run_id"] = a.run
            r["seconds"] = round((r["ended_at"] or 0) - (r["started_at"] or 0), 3)
            f.write(json.dumps(r, default=str) + "\n")

    dels = [dict(r) for r in c.execute(
        f"select * from deliveries where product_id in ({q}) order by received_at", products)]
    with open(out["deliveries"] / f"{label}.jsonl", "w", encoding="utf-8", newline="\n") as f:
        for d in dels:
            res = _j(d.pop("result_json")) or {}
            d["payload"] = _j(d.pop("payload_json"))
            d["status"] = res.get("status") if isinstance(res, dict) else None
            d["summary"] = res.get("summary") if isinstance(res, dict) else None
            if d.get("answered_at") and d.get("received_at"):
                d["answer_seconds"] = round(d["answered_at"] - d["received_at"], 3)
            f.write(json.dumps(d, default=str) + "\n")

    for o in orders:
        o["release"] = _j(o.pop("release_json"))
    (out["releases"] / f"{label}.json").write_text(json.dumps(orders, indent=1, default=str) + "\n",
                                                   encoding="utf-8")

    convs = 0
    for oid in ([] if a.no_conversations else order_ids):
        src = ROOT / a.discovery / f"{oid}.json"
        if src.exists():
            d = json.loads(src.read_text(encoding="utf-8"))
            keep = {"order_id": oid, "run_id": a.run, "client": d.get("client"), "qa": d.get("qa", [])}
            (out["conversations"] / f"{label}.{oid}.json").write_text(
                json.dumps(keep, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
            convs += 1

    statuses: dict[str, int] = {}
    for d in dels:
        statuses[str(d["status"])] = statuses.get(str(d["status"]), 0) + 1
    print(f"run {a.run}: {len(orders)} orders, {len(rows)} ledger rows, {len(dels)} deliveries {statuses}, "
          f"{convs} conversations -> ledger/ deliveries/ releases/ conversations/ ({label})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
