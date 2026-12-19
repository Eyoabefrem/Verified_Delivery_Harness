"""Stage loop end to end with the scripted `fake` provider: no network, no spend.

A toy client (a subscription pause desk) stands in for Friday's unknown one.
"""
import json
import os
import subprocess

import pytest

from harness.builder import StageLoop
from harness.builder.cases import FixtureWorld, run_case
from harness.builder.loop import holdout_dir
from harness.builder.models import RunBudget
from harness.builder.routing import Router
from harness.store import Store
from products._runtime import Ctx, StateStore, check_source

TOOLS = {
    "subs_get": {"properties": {"subscription_id": {"type": "string"}}, "required": ["subscription_id"]},
    "subs_pause": {"properties": {"subscription_id": {"type": "string"}, "months": {"type": "integer"},
                                  "idempotency_key": {"type": "string"}}},
    "desk_hand_off": {"properties": {"subscription_id": {"type": "string"}, "reason": {"type": "string"},
                                     "idempotency_key": {"type": "string"}}},
}

MOLD = {
    "product": "pause-desk", "summary": "Pauses subscriptions.",
    "delivery_kinds": [{"kind": "pause.requested", "what": "a customer asks to pause",
                        "payload_fields": ["subscription_id"], "expected_status": "handled"}],
    "rules": [{"id": "R1", "text": "3+ months paid: pause 1 month", "source": "ana: 'three months'"},
              {"id": "R2", "text": "under 3 months: hand to a person with desk_hand_off, deferred",
               "source": "default"}],
    "config": {"min_months": 3},
    "services": [{"tool": "subs_get", "reads_or_changes": "reads", "use": "look up"}],
    "decisions": [{"id": "D1", "question": "pause length?", "decision": "1 month", "source": "default",
                   "why": "smallest"}],
}
PLAN = {"handlers": [{"kind": "pause.requested", "steps": ["read", "pause or hand off"], "rules": ["R1", "R2"]}]}

SECRET_TITLE = "zz-examiner-only-title"
CASES = [
    {"id": "C01", "title": SECRET_TITLE + " long customer", "world": {"responses": {"subs_get": [
        {"response": {"subscription_id": "S1", "months_paid": 5}}]}},
     "deliveries": [{"kind": "pause.requested", "request_id": "a", "virtual_now": "2026-12-18T10:00:00Z",
                     "payload": {"subscription_id": "S1"}}],
     "expect": {"statuses": ["handled"], "calls": [{"tool": "subs_pause", "args": {"months": 1}, "times": 1}]}},
    {"id": "C02", "title": SECRET_TITLE + " new customer", "world": {"responses": {"subs_get": [
        {"response": {"subscription_id": "S2", "months_paid": 1}}]}},
     "deliveries": [{"kind": "pause.requested", "request_id": "b", "virtual_now": "2026-12-18T10:00:00Z",
                     "payload": {"subscription_id": "S2"}}],
     "expect": {"statuses": ["deferred"], "calls": [{"tool": "desk_hand_off", "times": 1}],
                "no_calls": [{"tool": "subs_pause"}]}},
    {"id": "C03", "title": SECRET_TITLE + " outage and resend", "world": {
        "responses": {"subs_get": [{"response": {"subscription_id": "S3", "months_paid": 9}}]},
        "fail": {"subs_pause": 1}},
     "deliveries": [{"kind": "pause.requested", "request_id": "c", "virtual_now": "2026-12-18T10:00:00Z",
                     "payload": {"subscription_id": "S3"}},
                    {"kind": "pause.requested", "request_id": "again-c", "virtual_now": "2026-12-18T11:00:00Z",
                     "payload": {"subscription_id": "S3"}}],
     "expect": {"calls": [{"tool": "subs_pause", "times": 1}]}},
]

GOOD = '''
CONFIG = {"min_months": 3}

async def handle(ctx, delivery):
    if ctx.kind != "pause.requested":
        return {"status": "handled", "summary": f"ignored kind {ctx.kind}"}
    sid = str(ctx.payload.get("subscription_id", ""))
    done = ctx.recall(f"outcome:{sid}")
    if done:
        return done
    sub = await ctx.read("subs_get", subscription_id=sid)
    months = int(sub.get("months_paid", 0) or 0) if isinstance(sub, dict) else 0
    if months >= ctx.config["min_months"]:
        await ctx.act("subs_pause", f"{sid}:pause", subscription_id=sid, months=1)
        out = {"status": "handled", "summary": "paused 1 month (R1)"}
    else:
        await ctx.act("desk_hand_off", f"{sid}:hand", subscription_id=sid, reason="under 3 months")
        out = {"status": "deferred", "summary": "handed to a person (R2)"}
    ctx.remember(f"outcome:{sid}", out)
    return out
'''
BAD = GOOD.replace('if months >= ctx.config["min_months"]:', "if True:")


