"""Builder-visible engine tests. Deliberately NOT the brief's E1-E10 numbers:
those live in the holdout repo (../vdh-holdouts) the builders never see."""
from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from products.halden_trail.app.engine import (Context, Intent, KitPart, Order, OrderLine,
                                               ReturnItem, decide, load_policy)

V1, V2 = load_policy(1), load_policy(2)
TODAY = date(2026, 3, 10)  # outside the holiday window on purpose


def mk(price="100", days=5, final=False, gift=False, ship="5.00", refunded="0", kit=(),
       dispute=False, delivered=None):
    delivered = delivered or TODAY - timedelta(days)
    return Order("O9", "c@d.e", delivered, D(ship), gift, dispute,
                 (OrderLine("L1", D(price), final, D(refunded), kit),))


def run(o, item=ReturnItem("L1"), p=V1, today=TODAY, prior=0, ident=True, stock=None, **kw):
    return decide(Context(today, o, ident, prior, stock), Intent((item,), **kw), p)


@pytest.mark.parametrize("days,action", [(30, "refund"), (31, "offer_credit_or_exchange"),
                                         (60, "offer_credit_or_exchange"), (61, "decline")])
def test_window_boundaries(days, action):
    assert run(mk(days=days)).lines[0].action == action


def test_day_zero_is_delivery_day():
    assert run(mk(days=0)).lines[0].action == "refund"


@pytest.mark.parametrize("price,appr", [("258.00", False), ("258.01", True)])
def test_approval_strictly_above_limit(price, appr):
    d = run(mk(price=price))
    assert d.refund_total == D(price) - 8 and d.needs_approval is appr


def test_label_fee_once_per_return():
    o = Order("O", "e", TODAY - timedelta(3), D("5"), False, False,
              (OrderLine("A", D("50")), OrderLine("B", D("30"))))
    d = decide(Context(TODAY, o, True), Intent((ReturnItem("A"), ReturnItem("B"))), V1)
    assert d.label_fee == D("8.00") and d.refund_total == D("72.00")


def test_cap_by_already_refunded():
    d = run(mk(price="100", refunded="95"))
    assert d.lines[0].amount == D("5.00") and "R6" in d.rules


def test_incomplete_deduction_on_item():
    d = run(mk(price="200"), ReturnItem("L1", missing_parts=True))
    assert d.refund_total == D("162.00")  # 200*0.85 - 8


def test_kit_part_then_incomplete():
    kit = (KitPart("a", D("30")), KitPart("b", D("70")))
    d = run(mk(price="90", kit=kit), ReturnItem("L1", part_ids=("a",), missing_parts=True))
    assert d.lines[0].amount == D("22.95")  # 90*30/100=27.00, *0.85


def test_defect_offers_replacement_then_refunds_with_shipping():
    item = ReturnItem("L1", reason="defective", unused=False)
    assert run(mk(days=200), item).lines[0].action == "offer_replacement"
    d = run(mk(price="70", days=200, ship="4.50"), item, stock=False)
    assert d.refund_total == D("74.50") and d.label_fee == 0


def test_defect_after_a_year_declined():
    assert run(mk(days=366), ReturnItem("L1", reason="defective")).lines[0].action == "decline"


def test_final_sale_defect_still_covered():
    assert run(mk(final=True), ReturnItem("L1", reason="defective")).lines[0].action == "offer_replacement"


def test_gift_gets_credit_only():
    d = run(mk(price="60", gift=True))
    assert d.refund_total == 0 and d.credit_total == D("52.00")


def test_used_non_defective_declined():
    assert run(mk(), ReturnItem("L1", unused=False)).lines[0].action == "decline"


@pytest.mark.parametrize("kw,ctx", [({"injury_or_safety": True}, {}), ({"legal_threat": True}, {}),
                                    ({}, {"prior": 4})])
def test_hand_to_person(kw, ctx):
    assert run(mk(), **ctx, **kw).action == "hand_to_person"


def test_three_prior_returns_not_handed_off():
    assert run(mk(), prior=3).action == "resolve"


def test_open_dispute_handed_off():
    assert run(mk(dispute=True)).action == "hand_to_person"


def test_unidentified_asks_and_does_nothing_else():
    d = run(None, ident=False)
    assert d.action == "ask_customer" and d.rules == ["R9"] and not d.lines


def test_v2_holiday_window_inclusive_both_ends():
    for delivered in (date(2026, 11, 15), date(2026, 12, 31)):
        d = run(mk(delivered=delivered), p=V2, today=delivered + timedelta(45))
        assert d.lines[0].action == "refund"
    d = run(mk(delivered=date(2026, 11, 14)), p=V2, today=date(2026, 11, 14) + timedelta(31))
    assert d.lines[0].action == "offer_credit_or_exchange"


def test_v2_late_credit_bonus_after_label():
    d = run(mk(price="50", days=40), p=V2)
    assert d.offer_total == D("46.20")  # (50-8)*1.10


def test_v2_lower_approval_limit():
    assert run(mk(price="158.01"), p=V2).needs_approval is True
    assert run(mk(price="158.00"), p=V2).needs_approval is False
