# Verified Delivery Harness

TRP2 Week 2. A delivery harness that takes a client's order through **Factory contract v1**
(an MCP server: `describe`, `submit_order`, `order_status`, `deliver`), turns it into a
checked, released app, serves that app's live traffic, and ships change orders while traffic
continues.

Two ways a product gets built:

- **Halden Trail refund desk** (the worked example): a deterministic policy engine (R1–R12) written
  for the brief, gated by 34 holdout checks that live in a separate repository.
- **Any other client** (Friday's scenario): the **builder stage loop** — analyse → plan → examine →
  implement ⇄ evaluate — writes the mold and the app with models, a different model writes the
  checks, and the gate releases a version only when they pass.

| Document | What it answers |
|---|---|
| [DESIGN.md](DESIGN.md) | How each of the brief's ten capabilities is built, and why |
| [CLAIMS.md](CLAIMS.md) | Every claim we make, with the evidence and the command to check it |
| [RELEASES.md](RELEASES.md) | What was released, when, from which commit, and what changed |
| [RESULTS.md](RESULTS.md) | Sim Hours runs, dry runs, mutation testing, and what went wrong |
| [docs/MUTATION.md](docs/MUTATION.md) | The mutation record: 13 of 15 planted bugs caught |
| [docs/CHECKS.md](docs/CHECKS.md) | Where the checks live, who writes them, which rules each covers, the gate's records |
| [docs/DISCOVERY_TRACE.md](docs/DISCOVERY_TRACE.md) | A client answer traced to a rule, and a gap to a default, through the code to a graded ticket |
| [provenance/](provenance) | Order and change-order texts as received, and the GitHub App's product repositories (commits, authors, issues) (`scripts/export_provenance.py`) |
| [docs/LEDGER_SUMMARY.md](docs/LEDGER_SUMMARY.md) | Ledger and delivery totals per stage, per change order and per delivery (`scripts/ledger_summary.py`) |
| [molds/](molds) | Every product's mold, with sources and marked defaults |

Evidence folders: [`ledger/`](ledger) (every stage run), [`deliveries/`](deliveries) (every deliver call
and the version that served it), [`releases/`](releases) (release records), [`conversations/`](conversations)
(discovery questions and answers).

## Layout

| Path | What |
|---|---|
| `harness/server.py` | MCP front door over Streamable HTTP (`/mcp`, `/healthz`) |
| `harness/relay.py` | The same front door over the Sim Hours relay (outbound only, no public address) |
| `harness/auth.py` | Bearer secret + `X-SimHours-Signature` HMAC over the raw body, ±300 s |
| `harness/orders.py` | The order pipeline: discovery → build → gate → deploy → mark complete; change orders |
| `harness/discovery.py` | Asks the client's people questions through the world's `ask_person` |
| `harness/channel.py` | Traffic channel: idempotent on `request_id`, answers before the deadline, kill switch |
| `harness/router.py` | Live-version pointer, health-checked blue-green switch, drain of the old version |
| `harness/store.py` | SQLite: orders, deliveries, effects (by idempotency key), ledger |
| `harness/gate.py` | Halden release gate: runs the holdouts black-box through the real channel |
| `harness/builder/` | Stage loop, model routing, examiner cases, product repos, ledger |
| `products/halden_trail/` | Mold, policies v1/v2 (data), engine (R1–R12), keyword intake, app |
| `products/_runtime/` | The narrow runtime every generated app runs inside (`ctx.read/act/recall`) |
| `scripts/` | `mutate.py` (mutation test), `export_evidence.py`, `smoke.py`, a sample order |
| `../vdh-holdouts/` | **Separate repository**, never read by the builder: Halden holdouts and generated checks |

## Run it

```powershell
python -m venv .venv; .\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
pytest -q                                              # 117 tests
python -m harness.gate --holdouts ..\vdh-holdouts\cases   # Halden gate: 34/34
copy .env.example .env                                 # then fill in VDH_SECRET and a model key
python -m harness.server                               # front door on :8000/mcp
python -m harness.relay                                # or: serve Sim Hours through its relay
```

Build a product by hand with the stage loop (needs a model key in `.env`; free tiers work):

```powershell
python -m harness.builder --product pine-demo --request scripts\sample_order\request.txt `
  --qa scripts\sample_order\qa.json --tools scripts\sample_order\tools.json --budget 1.0
# then a change order against the released version:
python -m harness.builder ... --change scripts\sample_order\change.txt
```

Stop everything at once: `VDH_KILL=1`, or create `data/KILL` (or `data/KILL_<run_id>` for one run).

## The harness's GitHub identity

Each product gets its own repository, made by the harness, not by a person. Locally the harness
signs in as a **GitHub App** installed on an organization (`harness/builder/github_app.py`): it
creates `<org>/<product>`, commits as the App's bot (`<app-slug>[bot]`), pushes after every commit
and opens the build's issues there, so `#N` in a commit message links to the issue it names. It
needs `VDH_GH_APP_ID`, `VDH_GH_APP_KEY_FILE` (the App's private key, kept outside the repository)
and `VDH_GH_ORG`; the App can reach only that organization, and no personal token is used.
Precedence: an explicit remote (`VDH_PRODUCT_REMOTE`, or the sandbox's `SIMHOURS_GIT_REMOTE`) wins,
then the App, then a local repository only. `python -m harness.builder.publish <product>` moves a
product built before the App existed into the organization (its old commits keep their identity).

## Container (linux/amd64, serves on `$PORT`)

The Week 2 sandbox submission was withdrawn by the programme (no sandbox evaluation this week);
the image is kept because it is how a client would run the harness themselves.

```powershell
docker build --platform linux/amd64 --build-context holdouts=..\vdh-holdouts\cases -t vdh-harness .
docker run -p 8000:8000 -e PORT=8000 -e VDH_SECRET=... vdh-harness          # front door
docker run -e VDH_MODE=relay -e SIMHOURS_RELAY_KEY=... -e VDH_SECRET=... vdh-harness   # via the relay
```

No secrets are in the image. At run time it reads `VDH_SECRET` and the relay key, and the sandbox's
variables:

| Variable | Used for |
|---|---|
| `SIMHOURS_MODEL_ANTHROPIC_BASE_URL`, `SIMHOURS_MODEL_OPENAI_BASE_URL`, `SIMHOURS_MODEL_API_KEY` | every model call; the Anthropic base is preferred when both are set (builder `claude-opus-5-5`/`claude-sonnet-5-5`, examiner `claude-sonnet-5-5`); `VDH_SIMHOURS_PROVIDER=openai` switches |
| `SIMHOURS_BUDGET_USD` | the run's spend cap, shared by the build and the change order, with 10% held back |
| `SIMHOURS_GIT_REMOTE` | each product repository is pushed after every commit, to branch `products/<product_id>` |
| `SIMHOURS_WORKDIR` | database, product repositories, discovery logs and relay log (`/app/data` when unset) |

Outside the sandbox, `VDH_MODEL_*` or `ANTHROPIC_API_KEY` and `VDH_PRODUCT_REMOTE` do the same jobs. The holdout checks enter through their own build context into `/opt/vdh-holdouts`, outside the
application folder; without them the gate refuses every release.

## Credits and what is ours

Open source used as published: the MCP Python SDK (`mcp`, FastMCP and its Streamable HTTP client),
Starlette, Uvicorn, httpx, PyYAML, pytest and pytest-asyncio. Models used through their public APIs:
Groq and Google Gemini free tiers for builder dry runs; any OpenAI-compatible gateway or the
Anthropic API is supported.

Techniques taken from published work and credited where used: holdout checks (McCarthy 2026),
blue-green release (Fowler 2010), idempotency keys (IETF Idempotency-Key draft), mutation testing
(DeMillo et al. 1978), the mold as source (Böckeler 2025).

Everything under `harness/`, `products/`, `scripts/` and `tests/` was written for this project, with
Claude Code as the coding assistant under the author's direction and review. The Halden holdout
cases in `../vdh-holdouts` were written by a separate examiner: Gemini, in the Antigravity IDE, in its
own session with only the `vdh-holdouts` folder open (never this repository), working from the brief and
`docs/holdout_case_schema.md` only, following `docs/examiner_prompt.md`. The builder side (Claude Code)
never read them; it sees only the gate's verdicts and failure names.

The Larkspur Pantry app (`products/larkspur_pantry/app.py`) was also written in this session by
Claude Code, from the harness's discovery answers and the change order, after the stage loop's
builds were blocked by its gate and the model budget ran out (see `RESULTS.md`). With `VDH_PREBUILT=1`
the harness deploys `products/<client>/app.py` for that client instead of building one.
