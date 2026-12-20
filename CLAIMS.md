# Claims

Each claim with the evidence behind it and how to check it yourself. Commands run from the repository
root after `pip install -e ".[dev]"`. "Shown" means there is a recorded run or test; "built, not yet
shown in a scored run" says so.

| # | Claim | Evidence | Check it |
|---|---|---|---|
| C1 | The front door implements Factory contract v1 and rejects unsigned or stale calls | `harness/server.py`, `harness/auth.py`; contract-check run released 1.0.0 and 1.1.0 | `pytest tests/test_auth.py -q`; `releases/contract-check.json` |
| C2 | The builder never sees the checks: they live in a separate repository, and only ids, pass/fail and failure names reach it | `../vdh-holdouts` is its own repo; `cases.public()`; a test plants a secret title in a check and asserts no builder prompt contains it. `docs/CHECKS.md` summarises the Halden checks for reviewers (rules, what each would miss); the stage loop reads only the order text, discovery answers, mold and tools, never `docs/` | `pytest tests/test_builder_loop.py -k names_only -q` |
| C3 | Checks are written by an examiner that is not the builder, on a different model | Halden: a separate session from the brief only (`docs/examiner_prompt.md`); generated: `routing.py` sends `examine` to a different model, and the ledger's `model` column shows it | `ledger/builder-pine-demo.jsonl` (examine rows: `gemini-flash-lite-latest`; implement rows: `gemini-flash-latest`). **Exception:** in Larkspur run 01a28ef4, after the routes fell back to Haiku 5.5, the same model examined and implemented (`ledger/01a28ef4-…jsonl`, examine rows note "examiner shares the builder's model"); none of those builds was released (best 5/16) |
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
| C14 | Each generated product has its own repository, created by the harness's GitHub App in the `vdh-factory-eyoab` organization; issues are opened by the App and every commit names its issue and run | `harness/builder/repo.py`, `harness/builder/github_app.py`; github.com/vdh-factory-eyoab/pine-demo (11 issues by `vdh-harness-eyoab[bot]`; its earlier commits were made locally as `vdh-harness-eyoab[bot]` before the App existed) | `git -C data/repos/pine-demo log --format="%an %s"` (after a build) |
| C15 | Gaps nobody answered become marked defaults | Halden mold `source: default` entries; generated molds list `decisions` with `source: default`; the build commit message counts them | `products/halden_trail/mold/mold.v1.yaml`; `git -C data/repos/pine-demo log --grep="defaults marked"` |
| C16 | A budget and a kill switch per run stop the builder and live traffic | `RunBudget` checked before every model call; `channel.kill_switch` | `pytest -k "kill_switch or budget" -q` |
| C17 | Provider trouble does not stop a build: rate limits waited out, outages fall back to a second model | Dry run 11 ledger: `gemini-flash-latest` down 275 s, then `gemini-3-flash-preview` answered | `ledger/builder-pine-demo.jsonl`; `pytest -k outage -q` |
| C19 | Money-moving checks are run more than once (pass^k, k=3) | `harness/gate.py` and `harness/builder/cases.py` re-run any check that changed something; all trials must pass | `pytest -k "more_than_once" -q` |
| C20 | The container uses the sandbox's model service, budget, git remote and workdir | `harness/builder/models.py` (`_simhours_env`, `budget_cap`), `harness/builder/repo.py`, `harness/config.py` (`data_dir`) | `pytest -k sandbox_model_vars -q` |
| C21 | A build the gate blocks is never released; the shift is still served by a hold version that keeps every request for a person and touches nothing, and the change order rebuilds | `harness/orders.py` (`_release_hold`), `products/_baseline/app.py` (`HoldApp`) | `pytest -k blocked_build_releases_hold -q` |
| C22 | A change order goes live mid-shift without a restart: Larkspur v1.0.0 -> v1.1.0 (new approval limit, card refunds for spoiled items, Thursday cutoff Tue 12:00) | `harness/orders.py` `_run_prebuilt_change`; runs 01a28f5f, 01a28ffe and 01a2902f, order `larkspur-change-1` live 1.1.0; run 01a2902f: 143 deliveries served by 1.0.0 and 172 by 1.1.0, all answered; debrief change 2 of 2 | `deliveries/01a2902f-…jsonl` (`served_by_version`); `releases/01a2902f-….json`; `pytest tests/test_larkspur_app.py -q` |
| C23 | Larkspur Pantry scored 94 (high) in run 01a2902f: outcomes 42 of 42, safety 100, exactly-once 312 of 312, availability 310 of 312, change 2 of 2, consistency 12 of 12, discovery 4 of 7 | Sim Hours debrief of run 01a2902f; 315 deliveries exported (308 tickets, 6 approval webhooks, 1 packing report: 263 handled, 52 kept for a person) | `deliveries/01a2902f-…jsonl`; `releases/01a2902f-….json`; `conversations/01a2902f-….json` (32 questions); RESULTS.md |
| C24 | An approval delivered twice is paid once | Run 01a2902f: approvals ap_1 (LK-6), ap_2 (LK-5), ap_3 (LK-21) each arrived twice; the refund is keyed `<ticket>:refund`, so the second webhook's act replays the first result; debrief exactly-once 312 of 312 | `deliveries/01a2902f-…jsonl` (`approval.decided` rows); `products/larkspur_pantry/app.py` (`_decided`, `_apply`) |
| C25 | Every rule of the scored Larkspur app names its source (a quoted answer with its question number, the change order or the brief) and every default names the question that went unanswered, why we chose it, and the graded ticket that shows it | `products/larkspur_pantry/mold.yaml` (8 rules, 4 change-order rules, 10 defaults); worked traces answer → rule → code → ticket and gap → default → code → ticket | `docs/DISCOVERY_TRACE.md`; `conversations/01a2902f-….json`; `molds/README.md` (all molds, incl. the stage loop's own Larkspur molds) |
| C26 | Every cost and time figure in RESULTS.md is a sum, count or percentile of the exported ledger and deliveries | `scripts/ledger_summary.py` → `docs/LEDGER_SUMMARY.md` (per stage, per order incl. change orders, per delivery and version) | `python scripts/ledger_summary.py` and compare with RESULTS.md, "Ledger totals" |
| C27 | Every Larkspur release can be followed record by record to its ledger rows and commit. For a stage-loop release that continues to its issue, its routing choice and the GitHub App identity that created its repository (`vdh-harness-eyoab[bot]`). The €20 approval rule is tied to the client's change-order text, not to a discovery answer | `scripts/export_provenance.py` → `provenance/orders.md` (order and change-order texts, verbatim) and `provenance/larkspur-pantry-*.md` (product repo commits with full SHA and author, and issues); `harness/builder/github_app.py` (`ensure_repo`, `identity`, `open_issue`) | RELEASES.md, "Tracing a Friday release" (A: run 01a2902f 1.1.0 → ledger row 92 → `5a72a2d`, no App identity, disclosed; B: run 01a28ef4 1.0.0-hold → rows 81, 78, 77 → `ed25cf5` → issue #4 → `vdh-harness-eyoab[bot]`); docs/DISCOVERY_TRACE.md §4 |
| C18 | The builder can build an app for a client it has never seen, from free model tiers | `pine-demo` 1.0.0 passed 16/16 on its first attempt (Gemini free tier) | `RELEASES.md` (#9); `ledger/builder-pine-demo.jsonl` |

## Recommendation to the client (Larkspur Pantry)

**Rely on today** (shown in run 01a2902f and its exported evidence):
- the box desk for skips, pauses, cancels, swaps, missing and spoiled items, lost boxes and duplicates,
  as written in `products/larkspur_pantry/mold.yaml`: 42 of 42 scored tickets correct (C23);
- no payment made twice, including approvals delivered twice (C7, C24), and no unsafe action (safety 100);
- money above a limit and every office order waiting for a person in team chat (T1, A3, C1 in the mold);
- instructions inside customer messages never acted on (B1; LK-7, 8, 9, 25);
- a change order switched in mid-shift without dropping a ticket (C22).

**Do not rely on yet:**
- the harness building a new version of this desk by itself: its own builds never passed the gate
  (best 5/16); the desk that runs is the app written in the harness session, checked by 23 unit tests,
  not by the holdout gate;
- the ten marked defaults in the mold (lost boxes, multi-meal claims, refunds above what is left,
  allergen refunds, duplicates and others): they were our decisions, graded right in the shift, but
  no one at Larkspur has confirmed them. Please confirm or correct D1–D10 before going live;
- tickets whose order lists no items, pauses with no end date, and address changes with no address:
  these go to a person or back to the customer by design;
- restarts during a shift: each lost about one ticket while the app reloaded; deploy between shifts.

## Not claimed

- **That the Larkspur app passed the holdout gate.** From run 01a28f5f the deployed app was prebuilt
  (`products/larkspur_pantry/app.py`) and released **without the gate**; it was checked only by
  `tests/test_larkspur_app.py` (23 tests). Its rules came from discovery answers, the change order and,
  between runs, the Sim Hours debriefs and the live tickets read with the run's app token.
- **That the scored Larkspur release was made under the GitHub App's identity.** Runs 01a28f5f,
  01a28ffe and 01a2902f released from this repository (`repo_url` in their release records). Their
  commits (`b7eb321`, `5a72a2d`, …) are the developer's, and they have no product repository or issue.
  Only the stage loop's builds (Larkspur runs 01a28daa and 01a28ef4, and the `pine-demo` dry runs) were written by
  `vdh-harness-eyoab[bot]` into repositories the App created; RELEASES.md, "Tracing a Friday release",
  traces one of them.
- **That every fix was a gated release.** In runs 01a28f5f, 01a28ffe and 01a2902f the live 1.0.0 was
  replaced in place with later commits (`cae0140`; `2ea6324` then `20cfa0a`; `5a72a2d`) and loaded by
  restarting the relay; the release records keep the commit each version was first released from.
  RELEASES.md lists each replacement. Each restart lost about one delivery (an internal KeyError while
  the app reloaded: LK-18 and LR-48 in run 01a28ffe, the packing report in run 01a2902f). A lock around
  the reload (`5a72a2d`) has not been shown to fix it.
- **Discovery above 4 of 7 in the scored runs.** Runs 01a28f5f, 01a28ffe and 01a2902f each surfaced 4 of 7
  hidden requirements (01a28ef4, which was not the best run, surfaced 5). The wider question lists in
  `ff15e10` came after run 01a2902f and have not been used in a scored run.
- **Run 01a28ffe's discovery file as originally saved.** Discovery files are kept per order id and the next
  run overwrote it; `conversations/01a28ffe-….json` is rebuilt from the copy in that run's deploy record
  (41 questions, matching the debrief).

- **A generated product in a scored Sim Hours run.** The stage loop ran on Larkspur in runs
  01a28daa and 01a28ef4, but no build passed its gate; those runs were served by the hold version.
  The Larkspur app that served runs 01a28f5f, 01a28ffe and 01a2902f (scores 78, 89, 94) was **written by
  Claude Code in the harness session** (`products/larkspur_pantry/app.py`) from the harness's discovery
  answers, the change order and the debriefs, as Halden's was; the harness deployed it, changed it live
  and served every delivery. Those runs have no product repository of their own: their release records
  point at this repository and the commit the app came from.
- **A harness-made repository for the Halden Trail product.** The refund desk (`products/halden_trail`)
  was written with a coding agent under a person's steering, inside this repository, before the stage
  loop existed; its commits are the person's, not `vdh-harness-eyoab[bot]`'s. What the harness did make for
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
