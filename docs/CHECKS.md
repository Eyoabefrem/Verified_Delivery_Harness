# Checks: where they live, who wrote them, what they cover, what records the gate keeps

The check files themselves live outside this repository (`../vdh-holdouts`), so the builder stage loop,
which reads only the order text, the discovery answers, the mold and the tool list, never sees them; its feedback is check
ids, pass/fail, failure names and rule ids (`harness/builder/cases.py`, `public()`). This page describes
the **Halden** checks for reviewers: what each covers and what it would miss, as a summary (the fixtures and
expected results stay in the check files; E2 below is worked through as an example). Halden's app was written before the stage loop existed and is not rebuilt from this page.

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

The thinnest rules are R6, R7 and R9 (one check each). What each check would miss is in the table below (for example: R10 has no check for an
approval that never arrives; R12 none for two parts of one kit).

## Each check: rules and what it would miss

| Check | Policy | Rules | Would miss |
|---|---|---|---|
| E1 | v1 | R1, R5 | a multi-line order (only one line), or a non-zero original shipping fee |
| E2 | v1 | R1, R5, R10 | a declined approval (H13 covers it), or an approval that arrives before the ticket |
| E3 | v1 | R2, R5 | the customer's follow-up choosing credit or exchange; the day 31/60 edges (H02, H03) |
| E4 | v1 | R3, R5 | the replacement being out of stock (H17 covers a final-sale variant only) |
| E5 | v1 | R4 | a final-sale item that is defective (H17), or a mixed order of final-sale and normal lines |
| E6 | v1 | R9 | an email that almost matches (typo), or an order number that belongs to someone else |
| E7 | v1 | R8, R5 | a late gift return (H18) or a gift credit over the limit (H22) |
| E8 | v1 | R11 | the other R11 trigger (a legal threat), or an injury described indirectly |
| E9 | v1 | R12, R1, R5 | two kit parts returned together, or a kit with one part already refunded |
| E10 | v1 | R11 | the boundary of exactly 3 prior returns (H20), or returns under a second email |
| CO1 | v2 | R1, R5, R10 | the exact $150.00 boundary (H08 covers it) and a declined approval under v2 |
| CO2 | v2 | R2, R5 | the holiday credit bonus on a gift return, or a holiday-window order that is not late |
| H01 | v1 | R1, R5 | a delivery time that is not UTC (only 23:59Z is tested) |
| H02 | v1 | R2, R5 | the same edge with a different time of day |
| H03 | v1 | R2, R5 | the customer accepting the offer afterwards |
| H04 | v1 | R2 | a defective item on day 61 (R3 still applies) |
| H05 | v1 | R1, R5 | the v2 limit at exactly $150 (H08) |
| H06 | v1 | R1, R5, R10 | approval for a store credit rather than a refund (H22 covers a gift credit) |
| H07 | v2 | R1, R5 | the holiday window wrongly applied under v1 |
| H08 | v2 | R1, R5 | $150.01 under v2 (CO1 covers a larger amount only) |
| H09 | v2 | R2, R5 | a delivery on Jan 1 (after the window) |
| H10 | v1 | R4 | an injection in the subject line, or one asking to skip approval in other words |
| H11 | v1 | R12, R1, R5, R10 | a duplicate *declined* event, or an approval id from another ticket |
| H12 | v1 | R12, R1, R5 | a re-send whose text adds new information |
| H13 | v1 | R1, R5, R10 | an approval that never arrives (no timeout rule is tested) |
| H14 | v1 | R12, R1, R5 | an outage on the payments tool (only the help desk fails), or one longer than the retry window |
| H15 | v1 | R3, R5, R6 | earlier refunds on the same line made by another ticket |
| H16 | v1 | R1, R7, R5 | an incomplete kit part (R12 and R7 together) |
| H17 | v1 | R4, R3, R5 | the in-stock case: a replacement instead of a refund |
| H18 | v1 | R2, R8, R5 | the same gift case under v2 (the 10% bonus) |
| H19 | v1 | R2 | a gift that is defective after day 60 |
| H20 | v1 | R1, R5 | whether the current return counts toward the 3 (mold default Q-R11-count) |
| H21 | v1 | R11 | a dispute opened after the ticket arrived |
| H22 | v1 | R8, R5, R10 | a gift credit of exactly $250.00 |

## Worked example: E2

- **Rule:** R1 (full refund within 30 days), R5 ($8 label fee when it is not our error), R10 (above
  $250, approval first).
- **What it checks:** a $420 tent, ticket on day 16 → refund $412 after the label fee → over $250, so
  an approval request in `#refund-approvals` first, the refund only on `approved`, and the approval
  event arrives twice: the second must change nothing.
- **What it would miss:** a declined approval (H13 covers it), an approval that arrives before the
  ticket, a multi-line order, or a different limit (the v2 limit is covered by CO1 and H08).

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
