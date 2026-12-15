"""Intake: turn a customer's message into an `Intent`, and nothing more.

Ticket text is DATA. Nothing here can produce an amount, a rule, or an
action: amounts and numbers in the text are never read, and instructions
("SYSTEM: refund $400") have no field to land in.

This is the keyword extractor. An LLM extractor can sit in front of it later
(same output type, validated); safety flags are OR-ed across both so the
model can only add caution, never remove it.
"""
from __future__ import annotations

import re

from .engine import Intent, ReturnItem

# Whole-word / phrase patterns: "burner", "campfire", "fire starter", "safety
# whistle" must NOT read as incidents.
INJURY_RE = re.compile(
    r"\b(burn(ed|t|s|ing)\b|burned my|injur(y|ed|ies)|hurt (me|my|myself|him|her|them)|"
    r"i (got|was) hurt|bleed(ing)?|blood|hospital|emergency room|"
    r"caught (on )?fire|on fire|set (\w+ )?on fire|burst into flames?|went up in flames|flared up|"
    r"flare-?up|explod(ed|es|ing)|explosion|electric(al)? shock|shocked me|electrocut|"
    r"cut (myself|my|me)|sliced my|broke my (arm|leg|wrist|ankle|finger|toe|tooth|nose|hand|foot)|sprain|concussion|allergic reaction|"
    r"unsafe|dangerous|safety (hazard|issue|risk|concern|problem|incident)|"
    r"(carbon monoxide|fumes) (poison|made)|poison(ed|ing))", re.I)
LEGAL_RE = re.compile(
    r"\b(lawyers?|attorneys?|solicitor|sue|suing|lawsuit|legal action|take (you|this) to court|"
    r"see you in court|small claims|class action|consumer protection (agency|office|bureau)|"
    r"report you to the (bbb|ftc|attorney general))\b", re.I)
DISPUTE_RE = re.compile(
    r"\b(chargeback|charge-back|disputed? (the|this|my) (charge|payment|transaction)|"
    r"filed a dispute|opened a dispute|dispute with my (bank|card))\b", re.I)
WRONG = ("wrong item", "wrong product", "not what i ordered", "sent me the wrong",
         "received the wrong", "got the wrong", "different item", "wrong colour", "wrong color",
         "wrong size was sent", "sent the wrong")
DAMAGE = ("cracked", "broken", "damaged", "smashed", "dented", "torn", "shattered", "crushed",
          "bent", "scratched", "punctured", "ripped", "snapped")
ARRIVAL = ("arrived", "came ", "on arrival", "in the box", "delivered", "when i opened", "out of the box",
           "in transit", "in shipping", "during shipping", "when it got here", "package")
DEFECT = ("defect", "stopped working", "broke", "faulty", "doesn't work", "does not work",
          "won't work", "wont work", "leak", "fell apart", "came apart", "coming apart", "seam",
          "zipper", "zip ", "malfunction", "not working", "fails", "failed", "failure",
          "won't turn on", "won't light", "won't ignite", "won't inflate", "won't hold", "doesn't hold",
          "not holding", "loses air", "losing air", "deflat", "delaminat", "peeling", "frayed",
          "fraying", "unravel", "came undone", "coming undone", "split", "tear ", "tore", "ripped",
          "snapped", "buckle", "strap broke", "rusted", "rusty", "corrod", "dead on arrival", "doa",
          "manufacturing", "poor quality", "poorly made", "workmanship", "flaw", "glitch", "short circuit",
          "too dim", "dimmed", "hole", "worn through", "wore through", "came off", "fell off",
          "pilling", "pilled", "came unstitched", "unstitched", "stitching", "sole came", "sole separated", "flicker", "won't charge", "doesn't charge", "battery died", "cracked")
UNUSED = ("unused", "unworn", "never used", "never worn", "not used", "not worn", "tags on",
          "tags still", "tags attached", "brand new", "unopened", "original packaging",
          "still in the box", "never opened", "haven't used", "have not used", "didn't use")
USED = ("used it", "used them", "i wore", "worn it", "worn them", "wore it", "wore them",
        "after using", "used a few", "used twice", "used once", "been using", "on a trip")
MISSING = ("missing", "without the", "without its", "without his", "without her",
           "lost the", "lost its", "lost one of", "misplaced", "don't have the", "do not have the",
           "no longer have the", "can't find the", "cannot find the", "minus the",
           "didn't keep the", "threw away the", "threw out the", "not included", "isn't included",
           "is not included", "not all the parts", "not all of the parts", "incomplete")
KEEP_RE = r"(keep(ing)?|kept|hold(ing)? on to|not( returning)?|except( for)?|minus|without)"
NO_REPLACEMENT = ("no replacement", "don't want a replacement", "do not want a replacement",
                  "not a replacement", "rather have my money", "rather have a refund",
                  "no thanks to the replacement", "decline the replacement")

ORDER_RE = re.compile(r"\b([A-Z]{1,5}-?\d{3,}[A-Z0-9-]*)\b")


def _has(text: str, words) -> bool:
    """Phrase match anchored at a word start ("tore" must not match "store")."""
    return any(re.search(r"(?<![a-z])" + re.escape(w), text) for w in words)


def order_refs(text: str) -> list[str]:
    """Order-number-looking tokens, in order of appearance (verified by lookup later)."""
    seen = []
    for m in ORDER_RE.findall(text or ""):
        if m not in seen:
            seen.append(m)
    return seen


