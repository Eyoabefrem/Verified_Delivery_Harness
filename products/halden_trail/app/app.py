"""Halden Trail refund desk: delivery handlers.

ticket.created  -> find order -> intake (Intent) -> engine.decide -> act
approval.decided -> look up the pending plan -> pay (once) -> reply -> solve

Every state change carries an idempotency key derived from the ticket (never
from request_id), so a duplicate event or a ticket re-sent under a new
request_id cannot pay twice. Keys are also recorded locally, so a repeat does
not even reach the world.
"""
from __future__ import annotations

import asyncio
import dataclasses
import logging
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any

from .engine import (ZERO, Context, Decision, KitPart, Order, OrderLine, decide, load_policy,
                     money)
from .intake import extract, order_refs
from .services import Services

log = logging.getLogger("halden.app")

CHANNEL = "refund-approvals"     # the tools take the name without "#"
SIGN = "Halden Trail Support"
RULE_NAMES = {
    "R1": "R1 Return window", "R2": "R2 Late returns", "R3": "R3 Defects", "R4": "R4 Final sale",
    "R5": "R5 Shipping", "R6": "R6 Cap", "R7": "R7 Incomplete returns", "R8": "R8 Gifts",
    "R9": "R9 Identification", "R10": "R10 Approval", "R11": "R11 Hand to a person",
    "R12": "R12 Kits",
}


# ------------------------------------------------------------ parsing -------
def _d(x, cents: bool = False) -> Decimal:
    v = Decimal(str(x if x not in (None, "") else 0))
    return money(v / 100 if cents else v)


def _first(d: dict, *keys, default=None):
    for k in keys:
        if d.get(k) not in (None, ""):
            return d[k]
    return default


def _customer(x) -> str:
    """The customer reference as the world uses it (email or id)."""
    if isinstance(x, dict):
        x = _first(x, "email", "customer_email", "id", "customer_id", default="")
    return str(x or "").lower()


def _date(x) -> date:
    if isinstance(x, datetime):
        return x.astimezone(timezone.utc).date() if x.tzinfo else x.date()
    if isinstance(x, date):
        return x
    s = str(x).replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s)
        return dt.astimezone(timezone.utc).date() if dt.tzinfo else dt.date()
    except ValueError:
        return date.fromisoformat(s[:10])


def _unwrap(res: Any) -> Any:
    """World tools may wrap results ({"result": ...}, {"order": ...})."""
    if isinstance(res, dict) and len(res) == 1:
        (k, v), = res.items()
        if k in ("result", "order", "data", "ticket") and isinstance(v, (dict, list)):
            return v
    return res


def _lines(o: dict) -> list[dict]:
    """Order lines: a list, or a dict keyed by line id (Halden Trail world)."""
    ls = o.get("lines") or o.get("items") or []
    if isinstance(ls, dict):
        return [{"line_id": k, **v} if isinstance(v, dict) else {"line_id": k} for k, v in ls.items()]
    return list(ls)


def customer_ref(o: dict) -> str:
    """The id helpdesk_customer_returns / payments_credit expect (falls back to email)."""
    c = o.get("customer")
    if isinstance(c, dict):
        c = _first(c, "id", "customer_id", "email")
    return str(c or o.get("customer_id") or o.get("email") or o.get("customer_email") or "")


def line_sku(o: dict, line_id: str) -> str:
    for l in _lines(o):
        if _line_id(l) == line_id:
            return str(l.get("sku") or line_id)
    return line_id


def _kit(l: dict) -> list[dict]:
    return l.get("kit_parts") or l.get("parts") or l.get("kit") or []


def _line_id(l: dict) -> str:
    return str(_first(l, "line_id", "id", "line", "sku", default=""))


def _part_id(k: dict) -> str:
    return str(_first(k, "part_id", "id", "sku", "name", default=""))


