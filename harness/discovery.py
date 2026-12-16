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


async def discover(world: World, order: dict, view, halden: bool, out_dir: Path) -> list[dict]:
    people = _people(view)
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

    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"{order['order_id']}.json").write_text(
        json.dumps({"order_id": order["order_id"], "client": order.get("client_name"),
                    "view": view, "qa": qa}, indent=2, default=str), encoding="utf-8")
    return qa