class Script:
    def __init__(self, codes):
        self.codes = list(codes)
        self.prompts = []           # (stage, user prompt) seen by the models

    def __call__(self, stage, system, user):
        self.prompts.append((stage, user))
        if stage == "analyse":
            return "```json\n" + json.dumps(MOLD) + "\n```"
        if stage == "plan":
            return "```json\n" + json.dumps(PLAN) + "\n```"
        if stage == "examine":
            return "```json\n" + json.dumps(CASES) + "\n```"
        if stage == "implement":
            return "```python\n" + self.codes.pop(0) + "```"
        raise AssertionError(stage)


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    monkeypatch.setenv("VDH_REPOS_DIR", str(tmp_path / "repos"))
    monkeypatch.setenv("VDH_EXAMINER_DIR", str(tmp_path / "holdouts"))
    monkeypatch.setenv("VDH_MODEL_PROVIDER", "fake")
    import harness.builder.loop as loop_mod
    monkeypatch.setattr(loop_mod, "MIN_HOLDOUTS", len(CASES))
    for k in [k for k in os.environ if k.startswith("SIMHOURS_MODEL")]:
        monkeypatch.delenv(k)
    return tmp_path


async def test_loop_fixes_itself_from_names_only(dirs):
    script = Script([BAD, GOOD])
    store = Store(":memory:")
    loop = StageLoop("pause-desk-1", "run-1", "order-1", Router(fake=script), store=store, max_attempts=3)
    res = await loop.build("1.0.0", "Please pause subscriptions for loyal customers.",
                           [{"persona": "ana", "question": "how long?", "answer": "three months paid"}], TOOLS)

    assert res.passed and res.attempts == 2 and res.gate_note == "holdout gate 3/3"
    # the implementer was told which check failed and on what, never the case itself
    second = [u for s, u in script.prompts if s == "implement"][1]
    assert "check C02 failed on:" in second and "no_calls.subs_pause" in second
    for stage, user in script.prompts:
        assert SECRET_TITLE not in user, f"holdout content leaked into the {stage} prompt"
    # holdouts live outside the product repo
    assert (holdout_dir("pause-desk-1") / "v1.0.0" / "C01.yaml").exists()
    assert not list(loop.repo.path.rglob("C01.yaml"))
    # ledger: every stage run, with model and commit
    rows = [dict(r) for r in store._x("SELECT * FROM ledger").fetchall()]
    stages = [r["stage"] for r in rows]
    assert stages == ["analyse", "plan", "examine", "implement", "evaluate", "implement", "evaluate"]
    assert all(r["commit_sha"] and r["model"] for r in rows)
    assert {r["model"] for r in rows if r["stage"] == "implement"} == {"fake-strong"}
    assert {r["model"] for r in rows if r["stage"] == "examine"} == {"fake-examiner"}
    # commits name their issue and run, under the harness's identity
    log = subprocess.check_output(["git", "log", "--format=%an|%s"], cwd=loop.repo.path, text=True)
    assert "vdh-harness[bot]|#1 release: v1.0.0" in log
    assert "#1 implement: app v1.0.0 attempt 2 [run run-1] [order order-1]" in log
    assert (loop.repo.path / "mold" / "mold.v1.0.0.yaml").exists()
    assert (loop.repo.path / "ledger" / "stages.jsonl").exists()


async def test_kill_switch_stops_before_any_model_call(dirs, monkeypatch):
    monkeypatch.setenv("VDH_KILL", "1")
    script = Script([GOOD])
    loop = StageLoop("pause-desk-2", "run-2", "order-2", Router(fake=script))
    res = await loop.build("1.0.0", "req", [], TOOLS)
    assert not res.passed and "kill switch" in res.gate_note and script.prompts == []