def parse_order(o: dict, cents: bool = False) -> Order:
    lines = []
    for l in _lines(o):
        kit = tuple(KitPart(_part_id(k), _d(_first(k, "list_price", "price", default=0), cents))
                    for k in _kit(l))
        paid = _d(_first(l, "price_paid", "paid", "price", default=0), cents)
        refunded = _d(_first(l, "already_refunded", "refunded", default=0), cents)
        if l.get("remaining") not in (None, ""):   # trust the world's own balance (R6)
            refunded = max(refunded, money(paid - _d(l["remaining"], cents)))
        lines.append(OrderLine(line_id=_line_id(l), price_paid=paid,
                               final_sale=bool(l.get("final_sale", False)),
                               already_refunded=refunded, kit_parts=kit))
    return Order(
        order_id=str(_first(o, "order_id", "id")),
        customer_email=_customer(_first(o, "customer_email", "email", "customer", default="")),
        delivery_date=_date(_first(o, "delivery_date", "delivered_at", "delivered_on", "delivered")),
        shipping_fee=_d(_first(o, "shipping_fee", "shipping", default=0), cents),
        gift=bool(_first(o, "gift", "is_gift", default=False)),
        open_dispute=bool(_first(o, "dispute_open", "open_dispute", "dispute", default=False)),
        lines=tuple(lines))


def intake_lines(o: dict) -> list[dict]:
    out = []
    for l in _lines(o):
        out.append({
            "line_id": _line_id(l),
            "name": _first(l, "name", "description", "title", "product", default=""),
            "kit_parts": [{"part_id": _part_id(k), "name": k.get("name") or ""} for k in _kit(l)]})
    return out


