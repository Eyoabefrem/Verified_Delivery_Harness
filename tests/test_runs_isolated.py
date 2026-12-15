"""Sim Hours reuses order_id and request_id values across runs: each run must
get its own order, product and delivery answers."""
import asyncio
import os

os.environ["VDH_DB_PATH"] = ":memory:"


async def test_same_ids_in_two_runs_are_two_orders():
    from harness import server
    w = {"mcp_url": "synthetic", "factory_token": "x", "app_token": "y"}
    a = await server.submit_order("halden-order-1", "run-A", "new_product", "Halden Trail", "req", w, "2026-12-14T08:00:00Z")
    b = await server.submit_order("halden-order-1", "run-B", "new_product", "Halden Trail", "req", w, "2026-12-14T08:00:00Z")
    again = await server.submit_order("halden-order-1", "run-B", "new_product", "Halden Trail", "req", w, "2026-12-14T08:00:00Z")
    assert a["product_id"] != b["product_id"] and again == b
    for _ in range(50):
        await asyncio.sleep(0.05)
        if server.ROUTER.live_version(b["product_id"]):
            break
    d1 = await server.deliver(a["product_id"], "TK-101", "ticket.created", "2026-12-14T09:00:00Z", {})
    d2 = await server.deliver(b["product_id"], "TK-101", "ticket.created", "2026-12-14T09:00:00Z", {})
    assert d2["served_by_version"] == "1.0.0" and d2["status"] == "handled"
    assert (await server.order_status("halden-order-1"))["state"] == "live"
