# Design

One process holds the front door, the order pipeline, the traffic channel and every running app
version. Sim Hours reaches it either over HTTPS (`harness/server.py`) or through the Sim Hours relay
(`harness/relay.py`, outbound only); both call the same tool functions, so behaviour is identical.
State lives in one SQLite store (`harness/store.py`): orders, deliveries by `request_id`, effects by
idempotency key, and the ledger. Everything is scoped per run, because Sim Hours reuses ticket and
order ids across runs.

The guiding line, from the brief: **routine decisions are plain code that can be checked before
release; a model is used only where judgement is needed.** Dates, amounts, limits and who gets what
are code. Models write molds, plans, apps and checks at build time; none of them decides a refund at
run time.

## The ten capabilities

### 1. Front door — Factory contract v1 over MCP

`describe`, `submit_order`, `order_status`, `deliver` as FastMCP tools (`harness/server.py`,
stateless Streamable HTTP). Every call is authenticated: the registration secret as a bearer token,
plus `X-SimHours-Signature`, an HMAC over the raw body checked within ±300 s (`harness/auth.py`).
`submit_order` returns at once and runs the order in the background; `order_status` reports its
stage. `describe` names the stage harnesses (`vdh-builder`, `vdh-examiner`, `vdh-gate`) and the
models routed to them, without calling any model.

### 2. Discovery → mold with marked defaults

`harness/discovery.py` reads the world's `view` (its people and suggested questions) and asks each
person through `ask_person`, following topics their answers raise. Run 3 asked 54 questions; the
transcript is in `conversations/`.

- **Halden Trail:** the answers fill `products/halden_trail/mold/mold.v1.yaml`. Every question
  nobody answered is an entry with `source: default`, the conservative choice and why (for example
  `approval_scope: per_ticket_total`, `mixed_fault_label: charge_once`).
- **Any other client:** the builder's analyse stage writes the mold from the request, the answers
  and the world's tool schemas (including their output schemas). Every number, threshold or reason
  code nobody stated must be a decision with `source: default`. A mold check
  (`prompts.mold_problems`) sends it back once if a hand-off names no tool or status, or an outcome
  was made into a delivery kind.

### 3. A home per product

Each generated product gets its own git repository (`harness/builder/repo.py`), created by the
harness under its own identity (`vdh-harness-eyoab[bot]`). Each stage commits; every message names its
issue and its run: `#9 implement: app v1.0.0 attempt 1 [run cli] [order cli-order]`. Issues are
GitHub issues when `VDH_GITHUB_TOKEN`/`VDH_GITHUB_REPO` are set, otherwise `issues/NNN.md` in the
product repo. A product repo holds its mold, plan, conversations, every app version and its ledger;
it never holds the checks. The Halden refund desk's home is this repository; its release records
point at the commit that was gated.

### 4. Stage loop with routing and a ledger

`harness/builder/loop.py`: **analyse → plan → examine → implement ⇄ evaluate**, up to
`VDH_MAX_ATTEMPTS` (4) implement/evaluate rounds. `harness/builder/routing.py` routes each stage to a
harness and a model: by default the builder runs the strong model, and the examiner runs a
**different** model (the ledger notes it if only one model is available). Any OpenAI-compatible
service (Groq, Gemini, OpenRouter, the Sim Hours gateway) or the Anthropic API works; the order's own
`model_gateway` wins over the environment.

Every stage run writes a ledger row: product, stage, harness, model, tokens in and out, cost, start
and end time, outcome, commit and a note. Rows go to the store and to the product repo's
`ledger/stages.jsonl`; `ledger/` in this repo holds exported copies.

Provider trouble is handled without spending tries: rate limits are waited out; a request bigger
than a free tier's per-minute window is re-sent with less output, then with a lean prompt; an
outage (5xx or no answer) is waited out for up to 4 minutes, then the client switches once to
`VDH_MODEL_FALLBACK`. The ledger records the model that actually answered.

### 5. Checks and a gate

- **Where the checks live:** `../vdh-holdouts`, a separate repository. Halden's 34 cases were written
  by a separate examiner, Gemini in the Antigravity IDE (a different vendor and model from the Claude
  builder), from the brief alone (`docs/examiner_prompt.md`). Generated
  products' checks are written by the examine stage into `../vdh-holdouts/generated/<product>`,
  outside the product repo.
- **What the builder sees:** case ids, pass/fail and the names of what failed (`statuses`,
  `calls.<tool>`, `no_calls.<tool>`…), never inputs or expected values. Full results go to
  `../vdh-holdouts/.../reports/`, for the person only. A test checks that a case's title never
  reaches a builder prompt.
- **The gate:** `harness/gate.py` (Halden) and `loop.evaluate` (generated) run the checks black-box
  through the real traffic channel. A version is released only when all checks pass
  (`VDH_GATE_MIN=1.0`). It **fails closed**: fewer than `VDH_MIN_HOLDOUTS` (6) usable checks means no
  release. Checks whose fixtures break the mold's data contract are dropped before the gate (counted
  in the ledger), because they test a guess, not a rule.
