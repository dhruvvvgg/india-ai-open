# Dellivery NDR Rescue Pilot

Automated, multilingual COD Non-Delivery Report (NDR) rescue platform with a durable TMS write-back journal, optimistic locking, tenant-scoped storage, reversible `PIIVault`, human-in-the-loop Ops Control Tower, WhatsApp-style web chat simulator, and interactive browser voice simulator plus unit-tested TwiML handler.

## Honest Unseen Generalization Progression & Verification
All numbers below come from runnable code checked by `scripts/audit_numbers.py`. No safety violations were observed on any tested case.

| Suite | Mode / Scope | Raw First Pass | Post-Fix Regression | Safety Violations |
| --- | --- | --- | --- | --- |
| **Untouched holdout v3 (`n=20`, `635e69c`, frozen)** | Multi-turn live `gpt-6.2-sol` (never retuned) | **19/20 (95.0%)** (`$0.0876`, INR `8.11`) | frozen | 0 |
| **Untouched holdout v2 (`n=15`, `5bca1a7`, frozen)** | Live `gpt-6.2-sol` (never retuned) | **11/15 (73.33%)** (`$0.0695`, INR `6.43`) | frozen | 0 |
| **Untouched holdout v1 (`n=45`, `b904480`, frozen)** | Live `gpt-6.2-sol` vs Tier 0 (`16/45`) | **30/45 (66.67%)** (`$0.1608`, INR `14.88`) | **38/45 (84.44%)** (`$0.2005`, INR `18.56`) | 0 |
| Blind holdout v1 (`n=15`, messy) | Live `gpt-6.2-sol` (`$0.0124`) | 11/15 | 15/15 | 0 |
| Red-team audit v1 (`n=25`) | Adversarial deterministic suite | 6/25 | 25/25 | 0 |
| Deterministic fixture replay (`n=300`) | 49 repeated pilot-pack templates (not unseen; INR 1,852,500 COD cohort) | 300/300 (100.00%, 11/11 pin, 118/118 script) | n/a | 0 |

Paired routing comparison on `untouched_holdout_v1` (`eval/reports/routing_comparison_v1.json`): full Tier 0 deterministic regex scored **`16/45 (35.56%)`** (`$0.00`), while narrow Tier 0 + `gpt-6.2-sol` scored **`38/45 (84.44%)`** (`+48.88 pp` lift, LLM rescued 24 unseen messy cases; 4 of 7 remaining misses are bare-pincode turns where the agent safely stayed in `AWAITING_INFO` without a street address).

| Verification Check | Result | Source / Command |
| --- | --- | --- |
| Live Neon Postgres (`psycopg` v3, pooled `DATABASE_URL`) | **8/8 checks passed** (`sslmode=require`, `channel_binding=require`, `prepare_threshold=None`) | `SERVERLESS_DB=1 python3 scripts/verify_postgres.py` |
| Backend, safety, concurrency, chaos, TTL & polish tests | **138/138 passed** (0 failed) | `OPENAI_API_KEY="" pytest -q` |
| Playwright E2E (desktop + mobile) | **12/12 passed** | `web/tests/e2e.spec.ts` |
| Discovery brief PDF page budget (`M1`) | **2/2 A4 pages** (`790` words) | `python3 scripts/audit_numbers.py` |
| Live TMS sandbox integration | Verified via `RUN_LIVE_TMS=1` | `tests/test_live_sandbox.py` |

Voice status: real Twilio REST placement (env-gated with `TWILIO_TEST_TO_NUMBER` override), TwiML `<Gather>` webhook (`GET`/`POST /api/voice/twiml`, `POST /api/voice/gather`), `X-Twilio-Signature` HMAC-SHA1 validation, idempotent non-responder escalation in `/api/jobs/run-reminders`, and server-generated TTS audio (`GET /api/voice/audio/{conversation_id}`, cached OpenAI `tts-1` MP3 when live, PCM WAV chime fallback offline) are implemented, live, and unit-tested. Live PSTN handset dialing is env-gated and not active without Twilio credentials, so it is not claimed as a demonstrated live phone-call bonus.

