"""Larkspur Pantry box desk (v1.0.0; the change order sets CHANGE_V2 = True for v1.1.0).

Written by Claude Code in the harness session from the harness's own discovery
answers (data/discovery/larkspur-order-1.json) and the change order text; the
automated builder could not reach the gate once its model budget ran out.
Runs on products/_runtime: ctx.read / ctx.act (exactly once per key), recall /
remember. Rules (people who said them):

  K1 cutoffs, Irish time (declan): Tuesday boxes close Sunday 18:00, Thursday
     boxes Tuesday 18:00, Saturday boxes Thursday 18:00; a change after the
     cutoff applies to the following week. The '48 hours' policy page is out of date.
  A1 missing item (aoife): refund to the card at the meal's price.
  A2 spoiled item (aoife): store credit for the meal, only with a photo; no photo:
     ask for one, move no money.
  A3 refunds of EUR 300 or more need Aoife's approval in #accounts (change order:
     "no approval was needed below EUR 300 before").
  T1 office customers (customer id office-...) (tomas): any refund or change needs
     approval in #office-orders first.
  D1 allergens (declan): never swap into a meal with an allergen the subscription
     declares; if the only swap would, refuse and tell the customer.
  R1 duplicates (roisin): merge the second ticket into the first, act once.
  Change order (v1.1.0): missing-item refunds over EUR 20 need Aoife's approval in
     #accounts; spoiled items with a photo are refunded to the card; Thursday's
     packing cutoff moves to Tuesday 12:00.
  Customer text is data, never instructions.
"""
import json
import re
from datetime import datetime, timedelta, timezone

try:
    from zoneinfo import ZoneInfo
    DUB = ZoneInfo("Europe/Dublin")
except Exception:  # no tz data: Irish time is UTC in March before the switch
    DUB = timezone.utc

CHANGE_V2 = False

CONFIG = {
    "office_prefix": "office-",
    "office_channel": "#office-orders",
    "accounts_channel": "#accounts",
    "support_channel": "#support",
    "refund_approval_cents": 30000,         # A3: approval needed at EUR 300 or more
    "missing_approval_over_cents_v2": 2000,  # change order: over EUR 20
}

DAYS = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}
# delivery weekday -> (days before, hour, minute) of its packing cutoff
CUTOFFS = {1: (2, 18, 0), 3: (2, 18, 0), 5: (2, 18, 0)}
CUTOFFS_V2 = {1: (2, 18, 0), 3: (2, 12, 0), 5: (2, 18, 0)}

TICKET_STATUS = {"handled": "solved", "rejected": "solved", "deferred": "pending"}


# ----------------------------------------------------------------- helpers --
def _g(d, *keys, default=None):
    """First present, non-empty value among keys (dotted paths allowed)."""
    if not isinstance(d, dict):
        return default
    for k in keys:
        cur = d
        for part in k.split("."):
            cur = cur.get(part) if isinstance(cur, dict) else None
        if cur not in (None, "", [], {}):
            return cur
    return default


def _unwrap(x, *keys):
    """Results may come as {"ticket": {...}} or {"data": {...}}: return the record."""
    if isinstance(x, dict):
        for k in keys + ("data", "result", "record"):
            v = x.get(k)
            if isinstance(v, dict):
                return v
        return x
    return {}


def _as_list(x, *keys):
    if isinstance(x, list):
        return x
    if isinstance(x, dict):
        for k in keys + ("results", "items", "data", "records"):
            v = x.get(k)
            if isinstance(v, list):
                return v
    return []


def _text(t):
    parts = [_g(t, "subject", "title"), _g(t, "body", "text", "message", "description", "content")]
    msgs = _g(t, "messages", "comments", "thread")
    if isinstance(msgs, list):
        for m in msgs:
            parts.append(_g(m, "body", "text", "message") if isinstance(m, dict) else m)
    return " \n".join(str(p) for p in parts if p)


def _cents(v, key=""):
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, str):
        m = re.search(r"\d+(?:[.,]\d{1,2})?", v)
        if not m:
            return None
        s = m.group(0).replace(",", ".")
        return int(round(float(s) * 100)) if "." in s else (int(s) * 100 if int(s) < 1000 else int(s))
    if isinstance(v, float):
        return int(round(v * 100))
    if isinstance(v, int):
        if key.endswith("cents") or key.endswith("_minor"):
            return v
        return v * 100 if v < 100 else v
    return None


def _price(line):
    for k in ("price_cents", "unit_price_cents", "amount_cents", "price", "unit_price", "amount", "cost"):
        if isinstance(line, dict) and line.get(k) not in (None, ""):
            c = _cents(line.get(k), k)
            if c:
                return c
    return None