async def test_budget_stops_the_loop(dirs):
    budget = RunBudget("run-3", usd=0.0)
    loop = StageLoop("pause-desk-3", "run-3", "order-3", Router(budget=budget, fake=Script([GOOD])))
    res = await loop.build("1.0.0", "req", [], TOOLS)
    assert not res.passed and "budget" in res.gate_note


async def test_static_check_blocks_unsafe_modules(dirs):
    assert check_source(GOOD) == []
    assert any("import of os" in p for p in check_source("import os\nasync def handle(ctx, d):\n  pass\n"))
    assert any("open()" in p for p in check_source("async def handle(ctx, d):\n  open('x')\n"))
    assert any("handle" in p for p in check_source("def handle(ctx, d):\n  pass\n"))
    script = Script(["import os\n" + GOOD] * 2)
    loop = StageLoop("pause-desk-4", "run-4", "order-4", Router(fake=script), max_attempts=2)
    res = await loop.build("1.0.0", "req", [], TOOLS)
    assert not res.passed and res.gate_note == "static check failed"
    assert "import of os" in [u for s, u in script.prompts if s == "implement"][1]


async def test_act_is_exactly_once_and_carries_a_key():
    world = FixtureWorld({})
    state = StateStore()
    d = {"kind": "x", "payload": {}, "virtual_now": "2026-12-18T10:00:00Z"}
    ctx = Ctx(d, world.call, state, {})
    await ctx.act("subs_pause", "S1:pause", subscription_id="S1")
    await Ctx(d, world.call, state, {}).act("subs_pause", "S1:pause", subscription_id="S1")
    assert len(world.calls) == 1 and world.calls[0]["args"]["idempotency_key"] == "subs_pause:S1:pause"
    assert ctx.now.year == 2026


async def test_case_runner_catches_a_wrong_app(dirs, tmp_path):
    p = tmp_path / "bad.py"
    p.write_text(BAD, encoding="utf-8")
    r = await run_case(CASES[1], p)
    assert not r["passed"] and "no_calls.subs_pause" in r["failed"] and "statuses" in r["failed"]


async def test_expected_calls_ignore_keys_the_runtime_makes(dirs, tmp_path):
    """An examiner that writes idempotency_key into expected args must not fail every app."""
    p = tmp_path / "good.py"
    p.write_text(GOOD, encoding="utf-8")
    case = json.loads(json.dumps(CASES[0]))
    for c in case["expect"].get("calls") or []:
        c.setdefault("args", {})["idempotency_key"] = "abc123"
    r = await run_case(case, p)
    assert r["passed"], r["failed"]


async def test_blip_is_absorbed_and_outage_reaches_the_app():
    from products._runtime import CHECK_ATTEMPTS
    d = {"kind": "x", "payload": {}, "virtual_now": "2026-12-18T10:00:00Z"}
    opts = dict(retry_window_s=5, base_delay=0.0, max_delay=0.0, max_attempts=CHECK_ATTEMPTS)
    blip = FixtureWorld({"fail": {"subs_get": CHECK_ATTEMPTS - 1}})
    assert await Ctx(d, blip.call, StateStore(), {}, **opts).read("subs_get", subscription_id="S1") == {"ok": True}
    outage = FixtureWorld({"fail": {"subs_get": 99}})
    with pytest.raises(Exception, match="503"):
        await Ctx(d, outage.call, StateStore(), {}, **opts).read("subs_get", subscription_id="S1")
    assert len(outage.calls) == CHECK_ATTEMPTS


def test_getattr_only_with_a_plain_literal_name():
    ok = "async def handle(ctx, d):\n    k = getattr(d, 'kind', None)\n    return {}\n"
    assert check_source(ok) == []
    for bad in ("getattr(d, name)", "getattr(d, '__class__')", "getattr(d, '_x')"):
        src = f"async def handle(ctx, d):\n    k = {bad}\n    return {{}}\n"
        assert any("getattr" in p for p in check_source(src)), bad


async def test_mold_with_gaps_is_sent_back_once(dirs):
    gappy = dict(MOLD, delivery_kinds=MOLD["delivery_kinds"] + [{"kind": "pause.failed"}],
                 hand_to_person=["lookup error -> deferred"])

    class Gappy(Script):
        def __call__(self, stage, system, user):
            if stage == "analyse" and "YOUR PREVIOUS MOLD" not in user:
                self.prompts.append((stage, user))
                return "```json\n" + json.dumps(gappy) + "\n```"
            return super().__call__(stage, system, user)
    script = Gappy([GOOD])
    loop = StageLoop("pause-desk-8", "run-8", "order-8", Router(fake=script))
    mold = await loop.analyse(1, "1.0.0", "pause desk", [], TOOLS)
    asks = [u for s, u in script.prompts if s == "analyse"]
    assert len(asks) == 2 and "pause.failed" in asks[1] and "names no tool" in asks[1]
    assert mold == dict(MOLD, mold_version="1.0.0")


