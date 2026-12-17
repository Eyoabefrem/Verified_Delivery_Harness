# Mutation record: Halden Trail holdout checks

Run 2026-12-17 19:36 UTC with `python scripts/mutate.py`. Baseline: 34/34 holdout checks pass on the unmutated app.

Each mutant plants one bug in the refund desk (policy data or engine code), runs the real release gate on the holdouts, and restores the file. A mutant is **killed** when at least one check fails. Counts only; the checks themselves stay in the holdout repository.

**Score: 13/15 mutants killed.**

| Mutant | Rule | Planted bug | Checks that failed | Verdict |
|---|---|---|---|---|
| M01 | R1 | refund window 30 -> 31 days | 1 of 34 | killed |
| M02 | R1 | day 30 falls outside the window (<= becomes <) | 3 of 34 | killed |
| M03 | R5 | no return-label fee | 15 of 34 | killed |
| M04 | R10 | approval limit $250 -> $2500 | 5 of 34 | killed |
| M05 | R10 | exactly $250 also waits (> becomes >=) | 2 of 34 | killed |
| M06 | R4 | final-sale items are returnable | 2 of 34 | killed |
| M07 | R11 | open payment disputes are not handed to a person | 1 of 34 | killed |
| M08 | R11 | return-abuse limit 3 -> 30 prior returns | 1 of 34 | killed |
| M09 | R12 | kit part refunded at the full kit price | 4 of 34 | killed |
| M10 | money | amounts rounded down instead of half-up | 1 of 34 | killed |
| M11 | R7 | incomplete-return deduction 15% -> 0% | 1 of 34 | killed |
| M12 | exactly-once | no local guard and a fresh idempotency key on every call | 0 of 34 | **survived** |
| M13 | exactly-once | M12, and a duplicate approval event is acted on again | 0 of 34 | **survived** |
| M15 | exactly-once | M13, and the event-id guard too: every approval event pays | 2 of 34 | killed |
| M14 | exactly-once | M12, and a ticket re-sent under a new id is processed again | 1 of 34 | killed |

## What the survivors say

- M12 (exactly-once): not a weak check: exactly-once has four more layers above the local guard (the channel's request_id store, per-ticket outcome memory, the event-id guard and the decided-approval guard), so no payment is doubled and there is nothing for a check to see. M14 and M15 remove the layers above it and are killed.
- M13 (exactly-once): not a weak check: the event-id guard still stops the duplicate approval event. With it removed too (M15), two checks fail.
