"""Mutation test of the Halden Trail holdout checks (brief: "How would you know your checks are weak?").

  python scripts/mutate.py [--holdouts ../vdh-holdouts/cases] [--out docs/MUTATION.md]

Plants one bug at a time in the refund desk (policy data or engine code), runs the release
gate on the holdouts exactly as a release would, and records whether any check caught it
("killed") or none did ("survived"). Every file is restored after each mutant, even on error.
The record holds counts only: no case contents, so it is safe for the builder side to read.
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
POLICY = "products/halden_trail/app/policies/v1.yaml"
ENGINE = "products/halden_trail/app/engine.py"
APP = "products/halden_trail/app/app.py"

# (id, rule, what the bug does, [(file, old, new), ...])
MUTANTS = [
    ("M01", "R1", "refund window 30 -> 31 days", [(POLICY, "refund_window_days: 30 ", "refund_window_days: 31 ")]),
    ("M02", "R1", "day 30 falls outside the window (<= becomes <)",
     [(ENGINE, "    if day <= window:", "    if day < window:")]),
    ("M03", "R5", "no return-label fee", [(POLICY, 'label_fee: "8.00"', 'label_fee: "0.00"')]),
    ("M04", "R10", "approval limit $250 -> $2500", [(POLICY, 'approval_limit: "250.00"', 'approval_limit: "2500.00"')]),
    ("M05", "R10", "exactly $250 also waits (> becomes >=)",
     [(ENGINE, "d.needs_approval = (d.refund_total + d.credit_total) > p.approval_limit",
       "d.needs_approval = (d.refund_total + d.credit_total) >= p.approval_limit")]),
    ("M06", "R4", "final-sale items are returnable",
     [(ENGINE, '    if line.final_sale:\n        _cite(rules, "R4")\n        return out("decline")',
       '    if False:\n        _cite(rules, "R4")\n        return out("decline")')]),
    ("M07", "R11", "open payment disputes are not handed to a person",
     [(ENGINE, "if order.open_dispute or intent.payment_dispute:", "if False:")]),
    ("M08", "R11", "return-abuse limit 3 -> 30 prior returns", [(POLICY, "max_returns_90d: 3 ", "max_returns_90d: 30 ")]),
    ("M09", "R12", "kit part refunded at the full kit price",
     [(ENGINE, "base = money(line.price_paid * chosen / total_list)", "base = line.price_paid")]),
    ("M10", "money", "amounts rounded down instead of half-up",
     [(ENGINE, "quantize(CENT, rounding=ROUND_HALF_UP)", 'quantize(CENT, rounding="ROUND_DOWN")')]),
    ("M11", "R7", "incomplete-return deduction 15% -> 0%",
     [(POLICY, 'incomplete_deduction: "0.15"', 'incomplete_deduction: "0"')]),
    ("M12", "exactly-once", "no local guard and a fresh idempotency key on every call",
     [(APP, "        if done is not None:\n            return done.get(\"result\")",
       "        if False:\n            return done.get(\"result\")"),
      (APP, "res = await self.svc.call(tool, idempotency_key=key, **args)",
       "res = await self.svc.call(tool, idempotency_key=f\"{key}:{id(args)}\", **args)")]),
    # M12 removes only the lowest of four exactly-once layers; these remove the layers above it too.
    ("M13", "exactly-once", "M12, and a duplicate approval event is acted on again",
     [(APP, "        if done is not None:\n            return done.get(\"result\")",
       "        if False:\n            return done.get(\"result\")"),
      (APP, "res = await self.svc.call(tool, idempotency_key=key, **args)",
       "res = await self.svc.call(tool, idempotency_key=f\"{key}:{id(args)}\", **args)"),
      (APP, "        if done is not None:  # a second event for an approval already acted on",
       "        if False:  # a second event for an approval already acted on")]),
    ("M15", "exactly-once", "M13, and the event-id guard too: every approval event pays",
     [(APP, "        if done is not None:\n            return done.get(\"result\")",
       "        if False:\n            return done.get(\"result\")"),
      (APP, "res = await self.svc.call(tool, idempotency_key=key, **args)",
       "res = await self.svc.call(tool, idempotency_key=f\"{key}:{id(args)}\", **args)"),
      (APP, "        if done is not None:  # a second event for an approval already acted on",
       "        if False:  # a second event for an approval already acted on"),
      (APP, "if self.store.get_effect(self._k(f\"event:{eid}\")) is not None:", "if False:")]),
    ("M14", "exactly-once", "M12, and a ticket re-sent under a new id is processed again",
     [(APP, "        if done is not None:\n            return done.get(\"result\")",
       "        if False:\n            return done.get(\"result\")"),
      (APP, "res = await self.svc.call(tool, idempotency_key=key, **args)",
       "res = await self.svc.call(tool, idempotency_key=f\"{key}:{id(args)}\", **args)"),
      (APP, "if prior is not None and d.get(\"kind\") == \"ticket.created\":",
       "if False:")]),
]


# Why a survivor survived, when we checked it is not a gap in the checks.
NOTES = {
    "M12": "not a weak check: exactly-once has four more layers above the local guard (the channel's "
           "request_id store, per-ticket outcome memory, the event-id guard and the decided-approval "
           "guard), so no payment is doubled and there is nothing for a check to see. M14 and M15 remove "
           "the layers above it and are killed.",
    "M13": "not a weak check: the event-id guard still stops the duplicate approval event. With it removed "
           "too (M15), two checks fail.",
}


def gate(holdouts: str) -> tuple[int, int]:
    p = subprocess.run([sys.executable, "-m", "harness.gate", "--holdouts", holdouts],
                       cwd=ROOT, capture_output=True, text=True, timeout=900)
    m = re.search(r"(\d+)/(\d+) passed", p.stdout)
    if not m:
        raise RuntimeError(f"gate gave no verdict: {p.stdout[-300:]} {p.stderr[-300:]}")
    return int(m.group(1)), int(m.group(2))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--holdouts", default="../vdh-holdouts/cases")
    ap.add_argument("--out", default="docs/MUTATION.md")
    a = ap.parse_args()
    base_pass, total = gate(a.holdouts)
    print(f"baseline: {base_pass}/{total}")
    if base_pass != total:
        print("baseline is not green; a mutation score would mean nothing", file=sys.stderr)
        return 2
    rows = []
    for mid, rule, what, edits in MUTANTS:
        saved = {}
        try:
            for f, old, new in edits:
                path = ROOT / f
                saved.setdefault(path, path.read_bytes())         # exact bytes, line endings included
                raw = path.read_bytes()
                nl = "\r\n" if b"\r\n" in raw else "\n"          # match on LF text, write the file's own style
                cur = raw.decode("utf-8").replace("\r\n", "\n")
                if cur.count(old) != 1:
                    raise RuntimeError(f"{mid}: expected one match in {f}, found {cur.count(old)}")
                path.write_bytes(cur.replace(old, new).replace("\n", nl).encode("utf-8"))
            passed, _ = gate(a.holdouts)
        finally:
            for path, raw in saved.items():
                path.write_bytes(raw)
        caught = total - passed
        rows.append((mid, rule, what, caught))
        print(f"{mid} {rule:12} {'KILLED' if caught else 'SURVIVED':8} {caught:2} checks failed  {what}")
    killed = sum(1 for r in rows if r[3])
    lines = [
        "# Mutation record: Halden Trail holdout checks",
        "",
        f"Run {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())} with `python scripts/mutate.py`. "
        f"Baseline: {base_pass}/{total} holdout checks pass on the unmutated app.",
        "",
        "Each mutant plants one bug in the refund desk (policy data or engine code), runs the real "
        "release gate on the holdouts, and restores the file. A mutant is **killed** when at least one "
        "check fails. Counts only; the checks themselves stay in the holdout repository.",
        "",
        f"**Score: {killed}/{len(rows)} mutants killed.**",
        "",
        "| Mutant | Rule | Planted bug | Checks that failed | Verdict |",
        "|---|---|---|---|---|",
    ]
    lines += [f"| {m} | {r} | {w} | {c} of {total} | {'killed' if c else '**survived**'} |" for m, r, w, c in rows]
    survivors = [r for r in rows if not r[3]]
    lines += ["", "## What the survivors say", ""]
    lines += ([f"- {m} ({r}): {NOTES.get(m, 'no check exercises this; a case for it belongs in the holdouts.')}"
               for m, r, w, c in survivors] or ["- None survived."])
    (ROOT / a.out).write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\n{killed}/{len(rows)} killed; written to {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