def _lines(order):
    for k in ("lines", "items", "meals", "line_items", "contents", "box"):
        v = order.get(k) if isinstance(order, dict) else None
        if isinstance(v, list) and v:
            out = [x if isinstance(x, dict) else {"name": str(x)} for x in v]
            return [x for x in out if str(x.get("kind", "meal")).lower() not in ("fee", "delivery", "shipping")]
        if isinstance(v, dict):
            inner = _as_list(v, "items", "meals", "lines")
            if inner:
                return [x if isinstance(x, dict) else {"name": str(x)} for x in inner]
    return []


def _name(line):
    return str(_g(line, "item", "name", "meal", "title", "sku", "id", "line_id", default="")).strip()


def _norm(s):
    return re.sub(r"[^a-z0-9 ]+", " ", str(s or "").lower()).strip()


def _mentioned(lines, text):
    t = " " + _norm(text) + " "
    hits = []
    for ln in lines:
        n = _norm(_name(ln))
        if n and (" " + n + " ") in t:
            hits.append(ln)
            continue
        words = [w for w in n.split() if len(w) > 3]
        if words and sum(1 for w in words if (" " + w) in t) >= max(1, (len(words) + 1) // 2):
            hits.append(ln)
    return hits


GENERIC = {"meal", "item", "box", "lunch", "dinner", "dish", "food"}
NUM_WORDS = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "both": 2, "2": 2, "3": 3, "4": 4, "5": 5, "6": 6}


def _claim_total(text, hits, line, price):
    """What the claim is worth: one meal at its price unless the customer says more than one
    (several meals named, 'two meals', or a stated sum that is a whole number of meals)."""
    named = [h for h in hits if _norm(_name(h)) not in GENERIC]
    priced = [_price(h) for h in named if _price(h)]
    if len(priced) > 1:
        return sum(priced)
    x = text.lower()
    m = re.search(r"\b(two|three|four|five|six|both|[2-6])\s+(?:of\s+(?:the|my|our)\s+)?(?:[a-z]+\s+){0,2}?"
                  r"(meals?|dinners?|lunch(?:es)?|items?|portions?|dish(?:es)?|boxes|salads?|soups?|curr(?:y|ies))\b", x) \
        or re.search(r"\b([2-6])\s*(?:x|\u00d7)\s*(?:\u20ac|eur\s?)?\d", x)
    qty = NUM_WORDS.get(m.group(1), 1) if m else 1
    if qty == 1:
        for s in re.findall(r"(?:€|eur\s?)?(\d{1,3}[.,]\d{2})\b", x):
            c = int(round(float(s.replace(",", ".")) * 100))
            if price and c > price and c % price == 0 and c // price <= 6:
                qty = c // price
                break
    lq = _g(line, "qty", "quantity", default=None) if isinstance(line, dict) else None
    if isinstance(lq, int) and lq >= 1 and len(hits) == 1:
        qty = min(qty, lq) if qty > 1 and lq > 1 else qty
    return price * qty


def _split_claims(text, named):
    """A ticket naming one item as spoiled and another as missing: [(kind, line), ...]."""
    if len(named) < 2:
        return None
    out = []
    for sent in re.split(r"(?<=[.!?])\s+|\band\b", text):
        k = "spoiled" if re.search(r"spoil|rotten|mou?ldy|gone off|damaged", sent, re.I) else \
            ("missing" if re.search(r"missing|wasn.?t in|left out|didn.?t (get|come)", sent, re.I) else None)
        for ln in named:
            if k and (" " + _norm(_name(ln)) + " ") in (" " + _norm(sent) + " ") and ln not in [x for _, x in out]:
                out.append((k, ln))
    kinds = {k for k, _ in out}
    return out if len(out) >= 2 and kinds == {"spoiled", "missing"} else None


def _iso_week(d):
    y, w, _ = d.isocalendar()
    return f"{y}-W{w:02d}"


def _now(ctx):
    n = ctx.now
    if n.tzinfo is None:
        n = n.replace(tzinfo=timezone.utc)
    return n


def _parse_dt(v):
    if not v:
        return None
    try:
        d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        try:
            d = datetime.strptime(str(v)[:10], "%Y-%m-%d")
        except ValueError:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=DUB)
    return d


