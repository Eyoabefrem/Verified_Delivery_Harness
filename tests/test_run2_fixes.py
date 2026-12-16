"""Regressions from the Halden run-2 debrief (own cases, live world shapes)."""
import asyncio

from harness.channel import Channel
from harness.router import Router
from harness.store import Store
from products.halden_trail.app.app import HaldenApp
from products.halden_trail.app.intake import extract
from products.halden_trail.app.services import Services


def live_world(order: dict, text: str, ticket_customer: str):
    calls = []

    async def call(tool, args):
        calls.append((tool, args))
        if tool == "helpdesk_get_ticket":
            return {"merged_into": "", "text": text, "ticket_id": args["ticket_id"],
                    "ticket": {"id": args["ticket_id"], "customer": ticket_customer,
                               "email": f"{ticket_customer}@example.com", "order_id": order["id"],
                               "text": text}}
        if tool == "payments_get_order":
            return {"order": order}
        if tool == "helpdesk_customer_returns":
            return {"count": 0, "returns": []}
        if tool == "payments_replacement":
            return {"error": "out_of_stock"}
        return {"ok": True}
    return call, calls


def gift_order():
    return {"id": "HO-107", "customer": "cust-107b", "email": "cust-107b@example.com",
            "delivered_on": "2026-12-04", "gift": True, "dispute_open": False,
            "lines": {"L1": {"line_id": "L1", "name": "Fleece", "paid": 9000, "list_price": 9000,
                             "parts": [], "final_sale": False, "refunded": 0, "credited": 0,
                             "remaining": 9000, "sku": "fleece"}}}


async def run_ticket(order, text, who, tmp_path):
    call, calls = live_world(order, text, who)
    store = Store(str(tmp_path / "t.db"))
    app = HaldenApp("1.0.0", 1, Services(call, cents=True, base_delay=0), store, "p1", cents=True)
    out = await app.handle({"kind": "ticket.created", "request_id": "TK-1",
                            "virtual_now": "2026-12-14T15:40:00Z",
                            "payload": {"ticket_id": "TK-1", "order_id": order["id"]}})
    return out, calls


async def test_gift_credit_goes_to_the_recipient(tmp_path):
    out, calls = await run_ticket(gift_order(), "This fleece was a gift, can I get cash back?",
                                  "cust-107", tmp_path)
    credit = [a for t, a in calls if t == "payments_credit"]
    assert len(credit) == 1 and credit[0]["amount"] == 8200
    assert (credit[0].get("customer") or credit[0].get("customer_email")) == "cust-107"          # recipient, not buyer cust-107b
    assert not [a for t, a in calls if t == "payments_refund"]


def test_hole_is_a_defect():
    lines = [{"line_id": "L1", "name": "Clearance wool socks", "kit_parts": []}]
    i = extract("The clearance wool socks from HO-130 got a hole on the first short walk.", lines)
    assert i.items and all(x.reason == "defective" for x in i.items)
    assert extract("I want to return the whole thing, unused.", lines).items[0].reason == "changed_mind"


class SlowRouter(Router):
    async def dispatch(self, d):
        await asyncio.sleep(3.0)
        return {"status": "handled", "served_by_version": "1.0.0", "summary": "done"}

    def live_version(self, pid):
        return "1.0.0"


async def test_channel_answers_deferred_before_the_callers_deadline(tmp_path):
    ch = Channel(Store(str(tmp_path / "c.db")), SlowRouter(), soft_deadline_s=40)
    d = {"product_id": "p", "request_id": "r1", "kind": "ticket.created", "payload": {}}
    t0 = asyncio.get_running_loop().time()
    out = await ch.deliver(d, answer_within_s=0.1)
    assert out["status"] == "deferred"
    assert asyncio.get_running_loop().time() - t0 < 5
    await asyncio.sleep(1.5)                               # the work still finishes ...
    assert (await ch.deliver(d))["summary"] == "done"      # ... and a retry gets it


async def test_long_outage_is_retried_not_dropped():
    """Run 3, TK-122: a 503 longer than a few quick retries."""
    from harness.world import WorldToolError
    n = {"fails": 9}

    async def call(tool, args):
        if n["fails"]:
            n["fails"] -= 1
            raise WorldToolError(tool, "service_unavailable", {"status": 503})
        return {"ok": True}
    s = Services(call, base_delay=0)
    assert await s.call("helpdesk_get_ticket", ticket_id="TK-122") == {"ok": True}
