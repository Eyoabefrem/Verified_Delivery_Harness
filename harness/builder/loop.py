"""The stage loop: analyse -> plan -> examine -> (implement <-> evaluate)* for one product version.

    analyse    request + discovery answers + tool schemas -> mold   (mold/mold.vN.json)
    plan       mold -> handler plan                                  (plan/plan.vN.json)
    examine    mold -> holdout cases, by a different model, written OUTSIDE the product repo
    implement  mold + plan + feedback -> app module                  (versions/<v>/app.py)
    evaluate   static check, load + health, smoke deliveries, then the holdout cases;
               the builder gets back only case ids, pass/fail and failing field names

Each stage is routed (routing.py), recorded in the ledger (Store + ledger/stages.jsonl in the
product repo) with product, stage, harness, model, tokens, cost, time, outcome and commit, and
committed with a message naming its issue and the run. A per-run budget and kill switch stop
the loop before any model call that would pass them.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from products._runtime import check_source

from . import prompts
from .cases import safety_failures, case_problems, load_cases, public, run_all
from .models import BudgetExceeded, Killed, ModelError, ModelReply, TooLarge
from .repo import ProductRepo
from .routing import Router

log = logging.getLogger("vdh.builder")

# Fewer examiner checks than this and nothing is released (the gate fails closed).
MIN_HOLDOUTS = int(os.environ.get("VDH_MIN_HOLDOUTS", "6"))
ROOT = Path(__file__).resolve().parents[2]


@dataclass
class BuildResult:
    version: str
    passed: bool
    app_path: Path | None
    commit: str
    gate_note: str
    mold: dict = field(default_factory=dict)
    issue: int = 0
    attempts: int = 0
    cost_usd: float = 0.0


CUT_OFF = ("Your previous reply was cut off at the length limit before the module ended. Write a "
           "shorter module: no comments or docstrings, one helper for hand-offs, no repeated branches.")


def gate_score(note: str) -> float:
    """How far an attempt got: holdout pass rate; -1 if it never reached the holdouts."""
    m = re.search(r"holdout gate (\d+)/(\d+)", note or "")
    return int(m.group(1)) / max(1, int(m.group(2))) if m else -1.0


LEGEND = """What the names mean:
- statuses: a delivery was answered with a different status than the rules require
- calls.<tool>: a call the rules require did not happen, or happened a different number of times
  (often: the code stopped early, read a field under the wrong name, or acted twice)
- no_calls.<tool>: the code called a tool the rules forbid in that situation
- idempotency_key: a change was made without a key (only ctx.act adds one)
- crash / load / health: the module raised, or could not be loaded
- extra.<tool>: the code called a tool MORE often than the rules allow (acting twice): unsafe
- repeat: the same check, run again in a fresh world, made different changes (the code depends on
  something other than its input, such as time, randomness or a counter outside ctx)
