# Results

What happened when the harness ran, including what went wrong. Numbers come from the exported
evidence in this repository (`deliveries/`, `ledger/`, `releases/`, `docs/MUTATION.md`) and from the
Sim Hours scores; the commands to reproduce each are in CLAIMS.md.

## Halden Trail in Sim Hours

| Run | Score | Deliveries | Served by 1.0.0 / 1.1.0 | Answer time p50 / max | Notes |
|---|---|---|---|---|---|
| 1 | 48 | – | – | – | Spoiled run; not used |
| 2 | 83 | 52 (44 handled, 8 deferred) | 24 / 28 | 14.3 s / **133.1 s** | Slowest answer far over the deadline; debrief misses fixed before run 3 |
| **3 (submitted interim)** | **98** | 52 (46 handled, 6 deferred) | 25 / 27 | **5.7 s / 37.4 s** | Change order switched live mid-shift; no delivery dropped |

- **Change while live:** in run 3, deliveries before the switch were served by 1.0.0 and after it by
  1.1.0 (`served_by_version` on every row of `deliveries/halden-run3.jsonl`); the old version drained
  and retired.
- **Gate:** every Halden release passed 34/34 holdout checks; the same checks run today
  (`python -m harness.gate`).
- **Discovery:** run 3 asked 54 questions (`conversations/halden-run3.halden-order-1.json`), up from
  16 in run 2.
- **Run 3's misses** (from the Sim Hours debrief): a help-desk outage outlasted our retry window on
  one ticket (TK-122), and duplicate approvals were not asked about in discovery. Both are fixed in
  `ce6efa0` (outage retries up to 150 s; a discovery question about duplicates) but have not been
  through a scored run.

## Are the checks strong? Mutation testing

`python scripts/mutate.py` plants one bug at a time in the refund desk and runs the real gate:
**13 of 15 planted bugs caught** ([docs/MUTATION.md](docs/MUTATION.md)). Every policy rule
mutated (R1 window and boundary, R4 final sale, R5 label fee, R7 deduction, R10 limit and its
boundary, R11 disputes and abuse limit, R12 kit proration, money rounding) fails at least one check;
the label fee is covered most (15 checks), the dispute rule least (1 check).

The two survivors are not weak checks: they remove only the lowest of five exactly-once layers, and
the layers above still stop any double payment. Removing those layers as well (M14, M15) is caught.
Where coverage is thinnest — single checks for disputes, the abuse limit, rounding and the R7
deduction — is where we would ask the examiner for more cases next.

## The builder (stage loop) on a client it has never seen

The sample order (`scripts/sample_order/`, a coffee-subscription pause desk) was built eleven times
with real models on free tiers between Dec 16 and 17. Each failure exposed a gap in the harness, not
only in the model; every row's fix is a commit.

| # | Provider | Outcome | What it showed | Fix |
|---|---|---|---|---|
| 1 | Groq | no call made | model name was empty | provider aliases, clear error (`fa30430`) |
| 2 | Groq | 0/16 | app required `request_id` in the payload; builder and examiner guessed different field names | mold carries a data contract (`062ece8`) |
| 3 | Groq | 0/16 | **the checker** compared the runtime-made idempotency key; the same app re-scored 16/16 | never compare runtime-made args (`5f2fd2c`) |
| 4 | Groq | 14/16 | mold invented a retry count and an HTTP status field | one meaning for outages; invented numbers must be marked defaults (`65647f7`) |
| 5 | Groq | 12/16, crash | failed retries counted as calls; "re-send" meant different things; prompt over the free tier's window | count answered reads; one re-send rule; shrink oversized requests (`c5debb3`) |
| 6 | Groq | **released with no checks** | examiner reply cut off; the gate opened anyway | **gate fails closed**; salvage cut-off replies (`07e88e0`) |
| 7 | Groq | 6/13 | mold invented a delivery kind and hand-offs without a tool | mold check before building (`4c78fe3`) |
| 8 | Groq | 8/16, crash | examiner fixtures off the mold's data shapes; prompt alone over the window | drop off-contract checks; lean prompt (`3d47c16`) |
| 9 | **Gemini** | **16/16, released** | first attempt passed; 3 defaults marked | – |
| 10 | Gemini | stopped | provider overloaded (503 "high demand") | wait out outages, then fall back (`fb21125`) |
| 11 | Gemini | 14/16 (change order) | fallback worked; two replies cut off; result reported the last attempt, not the best | keep the best attempt; never evaluate a cut-off module (`d8620e3`) |