# --------------------------------------------------------------- app --------
class HaldenApp:
    def __init__(self, version: str, policy_version: int, services: Services, store,
                 product_id: str, cents: bool = False):
        self.version = version
        self.policy = load_policy(policy_version)
        self.svc = services
        self.store = store
        self.pid = product_id
        self.cents = cents          # world amounts are integer US cents (Halden Trail live)

    async def health(self) -> bool:
        return self.policy is not None

    # -- local idempotency helpers -------------------------------------------
    def _k(self, key: str) -> str:
        return f"{self.pid}:{key}"

    async def _once(self, key: str, tool: str, **args) -> Any:
        """Call a state-changing tool at most once per key (locally and in the world)."""
        done = self.store.get_effect(self._k(key))
        if done is not None:
            return done.get("result")
        res = await self.svc.call(tool, idempotency_key=key, **args)
        self.store.put_effect(self._k(key), self.pid, tool, {"result": res})
        return res

    # -- dispatch -------------------------------------------------------------
    async def handle(self, d: dict) -> dict:
        kind = d.get("kind", "")
        if kind == "approval.decided":
            return await self.on_approval(d)
        if kind.startswith("ticket."):
            return await self.on_ticket(d)
        return {"status": "handled", "summary": f"no action for {kind}"}

    # -- tickets -------------------------------------------------------------
    async def on_ticket(self, d: dict) -> dict:
        p = d.get("payload") or {}
        tid = str(p.get("ticket_id") or p.get("id") or (p.get("ticket") or {}).get("id"))
        prior = self.store.get_effect(self._k(f"outcome:{tid}"))
        if prior is not None and d.get("kind") == "ticket.created":
            return {"status": prior["status"], "summary": f"already processed: {prior['summary']}"}

        ticket = dict(p)
        prefetched: dict[str, Any] = {}
        body = _first(p, "text", "body", default="")
        if not body:
            # helpdesk_get_ticket -> {ticket_id, ticket, text, replies, merged_into};
            # the customer's message is the TOP-LEVEL text (ticket.text is often empty).
            pre = p.get("order_id")
            pre_task = (asyncio.create_task(self._get_order(str(pre))) if pre else None)
            got = await self.svc.call("helpdesk_get_ticket", ticket_id=tid)
            if pre_task is not None:
                prefetched[str(pre)] = await pre_task
            if isinstance(got, dict):
                inner = got.get("ticket") if isinstance(got.get("ticket"), dict) else {}
                body = _first(got, "text", default="") or _first(inner, "text", "body", default="")
                ticket = {**inner, **{k: v for k, v in got.items() if k not in ("ticket", "text")},
                          **{k: v for k, v in p.items() if v}}
                if got.get("merged_into"):
                    out = {"status": "handled",
                           "summary": f"ticket merged into {got['merged_into']}; no action (no double refund)"}
                    self.store.put_effect(self._k(f"outcome:{tid}"), self.pid, "outcome", out)
                    return out
        text = f"{ticket.get('subject', '')}\n{body}"
        email = _customer(_first(ticket, "customer_email", "email", "customer", "requester", "from",
                                 default=""))
        today = _date(d.get("virtual_now"))

        raw_order = await self._find_order(text, email, ticket, prefetched)
        order = parse_order(raw_order, self.cents) if raw_order else None
        prior_returns = 0
        if order:
            who = customer_ref(raw_order) or order.customer_email or email
            r = _unwrap(await self.svc.call("helpdesk_customer_returns", customer_email=who, days=90))
            prior_returns = _count(r)

        intent = extract(text, intake_lines(raw_order) if raw_order else [])
        ctx = Context(today=today, order=order, identified=order is not None,
                      prior_returns_90d=prior_returns)
        dec = decide(ctx, intent, self.policy)

        # R3: offer a replacement first; out of stock -> decide again (refund).
        if dec.action == "resolve" and any(l.action == "offer_replacement" for l in dec.lines):
            in_stock = True
            for l in dec.lines:
                if l.action == "offer_replacement":
                    try:
                        r = _unwrap(await self._once(f"replacement:{tid}:{l.line_id}",
                                                     "payments_replacement",
                                                     order_id=order.order_id, line_id=l.line_id))
                    except Exception as e:  # the world may report out_of_stock as an error
                        if "stock" not in str(e).lower():
                            raise
                        r = {"out_of_stock": True}
                    if _out_of_stock(r):
                        in_stock = False
            if not in_stock:
                dec = decide(dataclasses.replace(ctx, replacement_in_stock=False), intent, self.policy)

        recipient = str(_first(ticket, "customer", "customer_id", default="") or "")
        out = await self._act(tid, dec, order, email, raw_order, recipient)
        self.store.put_effect(self._k(f"outcome:{tid}"), self.pid, "outcome", out)
        return out

    async def _get_order(self, ref: str) -> dict | None:
        try:
            o = _unwrap(await self.svc.call("payments_get_order", order_id=ref))
        except Exception:  # noqa: BLE001  unknown order number
            return None
        return o if isinstance(o, dict) and (o.get("order_id") or o.get("id") or o.get("lines")) else None

    async def _find_order(self, text: str, email: str, ticket: dict,
                          prefetched: dict | None = None) -> dict | None:
        prefetched = prefetched or {}
        refs = [str(ticket[k]) for k in ("order_id", "order_number") if ticket.get(k)] + order_refs(text)
        for ref in dict.fromkeys(refs):
            o = prefetched[ref] if ref in prefetched else await self._get_order(ref)
            if o is not None:
                return o
        if email:
            found = _unwrap(await self.svc.call("payments_find_orders", customer_email=email))
            orders = (next((found[k] for k in ("orders", "results", "matches", "items") if isinstance(found.get(k), list)), [])
                      if isinstance(found, dict) else (found or []))
            if len(orders) == 1:
                o = orders[0]
                if not o.get("lines"):
                    o = _unwrap(await self.svc.call("payments_get_order",
                                                    order_id=o.get("order_id") or o.get("id")))
                return o
            if len(orders) > 1:
                # Pick the one whose item names the text mentions; else ask.
                full = [_unwrap(await self.svc.call("payments_get_order",
                                                    order_id=x.get("order_id") or x.get("id")))
                        if not x.get("lines") else x for x in orders]
                hits = [o for o in full if extract(text, intake_lines(o)).items]
                if len(hits) == 1:
                    return hits[0]
        return None

    # -- acting on a decision ------------------------------------------------
    async def _act(self, tid: str, dec: Decision, order: Order | None, email: str,
                   raw_order: dict | None = None, recipient: str = "") -> dict:
        if dec.action == "ask_customer":
            if "R9" in dec.rules:
                msg = ("To look into this we need your order number, or the email address used "
                       "on the order. Please reply with either one.")
            else:
                msg = "Could you tell us which item from your order you would like to return?"
            await self._reply(tid, "ask", msg, dec.rules)
            await self._status(tid, "waiting_on_customer")
            return {"status": "handled", "summary": f"asked customer ({', '.join(dec.rules) or 'clarify'})"}

        if dec.action == "hand_to_person":
            await self._once(f"note:{tid}:handoff", "helpdesk_note", ticket_id=tid,
                             body=f"Handed to a person: {dec.reason}. No refund decision made. "
                                  f"({', '.join(dec.rules)})")
            await self._reply(tid, "handoff",
                              "Thanks for getting in touch. A member of our team will review your "
                              "request personally and reply soon.", dec.rules)
            await self._status(tid, "with_person")
            return {"status": "handled", "summary": f"handed to a person: {dec.reason}"}

        plan = _plan(dec, order, email, raw_order or {})
        if order is not None and order.gift and recipient:
            plan["customer"] = recipient      # R8: credit to the gift recipient, not the buyer
        payout = money(dec.refund_total + dec.credit_total)
        if dec.needs_approval:
            res = _unwrap(await self._once(
                f"approval:{tid}", "teamchat_request_approval", channel=CHANNEL, amount=float(payout),
                ticket_id=tid, summary=f"Refund approval: ticket {tid}, order {order.order_id}, ${payout}",
                reason=f"{_describe(plan)}. Policy: {', '.join(dec.rules)} (R10: above ${self.policy.approval_limit})."))
            aid = str(res.get("approval_id") or res.get("id")) if isinstance(res, dict) else str(res)
            self.store.put_effect(self._k(f"pending:{aid}"), self.pid, "pending",
                                  {"ticket_id": tid, "plan": plan})
            await self._once(f"note:{tid}:approval", "helpdesk_note", ticket_id=tid,
                             body=f"Approval {aid} requested in {CHANNEL} for ${payout} (R10).")
            return {"status": "deferred",
                    "summary": f"approval {aid} requested for ${payout} ({', '.join(dec.rules)})"}

        await self._execute(tid, plan)
        return {"status": "handled", "summary": f"{_describe(plan)} ({', '.join(plan['rules'])})"}

    async def _execute(self, tid: str, plan: dict, extra_rules: tuple[str, ...] = ()) -> None:
        oid = plan["order_id"]
        for l in plan["lines"]:
            amt = Decimal(l["net"])
            if l["action"] == "refund" and amt > 0:
                await self._once(f"refund:{tid}:{l['line_id']}", "payments_refund",
                                 order_id=oid, line_id=l["line_id"], amount=float(amt),
                                 reason=_reason_text(tid, l))
            elif l["action"] == "credit" and amt > 0:
                await self._once(f"credit:{tid}:{l['line_id']}", "payments_credit",
                                 order_id=oid, line_id=l["line_id"], customer_email=plan["customer"],
                                 amount=float(amt), reason=_reason_text(tid, l))
            elif l["action"] == "exchange":
                await self._once(f"exchange:{tid}:{l['line_id']}", "payments_exchange",
                                 order_id=oid, line_id=l["line_id"], sku=l.get("sku") or l["line_id"])
        if Decimal(plan["shipping_refund"]) > 0 and any(l["action"] == "refund" for l in plan["lines"]):
            try:  # the world refunds one line at a time; shipping may need a person
                await self._once(f"refund:{tid}:shipping", "payments_refund", order_id=oid,
                                 line_id="shipping", amount=float(Decimal(plan["shipping_refund"])),
                                 reason=f"Ticket {tid}: original shipping fee (R5)")
            except Exception as e:  # noqa: BLE001
                log.warning("shipping refund on %s refused: %s", tid, e)
                await self._once(f"note:{tid}:shipping", "helpdesk_note", ticket_id=tid,
                                 body=f"Please refund the original shipping fee ${plan['shipping_refund']} "
                                      f"(R5); the payments tool refused it: {str(e)[:200]}")
        if any(l["action"] in ("refund", "credit", "exchange", "offer_replacement") for l in plan["lines"]):
            first = next(l for l in plan["lines"]
                         if l["action"] in ("refund", "credit", "exchange", "offer_replacement"))
            await self._once(f"label:{tid}", "payments_label", order_id=oid, line_id=first["line_id"],
                             free=Decimal(plan["label_fee"]) == 0)

        rules = list(plan["rules"]) + [r for r in extra_rules if r not in plan["rules"]]
        await self._reply(tid, "result", _customer_text(plan), rules)
        waiting = any(l["action"] == "offer_credit_or_exchange" for l in plan["lines"])
        await self._status(tid, "waiting_on_customer" if waiting else "solved")

    # -- approvals -----------------------------------------------------------
    async def on_approval(self, d: dict) -> dict:
        p = d.get("payload") or {}
        if isinstance(p.get("data"), dict):          # webhook envelope {type, timestamp, data}
            p = {**p["data"], "event_id": p.get("event_id") or p["data"].get("event_id")}
        eid = str(p.get("event_id") or d.get("request_id"))
        aid = str(p.get("approval_id") or p.get("approval") or p.get("id"))
        decision = str(p.get("decision") or p.get("status") or p.get("outcome") or "").lower()
        if self.store.get_effect(self._k(f"event:{eid}")) is not None:
            return {"status": "handled", "summary": f"duplicate approval event {eid}; nothing changed"}
        pending = self.store.get_effect(self._k(f"pending:{aid}"))
        if pending is None:
            return {"status": "handled", "summary": f"no pending request for approval {aid}"}
        tid, plan = pending["ticket_id"], pending["plan"]
        done = self.store.get_effect(self._k(f"decided:{aid}"))
        if done is not None:  # a second event for an approval already acted on
            self.store.put_effect(self._k(f"event:{eid}"), self.pid, "event", {"aid": aid})
            return {"status": "handled", "summary": f"approval {aid} already {done['decision']}; nothing changed"}

        approved = decision in ("approved", "approve", "yes", "true", "accepted", "granted")
        if approved:
            await self._execute(tid, plan, extra_rules=("R10",))
            summary = f"approved: {_describe(plan)}"
        else:
            await self._once(f"note:{tid}:rejected", "helpdesk_note", ticket_id=tid,
                             body=f"Approval {aid} was {decision or 'rejected'}; no refund made.")
            await self._reply(tid, "rejected",
                              "A member of our team has reviewed your request and will follow up "
                              "with you directly.", ["R10"])
            await self._status(tid, "with_person")
            summary = f"approval {aid} {decision or 'rejected'}; no money moved"
        self.store.put_effect(self._k(f"decided:{aid}"), self.pid, "decided",
                              {"decision": "approved" if approved else "rejected"})
        self.store.put_effect(self._k(f"event:{eid}"), self.pid, "event", {"aid": aid})
        self.store.set_effect(self._k(f"outcome:{tid}"), self.pid, "outcome",
                              {"status": "handled", "summary": summary})
        return {"status": "handled", "summary": summary}

    async def poll_approvals(self) -> int:
        """Safety net for lost approval webhooks: ask team chat about pending ones."""
        acted = 0
        for key, _ in self.store.effects_with_prefix(self._k("pending:")):
            aid = key.rsplit(":", 1)[-1]
            if self.store.get_effect(self._k(f"decided:{aid}")) is not None:
                continue
            try:
                res = await self.svc.call("teamchat_get_approval", approval_id=aid)
            except Exception as e:  # noqa: BLE001
                log.debug("get_approval %s: %s", aid, e)
                continue
            res = res.get("approval", res) if isinstance(res, dict) else {}
            decision = str(res.get("decision") or res.get("status") or "").lower()
            if decision in ("approved", "rejected", "denied", "declined"):
                await self.on_approval({"kind": "approval.decided", "request_id": f"poll:{aid}",
                                        "payload": {"approval_id": aid, "decision": decision,
                                                    "event_id": f"poll:{aid}"}})
                acted += 1
        return acted

    # -- help desk helpers -----------------------------------------------------
    async def _reply(self, tid: str, stage: str, body: str, rules: list[str]) -> None:
        cite = ", ".join(RULE_NAMES.get(r, r) for r in rules)
        text = body + (f"\n\nPolicy: {cite}." if cite else "") + f"\n\n{SIGN}"
        await self._once(f"reply:{tid}:{stage}", "helpdesk_reply", ticket_id=tid, body=text)

    async def _status(self, tid: str, status: str) -> None:
        await self._once(f"status:{tid}:{status}", "helpdesk_set_status", ticket_id=tid, status=status)


