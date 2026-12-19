"""Discovery asks by topic, follows "Ask me about ..." and fills rule-number gaps."""
from harness.discovery import _topics, discover


class TopicWorld:
    """People answer only the topic a question names, as in Sim Hours."""
    KNOW = {
        "fin": {"approval": "R10 Approval. Above $250 waits.", "fee": "R5 Shipping. $8 label fee.",
                "cap": "R6 Cap. Never more than paid."},
        "ops": {"window": "R1 Return window. 30 days.", "kit": "R12 Kits. Kit price x share.",
                "rule r3": "R3 Defects. One year."},
    }
    DEFLECT = {"fin": "Ask me about approvals, fees or caps and I'll give you the exact rule.",
               "ops": "Ask me about the return window or kits."}

    def __init__(self):
        self.asked = []

    async def ask_person(self, pid, q):
        self.asked.append((pid, q))
        ql = q.lower()
        for k, a in self.KNOW[pid].items():
            if k in ql or k.rstrip("s") in ql:
                return a
        return self.DEFLECT[pid]


def test_topics_parsed_from_deflection():
    assert _topics("Ask me about approvals, limits, fees or repeat refunds and I'll give you the rule.") \
        == ["approvals", "limits", "fees", "repeat refunds"]


async def test_discovery_follows_topics_and_rule_gaps(tmp_path):
    w = TopicWorld()
    view = {"personas": [{"id": "fin", "suggested_questions": ["Who approves?"]},
                         {"id": "ops", "suggested_questions": []}]}
    qa = await discover(w, {"order_id": "o1"}, view, halden=False, out_dir=tmp_path)
    answers = " ".join(x["answer"] for x in qa)
    for rule in ("R1", "R3", "R5", "R6", "R10", "R12"):
        assert rule in answers, rule
    assert len(qa) <= 56 and (tmp_path / "o1.json").exists()


class ConcreteWorld:
    """Larkspur-like: no suggested questions; vague questions get a deflection."""
    KNOW = {"declan": {"cutoff": "K1 Changes close Thursday 12:00 for next week's box."},
            "aoife": {"spoiled": "A2 Spoiled items: store credit up to EUR 15, above that Aoife approves."}}

    def __init__(self):
        self.asked = []

    async def ask_person(self, pid, q):
        self.asked.append((pid, q))
        for k, a in self.KNOW.get(pid, {}).items():
            if k in q.lower():
                return a
        return "Ask me about anything specific."


async def test_open_discovery_asks_model_questions_and_skips_near_repeats(tmp_path):
    from harness.discovery import near_repeat
    w = ConcreteWorld()
    view = {"personas": [{"id": "declan", "role": "chef"}, {"id": "aoife", "role": "finance"}],
            "scenario": {"instruction_md": "Build a box desk."}}
    calls = []

    async def model(system, user):
        calls.append(user)
        if len(calls) == 1:
            return ('[{"persona": "declan", "question": "What is the cutoff for skipping next week?"},'
                    ' {"persona": "declan", "question": "What is the cutoff for skipping next week??"},'
                    ' {"persona": "aoife", "question": "How much do we give back for a spoiled yogurt?"}]')
        return '[{"persona": "aoife", "question": "Who approves a spoiled item credit above the limit?"}]'

    qa = await discover(w, {"order_id": "o2"}, view, halden=False, out_dir=tmp_path, ask_model=model)
    answers = " ".join(x["answer"] for x in qa)
    assert "K1" in answers and "A2" in answers
    qs = [q for _, q in w.asked]
    assert len(calls) == 2 and len(qs) == len(set(qs))
    for i, q in enumerate(qs):                      # nothing sent is a near repeat of an earlier one
        assert not near_repeat(q, [p for (pp, p) in w.asked[:i] if pp == w.asked[i][0]]), q


async def test_open_discovery_without_model_uses_concrete_bank(tmp_path):
    w = ConcreteWorld()
    view = {"personas": [{"id": "declan"}, {"id": "aoife"}]}
    qa = await discover(w, {"order_id": "o3"}, view, halden=False, out_dir=tmp_path)
    assert "K1" in " ".join(x["answer"] for x in qa) and 4 < len(qa) <= 56


async def test_view_retries_a_blip_and_names_the_real_error(monkeypatch):
    import asyncio
    from harness import world as wmod
    monkeypatch.setattr(asyncio, "sleep", lambda s: _nosleep())
    w = wmod.World("http://x", "t")
    calls = {"n": 0}

    async def flaky(tool, args=None):
        calls["n"] += 1
        if calls["n"] < 3:
            raise ExceptionGroup("unhandled errors in a TaskGroup", [ConnectionError("502 Bad Gateway")])
        return {"personas": []}
    monkeypatch.setattr(w, "call", flaky)
    assert await w.view() == {"personas": []} and calls["n"] == 3

    async def down(tool, args=None):
        raise ExceptionGroup("unhandled errors in a TaskGroup", [ConnectionError("502 Bad Gateway")])
    monkeypatch.setattr(w, "call", down)
    try:
        await w.view()
        raise AssertionError("should fail")
    except RuntimeError as e:
        assert "ConnectionError: 502 Bad Gateway" in str(e)


async def _nosleep():
    return None


async def test_world_call_retries_only_when_safe(monkeypatch):
    import asyncio
    from harness import world as wmod
    monkeypatch.setattr(asyncio, "sleep", lambda s: _nosleep())
    w = wmod.World("http://x", "t")
    n = {"busy": 0, "drop": 0, "keyed": 0}

    async def once(tool, args):
        if tool == "payments_refund" and "idempotency_key" not in args:
            n["drop"] += 1
            raise ConnectionError("reset")                       # may have applied: no retry
        if tool == "payments_refund":
            n["keyed"] += 1
            if n["keyed"] < 2:
                raise ConnectionError("reset")                   # keyed: safe to repeat
            return {"ok": 1}
        n["busy"] += 1
        if n["busy"] < 3:
            raise wmod.WorldToolError(tool, "503", {"error": "unavailable"})
        return {"sent": True}
    monkeypatch.setattr(w, "_call_once", once)
    assert await w.call("helpdesk_reply", {"ticket_id": "T1"}) == {"sent": True} and n["busy"] == 3
    assert await w.call("payments_refund", {"idempotency_key": "k"}) == {"ok": 1}
    try:
        await w.call("payments_refund", {"amount": 5})
        raise AssertionError("should not retry an unkeyed write")
    except ConnectionError:
        assert n["drop"] == 1

    async def stock(tool, args):
        raise wmod.WorldToolError(tool, "out_of_stock")
    monkeypatch.setattr(w, "_call_once", stock)
    try:
        await w.call("kitchen_swap", {})
        raise AssertionError
    except wmod.WorldToolError as e:
        assert e.code == "out_of_stock"


async def test_open_discovery_asks_role_questions_before_model_ones(tmp_path):
    w = ConcreteWorld()
    view = {"personas": [{"id": "roisin", "role": "customer-care-lead"}, {"id": "aoife", "role": "accounts"}]}
    calls = []

    async def model(system, user):
        calls.append(user)
        return "[]"

    await discover(w, {"order_id": "o4"}, view, halden=False, out_dir=tmp_path, ask_model=model)
    asked = [q for p, q in w.asked]
    assert any("two tickets about the same box" in q for q in asked)
    assert any("more than is left to refund" in q for q in asked)
    assert len(calls) == 1                     # only the follow-ups come from the model
