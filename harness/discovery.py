"""Discovery: ask the client's people, record every answer, mark every default.

Uses the world's `view` (people + suggested questions) and `ask_person`.
Answers are saved to data/discovery/<order_id>.json; for Halden Trail the
mold's open questions are asked of the persona the mold names.
"""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path

import yaml

from .world import World

log = logging.getLogger("vdh.discovery")
MAX_QUESTIONS = 40          # the world allows 60 per order; keep headroom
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


async def discover(world: World, order: dict, view, halden: bool, out_dir: Path) -> list[dict]:
    people = _people(view)
    ids = {_pid(p) for p in people}
    plan: list[tuple[str, str, str]] = []      # (persona, question, topic)
    for p in people:
        for q in (p.get("suggested_questions") or [])[:4]:
            plan.append((_pid(p), str(q), "suggested"))
    if halden and MOLD.exists():
        mold = yaml.safe_load(MOLD.read_text(encoding="utf-8"))
        for q in mold.get("open_questions", []):
            if not ids or q["ask"] in ids:
                plan.append((q["ask"], " ".join(str(q["question"]).split()), q["id"]))
    if not plan and people:  # nothing suggested: one open question per person
        for p in people:
            plan.append((_pid(p), f"For the request \"{order.get('request_text', '')[:300]}\", "
                                  "what rules or limits must the software follow in your area?", "open"))

    qa, seen = [], set()
    for persona, q, topic in plan[:MAX_QUESTIONS]:
        if (persona, q) in seen:
            continue
        seen.add((persona, q))
        try:
            a = _answer_text(await world.ask_person(persona, q[:500]))
        except Exception as e:  # noqa: BLE001
            a = f"<error: {type(e).__name__}: {e}>"
        qa.append({"persona": persona, "topic": topic, "question": q, "answer": a, "at": time.time()})
        log.info("asked %s [%s]: %s -> %s", persona, topic, q[:80], a[:160].replace("\n", " "))

    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"{order['order_id']}.json").write_text(
        json.dumps({"order_id": order["order_id"], "client": order.get("client_name"),
                    "view": view, "qa": qa}, indent=2, default=str), encoding="utf-8")
    return qa