The full stage ledger of these builds is `ledger/builder-pine-demo.jsonl` (78 rows: model, tokens,
time, outcome and commit per stage).

**What we take from it.** With a weak model and an 8 000-token-per-minute window, most failures were
disagreements between builder and examiner about things the mold left open. The fixes moved those
decisions into the mold (data shapes, outage meaning, re-sends, hand-offs) and made the harness
check the mold, and the examiner's checks, against it before building. On Gemini the same order
passed on the first attempt. Run 6 is the most important row: a gate that opens when its examiner
fails is not a gate; it now fails closed.

## Larkspur Pantry (Friday scenario)

| Run | Composite | What happened |
|---|---|---|
| 01a28d82 | 0 (ended) | Sim Hours outage; the relay socket hung, the order never reached the builder. Fixed: capped polls, jittered reconnect. |
| 01a28daa | 44 (no-app baseline 46) | Build reached 5/16 on the holdouts, gate blocked, the hold version served the shift: safety 100%, exactly-once 312/312, availability 267/312, outcomes 1/42, change 0/2 (the change order never reached the relay; sent during the second outage), **discovery 0 of 7 hidden requirements**. |
| 01a28ef4 | **56** (average tier) | New discovery: 54 questions, **5 of 7 hidden requirements**. Builds blocked by our own gate (examiner reply cut off; a test-runner bug treated reads as keyless writes; no time-zone data on Windows), so the hold version served: outcomes 1/42, change 0/2 (the change order arrived and was rebuilt, blocked at 2/16), safety 100%, exactly-once 312/312, availability 309/312, consistency 12/12. The OpenRouter key ran out during the rebuilds. |
| 01a28f33 | 4 (ended) | Sim Hours world down from 16:48 to ~17:28 UTC: 53 of 56 discovery questions failed. Ended by us. |
| 01a28f5f | 78 (above average) | Prebuilt app (see "The Larkspur app" below). Discovery 56 questions, no errors. v1.0.0 live at 17:37 UTC; the first minutes failed on our guesses about data shapes (an unknown `#support` channel, `item`/`price` order lines, subscription ids), fixed from live reads and redeployed at 17:42; the change order went live as v1.1.0 mid-shift. 310 deliveries in all: 175 handled, 135 kept for a person (the first five minutes, and many Sim Hours connection errors). |
| 01a28ffe | 89 (high) | Same prebuilt app, corrected from run 5's debrief (23 of 42 outcomes, 4 of 7 discovery, 1 of 2 change checks): claims priced by the number of meals (the change order's EUR 20 approval), a meal packed with a declared allergen refunded. Two fixes during the run, found by reading the scored tickets, each loaded by a relay restart: a line named 'meal' no longer doubles a one-meal claim and the approval channel is retried without '#'; a box that never arrived is refunded in full (approval at EUR 300 or for office), and a ticket with one spoiled and one missing item gets credit and refund separately. Change order live as v1.1.0; its approval came back and the refund was made once despite a duplicate webhook. Per-measure debrief not loaded (Sim Hours timeouts). |
| 01a2902f | **94** (high; best Larkspur run) | Same app with every run-6 fix loaded from the start, refunds capped at what is left on the order (LK-12), and discovery asking concrete per-role questions first: it found a rule earlier runs missed (roisin: sign replies 'The Larkspur Pantry team'), added during the run with one relay restart. Every scored LK ticket we checked came out as intended; the Monday packing report arrived during the restart and failed (KeyError). Change order live as v1.1.0, its approvals acted on once despite duplicate webhooks. |