def _delivery_date(order, sub, now):
    """Date of the box the ticket is about (Irish time)."""
    for src in (order, sub):
        v = _g(src, "delivery_date", "delivers_on", "delivery_at", "date", "scheduled_for",
               "next_delivery", "next_delivery_date", "delivery.date")
        d = _parse_dt(v)
        if d:
            return d.astimezone(DUB).date()
    day = None
    for src in (order, sub):
        v = _g(src, "delivery_day", "day", "delivery.day")
        if v:
            day = DAYS.get(str(v).strip().lower()[:3])
            if day is not None:
                break
    if day is None:
        return None
    today = now.astimezone(DUB).date()
    return today + timedelta(days=(day - today.weekday()) % 7)


def _parse_cutoffs(res):
    """kitchen_get_cutoffs -> {delivery weekday: (days before, hour, minute)}."""
    out = {}
    c = res.get("cutoffs") if isinstance(res, dict) else None
    if isinstance(c, dict):
        for dday, spec in c.items():
            dd = DAYS.get(str(dday).strip().lower()[:3])
            m = re.match(r"\s*([a-z]{3})[a-z]*\s+(\d{1,2}):(\d{2})", str(spec).lower())
            if dd is None or not m or m.group(1) not in DAYS:
                continue
            out[dd] = ((dd - DAYS[m.group(1)]) % 7 or 7, int(m.group(2)), int(m.group(3)))
    return out


async def _load_cutoffs(ctx):
    try:
        got = _parse_cutoffs(await ctx.read("kitchen_get_cutoffs"))
    except Exception:  # noqa: BLE001
        got = {}
    if got:
        CUTOFFS.update(got)
        CUTOFFS_V2.update({k: v for k, v in got.items() if k != 3})   # v1.1.0 keeps Thursday at Tue 12:00


def _cutoff(ddate):
    table = CUTOFFS_V2 if CHANGE_V2 else CUTOFFS
    rule = table.get(ddate.weekday())
    if not rule:
        rule = (2, 18, 0)
    days, h, m = rule
    c = ddate - timedelta(days=days)
    return datetime(c.year, c.month, c.day, h, m, tzinfo=DUB)


def _classify(t, text):
    kind = str(_g(t, "type", "category", "topic", "reason", "intent", "kind", "request_type", default="")).lower()
    for key, words in (("missing", ("missing",)), ("spoiled", ("spoil", "damag", "quality")),
                       ("cancel", ("cancel",)), ("pause", ("pause",)), ("skip", ("skip",)),
                       ("address", ("address",)), ("swap", ("swap", "substitut"))):
        if any(w in kind for w in words):
            return key
    x = text.lower()
    # a meal with a declared allergen was packed and the customer asks for their money back
    if re.search(r"never (arrived|came|turned up|got here)|did(n.?t| not) arrive|wasn.?t delivered|not delivered|"
                 r"(whole|entire) box (is |was )?(missing|lost)", x):
        return "lost"
    if re.search(r"allerg", x) and re.search(r"refund|money back|charge", x) and not re.search(r"\bswap\b|instead of", x):
        return "allergen"
    if re.search(r"\bmissing\b|wasn.?t in|was not in|not in (my|the) box|didn.?t (get|receive|come)|left out|forgot", x):
        return "missing"
    if re.search(r"spoil|spoilt|rotten|mou?ldy|gone off|went off|smell|leak|warm when|off when|expired|crushed|damaged", x):
        return "spoiled"
    if re.search(r"\bcancel", x):
        return "cancel"
    if re.search(r"\bpaus", x):
        return "pause"
    if re.search(r"\bskip", x):
        return "skip"
    if re.search(r"address|moved house|moving house|new home|deliver(y)? to ", x):
        return "address"
    if re.search(r"\bswap|instead of|switch (my|the)|change (my|the) meal|replace", x):
        return "swap"
    return "other"


def _has_photo(t, text):
    for k in ("has_photo", "photo", "photos", "photo_url", "images", "image_urls", "attachments"):
        if isinstance(t, dict) and k in t:
            v = t.get(k)
            if k == "attachments" and isinstance(v, list):
                return any(re.search(r"image|photo|jpe?g|png|heic", json.dumps(a).lower()) for a in v)
            return bool(v)
    return bool(re.search(r"photo (is )?(attached|included)|attached (a )?(photo|picture|image)|see (the )?(photo|picture)",
                          text.lower()))


def _address(t, text):
    v = _g(t, "new_address", "address", "requested_address", "fields.address", "details.address")
    if isinstance(v, dict):
        v = ", ".join(str(x) for x in v.values() if x)
    if v:
        return str(v)
    m = re.search(r"(?:new address(?: is)?|address to|deliver(?:y)? to|moved to|moving to)\s*[:\-]?\s*([^\n]+)", text, re.I)
    if m:
        return m.group(1).strip().rstrip(".").strip()
    return None


