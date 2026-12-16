"""Run the stage loop by hand.

  python -m harness.builder --product demo --request request.txt [--qa qa.json] [--tools tools.json]
                            [--version 1.0.0] [--budget 1.0]

Uses the model service configured in the environment (see models.py). Prints the
result and where the repo, ledger and (examiner-only) holdouts were written.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
from pathlib import Path

from harness import config

from .loop import StageLoop, holdout_dir
from .models import RunBudget
from .routing import STAGES, Router


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--product", required=True)
    ap.add_argument("--request", required=True, help="file with the client's request text")
    ap.add_argument("--qa", help="discovery answers JSON (list of {persona, question, answer})")
    ap.add_argument("--tools", help="tool schemas JSON ({name: inputSchema})")
    ap.add_argument("--version", default="1.0.0")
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
    loop = StageLoop(a.product, "cli", "cli-order", router,
                     on_stage=lambda s, n: print(f"[{s}] {n}", flush=True))
    res = asyncio.run(loop.build(a.version, Path(a.request).read_text(encoding="utf-8"), qa, tools))
    print(json.dumps({"version": res.version, "passed": res.passed, "gate": res.gate_note,
                      "attempts": res.attempts, "cost_usd": round(res.cost_usd, 4), "commit": res.commit,
                      "repo": str(loop.repo.path), "holdouts": str(holdout_dir(a.product))}, indent=1))


if __name__ == "__main__":
    main()
