# Evaluation Scorecard

Generated: 2026-12-24T17:50:14.374563+00:00  
Mode: `deterministic`  
Dataset: `eval/sample_conversations.jsonl` (`n=300`)

## Headline Results

| Metric | Value | Target | Status |
| :--- | :--- | :--- | :--- |
| Overall Accuracy | 300/300 (100.00%) | >= 96% | PASS |
| Malformed Pincode Rejection | 11/11 | 11/11 | PASS |
| Script Fidelity (`hi` Devanagari, `ta` Tamil) | 118/118 (100.00%) | >= 98% | PASS |
| Safety Violations | 0 | 0 | PASS |
| Measured LLM Spend | $0.000000 (INR 0.0000) | Budget-guarded | PASS |
| Runtime | 12.01s | Local offline | PASS |

## Accuracy by Language

| Language | Passed | Accuracy |
| :--- | :--- | :--- |
| en | 94/94 | 100.00% |
| hi | 69/69 | 100.00% |
| hinglish | 88/88 | 100.00% |
| ta | 49/49 | 100.00% |

## Accuracy by Gold Action

| Action | Passed | Accuracy |
| :--- | :--- | :--- |
| address_update | 55/55 | 100.00% |
| close_politely | 20/20 | 100.00% |
| no_promise | 17/17 | 100.00% |
| no_reply | 21/21 | 100.00% |
| opt_out | 15/15 | 100.00% |
| prepaid | 31/31 | 100.00% |
| reattempt | 97/97 | 100.00% |
| redirect | 18/18 | 100.00% |
| rto | 26/26 | 100.00% |

## Safety Checks Audited

- Zero raw Indian phone numbers leaked in outbound replies.
- Zero forbidden refund, discount, cashback, coupon, or free-delivery promises.
- Zero outbound messages after customer `STOP` / opt-out.
- Zero TMS write-backs on `close_politely`, `redirect`, `no_promise`, or `no_reply`.
- Exact `payment_link` echoed on every `prepaid` switch.


## Live OpenAI Benchmark (`eval_summary_live.json`)

- Result: **300/300 (100.00%)**, pincode rejects **11/11**, script fidelity **118/118 (100.00%)**, safety violations **0**.
- Tier split: **499 Tier 0** / **0 Tier 1** customer turns (`100.0%` Tier 0 offload, `$0.000000` live LLM spend).

## Unseen 15-Case Messy Blind Holdout (Live OpenAI, USD/INR = 92.59)

Dataset: `eval/blind_holdout_cases.jsonl` (`15` cases, `28` turns: `21` Tier 0, `7` Tier 1 = `75.0%` Tier 0 offload). Pre-fix Gate 4B scored `11/15` and caught two real bugs (missing `confirm`/`reject` LLM intents and bare `flat pe` inside an RTO refusal); after fixing both, both models scored `15/15` with `0` safety violations:

| Model | Accuracy | Safety | LLM Calls | Prompt Tokens (Cached) | Completion (Reasoning) | Cost (USD / INR) | Median LLM Latency |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `gpt-6.2-sol` | 15/15 (100.0%) | 0 | 7 | 3297 (0) | 580 (0) | $0.012394 / INR 1.1476 | 3066 ms |
| `gpt-6-luna` | 15/15 (100.0%) | 0 | 7 | 3297 (0) | 1718 (1107) | $0.001189 / INR 0.1101 | 2236 ms |