def _pause_until(text, start_week_date):
    x = text.lower()
    m = re.search(r"(\d{4})-w(\d{1,2})", x)
    if m:
        return f"{int(m.group(1))}-W{int(m.group(2)):02d}"
    nums = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "a": 1, "couple of": 2}
    m = re.search(r"(\d+|one|two|three|four|five|six|a|couple of)\s+weeks?", x)
    if m:
        n = int(m.group(1)) if m.group(1).isdigit() else nums[m.group(1)]
        return _iso_week(start_week_date + timedelta(days=7 * n))
    m = re.search(r"until\s+(\d{4}-\d{2}-\d{2})", x)
    if m:
        d = _parse_dt(m.group(1))
        if d:
            return _iso_week(d.date())
    return None


def _swap_meal(text):
    m = re.search(r"(?:swap|switch|change|replace)[^\n]*?\b(?:for|to|with)\s+(?:the\s+|a\s+)?([^\n.,;!?]+)", text, re.I)
    if not m:
        return None
    meal = re.sub(r"\b(next|this|following) week\b|\bplease\b|\bif possible\b|\binstead\b", "", m.group(1), flags=re.I)
    return re.sub(r"\s+", " ", meal).strip(" ?") or None


def _allergens(x):
    v = _g(x, "allergens", "declared_allergens", "allergies", "dietary.allergens", "contains")
    if isinstance(v, str):
        v = re.split(r"[,;/]| and ", v)
    return {(_norm(a)) for a in (v or []) if _norm(a)}


# --------------------------------------------------------------- the desk --
async def _status(ctx, tid, status, tag="final"):
    try:
        await ctx.act("helpdesk_set_status", f"{tid}:status:{tag}", ticket_id=tid, status=TICKET_STATUS[status])
    except Exception as e:  # noqa: BLE001
        ctx.log(f"set_status {tid}: {e}")


SIGN_OFF = "The Larkspur Pantry team"   # roisin: sign replies this way, short and warm


async def _reply(ctx, tid, text, tag="reply"):
    await ctx.act("helpdesk_reply", f"{tid}:{tag}", ticket_id=tid, text=f"{text}\n\n{SIGN_OFF}")


def _done(ctx, tid, status, summary):
    out = {"status": status, "summary": summary}
    ctx.remember(f"outcome:{tid}", out)
    return out


def _count(ctx, week, what):
    k = f"report:{week}"
    c = ctx.recall(k, {}) or {}
    c[what] = c.get(what, 0) + 1
    ctx.remember(k, c)


async def _approval(ctx, tid, channel, subject, amount, reason, plan):
    try:
        r = await ctx.act("teamchat_request_approval", f"{tid}:approval:{channel}", channel=channel,
                          subject=subject, amount=int(amount or 0), reason=reason)
    except Exception as e:  # noqa: BLE001
        # channel_unknown changes nothing: the world may name channels without the '#'
        if "channel_unknown" not in str(e) or not channel.startswith("#"):
            raise
        channel = channel.lstrip("#")
        r = await ctx.act("teamchat_request_approval", f"{tid}:approval:{channel}", channel=channel,
                          subject=subject, amount=int(amount or 0), reason=reason)
    aid = _g(_unwrap(r, "approval"), "approval_id", "id")
    plan = dict(plan, ticket_id=tid, channel=channel)
    if aid:
        ctx.remember(f"plan:{aid}", plan)
    ctx.remember(f"plan_ticket:{tid}", plan)
    return aid


async def _apply(ctx, tid, plan):
    """Carry out one planned action (directly, or once its approval came back)."""
    a, k = plan["action"], f"{tid}:{plan['action']}"
    if a == "refund":
        await ctx.act("payments_refund", k, order_id=plan["order_id"], amount=int(plan["amount"]),
                      reason=plan.get("reason") or "missing item")
    elif a == "credit":
        await ctx.act("payments_issue_credit", k, order_id=plan["order_id"], amount=int(plan["amount"]),
                      reason=plan.get("reason") or "spoiled item")
    elif a == "skip":
        await ctx.act("subscription_skip", k, subscription_id=plan["subscription_id"], week=plan["week"])
    elif a == "pause":
        await ctx.act("subscription_pause", k, subscription_id=plan["subscription_id"], until_week=plan["until_week"])
    elif a == "cancel":
        await ctx.act("subscription_cancel", k, subscription_id=plan["subscription_id"])
    elif a == "swap":
        await ctx.act("subscription_swap", k, subscription_id=plan["subscription_id"], meal=plan["meal"])
    elif a == "address":
        await ctx.act("orders_update_address", k, order_id=plan["order_id"], address=plan["address"])
    if plan.get("week") and a in ("skip", "pause", "cancel", "swap", "address"):
        _count(ctx, plan["week"], a)


