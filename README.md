# Verified Delivery Harness

TRP2 Week 2. A delivery harness exposing **Factory contract v1** over MCP
(`describe`, `submit_order`, `order_status`, `deliver`). It turns a client order
into a running, gated product and serves that product's live traffic.

## Layout

| Path | What | Status |
|---|---|---|
| `harness/server.py` | MCP front door (Streamable HTTP at `/mcp`, `/healthz`) | scaffolded |
| `harness/auth.py` | Bearer + `X-SimHours-Signature` HMAC on the raw body, ±300 s | done + tests |
| `harness/store.py` | SQLite: orders, deliveries (by `request_id`), effects (by idem key), ledger | done |
| `harness/router.py` | live-version pointer, blue-green switch, in-flight drain | done + tests |
| `harness/orders.py` | background pipeline; currently deploys the baseline app | stub |
| `harness/world.py` | MCP client to the Sim Hours world | needs live check |
| `products/halden_trail/mold/` | mold v1, open questions with marked defaults | draft |
| `products/halden_trail/app/` | refund desk: deterministic engine + LLM intake | next |
| `../vdh-holdouts/` (separate private repo) | E1–E10 holdout checks; builders never get it | next |

## Run locally

```powershell
python -m venv .venv; .\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
pytest -q
$env:VDH_SECRET="change-me"; python -m harness.server
# second terminal:
$env:VDH_SECRET="change-me"; python scripts/smoke.py http://localhost:8000/mcp
```

## Credits

- MCP Python SDK (`mcp`, FastMCP), Starlette, Uvicorn, httpx: open source.
- Everything under `harness/` and `products/` was written for this project.