## Architecture Overview
- **Backend (`backend/app/`):** FastAPI + SQLAlchemy 2.0 (SQLite locally; Neon Postgres in production via `psycopg[binary]`, `prepare_threshold=None`, and `NullPool` when `SERVERLESS_DB=1` or `VERCEL=1`). Enforces `<= 24 req/min` per key via DB sliding-window rate limiter with transaction-scoped `pg_advisory_xact_lock`, shipment-row locking (`lock_shipment`) plus cross-conversation blocking when `IN_FLIGHT`/`NEEDS_RECONCILIATION` is open, `MAX_TURN_BUDGET_SEC=25.0` with `tier0_fallback_count` telemetry, atomic `LLMSpendReservation` with 120s `EXPIRED_UNKNOWN` TTL sweep under `MAX_LLM_SPEND_USD=5.00`, correction-before-confirmation, paired multilingual `STOP`/opt-out priority (`messages band karo`, `mat bhejo`, Hindi/Tamil variants) over paired actions, Unicode/spaced/latest-6-digit pincode normalization, clause-scoped refund/discount promise blocking (including affirmative-future promises), and fail-closed `OPS_ADMIN_TOKEN`/`CRON_SECRET` enforcement (supporting both `GET` and `POST` on `/api/jobs/run-reminders`).
- **Frontend (`web/`):** Next.js 15 static export (`web/out/`) served on a single origin with Noto Sans Devanagari and Noto Sans Tamil fonts: Ops Control Tower (`/` with `Needs Attention` lane, honest KPI definitions separating `"Delivered Rescue (not observed in mock TMS)"`, and 2 one-click walkthrough fixtures), WhatsApp-Style Chat & Voice Simulator (`/chat` with inline server audio player inside `VoiceCallModal`), Brand Policy Configurator (`/brands`), and Eval Scorecard (`/analytics`).
- **Live Deployment:** **`https://dellivery-ndr-rescue-seven.vercel.app`** (Vercel Services `web` Next.js + `api` FastAPI pinned to **`sin1`** Singapore next to Neon `ap-southeast-1`, Python 3.12, `2048 MB`, **`300s` timeout**, `x-vercel-id: sin1::sin1::...`, `db=postgresql`; `/api/health` cold **`96 ms`** / warm **`68 ms`** down from `3011 ms` / `3195 ms` on `iad1`; `/api/ops/eval-report` `51 ms`; authorized `GET /api/jobs/run-reminders` HTTP 200 in `76 ms`; all 4 routes HTTP 200 in `22-78 ms`; expanded `scripts/smoke_live_url.py` matrix `a-g` + live anonymous Playwright E2E passed with 0 console/page errors and 0 404s). Note: Vercel's current `OPENAI_API_KEY` returned HTTP 401 on `chat/completions` and `audio/speech` (graceful Tier 0 + WAV fallback kept all live endpoints HTTP 200); set a raw OpenAI `sk-...` key in Vercel Production env vars to enable live `gpt-6.2-sol` and `tts-1` in production.

## Verified Sanitized TMS Sandbox Contract Trace
Captured live from `https://d2fx6o52qv8n2b.cloudfront.net` using an ephemeral tenant (PII redacted):

```json
// GET /v1/ndr?awb=DLV76B1100000
{
  "data": [
    {
      "ndr_id": "NDR76B100001",
      "awb": "DLV76B1100000",
      "brand": "Wakefit",
      "reason_code": "CUSTOMER_NOT_REACHABLE",
      "courier_remark": "Phone switched off, no answer at door",
      "attempt_no": 2,
      "attempted_at": "2026-12-21T10:08:56.153Z",
      "payment_mode": "COD",
      "cod_amount": 399,
      "customer": { "name": "<REDACTED_NAME>", "phone": "98******10", "preferred_language": null },
      "address": { "line1": "<REDACTED_LINE1>", "city": "Mumbai", "pincode": "400013" },
      "items": [{ "sku": "SKU8413", "name": "<REDACTED_NAME>", "qty": 1 }],
      "status": "open"
    }
  ],
  "page": 1,
  "per_page": 1,
  "total": 1,
  "next_page": null
}
```