Why discovery found nothing: Larkspur's people answer only concrete questions, and Sim Hours ignores near repeats. Our four generic probes, sent to every person, and the templated "What are the exact rules for X?" follow-ups got deflections, and 22 of the 30 questions were counted as near repeats. Since then, a client whose people offer no suggested questions gets one distinct opener each, then about 11 concrete questions per person that the plan model writes from the brief and the openers (each names one situation and asks for a number, time, limit or approver), then follow-ups on what was heard. No question that shares most of its words with an earlier one is sent. Without a model a fixed bank of concrete questions is used.


**Model cost per Larkspur run** (sums of `cost_usd` in `ledger/<run>.jsonl`): run 01a28daa **$1.19**
(Sonnet 5.5 $1.09, gpt-5.4-mini $0.09, Haiku 5.5 $0.01); run 01a28ef4 **$0.82** (Sonnet 5.5 $0.66,
Haiku 5.5 $0.09, gpt-5.4-mini $0.07; Gemini rows are free-tier and unpriced); runs 01a28f5f, 01a28ffe and
01a2902f **$0.00**: the app was prebuilt and discovery's questions came from the harness's own lists
(the ledger's `discover` rows have model `none`). Sim Hours left cost unmeasured in the scored runs
("the run used no model gateway").

**Ledger totals, per stage, per change and per delivery** (all from `docs/LEDGER_SUMMARY.md`, generated
by `python scripts/ledger_summary.py` from `ledger/` and `deliveries/`; re-run it to check every figure here):

| Figure | Value | Row in the summary |
|---|---|---|
| Run 01a28daa, analyse (3 runs, Sonnet 5.5) | $0.3281, 308.1 s | `ledger/01a28daa…` analyse |
| Run 01a28daa, implement (6 runs, 2 cut off) | $0.7644, 401.5 s | implement |
| Run 01a28daa, examine (2 runs, gpt-5.4-mini) | $0.0877, 67.4 s | examine |
| Run 01a28daa, total | **$1.1893**, 22 stage runs | all |
| Run 01a28ef4, new product / change order | $0.6915 (27 stage runs) / **$0.1288** (10 stage runs) | per-order table |
| Run 01a28ef4, examine (4 runs; 1 cut off) | $0.1046, 744.4 s | examine |
| Run 01a28ef4, total | **$0.8203**, 37 stage runs | all |
| Runs 01a28f5f / 01a28ffe / 01a2902f, change order deployed | 16.8 s / 21.6 s / 16.0 s, $0 | per-order table, `larkspur-change-1` |
| Run 01a2902f, answer time per delivery | p50 **5.1 s**, p95 24.6 s, max 62.4 s (143 by 1.0.0, 172 by 1.1.0) | `deliveries/01a2902f…` |
| Run 01a28ffe, answer time per delivery | p50 4.9 s, max 49.3 s | `deliveries/01a28ffe…` |
| Halden run 3, answer time per delivery | p50 5.7 s, max 37.4 s (run 2: max 133.1 s, the reason for the deadline fix) | `deliveries/halden-run3`, `halden-run2` |
| `pine-demo` builder dry runs | 78 stage runs, $0 (free tiers, unpriced), 1692.0 s | `ledger/builder-pine-demo` |

Run 7 (01a2902f) per-measure debrief: outcomes 42 of 42, safety 100, exactly-once 312 of 312,
availability 310 of 312 (two Sim Hours-side timeouts, LM-10 and LM-11), change 2 of 2, consistency
12 of 12, discovery 4 of 7 (32 questions). Run 6 (01a28ffe): outcomes 36 of 42 (LK-1, 4, 5, 6, 14 answered
before that run's in-place fixes were loaded; LK-12 refused by payments), discovery 4 of 7 (41 questions),
availability 310 of 312, change 2 of 2.

### The Larkspur app (run 01a28f5f)

The stage loop could not get a Larkspur build through its own gate: with Sonnet 5.5 the examiner's
reply was cut off, then a runner bug and Windows time-zone data blocked good attempts, and once the
$3 OpenRouter key was spent the free Gemini model reached 2/16 at best offline. So, as for Halden,
the product was written in the harness session by Claude Code under the author's direction:
`products/larkspur_pantry/app.py`, from the harness's own discovery answers
(`data/discovery/larkspur-order-1.json`) and the change order's text, never from the holdouts or the
grader. The harness still did discovery, the deployment, the change order (v1.1.0 = the same app with
`CHANGE_V2 = True`), the ledger and every delivery (`harness/orders.py`, `_run_prebuilt`). Before release
it waited (`VDH_PREBUILT_WAIT`) while the practice copy and live reads with the app token were used
to check the data shapes; most shapes were only visible once tickets arrived, which is why the first
five minutes of the shift went to a person.

## Routing changes

| When | Change | Reason | Measured effect |
|---|---|---|---|
| Dec 17 | all stages Groq (`gpt-oss-120b`, examiner `qwen3.8-27b`) → Gemini (`gemini-flash-latest`, examiner `gemini-flash-lite-latest`) | Groq free tier's 8 000 tokens/min cut replies and refused prompts (dry runs 1–8) | first Gemini build passed 16/16 on attempt 1 (run 9) |
| Dec 17 | fallback added: `gemini-3-flash-preview` | `gemini-flash-latest` returned 503 for minutes (run 10) | run 11's analyse answered after 275 s down, on the fallback |
| Dec 19 | examiner → `openrouter:anthropic/claude-sonnet-5.5`; fallback → `openrouter:anthropic/claude-haiku-5.5` | examiner from a different vendor than the Gemini builder; Gemini answered a one-word ping in 32.8 s; a $3/week OpenRouter key, guarded at $0.60 per run and a $0.30 reserve | probes: Sonnet 5.5 1.6 s, Haiku 5.5 1.2 s, $0.00008 for both; effect on a full build is recorded in the Larkspur ledger |
| Dec 19 | every stage on OpenRouter: analyse + implement `anthropic/claude-sonnet-5.5`, plan `anthropic/claude-haiku-5.5`, examiner `openai/gpt-5.4-mini` (a different vendor from the builder), fallback `anthropic/claude-haiku-5.5`; Gemini off | one paid key with real per-call cost in the ledger instead of a slow free tier; budget $3/week, guarded at $1.00 per run and a $0.30 reserve | examiner probe 3.4 s, $0.000035; full-build cost and time are in the Larkspur ledger |
| Dec 19 (during run 01a28ef4) | examiner and implement → `anthropic/claude-haiku-5.5`, then `gemini-3-flash-preview` as the OpenRouter key ran out | `gpt-5.4-mini`'s examiner reply was cut off at the length limit (0 checks kept) and Sonnet's implement cost $0.11–0.15 per attempt | ledger 01a28ef4: Haiku examined 16 checks for $0.012; Haiku implement replies were cut off at 16 000 tokens (raised to 32 000 in `bd6aa6d`); the best rebuild reached 5/16. In these rows **the examiner shared the builder's model** (the ledger notes it), which CLAIMS.md C3 discloses |

**Not yet shown:** the `pine-demo` change order (1.1.0) passing its gate; a generated product
passing its gate in a scored Sim Hours shift (the scored Larkspur runs used the prebuilt app).

## Tests

`pytest -q`: 117 tests (23 of them for the Larkspur app), covering the contract and its auth, idempotency and blue-green
switching (in-flight requests stay on the old version), the Halden engine and end-to-end app, discovery, the builder loop (including the
holdout separation, the fail-closed gate, outages and fallbacks), and the kill switch.