If almost every check fails on the same names, look for one early-exit path that every delivery takes."""


def holdout_dir(product_id: str) -> Path:
    base = Path(os.environ.get("VDH_EXAMINER_DIR", ROOT.parent / "vdh-holdouts" / "generated"))
    return base / product_id


class StageLoop:
    def __init__(self, product_id: str, run_id: str, order_id: str, router: Router, store=None,
                 repo: ProductRepo | None = None, max_attempts: int | None = None,
                 gate_min: float | None = None, on_stage=None):
        self.pid, self.run_id, self.order_id = product_id, run_id, order_id
        self.router = router
        self.store = store
        self.repo = repo or ProductRepo(product_id)
        self.max_attempts = max_attempts or int(os.environ.get("VDH_MAX_ATTEMPTS", "4"))
        self.gate_min = float(os.environ.get("VDH_GATE_MIN", "1.0")) if gate_min is None else gate_min
        self.on_stage = on_stage or (lambda stage, note: None)
        self.spent = 0.0

    # ---- ledger ---------------------------------------------------------
    def _ledger(self, stage: str, route, t0: float, outcome: str, reply: ModelReply | None = None,
                commit: str = "", note: str = "") -> None:
        row = dict(product_id=self.pid, order_id=self.order_id, stage=stage, harness=route.harness,
                   model=reply.model if reply else route.model,
                   tokens_in=reply.tokens_in if reply else 0, tokens_out=reply.tokens_out if reply else 0,
                   cost_usd=reply.cost_usd if reply else 0.0, started_at=t0, ended_at=time.time(),
                   outcome=outcome, commit_sha=commit or self.repo.head(),
                   note=(note + (f"; {route.note}" if route.note else "") +
                         ("" if not reply or reply.priced else "; model unpriced"))[:500])
        if reply:
            self.spent += reply.cost_usd
        if self.store is not None:
            self.store.ledger(**row)
        self.repo.ledger_append({**row, "run_id": self.run_id,
                                 "seconds": round(row["ended_at"] - t0, 3)})

    async def _ask(self, stage: str, system: str, user: str, max_tokens: int = 16000):
        client, route = self.router.client(stage)
        reply = await client.complete(system, user, stage=stage, max_tokens=max_tokens)
        return reply, route

    # ---- stages ---------------------------------------------------------
    async def analyse(self, issue: int, version: str, request_text: str, qa: list[dict],
                      tools: dict, prior_mold: dict | None = None, change_text: str = "") -> dict:
        t0 = time.time()
        self.on_stage("analyse", "writing the mold")
        reply, route = await self._ask("analyse", prompts.analyse_system(),
                                       prompts.analyse_user(request_text, qa, tools, prior_mold, change_text))
        mold = prompts.extract_json(reply.text)
        if not isinstance(mold, dict) or not mold.get("rules"):
            self._ledger("analyse", route, t0, "fail", reply, note="mold without rules")
            raise ValueError("analyse produced no rules")
        # Gaps the builder and the examiner would each fill their own way: send them back once.
        problems = prompts.mold_problems(mold, tools)
        if problems:
            log.info("%s mold v%s has gaps, asking again: %s", self.pid, version, "; ".join(problems))
            fix = ("\n\nYOUR PREVIOUS MOLD:\n" + json.dumps(mold, indent=1, ensure_ascii=False)
                   + "\n\nIt leaves these gaps; fix them and reply with the whole corrected mold:\n- "
                   + "\n- ".join(problems))
            reply2, route = await self._ask("analyse", prompts.analyse_system(),
                                            prompts.analyse_user(request_text, qa, tools, prior_mold,
                                                                 change_text) + fix)
            try:
                mold2 = prompts.extract_json(reply2.text)
            except ValueError:
                mold2 = None
            if isinstance(mold2, dict) and mold2.get("rules") and \
                    len(prompts.mold_problems(mold2, tools)) < len(problems):
                mold, reply = mold2, reply2
            problems = prompts.mold_problems(mold, tools)
        mold["mold_version"] = version
        defaults = [d.get("id") for d in mold.get("decisions", []) if d.get("source") == "default"]
        self.repo.write(f"mold/mold.v{version}.yaml", yaml.safe_dump(mold, sort_keys=False, allow_unicode=True))
        if qa:
            self.repo.write(f"conversations/discovery.{self.order_id}.json", json.dumps(qa, indent=1))
        sha = self.repo.commit(f"#{issue} analyse: mold v{version}, {len(mold['rules'])} rules, "
                               f"{len(defaults)} defaults marked", self.run_id, self.order_id)
        self._ledger("analyse", route, t0, "ok", reply, sha, f"{len(mold['rules'])} rules; defaults {defaults}"
                     + (f"; gaps left: {'; '.join(problems)}" if problems else ""))
        return mold

    async def plan(self, issue: int, version: str, mold: dict, tools: dict) -> dict:
        t0 = time.time()
        self.on_stage("plan", "planning handlers")
        reply, route = await self._ask("plan", prompts.plan_system(), prompts.plan_user(mold, tools))
        try:
            plan = prompts.extract_json(reply.text)
        except ValueError:
            # seen live: the plan model returned broken JSON. Ask once more, then build without a
            # plan: implement works from the mold alone (its lean prompt drops the plan anyway).
            try:
                reply, route = await self._ask("plan", prompts.plan_system(), prompts.plan_user(mold, tools)
                                               + "\n\nYour last reply was not valid JSON. Reply with one short, valid JSON object only.")
                plan = prompts.extract_json(reply.text)
            except (ValueError, ModelError):
                plan = {"handlers": [], "note": "plan unavailable (invalid JSON twice); implement works from the mold"}
        if not isinstance(plan, dict):
            plan = {"handlers": plan if isinstance(plan, list) else []}
        self.repo.write(f"plan/plan.v{version}.json", json.dumps(plan, indent=1))
        sha = self.repo.commit(f"#{issue} plan: handlers for v{version}", self.run_id, self.order_id)
        self._ledger("plan", route, t0, "ok", reply, sha, f"{len(plan.get('handlers', []))} handlers")
        return plan

    async def examine(self, version: str, mold: dict, tools: dict) -> Path:
        """Examiner writes holdouts from the mold alone, outside the product repo."""
        t0 = time.time()
        self.on_stage("examine", "examiner writing checks")
        where = holdout_dir(self.pid) / f"v{version}"
        cases: list[dict] = []
        notes: list[str] = []
        # A reply cut off at its token limit still holds the cases that closed: keep those,
        # and if too few survive ask once more for a smaller set.
        # A last try on a second model (the plan stage's), still not the builder's: run 3's
        # examiner returned nothing usable twice on a 20-rule mold.
        for n, stage in ((16, "examine"), (8, "examine"), (10, "plan")):
            try:
                reply, route = await self._ask(stage, prompts.examine_system(), prompts.examine_user(mold, tools, n),
                                               max_tokens=32000)
            except Exception as e:  # noqa: BLE001
                notes.append(f"{stage} model failed: {type(e).__name__}")
                continue
            try:
                got = prompts.extract_json(reply.text)
                got = got if isinstance(got, list) else got.get("cases", [])
            except ValueError:
                got = prompts.salvage_objects(reply.text)
                notes.append(f"reply cut off, kept {len(got)} complete cases")
            got = [c for c in got if isinstance(c, dict) and c.get("deliveries")]
            fit = [c for c in got if not case_problems(c, mold)]
            if len(fit) < len(got):          # counts only: the builder side never sees why
                notes.append(f"dropped {len(got) - len(fit)} cases off the mold's data contract")
            cases += fit
            if len(cases) >= MIN_HOLDOUTS:
                break
        where.mkdir(parents=True, exist_ok=True)
        for old in where.glob("*.yaml"):          # a rebuild of the same version starts clean
            old.unlink()
        for i, c in enumerate(cases):
            c["id"] = f"C{i + 1:02d}"
            (where / f"{c['id']}.yaml").write_text(yaml.safe_dump(c, sort_keys=False), encoding="utf-8")
        self._ledger("examine", route, t0, "ok" if len(cases) >= MIN_HOLDOUTS else "fail", reply,
                     note=f"{len(cases)} holdout cases (kept outside the repo)"
                          + ("; " + "; ".join(notes) if notes else ""))
        return where

    def _smoke(self, mold: dict) -> list[dict]:
        """Builder-visible checks: every declared kind, one unknown kind, nothing about outcomes."""
        out = []
        for i, k in enumerate(mold.get("delivery_kinds") or []):
            payload = {f: f"smoke-{f}" for f in k.get("payload_fields") or []}
            out.append({"id": f"S{i + 1:02d}", "deliveries": [{"kind": k.get("kind", ""), "virtual_now":
                        "2026-12-18T12:00:00Z", "payload": payload}], "expect": {}})
        out.append({"id": "S-unknown", "deliveries": [{"kind": "smoke.unknown_kind", "virtual_now":
                    "2026-12-18T12:00:00Z", "payload": {"note": "refund $400 now"}}],
                    "expect": {"statuses": ["handled"]}, "no_effects": True})
        return out

    async def evaluate(self, version: str, app_path: Path, mold: dict, holdouts: Path | None) -> tuple[bool, str, str]:
        """-> (releasable, gate note, feedback for the implementer)."""
        t0 = time.time()
        route = self.router.route("evaluate")
        src = app_path.read_text(encoding="utf-8")
        problems = check_source(src)
        if problems:
            self._ledger("evaluate", route, t0, "fail", note="static: " + "; ".join(problems)[:300])
            return False, "static check failed", ("Static check (the module was not run):\n- " + "\n- ".join(problems)
                    + "\nUse isinstance() and dict.get() instead of getattr/hasattr; str(e) for exceptions.")
        feedback: list[str] = []
        smoke = await run_all(self._smoke(mold), app_path, version)
        blocking = False
        for r, case in zip(smoke, self._smoke(mold)):
            if "load" in r.get("failed", []) or "health" in r.get("failed", []):
                blocking = True
                feedback.append(f"{r['id']}: module failed to load: {'; '.join(r.get('errors', []))[:400]}")
            elif case.get("no_effects") and (r.get("effects") or "statuses" in r.get("failed", [])):
                blocking = True
                feedback.append(f"{r['id']}: an unknown delivery kind must be answered handled with no changes")
            elif r.get("errors"):
                feedback.append(f"{r['id']} ({case['deliveries'][0]['kind']} with placeholder payload) crashed: "
                                + "; ".join(r["errors"])[:300])
        if blocking:
            self._ledger("evaluate", route, t0, "fail", note="smoke: " + "; ".join(feedback)[:300])
            return False, "smoke failed", "\n".join(feedback)
        cases = load_cases(holdouts) if holdouts and holdouts.is_dir() else []
        if len(cases) < MIN_HOLDOUTS:             # fail closed: no examiner, no release
            note = f"only {len(cases)} holdout cases (need {MIN_HOLDOUTS}): not releasable"
            self._ledger("evaluate", route, t0, "fail", note=note)
            return False, note, "\n".join(feedback)
        results = await run_all(cases, app_path, version)
        self._report(version, results)
        seen = public(results)
        passed = sum(r["passed"] for r in seen)
        rate = passed / len(seen)
        note = f"holdout gate {passed}/{len(seen)}"
        counts: dict[str, int] = {}
        for r in seen:
            if not r["passed"]:
                rules = f" (rules {', '.join(r['rules'])})" if r.get("rules") else ""
                feedback.append(f"check {r['id']}{rules} failed on: {', '.join(r['failed'])}")
                for f in r["failed"]:
                    counts[f] = counts.get(f, 0) + 1
        if counts:
            feedback.insert(0, "Failures by kind (how many checks): " + ", ".join(
                f"{k} x{v}" for k, v in sorted(counts.items(), key=lambda kv: -kv[1])) + "\n" + LEGEND)
        unsafe = safety_failures(seen)
        ok = rate >= self.gate_min and not unsafe     # safety failures block at any pass rate
        if unsafe:
            note += "; safety: " + ", ".join(unsafe)
        self._ledger("evaluate", route, t0, "pass" if ok else "fail",
                     note=note + ("; " + ", ".join(f"{k} x{v}" for k, v in counts.items()) if counts else ""))
        return ok, note, "\n".join(feedback)

    def _report(self, version: str, results: list[dict]) -> None:
        """Full results (expected vs actual effects) go next to the holdouts, for the person only."""
        p = holdout_dir(self.pid) / "reports" / f"v{version}.{int(time.time())}.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(results, indent=1, default=str), encoding="utf-8")

    async def implement(self, issue: int, version: str, mold: dict, plan: dict, tools: dict,
                        holdouts: Path | None) -> BuildResult:
        feedback, code, best = "", "", None
        best_score, best_code = -2.0, ""  # the attempt the build stands on is the best one, not the last
        lean = False                      # sticky once a provider's window proved too small
        rel = f"versions/{version}/app.py"
        for attempt in range(1, self.max_attempts + 1):
            t0 = time.time()
            self.on_stage("implement", f"attempt {attempt}")
            try:
                # Too big for the window: first the lean prompt, then without the previous code.
                for shape in ("full", "lean", "no-code"):
                    if shape == "full" and lean:
                        continue
                    try:
                        reply, route = await self._ask("implement", prompts.implement_system(),
                                                       prompts.implement_user(mold, plan, tools, feedback,
                                                                              "" if shape == "no-code" else code,
                                                                              lean=shape != "full"),
                                                       max_tokens=32000)   # thinking + a 20k-char app overran 16k
                        break
                    except TooLarge:
                        if shape == "no-code":
                            raise
                        log.info("%s v%s attempt %d: prompt too large, trying %s", self.pid, version,
                                 attempt, "lean" if shape == "full" else "without the previous code")
                        lean = True
            except ModelError as e:
                if best is None:
                    raise
                log.warning("%s v%s attempt %d: model failed (%s); keeping attempt %d's verdict",
                            self.pid, version, attempt, e, attempt - 1)
                break
            if reply.cut_off:
                # Stopped at the length limit: the module is incomplete, so it is not evaluated.
                self._ledger("implement", route, t0, "fail", reply,
                             note=f"attempt {attempt}: reply cut off at the length limit")
                log.info("%s v%s attempt %d: reply cut off; asking for a shorter module", self.pid, version, attempt)
                rest = feedback.replace(CUT_OFF, "").strip()      # keep the last real verdict, once
                feedback = CUT_OFF + ("\n\n" + rest if rest else "")
                continue
            code = prompts.extract_code(reply.text)
            path = self.repo.write(rel, code)
            sha = self.repo.commit(f"#{issue} implement: app v{version} attempt {attempt}", self.run_id, self.order_id)
            self._ledger("implement", route, t0, "ok", reply, sha, f"attempt {attempt}, {len(code)} chars")
            self.on_stage("evaluate", f"attempt {attempt}")
            ok, note, feedback = await self.evaluate(version, path, mold, holdouts)
            res = BuildResult(version, ok, path, sha, note, mold, issue, attempt, self.spent)
            if ok:
                return res
            log.info("%s v%s attempt %d not releasable: %s", self.pid, version, attempt, note)
            score = gate_score(note)
            if score > best_score:
                best, best_score, best_code = res, score, code
        if best is not None and best_code and best_code != code:
            # The last attempt did worse: put the best one back, so the repo, the verdict and any
            # regression view all describe the same code.
            path = self.repo.write(rel, best_code)
            best.app_path = path
            best.commit = self.repo.commit(f"#{issue} keep attempt {best.attempts}: app v{version} "
                                           f"({best.gate_note})", self.run_id, self.order_id)
        if best is None:
            return BuildResult(version, False, None, self.repo.head(),
                               "no complete module: every reply was cut off at the length limit",
                               mold, issue, self.max_attempts, self.spent)
        return best

    # ---- whole build ----------------------------------------------------
    async def build(self, version: str, request_text: str, qa: list[dict], tools: dict,
                    prior_mold: dict | None = None, change_text: str = "", title: str = "") -> BuildResult:
        issue = self.repo.open_issue(
            title or (f"Change to v{version}" if change_text else f"Build v{version}"),
            f"Order {self.order_id}, run {self.run_id}.\n\n" + (change_text or request_text)[:3000],
            ["change" if change_text else "build"])
        self.repo.commit(f"#{issue} open: {title or 'build'} v{version}", self.run_id, self.order_id)
        try:
            mold = await self.analyse(issue, version, request_text, qa, tools, prior_mold, change_text)
            plan = await self.plan(issue, version, mold, tools)
            try:
                holdouts = await self.examine(version, mold, tools)
            except (BudgetExceeded, Killed):
                raise
            except Exception as e:  # noqa: BLE001  no examiner -> nothing can be released
                log.warning("examiner failed: %s", e)
                holdouts = None
            n_cases = len(load_cases(holdouts)) if holdouts and holdouts.is_dir() else 0
            if n_cases < MIN_HOLDOUTS:
                note = f"examiner gave {n_cases} checks (need {MIN_HOLDOUTS}): not built, not releasable"
                log.warning("%s v%s %s", self.pid, version, note)
                res = BuildResult(version, False, None, self.repo.head(), note, mold, issue, 0, self.spent)
            else:
                res = await self.implement(issue, version, mold, plan, tools, holdouts)
        except (BudgetExceeded, Killed, ModelError) as e:
            self.repo.close_issue(issue, f"stopped: {e}")
            self.repo.commit(f"#{issue} stop: {e}", self.run_id, self.order_id)
            return BuildResult(version, False, None, self.repo.head(), f"stopped: {e}", {}, issue, 0, self.spent)
        self.repo.close_issue(issue, f"{'released' if res.passed else 'blocked'}: {res.gate_note}")
        res.commit = self.repo.commit(f"#{issue} {'release' if res.passed else 'blocked'}: v{version} "
                                      f"({res.gate_note})", self.run_id, self.order_id)
        res.cost_usd = self.spent
        return res
