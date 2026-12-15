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
