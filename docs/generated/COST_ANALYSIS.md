# Unit Economics & Cost Analysis

Generated: 2026-12-22T08:46:14.316214+00:00

This report strictly separates **measured** LLM token spend from **external Dec 2026 channel rate cards**.

## 1. Measured LLM Spend (This Benchmark Run)

- Mode: `deterministic`
- Conversations evaluated: 300
- Paid LLM API calls: 0
- Total measured LLM cost: **$0.000000 (INR 0.0000)**
- Average measured LLM cost per conversation: **INR 0.0000**
- Tier 0 deterministic share: **100.00%**

OpenAI hybrid pricing configured for live runs (USD per 1M tokens, USD/INR = 92.59):
- `gpt-6.2-sol` (primary): $2.00 input, $0.10 cached input, $10.00 output
- `gpt-6.3-astra` (escalation, gated OFF by default): $8.00 input, $0.40 cached input, $40.00 output
- `gpt-6-luna` (fast fallback): $0.10 input, $0.01 cached input, $0.50 output
- Verified live OpenAI session spend (Gates 4A-4D, USD/INR = 92.59): **$0.032049 (INR 2.9674)** vs `$1.80` cap.
- Structured 300-convo live eval (`eval_summary_live.json`): 499/499 turns handled at Tier 0 (**$0.000000**).
- Messy 15-case blind holdout (`gpt-6.2-sol`, 25% Tier 1 live): **$0.012394 (INR 1.1476)**, avg INR 0.0765/NDR. Blended with channel cost: INR 0.5314/NDR, INR 0.8711/actioned, INR 1.2445/delivered.
- Messy 15-case blind holdout (`gpt-6-luna`, 25% Tier 1 live): **$0.001189 (INR 0.1101)**, avg INR 0.0073/NDR. Blended with channel cost: INR 0.4622/NDR, INR 0.7577/actioned, INR 1.0824/delivered.
- Prompt cache note: static system prompt prefix is 445 tokens (below OpenAI's cache threshold), so `cached_tokens=0` was observed honestly. On `gpt-6-luna`, `completion_tokens` (1,718) already included `reasoning_tokens` (1,107); excluding double-billing prevented a +64% cost overcount.

## 2. External Channel Rate Cards (Dec 2026 Verified Estimates)

- Meta WhatsApp India utility template: INR 0.115 per message before GST, **INR 0.1357** incl. 18% GST (inbound messages: INR 0.00).
- Exotel outbound voice (local India): **INR 0.80** per minute.

## 3. Projected Cost Across 3 Transparent Denominators (vs INR 10 Ceiling)

- Outbound messages across 300 eval conversations: 820 (avg 2.73 msgs/convo)
- Estimated WhatsApp utility spend (if all outbound are billable utility templates): INR 111.27 (**INR 0.3709** / convo)
- Blended voice fallback (7% no-reply rate x 1.5 min x INR 0.80/min): **INR 0.0840** / convo
- **Per contacted NDR** (`n=300`): **INR 0.4549**
- **Per actioned rescue** (`183/300 = 61.0%` reattempt + address + prepaid): **INR 0.7457**
- **Per delivered rescue** (`42.7%` assuming 70% delivery success on actioned rescues): **INR 1.0653**

## 4. Baseline RTO Savings Context (`n=2,000` Pilot Pack)

- Each RTO costs the brand INR 150 to 200 in two-way freight.
- Moving pilot RTO rate from 31% to 24% (-7 pp) prevents 140 RTOs per 2,000 NDRs on a per-NDR denominator, saving INR 21,000 to 28,000 per 2,000 NDRs before subtracting pilot messaging cost.
