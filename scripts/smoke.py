"""Signed smoke test against a running front door, the way Sim Hours calls it.

  python scripts/smoke.py http://localhost:8000/mcp            # uses VDH_SECRET
Calls initialize, tools/list, describe, and a duplicate deliver.
"""
import json
import os
import sys
import time

import httpx

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from harness.auth import sign  # noqa: E402
from harness.config import _load_dotenv  # noqa: E402

_load_dotenv()
URL = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000/mcp"
SECRET = os.environ.get("VDH_SECRET", "change-me")
HDR = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


def rpc(i, method, params=None):
    body = json.dumps({"jsonrpc": "2.0", "id": i, "method": method, "params": params or {}}).encode()
    h = {**HDR, "Authorization": f"Bearer {SECRET}",
         "X-SimHours-Signature": sign(SECRET, int(time.time()), body)}
    r = httpx.post(URL, content=body, headers=h, timeout=30)
    print(f"{method:<12} {r.status_code} {r.text[:300]}")
    return r


rpc(1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                      "clientInfo": {"name": "smoke", "version": "0"}})
rpc(2, "tools/list")
rpc(3, "tools/call", {"name": "describe", "arguments": {}})
d = {"product_id": "nope", "request_id": "smoke-1", "kind": "ticket.created",
     "virtual_now": "2026-12-14T09:00:00Z", "payload": {}}
rpc(4, "tools/call", {"name": "deliver", "arguments": d})
rpc(5, "tools/call", {"name": "deliver", "arguments": d})
# Unsigned call must be refused:
print("unsigned    ", httpx.post(URL, content=b"{}", headers=HDR).status_code, "(expect 401)")
