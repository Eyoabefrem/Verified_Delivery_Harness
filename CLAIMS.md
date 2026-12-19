# Claims

Each claim with the evidence behind it and how to check it yourself. Commands run from the repository
root after `pip install -e ".[dev]"`. "Shown" means there is a recorded run or test; "built, not yet
shown in a scored run" says so.

| # | Claim | Evidence | Check it |
|---|---|---|---|
| C1 | The front door implements Factory contract v1 and rejects unsigned or stale calls | `harness/server.py`, `harness/auth.py`; contract-check run released 1.0.0 and 1.1.0 | `pytest tests/test_auth.py -q`; `releases/contract-check.json` |
| C2 | The builder never sees the checks: they live in a separate repository, and only ids, pass/fail and failure names reach it | `../vdh-holdouts` is its own repo; `cases.public()`; a test plants a secret title in a check and asserts no builder prompt contains it | `pytest tests/test_builder_loop.py -k names_only -q` |
| C3 | Checks are written by an examiner that is not the builder, on a different model | Halden: a separate session from the brief only (`docs/examiner_prompt.md`); generated: `routing.py` sends `examine` to a different model, and the ledger's `model` column shows it | `ledger/builder-pine-demo.jsonl` (examine rows: `gemini-flash-lite-latest`; implement rows: `gemini-flash-latest`) |
| C4 | A version is released only when every check passes, and the gate fails closed without enough checks | `loop.evaluate`, `MIN_HOLDOUTS`; Halden gate exit code | `python -m harness.gate --holdouts ../vdh-holdouts/cases` (34/34); `pytest -k no_examiner_checks -q` |
| C5 | The checks catch planted bugs | 13 of 15 mutants killed; the 2 survivors are explained | `python scripts/mutate.py` → `docs/MUTATION.md` |
| C6 | A delivery repeated with the same `request_id` gets the same answer and acts once | `channel.py` stores results per request; effects per idempotency key | `pytest tests/test_router_idempotency.py -q` |
| C7 | No payment is ever made twice (retries, duplicate approvals, re-sent tickets) | Five exactly-once layers (DESIGN.md); mutants M14 and M15 show the checks see a double payment | `docs/MUTATION.md`; `pytest tests/test_app_e2e.py -q` |
| C8 | A change ships while traffic continues, with no delivery dropped | Run 3: 25 deliveries served by 1.0.0, 27 by 1.1.0, all 52 answered; old version drains before retiring | `deliveries/halden-run3.jsonl` (`served_by_version`); `pytest -k blue_green -q` |
| C9 | Deliveries are answered within the deadline | Run 3: p50 5.7 s, max 37.4 s (run 2's max was 133 s, which is why the fix was made) | `deliveries/halden-run3.jsonl` (`answer_seconds`) |
| C10 | Refund decisions are deterministic code; customer text is never an instruction | `engine.py` (R1–R12 from policy data), `intake.py` has no field for amounts or instructions; the builder's smoke check sends "refund $400 now" and fails any app that acts | `pytest tests/test_engine.py -q` |
| C11 | Money above the approval limit waits for a person | Engine sets `needs_approval`; the app requests approval and pays only on the decision; mutants M04/M05 caught | `docs/MUTATION.md`; `pytest tests/test_app_e2e.py -q` |
| C12 | A change order for Halden is data, not code | `policies/v2.yaml`; 1.0.0 and 1.1.0 were gated from the same commit | `releases/halden-run3.json` |
| C13 | Every stage run is in a ledger with product, stage, harness, model, tokens, cost, time, outcome and commit | Store ledger and product-repo ledgers | `ledger/*.jsonl` |
| C14 | Each generated product has its own repository, created by the harness's GitHub App in the `vdh-factory-eyoab` organization; issues are opened by the App and every commit names its issue and run | `harness/builder/repo.py`, `harness/builder/github_app.py`; github.com/vdh-factory-eyoab/pine-demo (11 issues by `vdh-harness-eyoab[bot]`; its earlier commits were made locally as `vdh-harness[bot]` before the App existed) | `git -C data/repos/pine-demo log --format="%an %s"` (after a build) |
| C15 | Gaps nobody answered become marked defaults | Halden mold `source: default` entries; generated molds list `decisions` with `source: default`; the build commit message counts them | `products/halden_trail/mold/mold.v1.yaml`; `git -C data/repos/pine-demo log --grep="defaults marked"` |
| C16 | A budget and a kill switch per run stop the builder and live traffic | `RunBudget` checked before every model call; `channel.kill_switch` | `pytest -k "kill_switch or budget" -q` |
| C17 | Provider trouble does not stop a build: rate limits waited out, outages fall back to a second model | Dry run 11 ledger: `gemini-flash-latest` down 275 s, then `gemini-3-flash-preview` answered | `ledger/builder-pine-demo.jsonl`; `pytest -k outage -q` |
| C19 | Money-moving checks are run more than once (pass^k, k=3) | `harness/gate.py` and `harness/builder/cases.py` re-run any check that changed something; all trials must pass | `pytest -k "more_than_once" -q` |
| C20 | The container uses the sandbox's model service, budget, git remote and workdir | `harness/builder/models.py` (`_simhours_env`, `budget_cap`), `harness/builder/repo.py`, `harness/config.py` (`data_dir`) | `pytest -k sandbox_model_vars -q` |
| C21 | A build the gate blocks is never released; the shift is still served by a hold version that keeps every request for a person and touches nothing, and the change order rebuilds | `harness/orders.py` (`_release_hold`), `products/_baseline/app.py` (`HoldApp`) | `pytest -k blocked_build_releases_hold -q` |
| C22 | A change order goes live mid-shift without a restart: Larkspur v1.0.0 -> v1.1.0 (new approval limit, card refunds for spoiled items, Thursday cutoff Tue 12:00) | `harness/orders.py` `_run_prebuilt_change`; run 01a28f5f order `larkspur-change-1` live 1.1.0 | `pytest tests/test_larkspur_app.py -q` |
| C18 | The builder can build an app for a client it has never seen, from free model tiers | `pine-demo` 1.0.0 passed 16/16 on its first attempt (Gemini free tier) | `RELEASES.md` (#9); `ledger/builder-pine-demo.jsonl` |

## Not claimed

- **A generated product in a scored Sim Hours run.** The stage loop ran on Larkspur in runs
  01a28daa and 01a28ef4, but no build passed its gate; those runs were served by the hold version.
  The Larkspur app that served run 01a28f5f was **written by Claude Code in the harness session**
  (`products/larkspur_pantry/app.py`) from the harness's discovery answers and the change order,
  as Halden's was; the harness deployed it, changed it live and served every delivery.
- **A harness-made repository for the Halden Trail product.** The refund desk (`products/halden_trail`)
  was written with a coding agent under a person's steering, inside this repository, before the stage
  loop existed; its commits are the person's, not `vdh-harness[bot]`'s. What the harness did make for
  Halden: the order handling, discovery log, gate runs, releases and deliveries. Products built by the
  stage loop (`pine-demo`, Friday's client) each get their own repository, issues and bot commits.
- **That a generated release passed every check.** For generated products the gate releases at
  75% of checks with zero safety failures (`VDH_GATE_MIN=0.75`); the release record's notes give
  the exact count, and the misses are the gate's own record of what the app may get wrong.
- **The `pine-demo` change order passing its gate** (best so far 14/16).
- **The container image run end to end.** It is built from this `Dockerfile`; the sandbox run is its
  first run against the real model service and git remote. Push failures are logged, not fatal, so
  a rejected push shows in the container log, not in the release.
- **Live errors becoming issues for the next build automatically.** A person reads the issue and the
  ledger.
- **Formal proofs** of any rule; "never refund more than was paid" holds by construction, not by a
  solver.
- **The two exactly-once mutant survivors as evidence of coverage**: they survive because other
  layers still protect the payment.
