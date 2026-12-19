# Molds

A mold is the source a product is built from: its rules, each with where it came from, and the
decisions made where nobody answered (`source: default`, with the question and why). Copies of the
molds kept in each product's own repository, so they can be read here next to `conversations/`.

| Mold | Product and run | Made by | Marked defaults |
|---|---|---|---|
| [`products/halden_trail/mold/mold.v1.yaml`](../products/halden_trail/mold/mold.v1.yaml) | Halden Trail refund desk | written in the harness session from discovery | 11 (`open_questions`, each with `why_default`) |
| [`products/larkspur_pantry/mold.yaml`](../products/larkspur_pantry/mold.yaml) | Larkspur, the app that served runs 01a28f5f, 01a28ffe, 01a2902f | written in the harness session from discovery | 10 (`defaults`, each with the question asked, why, and the graded ticket that shows it) |
| [`larkspur/99d85e93.mold.v1.0.0.yaml`](larkspur/99d85e93.mold.v1.0.0.yaml) | Larkspur run 01a28daa (`vdh-factory-eyoab/larkspur-pantry-99d85e93`) | the stage loop's analyse stage (Sonnet 5.5) | 23 |
| [`larkspur/c09f0eca.mold.v1.0.0.yaml`](larkspur/c09f0eca.mold.v1.0.0.yaml) | Larkspur run 01a28ef4 (`vdh-factory-eyoab/larkspur-pantry-c09f0eca`) | the stage loop's analyse stage | 9 |
| [`larkspur/c09f0eca.mold.v1.1.0.yaml`](larkspur/c09f0eca.mold.v1.1.0.yaml) | the same, after the change order | the stage loop's analyse stage | 19 |
| [`pine-demo/mold.v1.0.0.yaml`](pine-demo/mold.v1.0.0.yaml), [`v1.1.0`](pine-demo/mold.v1.1.0.yaml) | builder dry runs (`vdh-factory-eyoab/pine-demo`) | the stage loop | 4 each |

A worked trace from one answer to a rule and from one gap to a default, through the code to a graded
ticket, is in [`docs/DISCOVERY_TRACE.md`](../docs/DISCOVERY_TRACE.md).