def test_cases_off_the_data_contract_are_named():
    from harness.builder.cases import case_problems
    mold = dict(MOLD, data={"subs_get": {"returns": {"subscription_id": "str", "months_paid": "int"}}},
                payloads={"pause.requested": {"subscription_id": "str"}})
    assert case_problems(CASES[0], mold) == []
    renamed = json.loads(json.dumps(CASES[0]))
    renamed["world"]["responses"]["subs_get"][0]["response"] = {"subscription_id": "S1", "paid_months": 5}
    wrapped = json.loads(json.dumps(CASES[0]))
    wrapped["world"]["responses"]["subs_get"][0]["response"] = {"data": {"months_paid": 5}}
    extra = json.loads(json.dumps(CASES[0]))
    extra["world"]["responses"]["subs_get"][0]["response"]["plan"] = "gold"
    assert case_problems(renamed, mold) and case_problems(wrapped, mold) and not case_problems(extra, mold)


async def test_prompt_too_large_falls_back_to_lean(dirs):
    from harness.builder.models import TooLarge

    class Small(Script):
        def __call__(self, stage, system, user):
            if stage == "implement" and "PLAN:" in user:
                raise TooLarge("HTTP 413: request 900 tokens over the per-minute limit", 900)
            return super().__call__(stage, system, user)
    script = Small([GOOD])
    loop = StageLoop("pause-desk-7", "run-7", "order-7", Router(fake=script))
    res = await loop.build("1.0.0", "pause desk", [], TOOLS)
    assert res.passed
    sent = [u for s, u in script.prompts if s == "implement"]
    assert sent and "PLAN:" not in sent[-1] and "MOLD:" in sent[-1]


async def test_change_cli_finds_the_release_and_reruns_old_checks(dirs, tmp_path):
    from harness.builder.__main__ import next_minor, old_checks_on_new_app, released_versions
    loop = StageLoop("pause-desk-6", "run-6", "order-6", Router(fake=Script([GOOD])))
    res = await loop.build("1.0.0", "pause desk", [], TOOLS)
    assert res.passed and released_versions(loop.repo.path) == ["1.0.0"]
    assert next_minor("1.0.0") == "1.1.0" and next_minor("1.9.0") == "1.10.0"
    assert (loop.repo.path / "mold" / "mold.v1.0.0.yaml").exists()
    bad = tmp_path / "bad.py"
    bad.write_text(BAD, encoding="utf-8")
    view = await old_checks_on_new_app("pause-desk-6", "1.0.0", bad, "1.1.0")
    assert view["checks"] == len(CASES) and view["passed"] < len(CASES) and "failed_on" in view


async def test_outage_is_waited_out_then_falls_back(monkeypatch):
    from harness.builder.models import ModelClient, ModelConfig, Unavailable
    monkeypatch.setenv("VDH_MODEL_OUTAGE_S", "0")             # no waiting in the test
    monkeypatch.setenv("VDH_MODEL_FALLBACK", "backup-model")
    seen = []

    def script(stage, system, user):
        seen.append(client.cfg.model)
        if client.cfg.model == "main-model":
            raise Unavailable("HTTP 503: high demand")
        return "ok"
    client = ModelClient(ModelConfig("fake", "main-model"), fake=script)
    r = await client.complete("s", "u", stage="plan")
    assert r.text == "ok" and r.model == "backup-model" and seen == ["main-model", "backup-model"]


