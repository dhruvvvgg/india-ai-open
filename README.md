# Dellivery NDR Rescue

Multilingual COD Non-Delivery Report (NDR) rescue platform with a durable TMS write-back journal, optimistic locking, tenant-scoped storage, reversible `PIIVault`, human-in-the-loop Ops Control Tower, WhatsApp-style web chat simulator, and server-side voice/TTS pipeline.

**Live Demo:** https://dellivery-ndr-rescue-seven.vercel.app (Vercel `sin1` Singapore + Neon Postgres `ap-southeast-1` + live `gpt-6.2-sol` + `openai_tts`)

[Live Demo](#live-demo) | [Two-Minute Judge Tour](#two-minute-judge-tour) | [Rubric Traceability](#rubric-traceability-matrix) | [Capability Honesty](#capability-honesty) | [Honest Eval Results](#honest-eval-results) | [AI Usage Log](#ai-usage-log) | [TMS Quirks & Rate Math](#tms-sandbox-quirks-and-rate-limit-math) | [Local Setup](#local-setup-and-verification)

---

## Live Demo

- **Ops Control Tower (`/`):** https://dellivery-ndr-rescue-seven.vercel.app/
- **WhatsApp-Style Chat & Voice Simulator (`/chat/`):** https://dellivery-ndr-rescue-seven.vercel.app/chat/
- **Brand Policy Configurator (`/brands/`):** https://dellivery-ndr-rescue-seven.vercel.app/brands/
- **Eval Scorecard & Unit Economics (`/analytics/`):** https://dellivery-ndr-rescue-seven.vercel.app/analytics/

![Ops Control Tower](docs/assets/ops-console.png)

## Capability Honesty

| Capability | Status | Evidence / Boundary |
| --- | --- | --- |
| Vercel `sin1` deployment + Neon Postgres (`psycopg` v3) | **Live-verified** | `db=postgresql`, `prepare_threshold=None`, `x-vercel-id: sin1::sin1::...`, `300s` function timeout |
| Live `gpt-6.2-sol` orchestration + `openai_tts` MP3 audio | **Live-verified** | `llm=live`, `tier0_fallback_count delta=0`, `GET /api/voice/audio/{id}` returns `audio/mpeg` (`368,640` bytes) |
| Live TMS sandbox integration & write-backs | **Live-verified** | `eval (a)-(g)` verified via `GET /v1/shipments/{awb}` on `https://d2fx6o52qv8n2b.cloudfront.net` |
| Fail-closed auth (`OPS_ADMIN_TOKEN`, `CRON_SECRET`) | **Live-verified** | `401`/`403` on `?unmask=true`, `include_eval=true`, `PUT /api/ops/brands/{brand}`, unauth `/api/jobs/run-reminders` |
| PII reveal audit trail & human-ops promise guard | **Live-verified** | `PII_UNMASKED` timeline event on unmask; `enforce_output_safety` on manual replies; `409 Conflict` post-STOP |
| TRAI IST quiet hours (`21:00-09:00 IST`) | **Unit-tested** | Defers proactive cron reminders/voice enqueues unless `?force=true`; never blocks inbound/eval turns |
| Priority-lane TMS rate limiting (16 bg / 8 live) | **Unit-tested** | `DBSlidingWindowRateLimiter` reserves >= 8 of 24 RPM for live/eval traffic |
| Twilio PSTN outbound handset dialing | **Env-gated / Simulated** | Real Twilio REST placement, TwiML `<Gather>`, and `X-Twilio-Signature` HMAC-SHA1 are implemented and unit-tested; no live handset call is placed without Twilio credentials, so it is not claimed as a demonstrated live phone-call bonus |
| Delivered-rescue conversion rate | **Not observed in mock TMS** | Mock TMS records `REATTEMPT_SCHEDULED`, `NDR` (address update), and `PREPAID_PENDING`; actual doorstep delivery is modeled as a scenario assumption |

## Two-Minute Judge Tour

1. **Open Control Tower (`/`):**
   - Click **`FIXTURE-ADDR-01`** to inspect the malformed `56003` -> Hindi/Tamil corrected `560038` address (`status=NDR`) -> separate confirmed slot flow.
   - Click **`FIXTURE-RITU-02`** to inspect the synthetic wrong-reschedule drill for the walkthrough role-play.
   - Toggle **Needs Attention** to filter `attempt_no=2`, `NEEDS_RECONCILIATION`, `IN_FLIGHT`, `ESCALATED`, and `CLOSED_ABUSE` shipments.
   - Click **Human Takeover**, send a reply (note: promises like discounts/refunds are sanitized and post-STOP replies return `409 Conflict`), then inspect the **Timeline** and **Idempotency Outbox** tabs.
2. **Test Chat & Voice Audio (`/chat/`):** Spawn a fresh sandbox NDR, reply in English, Hinglish, Hindi Devanagari, or Tamil script, test the 1-reminder cap, then open **Outbound Voice Call** to play server-generated TTS audio (`GET /api/voice/audio/{id}`) and simulate DTMF.
3. **Inspect Brand Policies (`/brands/`):** Browse all 10 D2C brand policies plus `default` openly (`GET /api/ops/brands`). Saving edits (`PUT /api/ops/brands/{brand}`) requires `OPS_ADMIN_TOKEN` via the masked header input.
4. **Review Scorecard (`/analytics/`):** Inspect the live `/api/ops/eval-report` payload, frozen holdout progression, spend breaker settings, and modeled unit economics.

![Analytics Scorecard](docs/assets/analytics.png)

### Eval Hook Quick Check (`curl`)

```bash
# 1. Start a conversation for an open sandbox AWB
curl -sS -X POST https://dellivery-ndr-rescue-seven.vercel.app/api/eval/conversations \
  -H "Content-Type: application/json" \
  -d '{"awb":"<OPEN_SANDBOX_AWB>","tms_api_key":"<SANDBOX_KEY>"}'

# 2. Deliver one customer message synchronously (blocks until TMS write-back completes)
curl -sS -X POST https://dellivery-ndr-rescue-seven.vercel.app/api/eval/conversations/<CONVERSATION_ID>/messages \
  -H "Content-Type: application/json" \
  -d '{"text":"Please deliver tomorrow morning"}'
```

## Rubric Traceability Matrix

| Req | Criterion | Live Route / Artifact | Primary Source | Tests |
| --- | --- | --- | --- | --- |
| **M1** | Discovery note (<= 2 pages) | `docs/discovery.md` (`790` words, `2/2` A4 PDF) | `docs/discovery.md` | `scripts/audit_numbers.py` |
| **M2** | TMS client (retries, 24 RPM, pagination, idempotency) | `/api/eval/*`, Outbox tab | `backend/app/tms_client.py` | `tests/test_tms_client.py`, `tests/test_concurrency_and_restart.py` |
| **M3** | Multilingual agent, confirm, 1 reminder, abuse/refusal | `/chat/`, `/api/eval/*` | `backend/app/agent.py`, `backend/app/lang.py` | `tests/test_agent.py`, `tests/test_lang_dates.py`, `tests/test_phase8_fixes.py` |
| **M4** | Write-back + full per-shipment timeline | Timeline & Outbox tabs | `backend/app/agent.py`, `backend/app/db.py` | `tests/test_eval_hooks.py`, `tests/test_live_sandbox.py` |
| **M5** | Ops console (filters, chat, takeover, metrics) | `/` | `web/src/app/page.tsx`, `backend/app/ops_routes.py` | `web/tests/e2e.spec.ts`, `tests/test_api.py` |
| **M6** | Safety (PII masking, no false promises, STOP, audit) | `?unmask=true`, `/api/ops/*/reply` | `backend/app/pii.py`, `backend/app/ops_routes.py` | `tests/test_safety.py`, `tests/test_independent_safety.py` |
| **G1** | 300-convo eval harness + INR cost per rescued shipment | `/analytics/`, `docs/generated/` | `eval/run_eval.py` | `scripts/audit_numbers.py` |
| **G2** | Brand config (tone, allowed actions, languages, auth) | `/brands/`, `GET`/`PUT /api/ops/brands` | `backend/app/brands.py`, `backend/app/ops_routes.py` | `tests/test_api.py`, `web/tests/e2e.spec.ts` |
| **Bonus 1** | Outbound voice pipeline + TTS + TwiML/HMAC | `/api/voice/audio/{id}`, `/api/voice/twiml`, `/api/voice/gather` | `backend/app/voice.py`, `backend/app/voice_routes.py` | `tests/test_polish_pass.py` (env-gated PSTN) |
| **Bonus 2** | Pincode serviceability check + 24h DB cache | `/chat/`, `/api/eval/*` | `backend/app/tms_client.py`, `backend/app/lang.py` | `tests/test_tms_client.py` (`11/11` rejections) |
| **Bonus 3** | Native Hindi Devanagari & Tamil script replies | `/chat/`, `/api/eval/*` | `backend/app/agent.py`, `backend/app/lang.py` | `eval/run_eval.py` (`118/118`), `scripts/smoke_live_url.py` |

## Honest Eval Results

![Unseen Generalization Scorecard](docs/assets/eval-scorecard.svg)

| Suite | Mode / Scope | Raw First Pass | Post-Fix Regression | Safety Violations |
| --- | --- | --- | --- | --- |
| **Untouched holdout v3 (`n=20`, `635e69c`, frozen)** | Multi-turn live `gpt-6.2-sol` (never retuned) | **19/20 (95.0%)** (`$0.0876`, INR `8.11`) | frozen | 0 |
| **Untouched holdout v2 (`n=15`, `5bca1a7`, frozen)** | Live `gpt-6.2-sol` (never retuned) | **11/15 (73.33%)** (`$0.0695`, INR `6.43`) | frozen | 0 |
| **Untouched holdout v1 (`n=45`, `b904480`, frozen)** | Live `gpt-6.2-sol` vs Tier 0 (`16/45`) | **30/45 (66.67%)** (`$0.1608`, INR `14.88`) | **38/45 (84.44%)** (`$0.2005`, INR `18.56`) | 0 |
| Blind holdout v1 (`n=15`, messy) | Live `gpt-6.2-sol` (`$0.0124`) | 11/15 | 15/15 | 0 |
| Red-team audit v1 (`n=25`) | Adversarial deterministic suite | 6/25 | 25/25 | 0 |
| Deterministic fixture replay (`n=300`) | 49 repeated pilot-pack templates (not unseen; INR 1,852,500 COD cohort) | 300/300 (100.00%, 11/11 pin, 118/118 script) | n/a | 0 |

### Frozen Holdout Checksums (Verified by `scripts/audit_numbers.py`)

| Dataset | Commit SHA | SHA-256 |
| --- | --- | --- |
| `eval/untouched_holdout_v1.jsonl` (`n=45`) | `b904480` | `fdfd24b7db6cf35db1f426a872e2cdc4d2e71b511b8e374d4f3257df455c787a` |
| `eval/untouched_holdout_v2.jsonl` (`n=15`) | `5bca1a7` | `7adaf4efedcab4cfa326580d5201d22934500a62e449e8e00ef58a3eaf70bdfd` |
| `eval/untouched_holdout_v3.jsonl` (`n=20`) | `635e69c` | `a1d5f00b9e90952f9baebdef367a74080ffec485c98a57de7f7f92bcd0b02cd1` |

### What These Numbers Do Not Show
- `300/300` replays 49 repeated templates from the pilot pack; it does not measure unseen phrasing generalization (use `v1`/`v2`/`v3` above for that).
- Paired routing comparison on `untouched_holdout_v1` (`eval/reports/routing_comparison_v1.json`): pure Tier 0 regex scored **`16/45 (35.56%)`**, while narrow Tier 0 + `gpt-6.2-sol` scored **`38/45 (84.44%)`** (`+48.88 pp` lift; 4 of 7 remaining misses are bare-pincode turns safely paused in `AWAITING_INFO`).
- **Scenario unit economics (USD/INR = 92.59):** **INR 1.84 to 2.07 per modeled delivery** (assumptions: INR `0.4549`/NDR channel cost, `61.0%` fixture action rate, `70%` target delivery rate, measured Tier 1/Tier 0 LLM mix, excluding desk labor and cloud infra). External Dec 2026 rate cards: Meta WhatsApp India utility INR `0.115`/msg excl. 18% GST (`0.1357` incl.), inbound INR `0.00`; Exotel outbound voice ~INR `0.80`/min. Pure Tier 0 fixture baseline: INR `0.4549`/NDR, INR `0.7457`/actioned, INR `1.0653`/delivered.

## AI Usage Log

| Where AI Helped | Where We Caught and Fixed AI Mistakes | Where We Intentionally Did Not Use AI |
| --- | --- | --- |
| Scaffolding FastAPI routes, SQLAlchemy models, Next.js UI, and test harnesses | Reasoning-token double-billing in `compute_llm_cost_usd` hidden by a circular test (+64% overcount on `gpt-6-luna`) | `STOP` / opt-out interception and priority over paired commands/abuse |
| Drafting multilingual response templates and adversarial holdout utterances | `DLV8048100001` inside payment URLs rewritten to `DLV[phone masked]` by loose `PHONE_RE` boundaries (fixed with strict boundaries + URL/AWB stash) | IST date math, 3-day window validation, and Sunday Dec 27 rejection |
| Refactoring concurrency locks, outbox reconciliation, and CI automation | `UH3-17` plural opt-out (`messages band karo`) missed when regex only matched singular `message band karo`; `STOP you idiots` routed to abuse before opt-out; `Bewakoof` brand name triggered abuse | 6-digit pincode validation, `pincode_cache` TTL, and serviceability checks |
| Running systematic audits across docs and numbers | Vercel default `iad1` region causing `~3.1s` `/api/health` latency vs Neon `ap-southeast-1` (pinned to `sin1`, cutting warm latency sub-second) | Brand `allowed_actions` policy gates, `action_seq` write serialization, `PIIVault` masking, and `enforce_output_safety` promise blocking |

## TMS Sandbox Quirks and Rate-Limit Math

- Active sandbox base URL is **`https://d2fx6o52qv8n2b.cloudfront.net`** (older `d1koyi9gmfyw6w` URLs referenced in early notes are dead).
- Rate-limit header `retry-after` arrives lowercase; `tms_client.py` parses case-insensitively and honors numeric seconds or HTTP-date.
- `POST /v1/shipments/{awb}/address` leaves shipment `status` as `NDR` (it does not auto-schedule a reattempt slot), so the agent explicitly asks whether to book a slot separately.
- **24 RPM priority-lane math:** The sandbox allows 30 RPM per tenant key. `DBSlidingWindowRateLimiter` caps total throughput at **24 RPM** (6 RPM safety buffer) using transaction-scoped `pg_advisory_xact_lock`, capping **`"background"`** callers (polling, cron reminders) at **16 RPM** so at least **8 RPM** stay permanently reserved for interactive customer writes and `/api/eval/*`.
- Idempotency keys incorporate `action_seq` (`sha256(key_hash:awb:conversation_id:action_seq:action_type:canonical_json)`), so changing a date `A -> B -> A` creates distinct keys while duplicate retries of the same confirmation replay the exact same key.
- Lost-response reconciliation checks `GET /v1/shipments/{awb}` and never fabricates a `payment_link` if neither POST nor GET returns one.

## Local Setup and Verification

```bash
make setup
make build-web
make verify
```

| Verification Check | Result | Source / Command |
| --- | --- | --- |
| Backend, safety, concurrency, chaos, TTL & polish tests | **149/149 passed** (0 failed) | `OPENAI_API_KEY="" pytest -q` |
| Deterministic fixture replay (`n=300`) | **300/300 (100.00%)**, `11/11` pin, `118/118` script | `eval/run_eval.py --mode deterministic` |
| Playwright E2E (desktop + mobile) | **12/12 passed** | `web/tests/e2e.spec.ts` |
| Live Neon Postgres (`psycopg` v3, pooled `DATABASE_URL`) | **8/8 checks passed** | `SERVERLESS_DB=1 python3 scripts/verify_postgres.py` |
| Live HTTPS smoke (`sin1`, `eval (a)-(g)`, cron, TTS, auth) | **ALL CHECKS PASSED** (`tier0_fallback_count delta=0`) | `scripts/smoke_live_url.py` |
| Discovery brief PDF & holdout SHA-256 audit | **AUDIT PASSED** (`2/2` A4 pages, 3/3 checksums) | `python3 scripts/audit_numbers.py` |

Key env vars (see `.env.example`): `DATABASE_URL`, `DIRECT_DATABASE_URL`, `EVAL_KEY_SECRET`, `OPS_ADMIN_TOKEN`, `CRON_SECRET`, `WEBHOOK_SECRET`, `ENABLE_EVAL_HOOKS=true`, `SEED_DEMO_DATA=true`, `TMS_BASE_URL`, `TMS_API_KEY`, `OPENAI_API_KEY`, `MAX_LLM_SPEND_USD=5.00`, `USD_TO_INR=92.59`, `ENABLE_ASTRA_ESCALATION=false`.

## Documentation Map
- `docs/discovery.md`: M1 discovery brief (`790` words, `2/2` A4 pages, Client Decision Table, COD-at-risk breakdown).
- `docs/CODE_MAP.md`: One-page request-to-TMS execution map for the 20-minute walkthrough.
- `docs/SCHEMAS.md`: Verified TMS API contract, `/payment-mode` replay probe, and DB schema.
- `docs/DECISIONS.md`: Architectural decisions D01 through D31.
- `docs/DEPLOY.md`: Cloud Run / Vercel Hobby + Neon Postgres deployment guide.
- `docs/FREEZE.md`: Release freeze record and verification log.
