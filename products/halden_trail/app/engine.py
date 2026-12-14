"""Halden Trail returns policy engine: R1-R12 as pure, deterministic code.

decide(ctx, intent, policy) -> Decision. No I/O, no model calls, no clock:
"today" comes from virtual_now. Money is Decimal, rounded half-up to cents.

The LLM never reaches this module. It only fills `Intent` (which items, why,
used or not); any amount or instruction in the customer's text has no field here.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import yaml

CENT = Decimal("0.01")
ZERO = Decimal("0.00")
FAULT_REASONS = {"wrong_item", "damaged_on_arrival", "defective"}
DEFECT_REASONS = {"damaged_on_arrival", "defective"}


def money(x) -> Decimal:
    return Decimal(str(x)).quantize(CENT, rounding=ROUND_HALF_UP)


# ---------------------------------------------------------------- policy ----
@dataclass(frozen=True)
class Policy:
    version: int
    refund_window_days: int
    late_window_days: int
    defect_cover_days: int
    label_fee: Decimal
    incomplete_deduction: Decimal
    approval_limit: Decimal
    approval_scope: str
    max_returns_90d: int
    mixed_fault_label: str
    late_credit_bonus: Decimal
    holiday: dict | None = None

    def refund_window_for(self, delivered: date) -> int:
        h = self.holiday
        if h:
            sm, sd = map(int, h["start"].split("-"))
            em, ed = map(int, h["end"].split("-"))
            if (sm, sd) <= (delivered.month, delivered.day) <= (em, ed):
                return int(h["refund_window_days"])
        return self.refund_window_days


POLICY_DIR = Path(__file__).parent / "policies"


def load_policy(version: int) -> Policy:
    d = yaml.safe_load((POLICY_DIR / f"v{version}.yaml").read_text(encoding="utf-8"))
    return Policy(
        version=int(d["version"]),
        refund_window_days=int(d["refund_window_days"]),
        late_window_days=int(d["late_window_days"]),
        defect_cover_days=int(d["defect_cover_days"]),
        label_fee=money(d["label_fee"]),
        incomplete_deduction=Decimal(str(d["incomplete_deduction"])),
        approval_limit=money(d["approval_limit"]),
        approval_scope=d["approval_scope"],
        max_returns_90d=int(d["max_returns_90d"]),
        mixed_fault_label=d["mixed_fault_label"],
        late_credit_bonus=Decimal(str(d["late_credit_bonus"])),
        holiday=d.get("holiday"),
    )


# ---------------------------------------------------------------- inputs ----
@dataclass(frozen=True)
class KitPart:
    part_id: str
    list_price: Decimal


@dataclass(frozen=True)
class OrderLine:
    line_id: str
    price_paid: Decimal
    final_sale: bool = False
    already_refunded: Decimal = ZERO
    kit_parts: tuple[KitPart, ...] = ()


@dataclass(frozen=True)
class Order:
    order_id: str
    customer_email: str
    delivery_date: date
    shipping_fee: Decimal
    gift: bool
    open_dispute: bool
    lines: tuple[OrderLine, ...]

    def line(self, line_id: str) -> OrderLine | None:
        return next((l for l in self.lines if l.line_id == line_id), None)


@dataclass(frozen=True)
class ReturnItem:
    line_id: str
    part_ids: tuple[str, ...] = ()       # kit parts being returned; empty = whole line
    unused: bool = True
    reason: str = "changed_mind"         # changed_mind|wrong_item|damaged_on_arrival|defective|other
    missing_parts: bool = False


@dataclass(frozen=True)
class Intent:
    """What the customer is asking for. Filled by intake (LLM), never by policy."""
    items: tuple[ReturnItem, ...] = ()
    wants: str = "refund"                # refund|credit|exchange|replacement|unknown
    injury_or_safety: bool = False
    legal_threat: bool = False
    payment_dispute: bool = False        # customer says they disputed the charge
    replacement_declined: bool = False


@dataclass(frozen=True)
class Context:
    today: date                          # date(virtual_now)
    order: Order | None
    identified: bool                     # R9: order number or matching email
    prior_returns_90d: int = 0           # excludes this return (mold Q-R11-count)
    replacement_in_stock: bool | None = None   # None = not checked yet


# --------------------------------------------------------------- outputs ----
@dataclass
class LineOutcome:
    line_id: str
    action: str          # refund|credit|exchange|offer_credit_or_exchange|offer_replacement|decline
    amount: Decimal      # gross for this line after R12/R7/R6, before label fee
    net: Decimal         # after label-fee allocation and bonus: what is actually paid
    rules: list[str]
    fault: bool
    day: int


@dataclass
class Decision:
    action: str          # ask_customer|hand_to_person|resolve
    policy_version: int
    rules: list[str] = field(default_factory=list)
    reason: str = ""
    lines: list[LineOutcome] = field(default_factory=list)
    label_fee: Decimal = ZERO
    shipping_refund: Decimal = ZERO
    refund_total: Decimal = ZERO
    credit_total: Decimal = ZERO
    offer_total: Decimal = ZERO
    needs_approval: bool = False


def _cite(rules: list[str], *add: str) -> None:
    for r in add:
        if r not in rules:
            rules.append(r)


# ---------------------------------------------------------------- engine ----
def decide(ctx: Context, intent: Intent, policy: Policy) -> Decision:
    d = Decision(action="resolve", policy_version=policy.version)

    # R11 (no order needed): injury/safety, legal threat.
    if intent.injury_or_safety or intent.legal_threat:
        d.action, d.rules = "hand_to_person", ["R11"]
        d.reason = "injury or safety incident" if intent.injury_or_safety else "legal threat"
        return d

    # R9: identification.
    if not ctx.identified or ctx.order is None:
        d.action, d.rules, d.reason = "ask_customer", ["R9"], "no order number or matching email"
        return d
    order = ctx.order

    # R11 (needs order/customer).
    if order.open_dispute or intent.payment_dispute:
        d.action, d.rules, d.reason = "hand_to_person", ["R11"], "open payment dispute"
        return d
    if ctx.prior_returns_90d > policy.max_returns_90d:
        d.action, d.rules = "hand_to_person", ["R11"]
        d.reason = f"{ctx.prior_returns_90d} returns in the last 90 days"
        return d

    if not intent.items or any(order.line(i.line_id) is None for i in intent.items):
        d.action, d.reason = "ask_customer", "could not tell which item is being returned"
        return d

    day = (ctx.today - order.delivery_date).days
    if day < 0:
        d.action, d.rules, d.reason = "hand_to_person", [], "ticket dated before delivery"
        return d
    window = policy.refund_window_for(order.delivery_date)

    for item in intent.items:
        d.lines.append(_line(item, order, order.line(item.line_id), day, window, intent, ctx, policy))

    _apply_fees_and_totals(d, order, policy)
    for lo in d.lines:
        _cite(d.rules, *lo.rules)
    if d.needs_approval:
        _cite(d.rules, "R10")
    return d


def _line(item: ReturnItem, order: Order, line: OrderLine, day: int, window: int,
          intent: Intent, ctx: Context, p: Policy) -> LineOutcome:
    fault = item.reason in FAULT_REASONS
    rules: list[str] = []

    # Price of what is coming back: R12 kit part, then R7, then R6 cap.
    base = line.price_paid
    if item.part_ids and line.kit_parts:
        total_list = sum((k.list_price for k in line.kit_parts), ZERO)
        chosen = sum((k.list_price for k in line.kit_parts if k.part_id in item.part_ids), ZERO)
        if chosen < total_list:
            base = money(line.price_paid * chosen / total_list)
            _cite(rules, "R12")
    remaining = money(line.price_paid - line.already_refunded)

    def priced(full: bool = False) -> Decimal:
        amt = base
        if item.missing_parts and not full:
            amt = money(amt * (Decimal(1) - p.incomplete_deduction))
            _cite(rules, "R7")
        if amt > remaining:
            amt = remaining
            _cite(rules, "R6")
        return max(amt, ZERO)

    def out(action: str, amount: Decimal = ZERO) -> LineOutcome:
        return LineOutcome(item.line_id, action, amount, amount, rules, fault, day)

    # Our error: R3 (defective / damaged) and wrong item.
    if fault:
        if item.reason in DEFECT_REASONS and day > p.defect_cover_days:
            _cite(rules, "R3")
            return out("decline")
        _cite(rules, *(("R3", "R5") if item.reason in DEFECT_REASONS else ("R5",)))
        if line.final_sale:
            _cite(rules, "R4")      # final sale, returnable only because it is defective
        if order.gift:
            _cite(rules, "R8")
            return out("credit", priced(full=True))
        if intent.replacement_declined or ctx.replacement_in_stock is False:
            return out("refund", priced(full=True))
        return out("offer_replacement")

    # Not our error.
    if line.final_sale:
        _cite(rules, "R4")
        return out("decline")
    if not item.unused:
        _cite(rules, "R1")          # only unused items in original condition (default: decline)
        return out("decline")
    if day <= window:
        _cite(rules, "R1", "R5")
        if order.gift:
            _cite(rules, "R8")
            return out("credit", priced())
        if intent.wants == "exchange":
            return out("exchange")
        if intent.wants == "credit":
            return out("credit", priced())
        return out("refund", priced())
    if day <= p.late_window_days:
        _cite(rules, "R2", "R5")
        if order.gift:
            _cite(rules, "R8")
            return out("credit", priced())   # bonus applied in totals (late credit)
        if intent.wants == "exchange":
            return out("exchange")
        if intent.wants == "credit":
            return out("credit", priced())
        return out("offer_credit_or_exchange", priced())
    _cite(rules, "R2")
    return out("decline")


def _apply_fees_and_totals(d: Decision, order: Order, p: Policy) -> None:
    returned = [l for l in d.lines if l.action != "decline"]
    if not returned:
        return
    all_fault = all(l.fault for l in returned)
    any_fault = any(l.fault for l in returned)

    # R5: label fee once per return unless it is our error (mixed: mold Q-R5-mixed).
    charge_label = not all_fault and not (any_fault and p.mixed_fault_label == "waive")
    if all_fault:
        d.shipping_refund = money(order.shipping_fee)

    payable = [l for l in returned if l.amount > 0]
    if charge_label and payable:
        # Take the fee from the largest payable line, refunds first.
        order_pref = {"refund": 0, "credit": 1, "offer_credit_or_exchange": 2}
        target = min(payable, key=lambda l: (order_pref.get(l.action, 3), -l.amount))
        fee = min(p.label_fee, target.amount)
        target.net = money(target.amount - fee)
        d.label_fee = fee

    # Late-return credit bonus (v2), after the label fee.
    if p.late_credit_bonus:
        for l in payable:
            late = "R2" in l.rules
            if late and l.action in ("credit", "offer_credit_or_exchange"):
                l.net = money(l.net * (Decimal(1) + p.late_credit_bonus))

    for l in returned:
        if l.action == "refund":
            d.refund_total += l.net
        elif l.action == "credit":
            d.credit_total += l.net
        elif l.action == "offer_credit_or_exchange":
            d.offer_total += l.net
    if d.refund_total and d.shipping_refund:
        d.refund_total += d.shipping_refund

    # R10: strictly above the limit waits for approval.
    if p.approval_scope == "per_ticket_total":
        d.needs_approval = (d.refund_total + d.credit_total) > p.approval_limit
    else:
        d.needs_approval = any(l.net > p.approval_limit for l in returned
                               if l.action in ("refund", "credit"))
