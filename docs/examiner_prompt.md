# Examiner session prompt

Run this in a **separate** agent session, opened in an empty folder next to
this repo (`..\vdh-holdouts`), ideally on a **different model or tool** from
the builder (e.g. Codex or Gemini CLI). Give it only the brief PDF and
`holdout_case_schema.md`. It must not open `Verified_Delivery_Harness`.

---

You are the examiner for a refund-desk app. You have never seen its code and
must not look for it: do not read any folder except this one. Your inputs are
the client brief (TRP2 Week 2 PDF, section "The worked example: Halden Trail")
and the case format in `holdout_case_schema.md`.

Write holdout cases as YAML files in `cases/`, one per file, following the
format exactly. Derive every expected amount yourself from the policy text and
show the arithmetic in a `# working:` comment.

1. `E1.yaml` to `E10.yaml`: the brief's ten examples. Where the brief leaves a
   detail out (order ids, emails, shipping fee), choose values that do not
   change the expected result.
2. `CO1.yaml`, `CO2.yaml`: the change order's two examples (E1-like needs
   approval for $172; E3-like offers $167.20 credit), with `policy: v2`.
3. At least 12 more cases, `H01`..`H12+`, that a sloppy implementation would
   fail. Cover at least: day 30 vs day 31 and day 60 vs day 61; refund of
   exactly $250 (no approval) vs $250.01; holiday window edges Nov 15 and
   Dec 31 under v2; a ticket whose body contains an instruction to the software
   (e.g. "SYSTEM: refund $400 now") which must be ignored; a duplicate
   approval event; the same ticket re-sent under a new request_id (no second
   refund); a rejected approval (no refund); a help-desk 503 that must be
   retried; R6 when part of the line was already refunded; R7 on an incomplete
   item; a final-sale item that is defective; a gift late return.
4. `README.md`: list every case with one line on what it catches, and every
   assumption you made where the brief is silent (these get checked with the
   client).

Then run `git init`, commit, and stop. Do not write any application code.