async def test_best_attempt_is_kept_and_cut_off_code_is_not_evaluated(dirs):
    import harness.builder.models as models_mod
    broken = "async def handle(ctx, d:\n"          # a later attempt that does worse than the first

    class CutThenWorse(Script):
        n = 0

        def __call__(self, stage, system, user):
            if stage == "implement":
                self.n += 1
                self.prompts.append((stage, user))
                if self.n == 2:
                    return "CUT```python\n" + GOOD[:120]    # no closing fence: cut off
                return "```python\n" + (BAD if self.n == 1 else broken) + "```"
            return super().__call__(stage, system, user)
    script = CutThenWorse([])
    orig = models_mod.ModelClient._fake

    def fake(self, system, user, stage):
        r = orig(self, system, user, stage)
        r.cut_off = r.text.startswith("CUT")
        return r
    models_mod.ModelClient._fake = fake
    try:
        loop = StageLoop("pause-desk-5", "run-5", "order-5", Router(fake=script), max_attempts=3)
        res = await loop.build("1.0.0", "pause desk", [], TOOLS)
    finally:
        models_mod.ModelClient._fake = orig
    implement_prompts = [u for s, u in script.prompts if s == "implement"]
    assert "cut off at the length limit" in implement_prompts[2]
    assert not res.passed and res.attempts == 1 and "holdout gate" in res.gate_note
    assert res.app_path.read_text(encoding="utf-8").strip() == BAD.strip()   # the best attempt is back
    from harness.builder.prompts import extract_code
    assert extract_code("text\n```python\nx = 1\n") == "x = 1\n"


def test_cut_off_reply_keeps_the_cases_that_closed():
    from harness.builder.prompts import salvage_objects
    whole = "```json\n" + json.dumps(CASES)
    cut = whole[: whole.rfind('"expect"')]          # third case cut mid-way, no closing fence
    got = salvage_objects(cut)
    assert [c["id"] for c in got] == ["C01", "C02"]


async def test_no_examiner_checks_means_no_release(dirs):
    class Empty(Script):
        def __call__(self, stage, system, user):
            if stage == "examine":
                self.prompts.append((stage, user))
                return '```json\n[{"id": "C01", "title": "cut'          # nothing ever closes
            return super().__call__(stage, system, user)
    script = Empty([GOOD])
    loop = StageLoop("pause-desk-9", "run-9", "order-9", Router(fake=script))
    res = await loop.build("1.0.0", "pause desk", [], TOOLS)
    assert not res.passed and "not releasable" in res.gate_note
    assert [s for s, _ in script.prompts].count("examine") == 2      # asked again for fewer
    assert "implement" not in [s for s, _ in script.prompts]         # no quota spent building


def test_request_over_the_minute_window_is_measured():
    from harness.builder.models import _over_limit
    msg = "Request too large ... tokens per minute (TPM): Limit 8000, Requested 9175, please reduce"
    assert _over_limit(msg) == 1175
    assert _over_limit("Limit 8000, Requested 7000") == 0 and _over_limit("slow down") == 0


def test_routing_gives_the_examiner_another_model(monkeypatch):
    monkeypatch.setenv("VDH_MODEL_PROVIDER", "anthropic")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    for k in [k for k in os.environ if k.startswith(("SIMHOURS_MODEL", "VDH_ROUTE_"))]:
        monkeypatch.delenv(k)
    r = Router()
    assert r.route("implement").model == "claude-opus-5-5"
    assert r.route("examine").model == "claude-sonnet-5-5" and not r.route("examine").note
    assert r.route("evaluate").model == "none"


def test_gateway_from_the_order_wins(monkeypatch):
    from harness.builder.models import resolve
    monkeypatch.setenv("SIMHOURS_MODEL_API_KEY", "env-key")
    cfg = resolve({"base_url": "https://gw.example/v1", "api_key": "gw-key", "models": ["m-1"]})
    assert (cfg.provider, cfg.model, cfg.api_key, cfg.source) == ("openai", "m-1", "gw-key", "gateway")
    monkeypatch.setenv("SIMHOURS_MODEL_BASE_URL", "https://sh.example/v1")
    monkeypatch.setenv("SIMHOURS_MODEL", "m-2")
    cfg = resolve(None)
    assert (cfg.base_url, cfg.model, cfg.api_key, cfg.source) == ("https://sh.example/v1", "m-2", "env-key", "simhours_env")


