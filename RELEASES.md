# Releases

Every version the harness released, with the commit that was gated and what changed. Times are UTC.
Sim Hours release records are exported in [`releases/`](releases); the builder's releases are commits in
the product's own repository (`data/repos/<product>`).

## Halden Trail refund desk (Sim Hours runs)

The app is the same code in both versions; a change order switches policy data (`policies/v1.yaml` →
`v2.yaml`), never code. Each version passed the 34 holdout checks before going live.

| Run | Version | Released | Commit gated | Gate | What changed |
|---|---|---|---|---|---|
| Run 3 (submitted interim) | 1.0.0 | 2026-12-16 10:34 | `d5acb48` | 34/34 | First release: policy v1, R1–R12; 54 discovery answers |
| Run 3 | 1.1.0 | 2026-12-16 10:39 | `d5acb48` | 34/34 | Change order: holiday window (Nov 15 – Dec 31, 45 days), 10% bonus on late-return credit after the label fee, approval limit $250 → $150. Switched live; 1.0.0 drained and retired |
| Contract check | 1.0.0 / 1.1.0 | 2026-12-16 10:27 | `d5acb48` | 34/34 | Factory contract check scenario |
| Run 2 | 1.0.0 | 2026-12-15 17:15 | `de636bf` | 34/34 | First release; 16 discovery answers |
| Run 2 | 1.1.0 | 2026-12-15 17:22 | `de636bf` | 34/34 | Same change order |

Between run 2 and run 3 (`de636bf` → `d5acb48`): the run-2 debrief misses (answer speed and
deadlines, gift recipients, defect handling, more discovery), connection-level 5xx from the help desk
retried (`1b5a771`), and a 90 s call timeout so a slow call is never re-sent early (`d5acb48`).
After run 3 (`ce6efa0`, not yet used in a scored run): outages retried for up to 150 s with the same
idempotency key (run 3's TK-122 miss) and a discovery question about duplicate approvals. See
RESULTS.md.

## Builder: `pine-demo` (dry runs of the stage loop)

The sample order in `scripts/sample_order/` (a coffee-subscription pause desk), built by the stage loop
with real models. Each row is one build; the commit is in `data/repos/pine-demo`.

| Issue | Version | Verdict | Commit | Note |
|---|---|---|---|---|
| #2 | 1.0.0 | blocked | `9cb95fb` | gate 0/16 (Groq) |
| #3 | 1.0.0 | blocked | `bf9c928` | gate 0/16 — the checker itself was wrong; fixed in `5f2fd2c` |
| #4 | 1.0.0 | blocked | `a2871c2` | gate 14/16 |
| #6 | 1.0.0 | **released without checks** | `c1582a5` | The examiner's reply was cut off, no checks survived, and the gate released on static and smoke checks alone. **This should never have happened.** Fixed in `07e88e0`: the gate now fails closed below 6 checks, and cut-off replies are salvaged. Treat this release as void |
| #7 | 1.0.0 | blocked | `d829cfb` | best attempt 6/13 |
| #8 | 1.0.0 | blocked | `3aedb4d` | gate 8/16 |
| **#9** | **1.0.0** | **released** | `24bbdd0` | **gate 16/16 on attempt 1** (Gemini: builder `gemini-flash-latest`, examiner `gemini-flash-lite-latest`); mold v1.0.0 with 3 marked defaults |
| #10 | 1.1.0 | stopped | `1076a02` | change order; the model provider was overloaded (503); fixed in `fb21125` (wait out, then fall back) |
| #11 | 1.1.0 | blocked | `5234996` | change order: fallback model answered; best attempts 14/16; two attempts were cut-off replies, fixed in `d8620e3` |

`pine-demo` 1.0.0 (#9) is the live version; the 1.1.0 change has not passed its gate yet.
