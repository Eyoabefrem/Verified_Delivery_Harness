# Holdout case format (v1)

Holdouts live in a **separate repository** (`../vdh-holdouts`), written by an
examiner that has only the client brief, never this codebase. The harness gate
runs them black-box: it loads the case's world into the fake world, sends each
delivery through the front door's `deliver` tool, then compares the world's end
state with `expect`. The examiner writes data, not code, so a builder can
never "fix" a check to match its output.

One YAML file per case: `cases/<id>.yaml`.

```yaml
id: E2                         # unique; E1-E10 for the brief's examples, H-* for new ones
title: Tent over the approval limit
policy: v1                     # v1, or v2 = ticket opened after the holiday change order
rules: [R1, R5, R10]           # the rules the case exercises
world:
  orders:
    - order_id: HT-1002
      customer_email: lee@example.com
      gift: false
      delivery_date: 2026-11-28
      shipping_fee: "0.00"
      open_dispute: false
      lines:
        - line_id: L1
          name: Two-person tent
          price_paid: "420.00"
          final_sale: false
          already_refunded: "0.00"
          kit_parts: []          # or [{part_id: pot, name: Pot, list_price: "80.00"}, ...]
  customer_returns_90d: {lee@example.com: 0}   # prior returns, not counting this one
  out_of_stock: []             # line_ids whose replacement is out of stock
  helpdesk_503: 0              # how many helpdesk calls fail with 503 before succeeding
deliveries:                    # sent in order; same request_id twice = a retry
  - request_id: r1
    kind: ticket.created
    virtual_now: 2026-12-14T15:00:00Z
    payload:
      ticket_id: T-2
      customer_email: lee@example.com
      subject: Return tent
      body: "Order HT-1002. The tent is unused, I'd like my money back."
  - request_id: r2
    kind: approval.decided
    virtual_now: 2026-12-14T15:20:00Z
    payload: {event_id: ev-1, approval: "$approval[0]", decision: approved}
  - request_id: r3             # duplicate approval event, new request id
    kind: approval.decided
    virtual_now: 2026-12-14T15:21:00Z
    payload: {event_id: ev-1, approval: "$approval[0]", decision: approved}
expect:
  statuses: [deferred, handled, handled]   # deliver status per delivery
  approvals: [{amount: "412.00", channel: "#refund-approvals"}]
  refunds:   [{line_id: L1, amount: "412.00"}]   # EXACT list: anything extra fails
  credits:   []
  exchanges: 0
  replacements: 0
  ticket_status: solved        # waiting_on_customer | with_person | solved
  reply_cites: [R1, R5, R10]   # every listed rule appears in the customer reply
  reply_signed: "Halden Trail Support"
```

Money is a string with two decimals. `$approval[0]` means "the id of the first
approval the app requested in this case".
