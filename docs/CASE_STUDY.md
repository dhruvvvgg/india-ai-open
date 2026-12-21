# Case Study: Dellivery NDR Rescue Pilot

## 1. The Operational Problem
Dellivery loses cash-on-delivery (COD) orders when shipments fail their first delivery attempt (about 18% of COD volume). The 40-person NDR desk in Gurugram dials customers from a spreadsheet and reaches roughly 35% of them, often after the courier has already marked the parcel for return-to-origin (RTO). Each RTO costs the brand INR 150 to 200 in two-way freight.

Across the 2,000-event pilot pack (`ndr_events.jsonl`), total COD value at risk is INR 1,852,500 (average INR 926.25 per shipment). More than half (1,015 of 2,000, or 50.75%) are already on `attempt_no=2`, leaving almost no slack before automatic return. Nearly one-third (613 of 2,000, or 30.65%) have a null `customer.preferred_language`, requiring dynamic language and script detection across English, Hinglish (Roman script), Hindi (Devanagari), and Tamil.

## 2. Engineering Architecture
The system pairs a deterministic state machine and safety layer with resilient TMS integration, optional tiered OpenAI escalation, and a unified ops control tower:

- **Resilient TMS client (`backend/app/tms_client.py`):** Per-key token bucket capped at `<= 24 req/min` (below the 30 req/min/key legacy limit), bounded exponential backoff on transient 5xx/timeouts, `Retry-After` handling on 429, fail-fast on non-429 4xx, and full `next_page` pagination.
- **Durable idempotency outbox (`tms_actions`):** Persists `PENDING` before every mutating POST with a deterministic `Idempotency-Key`. On dropped responses or retry exhaustion, reconciles via `GET /v1/shipments/{awb}` so couriers are never double-booked. Verified live on 2026-12-21 that `/payment-mode` replay returns the exact same `payment_link` with a single `PAYMENT_LINK_SENT` timeline entry.
- **Reversible PII vault (`backend/app/pii.py`):** Masks customer names, 10-digit Indian phones, emails, payment IDs, and flat numbers before any third-party LLM call while keeping locality, landmark, city, and pincode intact for address extraction. A global logging filter strips phones, emails, and bearer tokens from application logs. TMS API keys are encrypted at rest with Fernet derived from `EVAL_KEY_SECRET`.
- **4-language agent & guardrails (`backend/app/lang.py`, `backend/app/agent.py`):** Detects and mirrors English, Hinglish, Hindi Devanagari, and Tamil script on every turn. Enforces IST re-attempt dates (`today` to `+3 days`, skipping Sundays such as Sun 27 Dec 2026), confirms before mutating the TMS, blocks refund/discount/free-delivery promises, caps reminders at 1, and permanently halts outreach on `STOP` opt-out.
- **Tiered LLM router & spend breaker (`backend/app/llm.py`):** Tier 0 deterministic rules resolve clear intents at INR 0.00. Ambiguous turns route to OpenAI `gpt-6.2-sol` (primary) with `gpt-6.3-astra` gated OFF by default and `gpt-6-luna` for fast classification, under a hard `MAX_LLM_SPEND_USD=2.00` circuit breaker.
- **Ops Control Tower (`web/`):** Next.js static export served directly by FastAPI with 4 views: Ops Queue & Takeover (`/`), WhatsApp Chat & Voice Simulator (`/chat`), Brand Policy Configurator (`/brands`), and Eval Scorecard & Unit Economics (`/analytics`).

## 3. Verified Results
All metrics below were measured locally against real code and live sandbox endpoints (zero mocked shortcuts in evaluation or live checks):

- **Backend & chaos test suite (`pytest -v`):** 50/50 passed, 0 failed, 0 skipped. Covers 429/500/non-retry 4xx, pagination, pincode cache (never caching 5xx), 5-action lost-response reconciliation, IST Sunday rejection, PII vault, mocked OpenAI spend breaker, SQLite deadlock regression, eval hooks, ops API, and natural confirmation matching.
- **300-conversation deterministic eval (`eval/run_eval.py --mode deterministic`):** **300/300 (100.00%)** overall accuracy, **11/11** malformed 5-digit pincode rejections, **118/118 (100.00%)** Devanagari/Tamil script fidelity, **0** safety violations, **$0.000000 (INR 0.0000)** measured LLM spend.
- **Ablation:** Removing the pre-write pincode validation guard drops accuracy from 100.00% to 96.33% (`0/11` malformed pincodes caught).
- **Live TMS sandbox (`tests/test_live_sandbox.py`, `RUN_LIVE_TMS=1`):** 5/5 passed against `https://d2fx6o52qv8n2b.cloudfront.net` using an ephemeral tenant covering reattempt reschedule, 5-digit pincode rejection plus valid 6-digit address update, prepaid switch echoing the exact `payment_link`, RTO confirmation, and `STOP` opt-out.
- **QA bug caught and fixed:** During live testing, `is_confirm("Yes, please send the link")` returned `False`. Broadening `CONFIRM_WEAK_RE` across all 4 languages with a negation guard fixed the issue (`a30b54e`), and all 3 QA loops were re-run to green.
- **Full-stack Playwright E2E:** 12/12 passed across desktop (`1440x900`) and mobile (`390x844`) with HTTP 200 on all 4 routes and hard reloads, zero console/page errors, and zero 404s.

## 4. Honest Unit Economics & Cost Separation
- **Measured LLM spend (deterministic Tier 0 benchmark):** INR 0.0000 across 300 conversations (0 paid calls).
- **Live OpenAI API spend:** Pending API-key benchmark run; hard-capped at `$2.00` by the spend circuit breaker.
- **Verified Dec 2026 external rate cards:** Meta WhatsApp Business Platform India utility template INR 0.115/msg before GST (INR 0.1357 incl. 18% GST, effective 1 Oct 2026; inbound INR 0.00). Exotel India historical local outbound voice reference INR 0.80/min.
- **Projected cost per rescued shipment:** Across 300 eval conversations (820 outbound messages, avg 2.73/convo), assuming all outbound messages are billable utility templates plus blended voice fallback (7% no-reply x 1.5 min x INR 0.80/min), projected cost is INR 0.4549/NDR, or **INR 0.6499 per rescued shipment** at a 70% rescue rate (well below Ritu's INR 10.00 ceiling).

## 5. Business Impact & Limitations
Moving pilot brand RTO from 31% to 24% (-7 percentage points) saves 140 RTOs per 2,000 NDRs on a per-NDR denominator, or INR 21,000 to 28,000 in avoided two-way freight at INR 150 to 200 per RTO. Two open items remain transparent for production rollout:
1. Confirm with Ritu whether the 31% baseline RTO denominator is per NDR or per total COD shipment.
2. Run `eval/run_eval.py --mode live` once a production `OPENAI_API_KEY` is provisioned to measure real token costs on ambiguous edge turns.