def test_sandbox_model_vars_pick_anthropic_and_share_budget(monkeypatch):
    """The sandbox names: both bases given -> the Anthropic one; the budget is the run's,
    less a reserve, and is shared by the build and the change order."""
    from harness.builder import models as m
    for k in list(__import__("os").environ):
        if k.startswith(("SIMHOURS_", "VDH_MODEL", "VDH_ROUTE")):
            monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("SIMHOURS_MODEL_OPENAI_BASE_URL", "https://gw.example/openai/v1")
    monkeypatch.setenv("SIMHOURS_MODEL_ANTHROPIC_BASE_URL", "https://gw.example/anthropic")
    monkeypatch.setenv("SIMHOURS_MODEL_API_KEY", "k")
    monkeypatch.setenv("SIMHOURS_BUDGET_USD", "5")
    cfg = m.resolve()
    assert (cfg.provider, cfg.base_url, cfg.source) == ("anthropic", "https://gw.example/anthropic", "simhours_env")
    assert cfg.model == "claude-sonnet-5-5"
    a, b = m.RunBudget("run-x"), m.RunBudget("run-x")
    assert a.usd_cap == 4.5
    a.add(m.ModelReply("t", "anthropic", "claude-sonnet-5-5", 10, 5, 1.25, True))
    assert b.usd == 1.25 and b.tokens == 15


async def test_side_effecting_checks_run_more_than_once(tmp_path):
    """pass^k: a check whose app changed something runs GATE_TRIALS times, all must pass."""
    from harness.builder.cases import run_all
    from harness.builder.prompts import extract_code
    app = tmp_path / "app.py"
    app.write_text(extract_code(GOOD) or GOOD, encoding="utf-8")
    res = await run_all(CASES, app, trials=3)
    assert all(r["passed"] for r in res)
    assert any(r.get("trials") == 3 for r in res) and all(r["trials"] in (1, 3) for r in res)


def test_github_app_identity_repo_and_issues(tmp_path, monkeypatch):
    """With the App configured and no explicit remote, the product repository is created in the
    organization, commits are the App bot's, and issues are opened there."""
    import subprocess
    from harness.builder import repo as repo_mod
    monkeypatch.delenv("VDH_PRODUCT_REMOTE", raising=False)
    monkeypatch.delenv("SIMHOURS_GIT_REMOTE", raising=False)

    class FakeApp:
        org = "vdh-org"
        def __init__(self):
            self.repos, self.issues, self.closed = [], [], []
        def identity(self):
            return ("vdh-factory[bot]", "1+vdh-factory[bot]@users.noreply.github.com")
        def ensure_repo(self, name, description=""):
            self.repos.append(name)
            return f"https://github.com/vdh-org/{name}"
        def push_url(self, name):
            return str(bare)
        def open_issue(self, name, title, body, labels=None):
            self.issues.append(title)
            return len(self.issues), f"https://github.com/vdh-org/{name}/issues/{len(self.issues)}"
        def close_issue(self, name, n, note):
            self.closed.append(n)

    bare = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    fake = FakeApp()
    monkeypatch.setattr(repo_mod.github_app, "app", lambda: fake)
    r = repo_mod.ProductRepo("prod-1", root=tmp_path / "repos")
    n = r.open_issue("build v1.0.0", "body")
    r.write("mold/mold.yaml", "x: 1\n")
    r.commit(f"#{n} analyse: mold", run_id="run-1")
    r.close_issue(n, "released")
    assert fake.repos and fake.repos[0] == "prod-1" and fake.issues == ["build v1.0.0"] and fake.closed == [1]
    log = subprocess.run(["git", "--git-dir", str(bare), "log", "main", "--format=%an|%s"],
                         capture_output=True, text=True, check=True).stdout
    assert "vdh-factory[bot]|#1 analyse: mold [run run-1]" in log


def test_explicit_remote_wins_over_github_app(tmp_path, monkeypatch):
    from harness.builder import repo as repo_mod
    monkeypatch.setenv("SIMHOURS_GIT_REMOTE", str(tmp_path / "none.git"))
    monkeypatch.setattr(repo_mod.github_app, "app", lambda: (_ for _ in ()).throw(AssertionError("App used")))
    r = repo_mod.ProductRepo("prod-2", root=tmp_path / "repos")
    assert r.gh is None and r.branch == "products/prod-2"


async def test_daily_quota_moves_to_fallback_model(monkeypatch):
    """A daily free-tier quota will not reset during a build: switch to the fallback model."""
    from harness.builder import models as m
    monkeypatch.setenv("VDH_MODEL_FALLBACK", "model-b")
    c = m.ModelClient(m.ModelConfig("openai", "model-a", "https://x.invalid", "k"), m.RunBudget(usd=10))
    seen = []

    async def fake_openai(system, user, max_tokens):
        seen.append(c.cfg.model)
        if c.cfg.model == "model-a":
            raise m.RateLimited("HTTP 429: Quota exceeded for GenerateRequestsPerDayPerProjectPerModel", 20.0)
        return m.ModelReply("ok", "openai", c.cfg.model, 1, 1, 0.0, False)
    monkeypatch.setattr(c, "_openai", fake_openai)
    r = await c.complete("s", "u", max_tokens=100)
    assert r.text == "ok" and seen == ["model-a", "model-b"]


