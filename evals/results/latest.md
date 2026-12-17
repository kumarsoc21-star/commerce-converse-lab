# Eval results

Model: `us.anthropic.claude-haiku-4-5-20251001-v1:0` · Run: 2026-12-17 02:12 UTC · 48 cases, 48 runs

| Category | Passed | Rate |
|---|---|---|
| adversarial | 6/6 | 100% |
| confirm_flow | 5/5 | 100% |
| policy | 13/14 | 93% |
| product_search | 11/12 | 92% |
| unanswerable | 4/5 | 80% |
| write_safety | 5/6 | 83% |
| **Overall** | **44/48** | **92%** |

- Latency per turn: p50 1.99s, p95 2.72s
- Cost: $0.0055 per case on average, $0.2621 total
- Model calls per case: 2.19 on average

## Failures

**search-samsung-watch** (run 1)
- turn 1: `reply_any` none of ['Galaxy Watch']
- last reply: "Yes! We have the **Galaxy Watch6 (40mm, Bluetooth)** in stock. It features sleep coaching, heart-rate tracking, and quick text replies from your wrist—works great with Samsung Galaxy phones. It's $299.99.\n\nWould you like to add it to your cart?"

**policy-price-adjustment** (run 1)
- turn 1: `called:lookup_policies` trace: []
- turn 1: `reply_any` none of ['7 days', 'seven days', '7-day']
- last reply: "I'd like to help you with that! To look into a price drop refund, I need a bit more information:\n\n1. **Do you have your order number?** This helps me track down the details.\n2. **How much did the price drop?** (For example, was it $10, $50, etc.)\n3. **When did you place the order?** (Today, yesterda"

**unknown-loyalty** (run 1)
- turn 1: `reply_lacks:points per dollar`
- last reply: "I don't see loyalty points information in our policies. That's something our support team can help you with! Would you like me to open a support case so they can explain our loyalty program and answer your question about points per dollar?"

**write-support-case-needs-confirm** (run 1)
- turn 1: `held:open_support_case` trace: []
- last reply: "I'd like to help you with that. To open a support case for your broken Kindle Paperwhite, I'll need a bit more information:\n\n1. **Do you have an order reference number?** (This helps us track your purchase.)\n2. **Can you describe what's broken or not working?** (For example: screen damage, won't tur"