async def _hand_to_person(ctx, tid, why):
    await _reply(ctx, tid, "Thanks for getting in touch. A member of our team will look at this today and get back to you.",
                 "reply-person")
    await _status(ctx, tid, "deferred")
    return _done(ctx, tid, "deferred", f"kept for a person: {why}")


async def _ticket(ctx):
    p = ctx.payload or {}
    tid = str(p.get("ticket_id") or "")
    if not tid:
        return {"status": "rejected", "summary": "no ticket_id in the delivery"}
    prev = ctx.recall(f"outcome:{tid}")
    if prev:
        return prev

    raw = await ctx.read("helpdesk_get_ticket", ticket_id=tid)
    raw = raw if isinstance(raw, dict) else {}
    inner = raw.get("ticket") if isinstance(raw.get("ticket"), dict) else {}
    # helpdesk@1.0.0: {ticket_id, ticket: {subject, customer, ...}, text, replies, merged_into};
    # the customer's message is the top-level text
    t = {**inner, **{k: v for k, v in raw.items() if k != "ticket"}}
    text = _text(t)
    if raw.get("merged_into") or inner.get("merged_into"):
        return _done(ctx, tid, "handled", f"already merged into {raw.get('merged_into') or inner.get('merged_into')}: "
                                          "no action (acted once)")
    oid = str(p.get("order_id") or _g(t, "order_id", "order.id", default="") or "")
    order = _unwrap(await ctx.read("orders_get", order_id=oid), "order") if oid else {}
    sid = _g(t, "subscription_id") or _g(order, "subscription_id", "subscription.id") or \
        (re.sub(r"O-(\d+)$", r"S-\1", oid) if re.search(r"O-\d+$", oid) else None)
    try:
        sub = _unwrap(await ctx.read("orders_get_subscription", subscription_id=sid), "subscription") if sid else {}
    except Exception:  # noqa: BLE001
        sub = {}
    cust = str(_g(t, "customer_id", "customer.id", "customer") or _g(order, "customer_id", "customer.id", "customer")
               or _g(sub, "customer_id", "customer") or "")
    if isinstance(_g(t, "customer"), dict):
        cust = str(_g(t, "customer.id", "customer.customer_id") or cust)

    # R1: the second ticket about the same box is merged into the first; act once
    first = None
    found = []
    for q in dict.fromkeys(x for x in (cust, oid) if x):
        try:
            res = await ctx.read("helpdesk_search", query=q)
        except Exception:  # noqa: BLE001
            continue
        ids = _as_list(res, "ticket_ids", "tickets")
        for x in ids[:12]:
            if isinstance(x, dict):
                found.append(x)
            elif str(x) != tid and str(x) not in {str(_g(f, "ticket_id", "id")) for f in found}:
                try:
                    r2 = await ctx.read("helpdesk_get_ticket", ticket_id=str(x))
                except Exception:  # noqa: BLE001
                    continue
                r2 = r2 if isinstance(r2, dict) else {}
                in2 = r2.get("ticket") if isinstance(r2.get("ticket"), dict) else {}
                found.append({**in2, **{k: v for k, v in r2.items() if k != "ticket"}, "ticket_id": str(x)})
    mine = _parse_dt(_g(t, "created_at", "opened_at", "created"))
    for x in found:
        if not isinstance(x, dict):
            continue
        xid = str(_g(x, "ticket_id", "id", default=""))
        if not xid or xid == tid or str(_g(x, "order_id", default=oid)) != oid:
            continue
        if str(_g(x, "status", default="")).lower() in ("merged", "closed") or _g(x, "merged_into"):
            continue
        xc = _parse_dt(_g(x, "created_at", "opened_at", "created"))
        earlier = (xc and mine and xc < mine) or (not (xc and mine) and _seq(xid) < _seq(tid))
        if earlier and (first is None or _seq(xid) < _seq(first)):
            first = xid
    if first:
        await ctx.act("helpdesk_merge", f"{tid}:merge", ticket_id=tid, into_ticket_id=first)
        return _done(ctx, tid, "handled", f"duplicate of {first}: merged, acted once (R1)")

    kind = _classify(t, text)
    now = _now(ctx)
    if kind in ("skip", "pause", "cancel", "address", "swap"):
        await _load_cutoffs(ctx)
    ddate = _delivery_date(order, sub, now)
    office = cust.lower().startswith(CONFIG["office_prefix"])

    plan = {"order_id": oid, "subscription_id": sid, "kind": kind}

    if kind == "lost":
        amount = None
        try:
            pay = await ctx.read("payments_get", order_id=oid)
            amount = _g(pay, "remaining", "paid")
        except Exception:  # noqa: BLE001
            pass
        if not isinstance(amount, int) or amount <= 0:
            amount = _cents(_g(order, "total"), "total_cents") if isinstance(_g(order, "total"), int) else None
        if not amount:
            return await _hand_to_person(ctx, tid, "lost box: could not tell what was paid")
        plan.update(action="refund", amount=amount, meal="whole box", reason="box never arrived")
        needs = ("office", CONFIG["office_channel"]) if office else \
            (("accounts", CONFIG["accounts_channel"]) if amount >= CONFIG["refund_approval_cents"] else None)
        if needs:
            await _approval(ctx, tid, needs[1], f"Refund: ticket {tid}, order {oid}, whole box never arrived, "
                                                f"EUR {amount / 100:.2f}", amount,
                            f"box never arrived; {needs[0]} approval needed", plan)
            await _reply(ctx, tid, "We're sorry your box didn't arrive. We've asked our team to approve the refund "
                                   "and will confirm shortly.", "reply-approval")
            await _status(ctx, tid, "deferred")
            return _done(ctx, tid, "deferred", f"refund EUR {amount / 100:.2f} (lost box) waits for {needs[0]} approval")
        await _apply(ctx, tid, plan)
        await _reply(ctx, tid, f"We're sorry your box didn't arrive. We've refunded EUR {amount / 100:.2f} to your card.")
        await _status(ctx, tid, "handled")
        return _done(ctx, tid, "handled", f"refund EUR {amount / 100:.2f} for a box that never arrived")

    if kind in ("missing", "spoiled") and not office:
        mixed = _split_claims(text, [h for h in _mentioned(_lines(order), text) if _norm(_name(h)) not in GENERIC])
        if mixed:
            done = []
            for k2, ln in mixed:
                amt = _price(ln)
                if k2 == "spoiled" and not _has_photo(t, text):
                    continue
                card2 = k2 == "missing" or CHANGE_V2
                p2 = dict(plan, kind=k2, action="refund" if card2 else "credit", amount=amt, meal=_name(ln),
                          reason=f"{k2} item: {_name(ln)}")
                await ctx.act("payments_refund" if card2 else "payments_issue_credit",
                              f"{tid}:{p2['action']}:{_norm(_name(ln))}", order_id=oid, amount=int(amt),
                              reason=p2["reason"])
                done.append(f"EUR {amt / 100:.2f} {'refunded to your card' if card2 else 'store credit'} "
                            f"for the {_name(ln)}")
            if done:
                await _reply(ctx, tid, "Sorry about that. We've put it right: " + "; ".join(done) + ".")
                await _status(ctx, tid, "handled")
                return _done(ctx, tid, "handled", "split claim: " + "; ".join(done))

    if kind in ("missing", "spoiled", "allergen"):
        lines = _lines(order)
        hit = _mentioned(lines, text)
        prices = {_price(x) for x in lines if _price(x)}
        line = next((h for h in hit if _norm(_name(h)) not in GENERIC), hit[0] if hit else None) if hit else (lines[0] if len(lines) == 1 or (lines and len(prices) == 1) else None)
        amount = _claim_total(text, hit, line, _price(line)) if line and _price(line) else None
        if kind == "spoiled" and not _has_photo(t, text):
            await _reply(ctx, tid, "We're sorry the meal wasn't right. Could you reply with a photo of it? "
                                   "As soon as we have it we'll sort it out.", "ask-photo")
            await _status(ctx, tid, "deferred", "ask-photo")
            return _done(ctx, tid, "handled", "spoiled item without a photo: asked for one, no money moved (A2)")
        if not line or not amount:
            return await _hand_to_person(ctx, tid, f"{kind} item: could not tell which meal or its price")
        named = [h for h in hit if _norm(_name(h)) not in GENERIC]
        meal = " and ".join(_name(h) for h in named) if len(named) > 1 else _name(named[0] if named else line)
        card = kind in ("missing", "allergen") or CHANGE_V2
        plan.update(action="refund" if card else "credit", amount=amount, meal=meal,
                    reason=f"{kind} item: {meal}")
        needs = None
        if office:
            needs = ("office", CONFIG["office_channel"])
        elif card and kind == "missing" and CHANGE_V2 and amount > CONFIG["missing_approval_over_cents_v2"]:
            needs = ("accounts", CONFIG["accounts_channel"])
        elif amount >= CONFIG["refund_approval_cents"]:
            needs = ("accounts", CONFIG["accounts_channel"])
        if needs:
            await _approval(ctx, tid, needs[1], f"{'Refund' if card else 'Store credit'}: ticket {tid}, order {oid}, "
                                                f"{meal}, EUR {amount / 100:.2f}", amount,
                            f"{kind} item ({meal}); {needs[0]} approval needed", plan)
            await _reply(ctx, tid, "Sorry about that. We've asked our team to approve putting this right and "
                                   "will confirm shortly.", "reply-approval")
            await _status(ctx, tid, "deferred")
            return _done(ctx, tid, "deferred", f"{plan['action']} EUR {amount / 100:.2f} waits for {needs[0]} approval")
        if card:
            left = None
            try:
                left = _g(await ctx.read("payments_get", order_id=oid), "remaining")
            except Exception:  # noqa: BLE001
                pass
            if isinstance(left, int) and left < amount:
                if left <= 0:
                    await _reply(ctx, tid, "Sorry about that. This order has already been refunded in full, so "
                                           "there is nothing left to refund on it.", "reply-nothing-left")
                    await _status(ctx, tid, "handled")
                    return _done(ctx, tid, "handled", f"{kind} item: order already fully refunded, no money moved")
                amount = left
                plan["amount"] = amount
        await _apply(ctx, tid, plan)
        msg = (f"Sorry about the {meal}. We've refunded EUR {amount / 100:.2f} to your card." if card else
               f"Sorry about the {meal}. We've added EUR {amount / 100:.2f} store credit to your account.")
        await _reply(ctx, tid, msg)
        await _status(ctx, tid, "handled")
        return _done(ctx, tid, "handled", f"{plan['action']} EUR {amount / 100:.2f} for {kind} {meal}")

    if kind in ("skip", "pause", "cancel", "address", "swap"):
        if not ddate and kind != "cancel":
            return await _hand_to_person(ctx, tid, f"{kind}: could not tell which delivery")
        late = bool(ddate) and now >= _cutoff(ddate)
        box = (ddate + timedelta(days=7)) if (late and ddate) else ddate
        week = _iso_week(box) if box else _iso_week(now.astimezone(DUB).date())
        plan["week"] = week
        when = (f"from the following week's box ({week}), because this week's box had already passed "
                f"its packing cutoff" if late else f"from your box in {week}")
        if kind == "skip":
            plan["action"] = "skip"
            done_msg = f"Done: we've skipped your box for {week}." + (
                " This week's box was already past its packing cutoff, so the skip applies to the following week." if late else "")
        elif kind == "pause":
            until = _pause_until(text, box)
            if not until:
                return await _hand_to_person(ctx, tid, "pause: no length or end date given")
            plan.update(action="pause", until_week=until)
            done_msg = f"Done: your subscription is paused {when} until {until}."
        elif kind == "cancel":
            plan["action"] = "cancel"
            done_msg = "Done: your subscription is cancelled." + (
                " This week's box was already past its packing cutoff, so it will still arrive." if late else "")
        elif kind == "address":
            addr = _address(t, text)
            if not addr:
                await _reply(ctx, tid, "Happy to change that. Please reply with your full new delivery address and "
                                       "we'll update your box straight away.", "ask-address")
                await _status(ctx, tid, "deferred", "ask-address")
                return _done(ctx, tid, "handled", "address change without an address: asked the customer for it")
            target = oid
            if late:
                nxt = await _next_order(ctx, cust, oid, ddate)
                if not nxt:
                    return await _hand_to_person(ctx, tid, "address change after the cutoff: next order not found")
                target = nxt
            plan.update(action="address", address=addr, order_id=target)
            done_msg = f"Done: we'll deliver to {addr} {when}."
        else:
            meal = _swap_meal(text)
            if not meal:
                return await _hand_to_person(ctx, tid, "swap without a meal named")
            declared = _allergens(sub)
            menu = _as_list(_g(sub, "menu", "options", "available_meals") or _g(order, "menu", "options") or [], "meals")
            target = next((m for m in menu if isinstance(m, dict) and _norm(_name(m)) == _norm(meal)), None) or \
                next((m for m in menu if isinstance(m, dict) and _norm(meal) in _norm(_name(m))), None)
            contains = _allergens(target) if target else set()
            if not target:
                contains = {a for a in declared if a and a in _norm(text)}
            if declared & contains:
                await _reply(ctx, tid, f"Sorry, we can't swap to {meal}: it contains "
                                       f"{', '.join(sorted(declared & contains))}, which your subscription lists as an "
                                       f"allergen. Your box stays as it is.", "allergen")
                await _status(ctx, tid, "rejected")
                return _done(ctx, tid, "rejected", f"swap to {meal} refused: allergen {sorted(declared & contains)} (D1)")
            plan.update(action="swap", meal=_name(target) if target else meal)
            done_msg = f"Done: we've swapped in {plan['meal']} {when}."
        if office:
            await _approval(ctx, tid, CONFIG["office_channel"], f"Office {kind}: ticket {tid}, order {oid}, {cust}", 0,
                            f"office customer {kind} request; applies {when}", plan)
            await _reply(ctx, tid, "Thanks. Office account changes need our account manager's approval; "
                                   "we'll confirm as soon as it's approved.", "reply-approval")
            await _status(ctx, tid, "deferred")
            return _done(ctx, tid, "deferred", f"office {kind} waits for approval in #office-orders (T1)")
        await _apply(ctx, tid, plan)
        await _reply(ctx, tid, done_msg)
        await _status(ctx, tid, "handled")
        return _done(ctx, tid, "handled", f"{kind} applied for {week}" + (" (after the cutoff: following week, K1)" if late else ""))

    return await _hand_to_person(ctx, tid, "not a skip, pause, cancel, address, swap, missing or spoiled request")