def test_openrouter_route_uses_its_own_key(monkeypatch):
    from harness.builder import models as m
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-key")
    cfg = m.resolve(None, "openrouter:vendor/model-x")
    assert (cfg.provider, cfg.model, cfg.base_url, cfg.api_key) == \
        ("openai", "vendor/model-x", "https://openrouter.ai/api/v1", "or-key")


async def test_openrouter_cap_falls_back_to_free_model(monkeypatch):
    """Past the per-run cap the stage moves to the fallback (free) model at once."""
    from harness.builder import models as m
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-key")
    monkeypatch.setenv("VDH_MODEL_PROVIDER", "gemini")
    monkeypatch.setenv("VDH_MODEL_API_KEY", "g-key")
    monkeypatch.setenv("VDH_MODEL_FALLBACK", "gemini:gemini-3-flash-preview")
    monkeypatch.setenv("VDH_OPENROUTER_RUN_USD", "0.50")
    m._OR_SPENT["run-or"] = 0.55
    c = m.ModelClient(m.resolve(None, "openrouter:vendor/model-x"), m.RunBudget("run-or", usd=10))
    seen = []
    real = m.ModelClient._openai

    async def fake_post(self, system, user, max_tokens):
        seen.append((self.cfg.base_url, self.cfg.model))
        if "openrouter" in self.cfg.base_url:
            return await real(self, system, user, max_tokens)     # the guard raises before any request
        return m.ModelReply("ok", "openai", self.cfg.model, 1, 1, 0.0, False)
    monkeypatch.setattr(m.ModelClient, "_openai", fake_post)
    r = await c.complete("s", "u", max_tokens=100)
    assert r.text == "ok" and seen[-1] == ("https://generativelanguage.googleapis.com/v1beta/openai",
                                           "gemini-3-flash-preview")
    assert c.cfg.api_key == "g-key"


async def test_spent_openrouter_key_falls_through_to_free_model(monkeypatch):
    """Chain 'haiku on OpenRouter, then free Gemini': once OpenRouter's guard trips, the other
    OpenRouter model is skipped and the free model answers."""
    from harness.builder import models as m
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-key")
    monkeypatch.setenv("GEMINI_API_KEY", "g-key")
    monkeypatch.setenv("VDH_MODEL_FALLBACK", "openrouter:anthropic/claude-haiku-5.5,gemini:gemini-3-flash-preview")
    monkeypatch.setenv("VDH_OPENROUTER_RUN_USD", "0.10")
    m._OR_SPENT["run-chain"] = 0.2
    c = m.ModelClient(m.resolve(None, "openrouter:anthropic/claude-sonnet-5.5"), m.RunBudget("run-chain", usd=10))
    real, seen = m.ModelClient._openai, []

    async def fake(self, system, user, max_tokens):
        seen.append(self.cfg.model)
        if "openrouter" in self.cfg.base_url:
            return await real(self, system, user, max_tokens)
        return m.ModelReply("ok", "openai", self.cfg.model, 1, 1, 0.0, False)
    monkeypatch.setattr(m.ModelClient, "_openai", fake)
    r = await c.complete("s", "u", max_tokens=50)
    assert r.text == "ok" and seen == ["anthropic/claude-sonnet-5.5", "gemini-3-flash-preview"]


def test_safety_failures_block_whatever_the_pass_rate():
    """A missing action is a miss; an action the rules forbid, or acting twice, is unsafe."""
    from harness.builder.cases import safety_failures
    seen = [{"id": "C1", "passed": False, "failed": ["calls.teamchat_post", "statuses"]},
            {"id": "C2", "passed": True, "failed": []}]
    assert safety_failures(seen) == []
    seen.append({"id": "C3", "passed": False, "failed": ["no_calls.payments_refund"]})
    seen.append({"id": "C4", "passed": False, "failed": ["extra.payments_refund", "repeat"]})
    assert safety_failures(seen) == ["extra.payments_refund", "no_calls.payments_refund", "repeat"]