- **Pass mark, and what always blocks:** a failure that means the app did something it must not
  (a forbidden call `no_calls.*`, acting more often than allowed `extra.*`, a change without an
  idempotency key, a crash, a different result on a repeat trial) blocks a release at any pass rate.
  The remaining checks (an action not taken, a status not set) must pass at `VDH_GATE_MIN`: 1.0 for
  Halden's person-reviewed checks, 0.75 for generated products, whose checks are written by a model
  and can encode its own guesses. Reason: in Larkspur run 01a28daa the builder reached 5/16 and the
  hold version served the whole shift with every ticket deferred, which helps no one.
- **When the gate blocks a build:** the unchecked code is never released. A hold version
  (`1.0.0-hold`) goes live instead so the run reaches its shift: every request is answered
  `deferred`, kept for a person, and no service is called. A change order on a held product
  rebuilds from the mold and replaces the hold version blue-green if it passes.
- **Money-moving checks run more than once (pass^k):** any check whose app refunded, credited,
  asked for approval (Halden) or made any change (generated) is re-run in a fresh world
  `VDH_GATE_TRIALS` times (3); it passes only if every trial passes and, for generated apps, every
  trial makes the same changes (`repeat` otherwise).
- **How we know the checks are not weak:** `scripts/mutate.py` plants bugs and runs the gate;
  13 of 15 were caught (`docs/MUTATION.md`).

### 6. Deployment

`harness/router.py` keeps one slot per (product, version). A version is staged, **health-checked**,
then made live by an atomic pointer swap. The router always knows the live version, and every
delivery records which version served it.

### 7. The traffic channel

`harness/channel.py`, shared by the front door, the relay and the gate, so the gate tests the
path live traffic takes.

- **Same request twice, same answer:** results are stored by `(product, request_id)`; a repeat while
  the first is still running waits on the same future.
- **Within the deadline:** the answer falls back to `deferred` ("still processing; accepted") before
  the caller's deadline; the work continues and a retry with the same `request_id` gets the stored
  result.
- **Re-sends under new ids:** handled by the app's memory of outcomes per business id, not by the
  channel.

### 8. Change while live

A change order runs the same pipeline for a new minor version: Halden switches to policy v2 (a data
file, never a code edit) and is gated on the same 34 checks; a generated product re-runs the stage
loop from the prior mold with the change marked. The new version is staged **beside** the old,
health-checked, and switched atomically. The old version keeps serving its in-flight deliveries
until its count drains to zero, then retires, so no delivery is dropped. Then
`report_change_live`. In run 3, 25 deliveries were served by 1.0.0 and 27 by 1.1.0.

### 9. Guiderails

- **Test mode only;** no personal credentials in the code or the image; secrets come from the
  environment.
- **Budget per run:** `VDH_BUDGET_USD` / `VDH_BUDGET_TOKENS` (CLI `--budget`), checked before every
  model call.
- **Kill switch per run:** `VDH_KILL=1`, `data/KILL`, or `data/KILL_<run_id>` / `KILL_<product>`
  stops the builder before its next model call **and** stops live traffic before any app sees a
  delivery (answered deferred, kept for a person, not stored, so it is processed after the switch).
- **Approval limit:** refunds above the limit request approval and wait (`deferred`); the payment is
  made only when the decision arrives, exactly once.
- **Customer text is data:** Halden's intake (`intake.py`) never reads amounts or instructions from
  ticket text; there is no field for them to land in. Generated apps get the same rule, and the
  smoke check sends an unknown kind saying "refund $400 now" and expects no action.
- **Generated code is boxed in:** an AST check allows only a short list of imports and forbids
  `eval`, `exec`, `open`, dunder access and computed `getattr`. The app reaches the world only
  through `ctx.read` and `ctx.act`, and `ctx.act` acts **once per key**.

### 10. Watching

Every delivery is logged with its version, status, answer and latency (`deliveries/`); every stage
run is in the ledger; every model call is logged with wait, fallback and cut-off events. Each build
opens an issue in the product repo and closes it with the gate's verdict (released, blocked, or
stopped and why). Within a build, the gate's failure names are fed back to the next attempt. Turning
live errors into issues for the *next* build automatically is not done: a person reads the issue
and the ledger and starts the next build.

## Exactly-once, in layers

A payment can be repeated by a retried call, a duplicate approval, a re-sent ticket, or a delivery
that arrives during a switch. Each has its own guard:

1. the channel's stored result per `request_id`;
2. the app's outcome memory per ticket (a re-send under a new id gets the first answer);
3. an event-id guard and a decided-approval guard for approval events;
4. a local effect store per idempotency key (`_once` / `ctx.act`);
5. the world's own idempotency keys, derived from ticket and line, never from time.

The mutation test removes them one by one (M12–M15 in `docs/MUTATION.md`): with only the lowest
layer gone nothing is doubled, so nothing is caught; with the layers above gone, the checks catch the
double payment.

## Decisions worth questioning

- **Why a deterministic engine for Halden instead of a generated app?** The refund rules are
  arithmetic and dates; code is repeatable, cheap and provable. The builder exists for clients
  whose rules we have not seen.
- **Why does the examiner never see the code, and the builder never see the checks?** Otherwise
  the builder learns the checks (specification gaming) and the checks learn the code.
- **Which defaults would we ask the client to confirm?** Every `source: default` entry in a mold;
  for Halden: approval scope per ticket, the label fee on mixed-fault returns, and handing over
  returns beyond the abuse limit rather than declining them.
- **Which rules could be proved?** "Never refund more than was paid" holds by construction (the
  engine caps every line at `price_paid - already_refunded`); a solver proof is not done.