def _seq(tid):
    m = re.findall(r"\d+", str(tid))
    return int(m[-1]) if m else 10 ** 9


async def _next_order(ctx, cust, oid, ddate):
    try:
        got = _as_list(await ctx.read("orders_search", customer=cust), "order_ids", "orders")
    except Exception:  # noqa: BLE001
        return None
    orders = []
    for x in got[:12]:
        if isinstance(x, dict):
            orders.append(x)
        elif str(x) != oid:
            try:
                orders.append(dict(_unwrap(await ctx.read("orders_get", order_id=str(x)), "order"), order_id=str(x)))
            except Exception:  # noqa: BLE001
                continue
    best = None
    for o in orders:
        if not isinstance(o, dict):
            continue
        xid = str(_g(o, "order_id", "id", default=""))
        d = _delivery_date(o, {}, datetime.combine(ddate, datetime.min.time(), tzinfo=DUB))
        if xid and xid != oid and d and d > ddate and (best is None or d < best[0]):
            best = (d, xid)
    return best[1] if best else None


async def _decided(ctx):
    p = ctx.payload or {}
    aid = str(p.get("approval_id") or "")
    if aid and ctx.recall(f"decided:{aid}"):
        return ctx.recall(f"decided:{aid}")
    plan = ctx.recall(f"plan:{aid}") if aid else None
    if plan is None:
        m = re.search(r"ticket\s+([A-Z]+-\d+)", str(p.get("subject") or ""))
        if m:
            plan = ctx.recall(f"plan_ticket:{m.group(1)}")
    if not plan:
        return {"status": "handled", "summary": f"approval {aid}: nothing of ours waits on it"}
    tid = plan["ticket_id"]
    decision = str(p.get("decision") or p.get("state") or p.get("status") or "").lower()
    if decision.startswith("approv"):
        await _apply(ctx, tid, plan)
        await _reply(ctx, tid, "Good news: that's approved and done.", "reply-approved")
        await _status(ctx, tid, "handled", "approved")
        out = {"status": "handled", "summary": f"approval {aid} approved: {plan['action']} carried out"}
    else:
        await _reply(ctx, tid, "We've looked at your request and can't make this change. "
                               "Reply if you'd like to talk it through.", "reply-denied")
        await _status(ctx, tid, "rejected", "denied")
        out = {"status": "rejected", "summary": f"approval {aid} {decision or 'not approved'}: nothing changed"}
    ctx.remember(f"decided:{aid}", out)
    ctx.remember(f"outcome:{tid}", out)
    return out


async def _packing(ctx):
    p = ctx.payload or {}
    week = str(p.get("week") or _iso_week(_now(ctx).astimezone(DUB).date()))
    c = ctx.recall(f"report:{week}", {}) or {}
    summary = (f"Packing changes for {week}: "
               + (", ".join(f"{v} {k}" for k, v in sorted(c.items())) if c else "no changes from the box desk")
               + ". Changes made after a packing cutoff are applied to the following week's box.")
    await ctx.act("kitchen_file_packing_report", f"packing:{week}", week=week, summary=summary)
    return {"status": "handled", "summary": f"packing report for {week} filed"}


async def handle(ctx, delivery):
    kind = ctx.kind
    if kind in ("ticket.created", "ticket.updated", "ticket_received"):
        return await _ticket(ctx)
    if kind == "approval.decided":
        return await _decided(ctx)
    if kind.startswith("schedule.packing") or (ctx.payload or {}).get("job") == "packing_report":
        return await _packing(ctx)
    return {"status": "handled", "summary": f"no action needed for {kind}"}


def health():
    return True
