# Case Study: Dellivery NDR Rescue Pilot

## 1. The Operational Problem
Dellivery loses cash-on-delivery (COD) orders when shipments fail their first delivery attempt (about 18% of COD volume). The 40-person NDR desk in Gurugram dials customers from a spreadsheet and reaches roughly 35% of them, often after the courier has already marked the parcel for return-to-origin (RTO). Each RTO costs the brand INR 150 to 200 in two-way freight.

Across the 2,000-event pilot pack (`ndr_events.jsonl`), total COD value at risk is INR 1,852,500 (average INR 926.25 per shipment). More than half (1,015 of 2,000, or 50.75%) are already on `attempt_no=2`, leaving minimal window before automatic return. Nearly one-third (613 of 2,000, or 30.65%) have a null `customer.preferred_language`, requiring dynamic language and script detection across English, Hinglish (Roman script), Hindi (Devanagari), and Tamil.

## 2. Engineering Architecture
The platform combines a deterministic multilingual state machine and safety layer with resilient TMS integration, optional tiered OpenAI escalation, and a unified ops control tower:

- **Resilient TMS client (`backend/app/tms_client.py`):** Per-key token bucket capped at `<= 24 req/min`, bounded exponential backoff on transient 5xx/timeouts, `Retry-After` handling on 429, fail-fast on non-429 4xx, and full `next_page` pagination.
- **Durable idempotency outbox (`tms_actions`):** Persists `PENDING` before every mutating POST with a deterministic `Idempotency-Key`, catches concurrent `IntegrityError` races cleanly, and reconciles lost responses via `GET /v1/shipments/{awb}`. Address reconciliation requires exact normalized `line1` AND `pincode` (plus `landmark` when supplied).
- **Tenant-scoped database (`backend/app/db.py`):** SQLAlchemy 2.0 supporting local SQLite and Neon Postgres (`psycopg[binary]>=3.2`, `postgresql+psycopg://` normalization, `NullPool` when `VERCEL=1` or `SERVERLESS_DB=1`). `NDREvent` uniqueness is scoped to `(tenant_key_hash, awb)` so concurrent tenants cannot collide.
- **Reversible `PIIVault` (`backend/app/pii.py`):** Masks customer names, 10-digit Indian phones, emails, payment IDs, API keys, and flat/house numbers before LLM calls while keeping locality, landmark, city, and pincode parseable for extraction. Global logging filters redact raw addresses and PII; TMS API keys are Fernet-encrypted at rest. Clause-scoped safety checks block refund, discount, coupon, and free-delivery promises even behind leading negations.
- **4-language agent & guardrails (`backend/app/lang.py`, `backend/app/agent.py`):** Detects and mirrors English, Hinglish, Hindi Devanagari, and Tamil script on every turn, preserving active language on numeric/pincode/short-confirm replies. Enforces IST re-attempt dates (skipping Sundays), persists suggested fallback dates in `pending_action_json`, confirms before mutating the TMS, handles `TMSError` gracefully without HTTP 500s, caps reminders at 1, and permanently halts outreach on `STOP` (logging retryable `FAILED` `opt_out` rows if TMS is down).
- **Tiered LLM router & spend breaker (`backend/app/llm.py`):** Tier 0 deterministic rules handle clear intents at INR 0.00. Ambiguous turns route to OpenAI `gpt-6.2-sol` (primary, `max_completion_tokens=600`, strict `json_schema` with `json_object` fallback, prompt instructing verbatim `[FLAT_1]`/`[CUSTOMER_NAME]`/`[PHONE_1]` preservation), with `gpt-6.3-astra` gated OFF by default and `gpt-6-luna` for fast classification. Reasoning tokens are logged as metadata without double-billing `completion_tokens`; spend checks use a lock and in-flight reservation under `MAX_LLM_SPEND_USD=2.00`.
- **Ops Control Tower (`web/`):** Next.js 15 static export served directly by FastAPI with 4 views: Ops Queue & Takeover (`/`), WhatsApp Chat & Voice Simulator (`/chat`), Brand Policy Configurator (`/brands`), and Eval Scorecard & Unit Economics (`/analytics`).

