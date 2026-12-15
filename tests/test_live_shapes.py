"""Shapes from the Factory contract v1 & schema guide: cents, channel names,
schema-driven argument names, helpdesk_get_ticket's top-level text."""
from datetime import date
from decimal import Decimal as D

from products.halden_trail.app.app import parse_order
from products.halden_trail.app.services import Services

SCHEMAS = {
    "helpdesk_customer_returns": {"properties": {"customer": {}, "days": {}}},
    "teamchat_request_approval": {"properties": {"channel": {}, "amount": {}, "subject": {},
                                                 "idempotency_key": {}}},
    "payments_refund": {"properties": {"order_id": {}, "line_id": {}, "amount": {}, "idempotency_key": {}}},
}


def test_adapt_renames_converts_cents_and_strips_hash():
    s = Services(None, schemas=SCHEMAS, cents=True)
    assert s.adapt("helpdesk_customer_returns", {"customer_email": "a@b.c", "days": 90}) == \
        {"customer": "a@b.c", "days": 90}
    out = s.adapt("teamchat_request_approval", {"channel": "#refund-approvals", "amount": 412.0,
                                                "summary": "T-2", "ticket_id": "T-2",
                                                "idempotency_key": "k"})
    assert out == {"channel": "refund-approvals", "amount": 41200, "subject": "T-2", "idempotency_key": "k"}
    assert s.adapt("payments_refund", {"order_id": "O", "line_id": "L1", "amount": 51.43,
                                       "idempotency_key": "k"})["amount"] == 5143


def test_adapt_without_schema_keeps_names():
    s = Services(None)
    assert s.adapt("payments_refund", {"order_id": "O", "amount": 1.5}) == {"order_id": "O", "amount": 1.5}


def test_parse_order_in_cents_with_remaining_and_kit():
    o = {"id": "HT-9", "customer": {"email": "Lee@Example.com"}, "delivered_at": "2026-11-28T15:00:00Z",
         "shipping_fee": 695, "gift": False, "dispute_open": True,
         "lines": [{"id": "L1", "name": "Cook kit", "paid": 12000, "refunded": 0, "remaining": 8000,
                    "final_sale": False,
                    "kit_parts": [{"sku": "pot", "name": "Pot", "list_price": 8000},
                                  {"sku": "pan", "name": "Pan", "list_price": 6000}]}]}
    p = parse_order(o, cents=True)
    assert p.order_id == "HT-9" and p.customer_email == "lee@example.com"
    assert p.delivery_date == date(2026, 11, 28) and p.shipping_fee == D("6.95") and p.open_dispute
    line = p.lines[0]
    assert line.price_paid == D("120.00") and line.already_refunded == D("40.00")
    assert [k.list_price for k in line.kit_parts] == [D("80.00"), D("60.00")]
