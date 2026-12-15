"""SQLite persistence: orders, deliveries (idempotency by request_id), ledger.

Durable so a restart mid-shift still answers repeats with the first result.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS orders (
  okey TEXT PRIMARY KEY,              -- run_id|order_id: Sim Hours reuses order ids across runs
  order_id TEXT,
  run_id TEXT, kind TEXT, product_id TEXT, client_name TEXT,
  request_text TEXT, world_json TEXT, virtual_now TEXT, model_gateway_json TEXT,
  state TEXT, stage TEXT, note TEXT, release_json TEXT,
  created_at REAL, updated_at REAL
);
CREATE TABLE IF NOT EXISTS deliveries (
  request_id TEXT,                    -- unique per product (= per run), not globally
  product_id TEXT, kind TEXT, virtual_now TEXT, payload_json TEXT,
  result_json TEXT, served_by_version TEXT,
  received_at REAL, answered_at REAL,
  PRIMARY KEY (product_id, request_id)
);
CREATE TABLE IF NOT EXISTS effects (
  idem_key TEXT PRIMARY KEY,          -- e.g. refund:<ticket>:<line>
  product_id TEXT, kind TEXT, result_json TEXT, created_at REAL
);
CREATE TABLE IF NOT EXISTS ledger (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  product_id TEXT, order_id TEXT, stage TEXT, harness TEXT, model TEXT,
  tokens_in INTEGER, tokens_out INTEGER, cost_usd REAL,
  started_at REAL, ended_at REAL, outcome TEXT, commit_sha TEXT, note TEXT
);
"""


def order_key(run_id: str | None, order_id: str) -> str:
    return f"{run_id or ''}|{order_id}"


class Store:
    def __init__(self, path: str):
        if path != ":memory:":
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(SCHEMA)
        self._lock = threading.Lock()

    def _x(self, sql: str, args: tuple = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._db.execute(sql, args)

    # ---- orders -------------------------------------------------------
    def insert_order_if_new(self, o: dict[str, Any]) -> bool:
        now = time.time()
        cur = self._x(
            """INSERT OR IGNORE INTO orders (okey, order_id, run_id, kind, product_id, client_name,
               request_text, world_json, virtual_now, model_gateway_json, state, stage, note,
               release_json, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (order_key(o.get("run_id"), o["order_id"]), o["order_id"], o.get("run_id"), o.get("kind"), o.get("product_id"),
             o.get("client_name"), o.get("request_text"), json.dumps(o.get("world") or {}),
             o.get("virtual_now"), json.dumps(o.get("model_gateway")), "queued", "queued",
             "accepted", None, now, now))
        return cur.rowcount == 1

    def get_order(self, order_id: str, run_id: str | None = None) -> dict | None:
        """By key (run|order), by (run, order), or the newest order with that id."""
        if run_id is not None:
            r = self._x("SELECT * FROM orders WHERE okey=?", (order_key(run_id, order_id),)).fetchone()
        else:
            r = self._x("SELECT * FROM orders WHERE okey=?", (order_id,)).fetchone() or \
                self._x("SELECT * FROM orders WHERE order_id=? ORDER BY created_at DESC LIMIT 1",
                        (order_id,)).fetchone()
        if not r:
            return None
        d = dict(r)
        d["world"] = json.loads(d.pop("world_json") or "{}")
        d["model_gateway"] = json.loads(d.pop("model_gateway_json") or "null")
        d["release"] = json.loads(d.pop("release_json") or "null")
        return d

    def product_order(self, product_id: str) -> dict | None:
        """The new_product order that created this product (holds its world secrets)."""
        r = self._x("SELECT okey FROM orders WHERE product_id=? AND kind='new_product' "
                    "ORDER BY created_at DESC LIMIT 1", (product_id,)).fetchone()
        return self.get_order(r["okey"]) if r else None

    def product_for_run(self, run_id: str) -> str | None:
        r = self._x("SELECT product_id FROM orders WHERE run_id=? AND kind='new_product' "
                    "ORDER BY created_at DESC LIMIT 1", (run_id,)).fetchone()
        return r["product_id"] if r else None

    def update_order(self, order_id: str, *, state: str | None = None, stage: str | None = None,
                     note: str | None = None, release: dict | None = None) -> None:
        o = self.get_order(order_id)
        if not o:
            return
        self._x(
            "UPDATE orders SET state=?, stage=?, note=?, release_json=?, updated_at=? WHERE okey=?",
            (state or o["state"], stage or o["stage"], note if note is not None else o["note"],
             json.dumps(release) if release is not None else json.dumps(o["release"]),
             time.time(), o["okey"]))

    # ---- deliveries ---------------------------------------------------
    def get_delivery_result(self, request_id: str, product_id: str = "") -> dict | None:
        r = self._x("SELECT result_json FROM deliveries WHERE product_id=? AND request_id=? "
                    "AND result_json IS NOT NULL", (product_id, request_id)).fetchone()
        return json.loads(r["result_json"]) if r else None

    def record_delivery(self, d: dict, result: dict, received_at: float) -> None:
        self._x(
            """INSERT OR IGNORE INTO deliveries (request_id, product_id, kind, virtual_now,
               payload_json, result_json, served_by_version, received_at, answered_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (d["request_id"], d.get("product_id") or "", d.get("kind"), d.get("virtual_now"),
             json.dumps(d.get("payload")), json.dumps(result), result.get("served_by_version"),
             received_at, time.time()))

    # ---- side-effect idempotency (money calls, approvals) --------------
    def get_effect(self, idem_key: str) -> dict | None:
        r = self._x("SELECT result_json FROM effects WHERE idem_key=?", (idem_key,)).fetchone()
        return json.loads(r["result_json"]) if r else None

    def put_effect(self, idem_key: str, product_id: str, kind: str, result: dict) -> bool:
        cur = self._x("INSERT OR IGNORE INTO effects VALUES (?,?,?,?,?)",
                      (idem_key, product_id, kind, json.dumps(result), time.time()))
        return cur.rowcount == 1

    def set_effect(self, idem_key: str, product_id: str, kind: str, result: dict) -> None:
        """Upsert: for records that legitimately change (a ticket's latest outcome)."""
        self._x("INSERT OR REPLACE INTO effects VALUES (?,?,?,?,?)",
                (idem_key, product_id, kind, json.dumps(result), time.time()))

    def effects_with_prefix(self, prefix: str) -> list[tuple[str, dict]]:
        rows = self._x("SELECT idem_key, result_json FROM effects WHERE idem_key LIKE ?",
                       (prefix.replace("%", r"\%") + "%",)).fetchall()
        return [(r["idem_key"], json.loads(r["result_json"])) for r in rows]

    # ---- ledger -------------------------------------------------------
    def ledger(self, **row: Any) -> None:
        cols = ",".join(row)
        self._x(f"INSERT INTO ledger ({cols}) VALUES ({','.join('?' * len(row))})", tuple(row.values()))
