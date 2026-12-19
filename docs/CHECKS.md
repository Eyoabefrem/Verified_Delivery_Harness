# Checks: where they live, who wrote them, what they cover, what records the gate keeps

Only check ids and rule ids appear here: the same fields the builder is allowed to see
(`harness/builder/cases.py`, `public()`). The checks themselves, what each one catches and what each
would miss are in the separate repository: `vdh-holdouts/README.md` and `vdh-holdouts/COVERAGE.md`.

## Where they live and who writes them

| Product | Checks | Examiner | Configuration |
|---|---|---|---|
| Halden Trail | 34 in `vdh-holdouts/cases/` (E1–E10 from the brief, CO1–CO2 for the change order, H01–H22 edges) | Gemini in a separate IDE session with only `vdh-holdouts` open, from the brief alone | `docs/examiner_prompt.md`; schema `vdh-holdouts/holdout_case_schema.md` |
| Generated products | written per build into `vdh-holdouts/generated/<product>/<version>/` (outside this repository) | the `examine` route, a different model from `implement` unless only one is available (then the ledger says so) | `harness/builder/routing.py` (`TABLE`, `ROLE_MODELS`, `VDH_ROUTE_EXAMINE`); prompt in `harness/builder/prompts.py`; at least `MIN_HOLDOUTS = 6` or no build (`loop.py`) |

## Halden: rule → checks (computed from each case's `rules:`)

| Rule | Checks | Count |
|---|---|---|
| R1 30-day full refund | CO1, E1, E2, E9, H01, H05, H06, H07, H08, H11, H12, H13, H14, H16, H20 | 15 |
| R2 days 31–60 credit or exchange | CO2, E3, H02, H03, H04, H09, H18, H19 | 8 |
| R3 our error / defective | E4, H15, H17 | 3 |
| R4 final sale | E5, H10, H17 | 3 |
| R5 $8 label fee | CO1, CO2, E1, E2, E3, E4, E7, E9, H01–H03, H05–H09, H11–H18, H20, H22 | 26 |
| R6 cap at what is left | H15 | 1 |
| R7 15% incomplete deduction | H16 | 1 |
| R8 gift → store credit | E7, H18, H22 | 3 |
| R9 identify the customer | E6 | 1 |
| R10 approval limit | CO1, E2, H06, H11, H13, H22 | 6 |
| R11 hand to a person | E8, E10, H21 | 3 |
| R12 kit part price | E9, H11, H12, H14 | 4 |

The thinnest rules are R6, R7 and R9 (one check each). What the suite as a whole would miss, by
rule, is the last column of `vdh-holdouts/COVERAGE.md` (for example: R10 has no check for an
approval that never arrives; R12 none for two parts of one kit).

A worked example (E2: the rule it covers, what it checks, what it would miss) is in
`vdh-holdouts/COVERAGE.md`.

## How good the checks are

`python scripts/mutate.py` → `docs/MUTATION.md`: 15 bugs planted one at a time, 13 caught. The two
survivors (M12, M13) remove exactly-once layers that other layers still cover; removing the layers
above them (M14, M15) is caught.

## The gate's records

| Record | Where |
|---|---|
| Halden gate runs | `python -m harness.gate --holdouts ../vdh-holdouts/cases` (34/34); `vdh-holdouts/reports/last_run.json` |
| Generated builds, each evaluate | `ledger/*.jsonl` rows with `stage: evaluate` (e.g. `holdout gate 5/16; safety: ...`); totals in `docs/LEDGER_SUMMARY.md` |
| Full results (expected vs actual), for the person only | `vdh-holdouts/generated/<product>/reports/` |
| Release decisions | `releases/*.json`, RELEASES.md |
