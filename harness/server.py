"""Front door: MCP server implementing Factory contract v1.

Run:  python -m harness.server        (serves POST /mcp, GET /healthz)
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import JSONResponse

from . import __version__, config
import json

from .auth import SimHoursAuthMiddleware, verify_standard
from .channel import Channel
from .orders import OrderRunner, new_product_id
from .router import Router
from .store import Store, order_key

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("vdh.server")

SETTINGS = config.load()
STORE = Store(SETTINGS.db_path)
ROUTER = Router()
RUNNER = OrderRunner(STORE, ROUTER, SETTINGS.repo_url)
# Answer before the scenario's per-delivery deadline (60 s default, 120 s Halden Trail).
CHANNEL = Channel(STORE, ROUTER, soft_deadline_s=50, restore=RUNNER.restore)

# Host-header (DNS-rebinding) protection is off: every request must already carry
# the Bearer secret and a fresh HMAC signature (auth.py), and the public tunnel
# hostname changes between restarts.
mcp = FastMCP("verified-delivery-harness", stateless_http=True, json_response=True,
              transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False))


@mcp.custom_route("/healthz", methods=["GET"])
async def healthz(_: Request) -> JSONResponse:
    return JSONResponse({"ok": True, "version": __version__})


@mcp.tool()
async def describe() -> dict:
    """Factory contract v1: identify this harness."""
    return {
        "contract_version": "1",
        "name": "Verified Delivery Harness",
        "version": __version__,
        "repo_url": config.current().repo_url,
        "harnesses": ["vdh-builder", "vdh-examiner", "vdh-gate"],
        "models": _routed_models(),
    }


def _routed_models() -> list[str]:
    """The models the stage loop is routed to right now (no network call)."""
    try:
        from .builder.routing import STAGES, Router as BuildRouter
        r = BuildRouter()
        models = sorted({r.route(s).model for s in STAGES} - {"none", ""})
        return models or ["none (deterministic apps only)"]
    except Exception:  # noqa: BLE001  describe must always answer
        return ["unknown"]


@mcp.tool()
async def submit_order(order_id: str, run_id: str, kind: str, client_name: str,
                       request_text: str, world: dict, virtual_now: str,
                       product_id: str | None = None,
                       model_gateway: dict | None = None) -> dict:
    """Accept a new_product or change order; work continues in the background."""
    existing = STORE.get_order(order_id, run_id)      # order ids repeat across runs
    if existing:  # same order_id = same order: answer exactly as the first time
        return {"accepted": True, "product_id": existing["product_id"], "message": "order accepted"}
    if kind not in ("new_product", "change"):
        return {"accepted": False, "product_id": product_id or "", "message": f"unknown kind {kind!r}"}
    if kind == "change" and not product_id:
        return {"accepted": False, "product_id": "", "message": "change order needs product_id"}

    order = dict(order_id=order_id, run_id=run_id, kind=kind, client_name=client_name,
                 request_text=request_text, world=world, virtual_now=virtual_now,
                 model_gateway=model_gateway)
    order["product_id"] = product_id if kind == "change" else new_product_id(order)
    if STORE.insert_order_if_new(order):
        RUNNER.start(order_key(run_id, order_id))
    return {"accepted": True, "product_id": order["product_id"], "message": "order accepted"}


@mcp.tool()
async def order_status(order_id: str) -> dict:
    """Current state of an order."""
    o = STORE.get_order(order_id)
    if not o:
        return {"state": "failed", "stage": "unknown", "note": f"unknown order {order_id}"}
    out = {"state": o["state"], "stage": o["stage"] or o["state"], "note": o["note"] or ""}
    rel = o["release"]
    if rel:  # a version string such as "1.0.0", never an object; omit rather than send null
        out["release"] = str(rel.get("version")) if isinstance(rel, dict) else str(rel)
    return out


@mcp.custom_route("/hooks/{product_id}", methods=["POST"])
async def world_webhook(request: Request) -> JSONResponse:
    """Outbound webhooks from the world (approval.decided, refund.settled), signed
    with that run's world.webhook_secret (Standard Webhooks)."""
    pid = request.path_params["product_id"]
    body = await request.body()
    o = STORE.product_order(pid)
    if not o:
        return JSONResponse({"error": "unknown product"}, status_code=404)
    secret = (o["world"] or {}).get("webhook_secret", "")
    h = {k.lower(): v for k, v in request.headers.items()}
    reason = verify_standard(secret, None, h.get("webhook-id"), h.get("webhook-timestamp"),
                             h.get("webhook-signature"), body, 300)
    if reason:
        log.warning("webhook 401 for %s: %s", pid, reason)
        return JSONResponse({"error": reason}, status_code=401)
    wid = h["webhook-id"]
    try:
        env = json.loads(body or b"{}")
    except ValueError:
        return JSONResponse({"error": "bad json"}, status_code=400)
    etype = env.get("type", "")
    data = env.get("data") or {}
    if etype != "approval.decided":
        return JSONResponse({"ok": True, "ignored": etype})
    # Same webhook-id (retries) -> same request_id -> the channel answers it once.
    out = await CHANNEL.deliver({"product_id": pid, "request_id": f"wh:{wid}", "kind": "approval.decided",
                                 "virtual_now": env.get("timestamp"),
                                 "payload": {**data, "event_id": data.get("event_id") or wid}})
    log.info("webhook %s %s -> %s %s", wid, etype, out.get("status"), out.get("summary", "")[:120])
    return JSONResponse({"ok": True, "status": out.get("status")})


@mcp.tool()
async def deliver(product_id: str, request_id: str, kind: str, virtual_now: str,
                  payload: dict[str, Any] | None = None) -> dict:
    """Pass one live request/event to the product's live version. Idempotent on request_id."""
    return await CHANNEL.deliver(dict(product_id=product_id, request_id=request_id, kind=kind,
                                      virtual_now=virtual_now, payload=payload or {}))


def build_app():
    return SimHoursAuthMiddleware(mcp.streamable_http_app(), config.current)


app = build_app()

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=SETTINGS.port)