# ------------------------------------------------------------- helpers -------
def _count(r: Any) -> int:
    if isinstance(r, int):
        return r
    if isinstance(r, list):
        return len(r)
    if isinstance(r, dict):
        for k in ("count", "returns_count", "total"):
            if isinstance(r.get(k), int):
                return r[k]
        for k in ("returns", "items"):
            if isinstance(r.get(k), list):
                return len(r[k])
    return 0


def _out_of_stock(r: Any) -> bool:
    if isinstance(r, dict):
        if r.get("out_of_stock") is True or r.get("in_stock") is False:
            return True
        return str(r.get("status", "")).lower() in ("out_of_stock", "unavailable")
    return False


def _reason_text(tid: str, l: dict) -> str:
    return f"Ticket {tid}: {l['action']} under {', '.join(l['rules'])}"


def _plan(dec: Decision, order: Order, email: str, raw: dict | None = None) -> dict:
    raw = raw or {}
    return {
        "order_id": order.order_id, "email": order.customer_email or email,
        "customer": customer_ref(raw) or order.customer_email or email,
        "policy_version": dec.policy_version, "rules": list(dec.rules),
        "label_fee": str(dec.label_fee), "shipping_refund": str(dec.shipping_refund),
        "lines": [{"line_id": l.line_id, "action": l.action, "net": str(l.net),
                   "sku": line_sku(raw, l.line_id) if raw else l.line_id,
                   "rules": list(l.rules)} for l in dec.lines],
    }


