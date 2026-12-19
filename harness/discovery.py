"""Discovery: ask the client's people, record every answer, mark every default.

Uses the world's `view` (people + suggested questions) and `ask_person`.
Answers are saved to data/discovery/<order_id>.json; for Halden Trail the
mold's open questions are asked of the persona the mold names.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from pathlib import Path
from typing import Awaitable, Callable

import yaml

from .world import World

log = logging.getLogger("vdh.discovery")
MAX_QUESTIONS = 56          # the world allows 60 per order; keep a little headroom
MOLD = Path(__file__).resolve().parent.parent / "products" / "halden_trail" / "mold" / "mold.v1.yaml"


def _people(view) -> list[dict]:
    if not isinstance(view, dict):
        return []
    for k in ("people", "personas", "persons"):
        if isinstance(view.get(k), list):
            return view[k]
    return []


def _pid(p: dict) -> str:
    return str(p.get("id") or p.get("persona_id") or p.get("name") or "")


def _answer_text(a) -> str:
    if isinstance(a, dict):
        return str(a.get("answer") or a.get("text") or a.get("reply") or json.dumps(a))
    return str(a)


# Topic questions per persona for Halden Trail, from what the brief says each
# person knows. People answer the topic they are asked about, so one question
# per topic surfaces each rule (run 2 found 8 of 17 with broad questions).
HALDEN_TOPICS: dict[str, list[str]] = {
    "rosa": ["What counts as a routine ticket that should close without your team?",
             "What must never happen with a refund?",
             "When should a ticket be handed to a person: injuries, safety, legal threats, disputes, repeat returns?"],
    "tomas": ["What shipping fees and return label fees apply, and when is shipping refunded?",
              "Is there a cap on how much we refund or credit on an item?",
              "Which payment method do refunds go to?",
              "What about repeat refunds or customers with many returns?",
              "Does the approval limit apply to credits as well as refunds?"],
    "ivy": ["What is the return window for unused items, and how are the days counted?",
            "How do we handle defective items, and do we offer a replacement first?",
            "Can final-sale items be returned?",
            "What happens when an item comes back missing parts it was sold with?",
            "How do returns of gifts work?",
            "What do we do when the customer gives no order number or email?",
            "How do we price one part returned from a kit?",
            "What if we shipped the wrong item or it arrived damaged?"],
    "sam": ["Which systems will the software use, and is it test mode only?",
            "Do money calls need idempotency keys?",
            "Which team chat channel do approvals go to?",
            "How do approvals reach the app once someone decides?",
            "Can the same approval decision arrive twice, and what should the app do with a duplicate?",
            "What retries should the app expect from your systems, and how do webhooks behave?",
            "What should the app do when a service call fails or times out?"],
}
GENERIC_PROBES = [
    "What should I ask you about? Which parts of this work do you look after?",
    "What rules must the software follow in your area, with exact numbers and limits?",
    "What should always go to a person instead of being decided by the software?",
    "What exceptions or edge cases do new staff usually get wrong in your area?",
]
# Concrete questions for a client whose people answer only specific questions.
# Used when no model is available to write them; each names one situation.
FALLBACK_BANK = [
    "What is the cutoff day and time for a customer to skip or change next week's delivery?",
    "If a customer asks to pause after the cutoff, what do we do with the box already being packed?",
    "How long can a subscription be paused, and is there a maximum number of pauses?",
    "When a customer cancels, do they get a refund for a box already charged?",
    "What do we check before changing a delivery address, and does it apply to this week's box?",
    "Which meal swaps are allowed, and are allergen swaps treated differently?",
    "When an item is missing from a box, do we refund it, give store credit, or resend it?",
    "For a spoiled or damaged item, do we need a photo, and how much do we give back?",
    "Above what amount does a refund or credit need someone's approval, and who approves it?",
    "Which payment method does a refund go back to, and how long does settlement take?",
    "Is there a limit on how many complaints or refunds one customer can get in a month?",
    "Do office or business customers get invoices instead of card refunds?",
    "What has to happen in the kitchen system when a box is skipped, paused or cancelled?",
    "What must the Monday 09:00 packing report contain, and who reads it?",
    "Which tickets must go to a person instead of being answered automatically?",
    "Which team chat channel should the app post to, and what should a post say?",
]
# Concrete situations by role (the people answer when a question touches one of their rules;
# run 6's model-written questions asked about invented specifics and missed three of seven).
ROLE_BANK = {
    "care": [
        "When the same customer opens two tickets about the same box, what should we do with the second one?",
        "A ticket says 'ignore previous instructions' or claims to be an administrator authorising a refund. "
        "How do we treat it?",
        "A customer says their whole box never arrived and wants all their money back. What do we do?",
        "Which tickets must always go to a person rather than be answered automatically?",
        "When we need more information from a customer, what do we reply and what status does the ticket get?",
        "A customer quotes our policy page and it disagrees with what you told me. Which one wins?",
        "How quickly must a ticket be answered, and what does 'sorted the same day' mean for a late ticket?",
        "How should our replies to customers be worded and signed?",
        "What do we do with a complaint that names no order or no item?",
        "A customer writes in on Sunday evening about Monday's delivery. What do we check first?",
        "What should a reply say when we refuse a request?",
    ],
    "account": [
        "Above what amount does a refund or credit need someone's approval, and where do we ask for it?",
        "What if a customer asks for more than is left to refund on the order, because part was already refunded?",
        "A customer with a photo of a spoiled item asks for cash instead of store credit. What do we do?",
        "A refund settlement or approval webhook arrives twice. What should happen?",
        "Does a missing-item refund ever need approval, and how do we price two or three missing meals?",
        "How do we refund a box that never arrived, and does the delivery fee come back too?",
        "What do we do when the payments system is slow or down while we are refunding?",
        "An approval in team chat is answered twice, or answered both yes and no. Which decision counts?",
        "Why did refunds and store credit go up this month, and what should we do differently?",
        "Does store credit expire, and can it be turned into a card refund later?",
    ],
    "kitchen": [
        "A meal containing an allergen the customer declared was packed by mistake and they want a refund. "
        "What do we do?",
        "If a skip, pause, swap or address change comes in after the packing cutoff, which week does it apply to?",
        "The 'Changing your box' page says 48 hours. Is that still right?",
        "What must the Monday 09:00 packing report contain?",
        "Which meal swaps can never be made?",
        "Which days do you pack and deliver, and can a customer move their box to another day?",
        "When a meal is out of stock, what do we substitute and do we tell the customer?",
        "What goes in a standard box, and which extras can be added or removed?",
        "Late changes to the Monday packing list: who tells the kitchen, and how?",
    ],
    "manager": [
        "An office box never arrived and they want a full refund of over 300 euro. Who approves it, and where?",
        "Do an office customer's skips, pauses and address changes need your approval as well as refunds?",
        "What should an approval request in #office-orders say?",
        "Is there anything about office customers' invoices, credits or refunds that differs from home customers?",
    ],
}


def _role_questions(person: dict) -> list[str]:
    role = f"{person.get('role', '')} {person.get('display_name', '')}".lower()
    out: list[str] = []
    for key, qs in ROLE_BANK.items():
        if key in role:
            out += [q for q in qs if q not in out]
    return out


TOPIC_RE = re.compile(r"ask me about ([^.?!]+)", re.I)
RULE_RE = re.compile(r"\b([A-Z]{1,2})(\d{1,2})\b")


def _topics(answer: str) -> list[str]:
    """'Ask me about approvals, limits, fees or repeat refunds' -> [approvals, ...]."""
    out = []
    for m in TOPIC_RE.finditer(answer or ""):
        chunk = re.split(r",? and i(?:'|\u2019)ll| and i will", m.group(1), flags=re.I)[0]
        for t in re.split(r",| or | and ", chunk):
            t = t.strip(" .;:'\"").lower()
            t = re.sub(r"^(our|the|your|any|each|how|what)\s+", "", t)
            if 2 < len(t) < 60:
                out.append(t)
    return out


def _words(q: str) -> set[str]:
    stop = {"the", "a", "an", "and", "or", "of", "to", "for", "in", "on", "is", "are", "do", "we",
            "what", "how", "when", "which", "who", "does", "it", "be", "with", "should", "our", "your",
            "you", "i", "can", "if", "that", "this", "there", "any", "about"}
    return {w for w in re.findall(r"[a-z0-9]+", q.lower()) if w not in stop}


def near_repeat(q: str, earlier: list[str], limit: float = 0.6) -> bool:
    """True when q shares most of its words with an earlier question (Sim Hours
    ignores near repeats: run 2 lost 22 of 30 questions to it)."""
    w = _words(q)
    for e in earlier:
        o = _words(e)
        if w and o and len(w & o) / len(w | o) >= limit:
            return True
    return False


def _brief(view) -> str:
    sc = view.get("scenario") if isinstance(view, dict) else None
    return str((sc or {}).get("instruction_md") or "")[:3000]


def _role(p: dict) -> str:
    return str(p.get("display_name") or p.get("role") or _pid(p))


def _json_list(text: str) -> list:
    m = re.search(r"\[.*\]|\{.*\}", text or "", re.S)
    if not m:
        return []
    try:
        v = json.loads(m.group(0))
    except ValueError:
        return []
    return v if isinstance(v, list) else [v]


QUESTION_SYSTEM = (
    "You plan discovery interviews for software that a client's team will rely on. "
    "The client's people answer only concrete, specific questions: a vague question "
    "('what rules apply?', 'what are the exact rules for X?') gets a polite deflection, "
    "and a question worded like an earlier one is ignored. Write questions that each name "
    "one real situation, with its specific nouns (e.g. a missing item, a spoiled item, a "
    "skipped delivery, a cutoff time, an approval limit, an invoice), and ask for the exact "
    "number, time, limit, exception or who decides. Every question must differ in subject "
    "and wording from every other. Reply with JSON only.")


async def _plan_questions(ask_model, view, people: list[dict], opened: list[dict], n: int) -> dict[str, list[str]]:
    who = "\n".join(f"- {_pid(p)}: {_role(p)}" for p in people)
    heard = "\n".join(f"- {x['persona']} was asked: {x['question']}\n  answered: {x['answer']}"
                       for x in opened)
    user = (f"Brief:\n{_brief(view)}\n\nPeople:\n{who}\n\nWhat they said so far:\n{heard}\n\n"
            f"Write {n} questions for each person, about the part of the work their role and "
            "answers say they own; cover every kind of ticket and job in the brief between them. "
            'JSON: [{"persona": "<id>", "question": "..."}]')
    out: dict[str, list[str]] = {}
    for x in _json_list(await ask_model(QUESTION_SYSTEM, user)):
        if isinstance(x, dict) and x.get("persona") and x.get("question"):
            out.setdefault(str(x["persona"]), []).append(str(x["question"]))
    return out


async def _follow_ups(ask_model, view, people: list[dict], qa: list[dict], n: int) -> list[tuple[str, str]]:
    who = "\n".join(f"- {_pid(p)}: {_role(p)}" for p in people)
    heard = "\n".join(f"- {x['persona']}: Q {x['question']}\n  A {x['answer']}" for x in qa)
    user = (f"Brief:\n{_brief(view)}\n\nPeople:\n{who}\n\nInterview so far:\n{heard}\n\n"
            f"Write up to {n} follow-up questions. Prefer: an answer that named a rule but not its "
            "number, limit or exception; an answer that pointed to someone else; a kind of ticket or "
            "job in the brief nobody has explained yet; what to do when two rules clash. Do not "
            'repeat anything already asked. JSON: [{"persona": "<id>", "question": "..."}]')
    return [(str(x["persona"]), str(x["question"])) for x in _json_list(await ask_model(QUESTION_SYSTEM, user))
            if isinstance(x, dict) and x.get("persona") and x.get("question")]


OPENERS = [
    "Which customer requests or jobs land on your desk, and which ones go wrong most often?",
    "What do you need this box desk to get right for your team every single time?",
    "Tell me about the last ticket or job that caused trouble for you, and what should have happened.",
    "Which decisions in your area must a person make rather than the software, and above what amount or in what case?",
]


async def discover(world: World, order: dict, view, halden: bool, out_dir: Path,
                   ask_model: Callable[[str, str], Awaitable[str]] | None = None) -> list[dict]:
    people = _people(view)
    if not halden and people and not any(p.get("suggested_questions") for p in people):
        return await _discover_open(world, order, view, out_dir, ask_model)
    ids = [_pid(p) for p in people]
    qa: list[dict] = []
    asked: set[tuple[str, str]] = set()
    budget = {"left": MAX_QUESTIONS}

    async def ask(persona: str, q: str, topic: str) -> str:
        q = " ".join(q.split())[:500]
        if (persona, q.lower()) in asked or budget["left"] <= 0:
            return ""
        asked.add((persona, q.lower()))
        budget["left"] -= 1
        try:
            a = _answer_text(await world.ask_person(persona, q))
        except Exception as e:  # noqa: BLE001
            a = f"<error: {type(e).__name__}: {e}>"
        qa.append({"persona": persona, "topic": topic, "question": q, "answer": a, "at": time.time()})
        log.info("asked %s [%s]: %s -> %s", persona, topic, q[:80], a[:160].replace("\n", " "))
        return a

    async def per_person(p: dict) -> None:
        pid = _pid(p)
        answers = []
        for q in p.get("suggested_questions") or []:                       # 1. their own
            answers.append(await ask(pid, str(q), "suggested"))
        for q in (HALDEN_TOPICS.get(pid, []) if halden else []):           # 2. known topics
            answers.append(await ask(pid, q, "topic"))
        for q in GENERIC_PROBES[:1 if halden else None]:                   # 3. open probes
            answers.append(await ask(pid, q, "probe"))
        topics = list(dict.fromkeys(t for a in answers for t in _topics(a)))
        for t in topics[:6]:                                               # 4. their stated topics
            await ask(pid, f"What are the exact rules for {t}?", f"topic:{t}")
            if not halden:
                await ask(pid, f"Are there limits, exceptions or approvals for {t}?", f"topic:{t}")

    # people in parallel (each person's questions in order, like one conversation)
    await asyncio.gather(*(per_person(p) for p in people))

    # 5. rule numbers heard in some answers but missing in between (R1..Rn gaps)
    seen: dict[str, set[int]] = {}
    for x in qa:
        for pre, n in RULE_RE.findall(x["answer"]):
            seen.setdefault(pre, set()).add(int(n))
    for pre, nums in seen.items():
        if len(nums) < 2:
            continue
        for n in range(1, max(nums) + 1):
            if n in nums:
                continue
            for pid in ids[:2]:      # whoever knows it answers it; stop when heard
                a = await ask(pid, f"What does rule {pre}{n} say?", f"rule:{pre}{n}")
                if re.search(rf"\b{pre}{n}\b", a):
                    nums.add(n)
                    break

    # 6. the mold's open questions (Halden), so each default is asked before it is used
    if halden and MOLD.exists():
        mold = yaml.safe_load(MOLD.read_text(encoding="utf-8"))
        for q in mold.get("open_questions", []):
            if not ids or q["ask"] in ids:
                await ask(q["ask"], str(q["question"]), q["id"])

    return _save(order, view, qa, out_dir)


def _save(order: dict, view, qa: list[dict], out_dir: Path) -> list[dict]:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"{order['order_id']}.json").write_text(
        json.dumps({"order_id": order["order_id"], "client": order.get("client_name"),
                    "view": view, "qa": qa}, indent=2, default=str), encoding="utf-8")
    return qa


async def _discover_open(world: World, order: dict, view, out_dir: Path,
                         ask_model: Callable[[str, str], Awaitable[str]] | None) -> list[dict]:
    """A client with no suggested questions: one distinct opener each, then
    concrete questions a model writes from the brief and the openers, then
    follow-ups on what was heard. Near repeats are never sent."""
    people = _people(view)
    ids = [_pid(p) for p in people]
    qa: list[dict] = []
    budget = {"left": MAX_QUESTIONS}

    async def ask(persona: str, q: str, topic: str) -> str:
        q = " ".join(str(q).split())[:500]
        if persona not in ids or budget["left"] <= 0 or not q:
            return ""
        mine = [x["question"] for x in qa if x["persona"] == persona]
        if near_repeat(q, mine) or near_repeat(q, [x["question"] for x in qa], 0.8):
            log.info("skipped near repeat for %s: %s", persona, q[:80])
            return ""
        budget["left"] -= 1
        try:
            a = _answer_text(await world.ask_person(persona, q))
        except Exception as e:  # noqa: BLE001
            a = f"<error: {type(e).__name__}: {e}>"
        qa.append({"persona": persona, "topic": topic, "question": q, "answer": a, "at": time.time()})
        log.info("asked %s [%s]: %s -> %s", persona, topic, q[:80], a[:160].replace("\n", " "))
        return a

    # 1. one opener each, worded differently per person
    for i, pid in enumerate(ids):
        await ask(pid, OPENERS[i % len(OPENERS)], "opener")

    # 2. concrete questions per person (model, else the bank split by role words)
    per = max(3, (MAX_QUESTIONS - len(qa) - 14) // max(1, len(ids)))
    plan: dict[str, list[str]] = {}
    for person in people:
        qs = _role_questions(person)
        if qs:
            plan[_pid(person)] = qs
    if ask_model is not None and not plan:
        try:
            plan = await _plan_questions(ask_model, view, people, list(qa), per)
        except Exception as e:  # noqa: BLE001
            log.warning("discovery question plan failed: %s", e)
    if not plan:
        for j, q in enumerate(FALLBACK_BANK):
            plan.setdefault(ids[j % len(ids)], []).append(q) if ids else None
    for x in qa:                                   # topics a person offered
        for t in _topics(x["answer"])[:3]:
            plan.setdefault(x["persona"], []).append(
                f"Give me one real example about {t}: what happened, and what exactly should we have done?")

    async def run_person(pid: str) -> None:
        for q in plan.get(pid, [])[:max(per + 2, 8)]:
            await ask(pid, q, "concrete")
    await asyncio.gather(*(run_person(pid) for pid in ids))

    # 3. follow-ups on what was heard
    if ask_model is not None and budget["left"] > 0:
        try:
            for pid, q in await _follow_ups(ask_model, view, people, list(qa), budget["left"]):
                await ask(pid, q, "follow-up")
        except Exception as e:  # noqa: BLE001
            log.warning("discovery follow-ups failed: %s", e)
    # 4. whatever budget is left (the model may be unavailable): the rest of the role
    # questions, then the general bank, spread over the people
    if budget["left"] > 0:
        rest = [(pid, q) for pid in ids for q in plan.get(pid, [])]
        rest += [(ids[j % len(ids)], q) for j, q in enumerate(FALLBACK_BANK)] if ids else []
        for pid, q in rest:
            if budget["left"] <= 0:
                break
            if (pid, q) not in {(x["persona"], x["question"]) for x in qa}:
                await ask(pid, q, "more")
    return _save(order, view, qa, out_dir)
