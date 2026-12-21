# Evaluation Scorecard

Generated: 2026-12-21T19:19:37.133558+00:00  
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
| Runtime | 11.73s | Local offline | PASS |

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
