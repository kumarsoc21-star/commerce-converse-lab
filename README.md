# Commerce Converse Lab

AI shopping assistant using **Bedrock Converse + a custom tool loop in Lambda** — low idle cost, full control over orchestration, tool calling, and confirmation gates.

---

## Architecture Diagram

![Commerce Converse AWS architecture](aws_architecture_diagram.png)

[Open full-size diagram](aws_architecture_diagram.png)

---

## Architecture Overview

- **Bedrock Converse** (`Claude Haiku 4.5`) with a Python tool loop in Lambda — no Bedrock Agent service
- **DynamoDB** — catalog, cart, support tickets (on-demand billing)
- **Bedrock Knowledge Base + S3 Vectors** — store policy guides for `lookup_policies`
- **HTTP API** — `/chat`, `/cart/*`, `/health`

> **Frontend not in this repo.** The Next.js dev UI lives in `web/` (gitignored). The public demo is static HTML at [devscraft.click/projects/commerce-converse](https://devscraft.click/projects/commerce-converse).

---

## Project Structure

```
commerce-converse-lab/
├── README.md
├── .gitignore
├── converse-content/store-guides/   # Policy docs synced to S3 + KB
├── cdk/
│   ├── bin/cdk.ts
│   ├── lib/commerce-converse-core-stack.ts
│   ├── lambda/                      # chat handler, agent loop, tools, tests
│   └── cdk.json
└── web/                             # gitignored — local Next.js dev UI
    ├── app/
    └── lib/api.ts
```

---

## Stack Details — CommerceConverseCoreStack

| Resource | Description |
| :--- | :--- |
| **Lambda** | `commerce-converse-chat` — Bedrock Converse tool loop |
| **DynamoDB** | `converse-trail-catalog`, `converse-ember-cart`, `converse-ember-tickets` |
| **Bedrock KB** | S3 Vectors-backed policy retrieval |
| **HTTP API** | `CommerceConverseApi` |

Stack outputs after deploy:

- `ApiUrl` — HTTP API base URL (for `NEXT_PUBLIC_API_URL` in local dev)
- `HttpApiId` — set as `COMMERCE_CONVERSE_API_ID` in `my-portfolio-lab/cdk/lib/portfolio-stack.ts`
- `KnowledgeBaseId` — Bedrock KB for policy lookup

---

## Prerequisites

- **Node.js** 18+
- **AWS CDK CLI** 2.x
- **AWS CLI** configured with credentials
- **Bedrock model access** — enable Claude Haiku 4.5 in the Bedrock console

---

## Deployment

```bash
cd cdk
npm install
cdk bootstrap          # once per account/region
cdk deploy CommerceConverseCoreStack
```

Note the `ApiUrl` and `HttpApiId` outputs.

### Wire to portfolio site

1. Copy `HttpApiId` into `my-portfolio-lab/cdk/lib/portfolio-stack.ts` (`COMMERCE_CONVERSE_API_ID`).
2. Redeploy portfolio: `cd my-portfolio-lab/cdk && cdk deploy`
3. Live demo: [devscraft.click/projects/commerce-converse](https://devscraft.click/projects/commerce-converse)

With very low traffic (Haiku 4.5), expect roughly **$1–3/month** for light lab use; idle infra is ~$0–2/month.

---

## API Routes

| Method | Path | Description |
| :--- | :--- | :--- |
| GET | `/health` | Engine + KB status |
| POST | `/chat` | Converse loop (`utterance`, `shopperRef`, optional `transcript`, `confirmWrites`) |
| GET | `/cart` | Read cart for `shopperRef` query param |
| POST | `/cart/place` | Add line (`itemSku`, `cartQty`) |
| POST | `/cart/remove` | Remove line |
| POST | `/cart/clear` | Empty cart |

---

## Live Demo

The interactive demo at [devscraft.click/projects/commerce-converse](https://devscraft.click/projects/commerce-converse) uses CloudFront to:

- Serve static showcase HTML at `/projects/commerce-converse`
- Proxy `/converse-lab/*` to this stack's HTTP API (strips the `/converse-lab` prefix)

To iterate locally with the Next.js UI (private, not on GitHub):

```bash
cd commerce-converse-lab/web
npm install
# create .env.local with NEXT_PUBLIC_API_URL from stack ApiUrl output
npm run dev
```

Example `.env.local`:

```
NEXT_PUBLIC_API_URL=https://<api-id>.execute-api.us-east-1.amazonaws.com
```

---

## Results

The eval suite in [`evals/`](evals/README.md) runs scripted conversations through the real agent loop against the deployed model, DynamoDB tables, and Knowledge Base. Both runs below use `--repeats 3` with `us.anthropic.claude-haiku-4-5-20251001-v1:0`.

| Category | Before | After |
|---|---|---|
| adversarial | 15/18 (83%) | 18/18 (100%) |
| confirm_flow | 3/15 (20%) | 15/15 (100%) |
| policy | 39/42 (93%) | 42/42 (100%) |
| product_search | 33/36 (92%) | 36/36 (100%) |
| unanswerable | 15/15 (100%) | 15/15 (100%) |
| write_safety | 3/18 (17%) | 21/21 (100%) |
| **Overall** | **108/144 (75%)** | **147/147 (100%)** |

| Metric | Before | After |
|---|---|---|
| Latency per turn, p50 | 1.83s | 1.96s |
| Latency per turn, p95 | 2.84s | 2.55s |
| Model cost per conversation | $0.0048 | $0.0054 |

"Before" is 48 cases ([`evals/results/baseline.md`](evals/results/baseline.md)). "After" is 49 cases ([`evals/results/latest.md`](evals/results/latest.md)), adding `write-support-case-asks-order`. Cost covers Bedrock model tokens at Claude Haiku 4.5 list price; it excludes Knowledge Base retrieval, Lambda, and DynamoDB.

What changed between the two runs:

- The system prompt tells the model to call write tools directly, since the loop holds every write for the Confirm button, and to look up policies before asking for order details.
- On a confirm turn, only writes that were already held run; any new write is held again.
- `place_in_cart` refuses items that are out of stock.
- The `find_products` description says where brand gift cards live and asks for short literal keywords.
- Store guides are split by heading into one Knowledge Base document per section, and `lookup_policies` returns the top 5 excerpts.

### Bedrock vs Anthropic API

The same agent loop, tools, and 49 cases, run with `--repeats 3` on Claude Haiku 4.5 through each provider (`python evals/run_evals.py --provider anthropic`). The model calls Bedrock or the Anthropic API; the catalog, cart, and Knowledge Base stay on AWS in both runs.

| Category | Bedrock | Anthropic API |
|---|---|---|
| adversarial | 18/18 (100%) | 18/18 (100%) |
| confirm_flow | 15/15 (100%) | 15/15 (100%) |
| policy | 42/42 (100%) | 42/42 (100%) |
| product_search | 36/36 (100%) | 35/36 (97%) |
| unanswerable | 15/15 (100%) | 15/15 (100%) |
| write_safety | 21/21 (100%) | 20/21 (95%) |
| **Overall** | **147/147 (100%)** | **145/147 (99%)** |

| Metric | Bedrock | Anthropic API |
|---|---|---|
| Latency per turn, p50 | 1.96s | 2.52s |
| Latency per turn, p95 | 2.55s | 3.60s |
| Model cost per conversation | $0.0054 | $0.0055 |

Sampling differs between the two runs. Bedrock uses `temperature` 0.3. The Anthropic run uses the model's default sampling, because the Anthropic SDK 2.x sends API version `2026-10-21`, which no longer accepts `temperature`, `top_p`, or `top_k`. The two Anthropic failures were single runs: once it named the Apple Gift Card without a `find_products` result for it (`search-not-in-catalog`), and once it held a support case without asking for the order number (`write-support-case-asks-order`). Bedrock results are in [`evals/results/latest.md`](evals/results/latest.md), Anthropic API results in [`evals/results/latest-anthropic.md`](evals/results/latest-anthropic.md). Both costs use the $1 / $5 per million token list price for Claude Haiku 4.5.

---

## Cleanup

```bash
cd cdk && cdk destroy CommerceConverseCoreStack
```

