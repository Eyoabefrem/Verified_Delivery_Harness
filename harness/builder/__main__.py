"""Run the stage loop by hand.

  python -m harness.builder --product demo --request request.txt [--qa qa.json] [--tools tools.json]
                            [--version 1.0.0] [--budget 1.0]

  # a change order against the newest released version (or --from 1.0.0):
  python -m harness.builder --product demo --request request.txt --tools tools.json --change change.txt

Uses the model service configured in the environment (see models.py). Prints the
result and where the repo, ledger and (examiner-only) holdouts were written. A change
also re-runs the old version's checks on the new app and prints counts only.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import re
import subprocess
from collections import Counter
from pathlib import Path

import yaml

from harness import config

from .cases import load_cases, public, run_all
from .loop import StageLoop, holdout_dir
from .models import RunBudget
from .routing import STAGES, Router


def _vkey(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in v.split("."))


def released_versions(repo_path: Path) -> list[str]:
    """Versions the gate released, read from the product repo's commit messages."""
    out = subprocess.run(["git", "-C", str(repo_path), "log", "--format=%s"],
                         capture_output=True, text=True, check=False).stdout
    found = {m.group(1) for m in re.finditer(r"release: v(\d+\.\d+\.\d+)", out)}
    return sorted(found, key=_vkey)


def next_minor(v: str) -> str:
    major, minor, _ = _vkey(v)
    return f"{major}.{minor + 1}.0"


async def old_checks_on_new_app(pid: str, old: str, app_path: Path, version: str) -> dict:
    """Regression view for a change: the old version's checks against the new app.
    Checks on changed rules are expected to fail; the rest should still pass."""
    cases = load_cases(holdout_dir(pid) / f"v{old}")
    if not cases or not app_path:
        return {"checks": 0}
    res = public(await run_all(cases, Path(app_path), version))
    return {"checks": len(res), "passed": sum(r["passed"] for r in res),
            "failed_on": dict(Counter(f for r in res for f in r["failed"]))}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--product", required=True)
    ap.add_argument("--request", required=True, help="file with the client's request text")
    ap.add_argument("--qa", help="discovery answers JSON (list of {persona, question, answer})")
    ap.add_argument("--tools", help="tool schemas JSON ({name: inputSchema})")
    ap.add_argument("--version", default=None, help="default 1.0.0, or the next minor for a change")
    ap.add_argument("--change", help="file with a change order; builds on the version given by --from")
    ap.add_argument("--from", dest="from_version", help="version to change (default: newest released)")
    ap.add_argument("--budget", type=float, default=None, help="USD cap for this run")
    ap.add_argument("--routes", action="store_true", help="only print the stage routing and exit")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    config.load()                                   # apply .env

    router = Router(budget=RunBudget("cli", usd=a.budget))
    if a.routes:
        for s in STAGES:
            r = router.route(s)
            print(f"{s:10} harness={r.harness:13} provider={r.provider:9} model={r.model} {r.note}")
        return
    if not router.available():
        raise SystemExit("no model configured: set VDH_MODEL_PROVIDER/VDH_MODEL_API_KEY/VDH_MODEL "
                         "(or ANTHROPIC_API_KEY), or SIMHOURS_MODEL_*")
    qa = json.loads(Path(a.qa).read_text(encoding="utf-8")) if a.qa else []
    tools = json.loads(Path(a.tools).read_text(encoding="utf-8")) if a.tools else {}
    request = Path(a.request).read_text(encoding="utf-8")
    loop = StageLoop(a.product, "cli", "cli-change" if a.change else "cli-order", router,
                     on_stage=lambda s, n: print(f"[{s}] {n}", flush=True))
    prior_mold, change_text, old = None, "", None
    if a.change:
        released = released_versions(loop.repo.path)
        old = a.from_version or (released[-1] if released else None)
        mold_file = loop.repo.path / "mold" / f"mold.v{old}.yaml"
        if not old or not mold_file.exists():
            raise SystemExit(f"nothing to change: no released version with a mold in {loop.repo.path} "
                             f"(released: {released or 'none'}); build one first or pass --from")
        prior_mold = yaml.safe_load(mold_file.read_text(encoding="utf-8"))
        change_text = Path(a.change).read_text(encoding="utf-8")
        print(f"[change] v{old} -> v{a.version or next_minor(old)}", flush=True)
    version = a.version or (next_minor(old) if old else "1.0.0")
    res = asyncio.run(loop.build(version, request, qa, tools, prior_mold, change_text))
    out = {"version": res.version, "passed": res.passed, "gate": res.gate_note,
           "attempts": res.attempts, "cost_usd": round(res.cost_usd, 4), "commit": res.commit,
           "repo": str(loop.repo.path), "holdouts": str(holdout_dir(a.product))}
    if old:
        out["changed_from"] = old
        out["changed_rules"] = [r.get("id") for r in res.mold.get("rules") or []
                                if isinstance(r, dict) and r.get("changed")]
        if res.app_path:
            out["old_checks_on_new_app"] = asyncio.run(
                old_checks_on_new_app(a.product, old, res.app_path, version))
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