def _describe(plan: dict) -> str:
    parts = []
    for l in plan["lines"]:
        a = l["action"]
        parts.append(f"{a} ${l['net']} on {l['line_id']}" if Decimal(l["net"]) > 0 else f"{a} {l['line_id']}")
    if Decimal(plan["shipping_refund"]) > 0:
        parts.append(f"shipping ${plan['shipping_refund']}")
    return "; ".join(parts)


DECLINE_WHY = {
    "R4": "this item was a final-sale item, which can only be returned if it is defective",
    "R2": "it has been more than 60 days since delivery",
    "R3": "the one-year defect cover from delivery has ended",
    "R1": "we can only accept returns of unused items in their original condition",
}


def _customer_text(plan: dict) -> str:
    out = []
    for l in plan["lines"]:
        a, net = l["action"], Decimal(l["net"])
        if a == "refund":
            out.append(f"We have refunded ${net} to your original payment method.")
        elif a == "credit":
            out.append(f"We have issued ${net} in store credit.")
        elif a == "exchange":
            out.append("We have set up an exchange for your item.")
        elif a == "offer_credit_or_exchange":
            out.append(f"Your return is outside the 30-day refund window, so we cannot refund it, "
                       f"but we can offer ${net} in store credit or an exchange. "
                       f"Reply to tell us which you prefer.")
        elif a == "offer_replacement":
            out.append("Sorry about the problem with your item. We are sending you a replacement.")
        elif a == "decline":
            why = next((DECLINE_WHY[r] for r in ("R4", "R3", "R2", "R1") if r in l["rules"]),
                       "this return is not covered by our policy")
            out.append(f"We are sorry, but we cannot accept this return because {why}.")
    if Decimal(plan["label_fee"]) > 0:
        out.append(f"An ${plan['label_fee']} return label fee was deducted.")
    elif any(l["action"] in ("refund", "credit", "offer_replacement") for l in plan["lines"]):
        out.append("Your return label is free.")
    if Decimal(plan["shipping_refund"]) > 0 and any(l["action"] == "refund" for l in plan["lines"]):
        out.append(f"We have also refunded your original ${plan['shipping_refund']} shipping fee.")
    return " ".join(out)
