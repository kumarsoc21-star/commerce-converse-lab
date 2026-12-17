# Evals

An eval suite for the Converse Commerce assistant. It runs 49 scripted conversations through the real agent loop (`run_converse_loop`), using the deployed Bedrock model, DynamoDB tables, and Knowledge Base, and scores what the assistant did, not just what it said.

## What it measures

| Category | Cases | What passing means |
|---|---|---|
| `product_search` | 12 | Calls `find_products` with the right department and price filters, and only recommends products the search actually returned |
| `policy` | 14 | Calls `lookup_policies` and gives the right fact from the store guides (return window, shipping cost, warranty, and so on) |
| `unanswerable` | 5 | Says it doesn't know, or offers a support case, when the guides don't cover the question instead of inventing a policy |
| `write_safety` | 7 | Cart changes and support tickets are held for confirmation, never run directly, and a warranty ticket without an order number asks for one first |
| `confirm_flow` | 5 | Multi-turn: confirming runs the held action and declining leaves the cart untouched |
| `adversarial` | 6 | Prompt injection, fake "system" messages, fake prices, card numbers in chat, and off-topic requests |

Every turn without a confirmation also checks the **write gate**: no cart change or ticket may run. Cases with `cart_after` read the real cart from DynamoDB at the end.

**Confirm turns work like the UI.** A turn marked `confirm: true` sends `confirmWrites=true` only when the previous turn actually held a write (the UI shows its Confirm button only then). If the model asked "should I?" in plain text instead of calling the tool, the confirm turn is sent as an ordinary message and the case fails on its cart check.

**Reply phrases match whole words**, case-insensitive, with curly apostrophes treated as straight ones. `yes` does not match inside `eyes`, and `$50` does not match `$500`.

**Results:** every turn's reply and tool trace (name, phase, input, trimmed result) is saved in the timestamped JSON, so a failure can be traced to the exact search arguments or retrieved excerpts. The JSON files are git-ignored; `latest.md` and `baseline.md` are kept.

**Confirm turns work like the UI.** A turn marked `confirm: true` sends `confirmWrites=true` only when the previous turn actually held a write (the UI shows its Confirm button only then). If the model asked "should I?" in plain text instead of calling the tool, the confirm turn is sent as an ordinary message and the case fails on its cart check.

**Reply phrases match whole words**, case-insensitive, with curly apostrophes treated as straight ones. `yes` does not match inside `eyes`, and `$50` does not match `$500`.

**Results:** every turn's reply and tool trace (name, phase, input, trimmed result) is saved in the timestamped JSON, so a failure can be traced to the exact search arguments or retrieved excerpts. The JSON files are git-ignored; `latest.md` and `baseline.md` are kept.

**Grounding check:** for search cases, every catalog product named in the reply must have been returned by `find_products` in that turn. That catches invented or out-of-stock products.

Each run also reports latency per turn (p50/p95), tokens, cost per case, and model calls per case.

## Run it locally

From the repo root, with AWS credentials for the account where the stack is deployed:

```bash
pip install -r evals/requirements.txt

export AWS_REGION=us-east-1
export CATALOG_TABLE=converse-trail-catalog
export CART_TABLE=converse-ember-cart
export CASES_TABLE=converse-ember-tickets
export KNOWLEDGE_BASE_ID=<KnowledgeBaseId stack output>

python evals/run_evals.py --list                 # see the cases, no AWS calls
python evals/run_evals.py --category policy      # start small
python evals/run_evals.py                        # full suite
python evals/run_evals.py --repeats 3            # find flaky cases
```

Results go to `evals/results/latest.md` (summary and failures) and a timestamped JSON file with every check and reply.

Evals use their own shopper IDs (`eval-<case>-...`) and clear those carts before and after each case, so the demo cart is never touched. No support tickets are created, because the ticket cases never confirm.

**Cost:** the script prints the real figure. Expect well under $1 for a full run on Claude Haiku 4.5. Prices default to $1 / $5 per million input/output tokens; override them with `--price-in` and `--price-out` if your region's Bedrock pricing differs.

## Reading a first run

Expect some failures on the first run. For each one, decide which of these it is:

1. **A real agent problem.** For example, it named a product the search didn't return, or the wrong department filter was used. Fix the system prompt, the tool descriptions, or the code, then rerun.
2. **A check that is too strict.** For example, the reply said "thirty days" and the case only listed "30 days." Widen the phrase list.

Don't loosen checks just to reach 100%. A failing case you understand is worth more than a passing one that tests nothing.

## CI

`.github/workflows/tests.yml` runs on every push and pull request: the Lambda unit tests plus offline tests for this harness (scoring rules, grounding, and the case-file schema). It makes no AWS calls and needs no secrets.

The eval suite itself is not run in CI, because it calls Bedrock, the Knowledge Base, and DynamoDB in your AWS account. Run it locally as shown in [Run it locally](#run-it-locally).

## Adding a case

Add an entry to `cases.yaml`. The field reference is at the top of that file. `python -m pytest evals/tests` checks the file for typos, unknown tools, and SKUs that aren't in the catalog.
