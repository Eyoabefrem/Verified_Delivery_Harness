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