```json
// GET /v1/shipments/DLV76B1100000
{
  "awb": "DLV76B1100000",
  "brand": "Wakefit",
  "status": "NDR",
  "payment_mode": "COD",
  "cod_amount": 399,
  "address": { "line1": "<REDACTED_LINE1>", "city": "Mumbai", "pincode": "400013" },
  "next_attempt": null,
  "opted_out": false,
  "timeline": [{ "at": "2026-12-21T10:08:56.153Z", "event": "DELIVERY_FAILED", "detail": "CUSTOMER_NOT_REACHABLE" }]
}
```

## Scenario Unit Economics (USD/INR = 92.59)
- **Modeled delivery cost:** **INR 1.84 to 2.07 per modeled delivery** (scenario estimate under stated assumptions: INR `0.4549`/NDR channel cost, `61.0%` fixture action rate, `70%` target delivery rate, measured Tier 1/Tier 0 LLM mix, excluding desk labor and cloud infra).
- External Dec 2026 rate cards: Meta WhatsApp India utility INR `0.115`/msg excl. 18% GST (`0.1357` incl.), inbound INR `0.00`; Exotel outbound voice ~INR `0.80`/min.
- Pure Tier 0 fixture replay baseline (`n=300`, 49 repeated templates): INR `0.4549`/NDR, INR `0.7457`/actioned, INR `1.0653`/delivered (excludes LLM cost).

## Quickstart & Verification
```bash
make setup
make build-web
make verify
```
Key env vars (see `.env.example`): `DATABASE_URL`, `DIRECT_DATABASE_URL`, `EVAL_KEY_SECRET`, `OPS_ADMIN_TOKEN`, `CRON_SECRET`, `WEBHOOK_SECRET`, `ENABLE_EVAL_HOOKS=true`, `SEED_DEMO_DATA=true`, `TMS_BASE_URL`, `TMS_API_KEY`, `OPENAI_API_KEY`, `MAX_LLM_SPEND_USD=5.00`, `USD_TO_INR=92.59`, `ENABLE_ASTRA_ESCALATION=false`.

Privileged access fails closed (HTTP 401/403 when unset or mismatched) on `?unmask=true`, `include_eval=true`, any `is_eval=True` ops route, and `/api/jobs/*`. The synthetic demo workspace on `/`, `/chat/`, `/brands/`, and `/analytics/` stays open without a login wall so reviewers can test takeover, filters, walkthrough fixtures, and metrics immediately.

## Documentation Map
- `docs/discovery.md`: M1 discovery brief (<= 2 pages, Client Decision Table, COD-at-risk breakdown, 2 open rollout items).
- `docs/CODE_MAP.md`: One-page request-to-TMS execution map for the 20-minute walkthrough.
- `docs/SCHEMAS.md`: Verified TMS API contract, `/payment-mode` replay probe, and DB schema.
- `docs/DECISIONS.md`: Architectural decisions D01 through D30.
- `docs/DEPLOY.md`: Cloud Run / Vercel Hobby + Neon Postgres deployment guide.
- `docs/FREEZE.md`: Release freeze record and verification log.

## AI Tool Disclosure
AI coding agents assisted with scaffolding, refactoring, test generation, and documentation drafting. Every metric, API contract, Neon Postgres check, live TMS write-back, and test suite in this repository was executed and verified by runnable code, independent tests, and `scripts/audit_numbers.py`. Automated review and testing caught concrete agent-introduced bugs that were fixed directly:
- Reasoning-token double-billing in `compute_llm_cost_usd` hidden by a circular test (+64% overcount on `gpt-6-luna`).
- Bare Tamil negation (`வேண்டாம்`) triggering false RTO confirmations on valid reschedule requests.
- `PINCODE_MALFORMED_LABELED_RE` missing `"is"` in `"Address pin is 56003"` (`UH2-06`).
- Missing `_UNICODE_DIGITS_MAP` caught immediately by unit tests during the Unicode pincode rollout.
- Date-anchor confusion and `[FLAT_1]` literal placeholder surfaced by frozen untouched holdout v1 (`30/45 -> 38/45`).
