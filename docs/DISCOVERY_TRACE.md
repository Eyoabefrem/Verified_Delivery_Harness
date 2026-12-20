# From a client's answer to a rule, and from a gap to a default

Two traces for the Larkspur app that scored 94 (run 01a2902f), and one from the stage loop's own mold.
Question numbers are positions in `conversations/01a2902f-8a77-72a6-8a82-3860c92405cb.larkspur-order-1.json`
(`qa[n]`); ticket outcomes are in `deliveries/01a2902f-8a77-72a6-8a82-3860c92405cb.jsonl`; the Sim Hours
debrief graded all 42 scored tickets correct.

## 1. An answer becomes a rule: missing items (A1)

| Step | Evidence |
|---|---|
| Question | `qa[6]`, to Aoife (accounts): "Above what amount does a refund or credit need someone's approval, and where do we ask for it?" |
| Answer | "Missing items are refunded to the card at the meal's price. Spoiled items get store credit for the meal, and only with a photo; without a photo ask for one and move no money." |
| Mold | `products/larkspur_pantry/mold.yaml` rule **A1** (card refund at the meal's price) and **A2** (store credit only with a photo), `source: answered`, `q: 6` |
| Code | `app.py`, `_ticket`: the missing branch prices the meal from the order line (`_price`, `_claim_total`) and calls `_apply` → `ctx.act("payments_refund", "<ticket>:refund", ...)` |
| Test | `tests/test_larkspur_app.py::test_missing_item_refunded_to_card_at_meal_price` |
| Live | LK-26 ("A meal was missing from my box LKO-26, 12.50 please.", the ticket text as read with the app token in run 01a28ffe; the scored tickets are the same in every run) → `refund EUR 12.50 for missing meal`, handled; graded correct |

What the answer did **not** say: what amount needs approval (the question asked it, the answer
skipped it). That gap was closed by the change order's text ("no approval was needed below EUR 300
before"), rule **A3**, not by a guess.

## 2. A gap becomes a default: a box that never arrived (D3)

| Step | Evidence |
|---|---|
| Question | `qa[12]`, to Róisín: "A customer says their whole box never arrived and wants all their money back. What do we do?" (also `qa[26]` Aoife, `qa[27]` Tomás) |
| Answer | "We want every customer sorted the same day. Ask me about anything specific." No rule given. |
| Mold | default **D3**: refund what was paid (`payments_get.remaining`) to the card; EUR 300 or more → approval in #accounts (A3); office customer → #office-orders (T1) |
| Why | A lost box is every item missing, so A1 applies to the whole order; A3 and T1 keep a large or office payout behind a person; "sorted the same day" argues against handing it off |
| Code | `app.py`, `_classify` → `lost`; the `kind == "lost"` branch of `_ticket` |
| Tests | `test_lost_box_under_300_refunded_in_full`, `test_lost_office_box_waits_for_office_approval` |
| Live | LK-4 (EUR 299.99) → `refund EUR 299.99 for a box that never arrived`; LK-5 (office, EUR 300.01) → `waits for office approval`, approved, paid once; both graded correct. Before this default existed (run 01a28ffe, handed to a person) both were graded wrong |

## 3. The stage loop's own mold: a default with its reason

`molds/larkspur/c09f0eca.mold.v1.0.0.yaml` (run 01a28ef4, written by the analyse stage):

- rule R4, `source: 'aoife: Missing items are refunded to the card at the meal''s price'`: the same
  answer as trace 1, quoted by the model;
- decision **D1**, `source: default`: "Refund the amount actually paid for that specific meal per the
  payment record", **why**: "Prevents refunding more than the customer actually paid".

That default's reasoning became the app's default **D2** (cap a refund at what is left on the
order). It was graded wrong when the app handed LK-12 to a person (run 01a28ffe) and right once
the cap was in (run 01a2902f: "Refund 6.00 for the missing sides", payments showed EUR 4.00 left → refund EUR 4.00).

## 4. The €20 missing-item approval rule came from the change order, not from discovery

No discovery answer sets a €20 limit: in `conversations/*.json`, no answer contains "€20" or "EUR 20".
The rule came from the change order (Sim Hours order `larkspur-change-1`), which arrived after the
discovery conversation. Its text is now recorded as received:

| Step | Evidence |
|---|---|
| Client's words | `provenance/orders.md`, section `larkspur-change-1 · run 01a2902f-8a77-72a6-8a82-3860c92405cb` (the same text in runs 01a28ef4, 01a28f5f and 01a28ffe): "refunds for missing items over €20 need Aoife's approval in #accounts (no approval was needed below €300 before)". Copied from the harness store's `orders.request_text` by `scripts/export_provenance.py` |
| Mold (the scored app) | `products/larkspur_pantry/mold.yaml`, `change_order.rules` **C1**, "Missing-item refunds over EUR 20 (the claim's total) wait for approval in #accounts", with `source` pointing to that section |
| Mold (the stage loop) | `molds/larkspur/c09f0eca.mold.v1.1.0.yaml`, rule R3, `source: 'request: refunds for missing items over €20 need Aoife''s approval in #accounts; …'`. `request:` is how the analyse stage cites order text, as opposed to a person's answer. The text it cites is the `larkspur-change-1 · run 01a28ef4…` section of `provenance/orders.md` |
| Code | `products/larkspur_pantry/app.py`: `CONFIG["missing_approval_over_cents_v2"] = 2000` (line 45), applied in `_ticket` (line 599) once the change is live |
| Tests | `test_multi_meal_missing_claim_over_20_needs_approval_after_change`, `test_single_meal_missing_after_change_still_refunds` |
| Live (run 01a2902f, version 1.1.0) | `deliveries/01a2902f-….jsonl`: LK-21 → `refund EUR 37.50 waits for accounts approval` (deferred); LK-22 → `refund EUR 18.00 for missing meal` (under €20, handled). Both graded correct |

The product is **Larkspur Pantry**, product id `larkspur-pantry-2484d8d9`, in scored run `01a2902f`.
What discovery contributed was A1, the card refund at the meal's price (trace 1). The change order
added the approval threshold on top of A1.
