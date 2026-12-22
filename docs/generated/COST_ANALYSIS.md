# Unit Economics & Cost Analysis

Generated: 2026-12-21T19:58:00.910044+00:00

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
- Live OpenAI spend status: pending live API key benchmark run (circuit breaker hard-capped at $2.00).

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
