"""In-memory stand-in for the Sim Hours scenario services (help desk,
payments, team chat), used by the gate. Honours idempotency keys the way the
brief describes, refuses refunds above a line's remaining paid amount, can
fail help-desk calls with 503, and records everything for the gate to compare.
"""
from __future__ import annotations

from decimal import Decimal
from typing import Any

from products.halden_trail.app.services import MUTATING, ServiceUnavailable


class Refused(Exception):
    pass


def _m(x) -> Decimal:
    return Decimal(str(x)).quantize(Decimal("0.01"))


class FakeWorld:
    def __init__(self, world: dict, tickets: dict[str, dict] | None = None):
        self.orders = {str(o["order_id"]): o for o in world.get("orders", [])}
        self.returns_90d = {k.lower(): int(v) for k, v in (world.get("customer_returns_90d") or {}).items()}
        self.out_of_stock = {str(x) for x in world.get("out_of_stock", [])}
        self.fail_503 = int(world.get("helpdesk_503", 0))
        self.tickets = tickets or {}
        self._idem: dict[str, Any] = {}
        self.refunds: list[dict] = []
        self.credits: list[dict] = []
        self.approvals: list[dict] = []
        self.exchanges: list[dict] = []
        self.replacements: list[dict] = []
        self.labels: list[dict] = []
        self.replies: list[dict] = []
        self.notes: list[dict] = []
        self.statuses: dict[str, str] = {}
        self.posts: list[dict] = []
        self.violations: list[str] = []
        self.calls: list[str] = []

    async def call(self, tool: str, args: dict) -> Any:
        self.calls.append(tool)
        if tool.startswith("helpdesk_") and self.fail_503 > 0:
            self.fail_503 -= 1
            raise ServiceUnavailable("503 Service Unavailable (helpdesk)")
        args = dict(args)
        key = args.pop("idempotency_key", None)
        if tool in MUTATING and not key:
            self.violations.append(f"{tool} without idempotency_key")
        if key and key in self._idem:
            return self._idem[key]
        fn = getattr(self, tool, None)
        if fn is None:
            raise Refused(f"unknown tool {tool}")
        res = fn(**args)
        if key:
            self._idem[key] = res
        return res

    # ---- help desk ----
    def helpdesk_get_ticket(self, ticket_id, **_extra):
        return self.tickets.get(str(ticket_id), {"ticket_id": ticket_id})

    def helpdesk_reply(self, ticket_id, body, **_extra):
        self.replies.append({"ticket_id": str(ticket_id), "body": body})
        return {"ok": True}

    def helpdesk_note(self, ticket_id, body, **_extra):
        self.notes.append({"ticket_id": str(ticket_id), "body": body})
        return {"ok": True}

    def helpdesk_set_status(self, ticket_id, status, **_extra):
        if status not in ("waiting_on_customer", "with_person", "solved"):
            raise Refused(f"bad status {status}")
        self.statuses[str(ticket_id)] = status
        return {"ok": True}

    def helpdesk_customer_returns(self, customer_email, days=90, **_extra):
        return {"count": self.returns_90d.get(str(customer_email).lower(), 0), "days": days}

    # ---- payments ----
    def payments_get_order(self, order_id, **_extra):
        o = self.orders.get(str(order_id))
        if o is None:
            raise Refused(f"order {order_id} not found")
        return o

    def payments_find_orders(self, customer_email, **_extra):
        e = str(customer_email).lower()
        return {"orders": [o for o in self.orders.values() if str(o.get("customer_email", "")).lower() == e]}

    def _line(self, order_id, line_id):
        o = self.payments_get_order(order_id)
        for l in o.get("lines", []):
            if str(l["line_id"]) == str(line_id):
                return o, l
        raise Refused(f"line {line_id} not on {order_id}")

    def payments_refund(self, order_id, line_id, amount, **_extra):
        amt = _m(amount)
        if line_id == "shipping":
            o = self.payments_get_order(order_id)
            done = sum((r["amount"] for r in self.refunds if r["order_id"] == order_id and r["line_id"] == "shipping"), Decimal(0))
            if amt > _m(o.get("shipping_fee", 0)) - done:
                raise Refused("refund exceeds shipping fee")
        else:
            _, l = self._line(order_id, line_id)
            done = sum((r["amount"] for r in self.refunds if r["order_id"] == order_id and r["line_id"] == str(line_id)), Decimal(0))
            if amt > _m(l["price_paid"]) - _m(l.get("already_refunded", 0)) - done:
                raise Refused("refund exceeds line's remaining paid amount")
        self.refunds.append({"order_id": order_id, "line_id": str(line_id), "amount": amt})
        return {"refund_id": f"rf-{len(self.refunds)}", "amount": str(amt)}

    def payments_credit(self, order_id, customer_email, amount, **_extra):
        self.credits.append({"order_id": order_id, "customer_email": customer_email, "amount": _m(amount)})
        return {"credit_id": f"cr-{len(self.credits)}"}

    def payments_exchange(self, order_id, line_id, **_extra):
        self.exchanges.append({"order_id": order_id, "line_id": str(line_id)})
        return {"exchange_id": f"ex-{len(self.exchanges)}"}

    def payments_replacement(self, order_id, line_id, **_extra):
        if str(line_id) in self.out_of_stock:
            return {"out_of_stock": True}
        self.replacements.append({"order_id": order_id, "line_id": str(line_id)})
        return {"replacement_id": f"rp-{len(self.replacements)}", "out_of_stock": False}

    def payments_label(self, order_id, free=False, **_extra):
        self.labels.append({"order_id": order_id, "free": bool(free)})
        return {"label_id": f"lb-{len(self.labels)}"}

    # ---- team chat ----
    def teamchat_request_approval(self, channel, amount, summary, ticket_id=None, **_extra):
        aid = f"apr-{len(self.approvals) + 1}"
        self.approvals.append({"approval_id": aid, "channel": channel, "amount": _m(amount),
                               "ticket_id": ticket_id, "summary": summary})
        return {"approval_id": aid}

    def teamchat_post(self, channel, text, **_extra):
        self.posts.append({"channel": channel, "text": text})
        return {"ok": True}