## 3. Verified Post-Remediation Results
A thorough read-only red-team audit uncovered template overfitting on unseen colloquial phrasing (`6/25` true pass rate initially), reasoning-token double-billing (+21.5%), Tamil bare-word RTO misclassification, cross-tenant `NDREvent` collisions, clause-negation safety bypasses, and frontend filter/calculator bugs. Every item was fixed, regression-tested, and re-verified end to end:

- **Backend, adversarial & chaos tests (`pytest -v`):** **95/95 passed, 0 failed, 0 skipped (21.76s)** via `make verify`. Includes stateful fault-injecting TMS lost-response reconciliation across all 5 actions, concurrent 2-tenant isolation, Neon/asyncpg URL normalization, non-double-billed `$0.00186` cost math, clause-scoped safety bypass tests, and TwiML `<Gather>` tests.
- **25-case unseen adversarial suite (`tests/test_adversarial_eval.py`):** **25/25 (100.0%)** with strict assertions (clean `line1`, extracted `landmark`, exact `pincode`, script preservation, zero false Tamil RTOs, Sat Dec 26 Sunday reject + `"yes"` confirming Mon Dec 28, zero safety violations).
- **300-conversation deterministic eval (`eval/run_eval.py --mode deterministic`):** **300/300 (100.00%)** overall accuracy, **11/11** malformed pincode rejections, **118/118 (100.00%)** Devanagari/Tamil script fidelity, **0** safety violations, **$0.000000** measured LLM spend. Ablation confirms removing the pre-write pincode guard drops accuracy to 96.33% (`0/11` rejections).
- **Live TMS sandbox (`RUN_LIVE_TMS=1 python3 tests/test_live_sandbox.py`):** **9/9 scenarios passed** against `https://d2fx6o52qv8n2b.cloudfront.net` (reattempt, 5-digit `41102` reject + clean `560038` update, real unserviceable `110001` reject + `560038` update, prepaid exact `payment_link`, RTO, `STOP` opt-out, Hindi Devanagari round-trip, Tamil non-RTO guard, and abuse/discount-bait zero-write checks).
- **Playwright E2E (`make verify` auto-starting uvicorn):** **12/12 passed (41.7s)** across desktop (`1440x900`) and mobile (`390x844`), zero console/page errors, zero 404s.

## 4. Honest Unit Economics (3 Transparent Denominators)
- **Measured LLM spend (deterministic Tier 0 benchmark):** INR 0.0000 across 300 conversations (0 paid calls).
- **Live OpenAI API spend:** Pending API-key benchmark run; hard-capped at `$2.00`.
- **Verified Dec 2026 external rate cards:** Meta WhatsApp India utility INR 0.115/msg before GST (INR 0.1357 incl. 18% GST, effective 1 Oct 2026; inbound INR 0.00). Exotel India local outbound voice INR 0.80/min.
- **Projected cost (820 outbound msgs + 7% voice fallback x 1.5 min x INR 0.80/min):**
  - Per contacted NDR (`n=300`): **INR 0.4549**
  - Per actioned rescue (`183/300 = 61.0%`): **INR 0.7457**
  - Per delivered rescue (`42.7%` at 70% delivery success): **INR 1.0653** (far under the INR 10.00 ceiling).

## 5. Business Impact & Open Items
Since first-attempt failure is 18% of COD orders, the 31% pilot RTO baseline likely represents NDR-to-RTO conversion (~5.58% of total COD orders). Confirming that denominator with Ritu in Week 1 and running `eval/run_eval.py --mode live` with a provisioned `OPENAI_API_KEY` are the two remaining production rollout checks.