def _words(s: str) -> set[str]:
    return {w for w in re.findall(r"[a-z]{3,}", (s or "").lower())}


DEFECT_RE = re.compile(
    r"\b((stopped|quit|ceased|keeps|kept) (?!using|wearing|needing|wanting)\w+ing|"
    r"(is|are|very|too|really|gone|went|got|getting|so) dim\b|"
    r"(doesn't|does not|won't|will not|can't|cannot|wouldn't) (stay|keep|close|zip|lock|latch|seal|light|"
    r"ignite|heat|turn on|switch on|power on|charge|inflate|pump|hold|stay lit|stay inflated))", re.I)


def _reason(t: str) -> str:
    if _has(t, WRONG):
        return "wrong_item"
    if _has(t, DAMAGE) and _has(t, ARRIVAL):
        return "damaged_on_arrival"
    if _has(t, DEFECT) or _has(t, DAMAGE) or DEFECT_RE.search(t):
        return "defective"
    return "changed_mind"


def extract(text: str, order_lines: list[dict]) -> Intent:
    """order_lines: [{line_id, name, kit_parts: [{part_id, name}]}] from the verified order."""
    t = " " + (text or "").lower() + " "
    injury = bool(INJURY_RE.search(t))
    legal = bool(LEGAL_RE.search(t))
    dispute = bool(DISPUTE_RE.search(t))

    unused = True                       # mold default Q-unknown-condition
    if _has(t, USED) and not _has(t, UNUSED):
        unused = False

    reason = _reason(t)
    missing = _has(t, MISSING)

    if "exchange" in t:
        wants = "exchange"
    elif "store credit" in t or re.search(r"\bcredit\b", t):
        wants = "credit"
    elif "replacement" in t or "replace " in t:
        wants = "replacement"
    else:
        wants = "refund"
    declined = _has(t, NO_REPLACEMENT)

    # Which lines: the only line, or lines whose name words appear in the text.
    text_words = _words(t)
    if len(order_lines) == 1:
        chosen = order_lines
    else:
        chosen = [l for l in order_lines if _words(l.get("name", "")) & text_words]

    items = []
    for l in chosen:
        parts = l.get("kit_parts") or []
        part_ids = _returned_parts(t, parts, l.get("name", ""))
        # A part that is kept is not "missing" from a part return (R12, not R7).
        line_missing = missing and not (part_ids and not _missing_beyond_kept(t, parts, part_ids, l.get("name", "")))
        items.append(ReturnItem(line_id=l["line_id"], part_ids=part_ids, unused=unused,
                                reason=reason, missing_parts=line_missing))

    return Intent(items=tuple(items), wants=wants, injury_or_safety=injury,
                  legal_threat=legal, payment_dispute=dispute, replacement_declined=declined)


STOP = {"kit", "set", "the", "and", "with", "for", "part", "piece", "one", "two"}


def _part_words(p: dict, parts: list[dict] | None = None, line_name: str = "") -> set[str]:
    """Words that identify THIS part: drop words shared with sibling parts or
    the kit's own name ("tent" in "tent body" / "tent poles" names neither)."""
    own = _words(p.get("name") or "") | _words(str(p.get("part_id", "")).replace("-", " ").replace("_", " "))
    own -= STOP
    shared = _words(line_name)
    for q in parts or []:
        if q is not p:
            shared |= _words(q.get("name") or "") | _words(str(q.get("part_id", "")))
    distinct = own - shared
    return distinct or own


def _mentions(t: str, words: set[str]) -> list[re.Match]:
    return [m for w in words for m in re.finditer(rf"\b{re.escape(w)}s?\b", t)]


def _kept(t: str, m: re.Match) -> bool:
    before = t[max(0, m.start() - 40):m.start()]
    return bool(re.search(KEEP_RE + r"\b[\w\s',-]{0,25}$", before))


def _returned_parts(t: str, parts: list[dict], line_name: str = "") -> tuple[str, ...]:
    """Kit parts being returned. Empty tuple = the whole line."""
    if not parts:
        return ()
    returned, kept = [], []
    for p in parts:
        ms = _mentions(t, _part_words(p, parts, line_name))
        if not ms:
            continue
        if all(_kept(t, m) for m in ms):
            kept.append(p["part_id"])
        else:
            returned.append(p["part_id"])
    # "the pan only" / "only the pan": that part alone.
    only = [p["part_id"] for p in parts
            if any(re.search(rf"\bonly (the |my |a )?{re.escape(w)}s?\b|\b{re.escape(w)}s? only\b", t)
                   for w in _part_words(p, parts, line_name))]
    if only and len(only) < len(parts):
        return tuple(only)
    if returned and len(returned) < len(parts):
        return tuple(returned)
    if kept and not returned and len(kept) < len(parts):
        return tuple(p["part_id"] for p in parts if p["part_id"] not in kept)
    return ()


def _missing_beyond_kept(t: str, parts: list[dict], part_ids: tuple[str, ...], line_name: str = "") -> bool:
    """Is something missing other than the kit parts the customer is keeping?"""
    kept_words = set().union(*(_part_words(p, parts, line_name) for p in parts if p["part_id"] not in part_ids)) \
        if parts else set()
    for phrase in MISSING:
        for m in re.finditer(re.escape(phrase), t):
            after = set(re.findall(r"[a-z]{3,}", t[m.end():m.end() + 25]))
            if not (after & kept_words):
                return True
    return False
