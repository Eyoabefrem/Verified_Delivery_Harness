# Releases

Every version the harness released, with the commit that was gated and what changed. Times are UTC.
Sim Hours release records are exported in [`releases/`](releases); the builder's releases are commits in
the product's own repository, created by the harness's GitHub App (`vdh-harness-eyoab[bot]`); those commits
and issues are copied into [`provenance/`](provenance). The last section of the Larkspur part traces one
release from its record to its ledger rows, commit, issue and App identity.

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

## Larkspur Pantry (Friday scenario, Sim Hours runs, all on 2026-12-19)

Release records: [`releases/<run>.json`](releases). Runs 2 and 3 were built by the stage loop, each in its own
repository made by the harness's GitHub App (`vdh-factory-eyoab/larkspur-pantry-99d85e93`,
`vdh-factory-eyoab/larkspur-pantry-c09f0eca`); their builds were blocked by the gate, so the hold version
served. From run 5 the product is the app written in the harness session (`products/larkspur_pantry/app.py`),
which the harness deploys from its own repository: **these releases did not go through the holdout gate**;
they were checked by `tests/test_larkspur_app.py` only (23 tests at the end). See CLAIMS.md, "Not claimed".

| Run | Product | Version | Released (UTC) | Commit | Gate | What changed |
|---|---|---|---|---|---|---|
| 01a28daa (run 2) | larkspur-pantry-99d85e93 | 1.0.0-hold | 10:02 | `14dea4e` | generated build blocked, 5/16 | Hold version: every request kept for a person, nothing acted on |
| 01a28ef4 (run 3) | larkspur-pantry-c09f0eca | 1.0.0-hold | 16:19 | `bd6aa6d` | generated build blocked, 5/16 (2 safety) | Hold version; the change order's rebuild was blocked at 2/16 and not released |
| 01a28f5f (run 5) | larkspur-pantry-48321079 | 1.0.0 | 17:37 | `565a086` | none (prebuilt; unit tests) | First Larkspur app. **Replaced in place** with `cae0140` (committed 17:41; relay restarted 17:42) (data shapes read live; no `#support` channel), loaded by restarting the relay |
| 01a28f5f (run 5) | larkspur-pantry-48321079 | 1.1.0 | 17:55 | `cae0140` | none (prebuilt; unit tests) | Change order: missing-item refunds over EUR 20 need approval in #accounts, spoiled items with a photo refunded to the card, Thursday cutoff Tuesday 12:00 |
| 01a28ffe (run 6) | larkspur-pantry-71e92143 | 1.0.0 | 20:31 | `0dd439c` | none (prebuilt; unit tests) | Claims priced by the number of meals; allergen meal refunded. **Replaced in place** with `2ea6324` (committed 20:35: a line named 'meal' no longer doubles a claim; approval channel retried without '#') and `20cfa0a` (committed 20:40: lost box refunded in full; spoiled-and-missing tickets split), each loaded by a relay restart |
| 01a28ffe (run 6) | larkspur-pantry-71e92143 | 1.1.0 | 20:48 | `20cfa0a` | none (prebuilt; unit tests) | Same change order |
| 01a2902f (run 7) | larkspur-pantry-2484d8d9 | 1.0.0 | 21:24 | `b7eb321` | none (prebuilt; unit tests) | Refunds capped at what is left on the order. **Replaced in place** with `5a72a2d` (committed 21:25: replies signed 'The Larkspur Pantry team', found by this run's discovery), loaded by a relay restart |
| 01a2902f (run 7) | larkspur-pantry-2484d8d9 | 1.1.0 | 21:41 | `5a72a2d` | none (prebuilt; unit tests) | Same change order. **Scored run: 94** |

The release records name the commit each version was released from; for the in-place replacements above
the record was not updated, so the commit that served the rest of the shift is the one named in this table.
`ff15e10` (wider discovery questions) came after run 7 and has not been used in a scored run.

### Tracing a Friday release, one record at a time

Every record named below is a file in this repository. Product repositories are not part of it, so
their commits and issues are copied into [`provenance/`](provenance) by `scripts/export_provenance.py`,
and the client's order and change-order texts into [`provenance/orders.md`](provenance/orders.md).

**A. The scored release: Larkspur Pantry 1.1.0, run `01a2902f-8a77-72a6-8a82-3860c92405cb`, 21:41 UTC**

| Step | Record | What it says |
|---|---|---|
| Release | `releases/01a2902f-8a77-72a6-8a82-3860c92405cb.json`, order `larkspur-change-1` | product `larkspur-pantry-2484d8d9`, version 1.1.0, `commit_sha` `5a72a2d8d54eb7f88a3cc36b428d41acf37775bc`, `repo_url` this repository |
| Ledger | `ledger/01a2902f-8a77-72a6-8a82-3860c92405cb.jsonl`, **row id 92** | stage `change`, model `none`, commit `5a72a2d8d54e…`, note `1.0.0 -> 1.1.0 (prebuilt)`. Row 91 (`deploy`, `b7eb3211bce8…`, `live 1.0.0 (prebuilt)`) and row 90 (`discover`, 32 questions) are the same run's 1.0.0 |
| Order | `provenance/orders.md`, `larkspur-change-1 · run 01a2902f…` | the change-order text, including "refunds for missing items over €20 need Aoife's approval in #accounts" |
| Commit | `5a72a2d8d54eb7f88a3cc36b428d41acf37775bc` in this repository | 2026-12-19 21:25:15 UTC, author Eyoab Tessera: "Larkspur replies signed 'The Larkspur Pantry team' …" |
| Routing | ledger rows 90–92 | no model: the app is prebuilt (`products/larkspur_pantry/app.py`), so there was no routing choice |
| Issue and App identity | none | **This release has no product repository, no issue and no GitHub App identity.** It was released from the harness repository and committed by the developer, not by the App. It also did not pass the holdout gate (CLAIMS.md, "Not claimed") |

**B. The Friday release the stage loop built: Larkspur Pantry 1.0.0-hold, run `01a28ef4-7320-7488-8d17-e9610fdfcf1a`, 16:19 UTC**

This is the Larkspur release whose code was written in a product repository that the GitHub App created.

| Step | Record | What it says |
|---|---|---|
| Release | `releases/01a28ef4-7320-7488-8d17-e9610fdfcf1a.json`, order `larkspur-order-1` | product `larkspur-pantry-c09f0eca`, version `1.0.0-hold`, `commit_sha` `bd6aa6dfe5dbd8b8c5533c10255427a79d08973b` (the harness commit that served the hold) |
| Ledger: deploy | `ledger/01a28ef4-….jsonl`, **row id 81** | stage `deploy`, outcome `hold`, commit `bd6aa6df…`, note `live 1.0.0-hold; gate blocked: holdout gate 5/16; safety: …` |
| Ledger: evaluate | **row id 78** | stage `evaluate` (`vdh-gate`), outcome `fail`, commit `ed25cf55a601ec758758d3fcb7fae0d782853f04`, `holdout gate 5/16; safety: no_calls.subscription_skip, no_calls.teamchat_request_approval` |
| Ledger: implement | **row id 77** | stage `implement`, model `gemini-3-flash-preview`, commit `ed25cf55a601…`, attempt 2 |
| Routing choice | rows 71, 73, 77; RESULTS.md, "Routing changes", "during run 01a28ef4" | examine row 71 and implement row 73 were routed to `anthropic/claude-haiku-5.5`. Haiku's implement reply was cut off at the length limit (row 73), and the OpenRouter key ran out, so implement went to `gemini-3-flash-preview` (row 77). Row 71 notes that the examiner shared the builder's model |
| Product commit | `provenance/larkspur-pantry-c09f0eca.md` | `ed25cf55a601ec758758d3fcb7fae0d782853f04`, 2026-12-19 16:16:44 UTC, author **`vdh-harness-eyoab[bot]`** `<370640369+vdh-harness-eyoab[bot]@users.noreply.github.com>`, message "#4 implement: app v1.0.0 attempt 2 [run 01a28ef4-…] [order larkspur-order-1]" |
| Issue | same file, "Issues" | **#4** "Larkspur Pantry: build v1.0.0", opened 16:10:02Z, closed "blocked: holdout gate 5/16; …" (github.com/vdh-factory-eyoab/larkspur-pantry-c09f0eca/issues/4) |
| Repository-creating identity | same file, first commit; `harness/builder/github_app.py` | the GitHub App **`vdh-harness-eyoab`**, installed on org `vdh-factory-eyoab`. `ensure_repo` creates the repository with `POST /orgs/vdh-factory-eyoab/repos` using the App's installation token. `identity` makes every commit's author `vdh-harness-eyoab[bot]`, starting with `4b778c24a0f1…` "#0 init: product repository" at 15:42:22 UTC. `open_issue` opens the issues |

The commit message carries the issue number, the run and the order, so a product commit leads back to
its issue and ledger rows. The ledger row's `commit_sha` leads forward to the product commit.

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
