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
from .auth import SimHoursAuthMiddleware
from .orders import OrderRunner, new_product_id
from .router import Router
from .store import Store

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("vdh.server")

SETTINGS = config.load()
STORE = Store(SETTINGS.db_path)
ROUTER = Router()
RUNNER = OrderRunner(STORE, ROUTER, SETTINGS.repo_url)

# Deliveries in progress, so a retry that arrives mid-flight awaits the same work.
_INFLIGHT: dict[str, asyncio.Future] = {}
# Answer before the scenario's per-delivery deadline (60 s default, 120 s Halden Trail).
DELIVER_SOFT_DEADLINE_S = 50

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
        "harnesses": ["claude-code"],
        "models": ["claude-sonnet-5-5", "claude-haiku-5-5"],
    }


@mcp.tool()
async def submit_order(order_id: str, run_id: str, kind: str, client_name: str,
                       request_text: str, world: dict, virtual_now: str,
                       product_id: str | None = None,
                       model_gateway: dict | None = None) -> dict:
    """Accept a new_product or change order; work continues in the background."""
    existing = STORE.get_order(order_id)
    if existing:
        return {"accepted": True, "product_id": existing["product_id"],
                "message": f"order {order_id} already received (state={existing['state']})"}
    if kind not in ("new_product", "change"):
        return {"accepted": False, "product_id": product_id, "message": f"unknown kind {kind!r}"}
    if kind == "change" and not product_id:
        return {"accepted": False, "product_id": None, "message": "change order needs product_id"}

    order = dict(order_id=order_id, run_id=run_id, kind=kind, client_name=client_name,
                 request_text=request_text, world=world, virtual_now=virtual_now,
                 model_gateway=model_gateway)
    order["product_id"] = product_id if kind == "change" else new_product_id(order)
    if STORE.insert_order_if_new(order):
        RUNNER.start(order_id)
    return {"accepted": True, "product_id": order["product_id"], "message": "order accepted"}


@mcp.tool()
async def order_status(order_id: str) -> dict:
    """Current state of an order."""
    o = STORE.get_order(order_id)
    if not o:
        return {"state": "failed", "stage": None, "note": f"unknown order {order_id}", "release": None}
    return {"state": o["state"], "stage": o["stage"], "note": o["note"], "release": o["release"]}


@mcp.tool()
async def deliver(product_id: str, request_id: str, kind: str, virtual_now: str,
                  payload: dict[str, Any] | None = None) -> dict:
    """Pass one live request/event to the product's live version. Idempotent on request_id."""
    prior = STORE.get_delivery_result(request_id)
    if prior is not None:
        return prior

    fut = _INFLIGHT.get(request_id)
    if fut is None:
        fut = asyncio.get_running_loop().create_future()
        _INFLIGHT[request_id] = fut
        asyncio.create_task(_process(fut, dict(product_id=product_id, request_id=request_id,
                                                 kind=kind, virtual_now=virtual_now,
                                                 payload=payload or {})))
    try:
        return await asyncio.wait_for(asyncio.shield(fut), DELIVER_SOFT_DEADLINE_S)
    except asyncio.TimeoutError:
        # Work continues; the next retry with the same request_id gets the stored result.
        return {"request_id": request_id, "status": "deferred",
                "served_by_version": ROUTER.live_version(product_id),
                "summary": "still processing; accepted"}


async def _process(fut: asyncio.Future, d: dict) -> None:
    received = time.time()
    try:
        out = await ROUTER.dispatch(d)
    except Exception as e:
        log.exception("deliver %s failed", d["request_id"])
        out = {"status": "deferred", "served_by_version": ROUTER.live_version(d["product_id"]),
               "summary": f"internal error, queued for a person: {type(e).__name__}"}
    result = {"request_id": d["request_id"], "status": out.get("status", "handled"),
              "served_by_version": out.get("served_by_version"),
              "summary": out.get("summary", "")}
    STORE.record_delivery(d, result, received)
    _INFLIGHT.pop(d["request_id"], None)
    if not fut.done():
        fut.set_result(result)


def build_app():
    return SimHoursAuthMiddleware(mcp.streamable_http_app(), config.current)


app = build_app()

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=SETTINGS.port)
