# Dellivery NDR Rescue

I built Dellivery NDR Rescue to handle failed cash-on-delivery (COD) deliveries over a multilingual WhatsApp-style chat. It writes confirmed outcomes back to Dellivery's mock TMS with idempotent keys, optimistic locking, and tenant-scoped storage. It also ships a reversible `PIIVault`, an ops control tower with human takeover, and a server-side voice/TTS pipeline.

Live demo: https://dellivery-ndr-rescue-seven.vercel.app (Vercel `sin1` Singapore, Neon Postgres `ap-southeast-1`, live `gpt-6.2-sol`, and `openai_tts`).

[Live demo](#live-demo) | [Architecture](ARCHITECTURE.md) | [Discovery note](docs/discovery.md) | [Test access](#test-logins-and-access) | [Capability honesty](#capability-honesty) | [Evaluation results](#evaluation-results) | [AI usage log](#ai-usage-log) | [Local setup](#local-setup-and-verification)

---

## Live demo

- Ops control tower (`/`): https://dellivery-ndr-rescue-seven.vercel.app/
- WhatsApp-style chat & voice simulator (`/chat/`): https://dellivery-ndr-rescue-seven.vercel.app/chat/
- Brand policy configurator (`/brands/`): https://dellivery-ndr-rescue-seven.vercel.app/brands/
- Evaluation results & unit economics (`/analytics/`): https://dellivery-ndr-rescue-seven.vercel.app/analytics/

![Ops Control Tower](docs/assets/ops-console.png)

## Test logins and access

- **Read-only live UI:** The Ops Control Tower, Chat & Voice Simulator, Brand Policy viewer, and Analytics dashboard open directly in an incognito browser with no login wall.
- **Privileged operator writes (fail-closed):** `PUT /api/ops/brands/{brand}`, `?unmask=true`, `include_eval=true`, and `/api/jobs/run-reminders` return `401`/`403` unless `OPS_ADMIN_TOKEN` or `CRON_SECRET` is configured and sent in request headers.
- **Environment reference:** Copy [`.env.example`](.env.example) to `.env` for local runs. Real credentials are never committed to the repository.

## Capability honesty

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

## Quick verification

1. Open the control tower (`/`).
   - Click `FIXTURE-ADDR-01` to inspect the malformed `56003` pincode, the Hindi/Tamil corrected `560038` address (`status=NDR`), and the separate confirmed slot booking.
   - Click `FIXTURE-RITU-02` to inspect the synthetic wrong-reschedule drill.
   - Toggle Needs Attention to filter `attempt_no=2`, `NEEDS_RECONCILIATION`, `IN_FLIGHT`, `ESCALATED`, and `CLOSED_ABUSE` shipments.
   - Click Human Takeover and send a reply. Promises such as discounts or refunds are sanitized automatically, and post-STOP replies return `409 Conflict`. Open the Timeline and Idempotency Outbox tabs to see the audit log.
2. Open the chat and voice simulator (`/chat/`). Spawn a sandbox NDR and reply in English, Hinglish, Hindi Devanagari, or Tamil script. Trigger the 1-reminder cap, then open Outbound Voice Call to play server-generated TTS audio (`GET /api/voice/audio/{id}`) and simulate DTMF.
3. Open brand policies (`/brands/`). Browse all 10 D2C brand policies plus `default` openly (`GET /api/ops/brands`). Saving edits (`PUT /api/ops/brands/{brand}`) requires `OPS_ADMIN_TOKEN` via the masked header input.
4. Open analytics (`/analytics/`) to inspect the live `/api/ops/eval-report` payload, frozen holdout progression, spend breaker settings, and modeled unit economics.

![Analytics](docs/assets/analytics.png)

### Eval hook quick check (`curl`)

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

## Requirements map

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

## Evaluation results

![Holdout progression](docs/assets/eval-scorecard.svg)

![Frozen Holdout Comparison](docs/assets/eval-comparison.png)

![Language and Guardrail Breakdown](docs/assets/eval-breakdown.png)

| Suite | Mode / Scope | Raw First Pass | Post-Fix Regression | Safety Violations |
| --- | --- | --- | --- | --- |
| **Untouched holdout v3 (`n=20`, `635e69c`, frozen)** | Multi-turn live `gpt-6.2-sol` (never retuned) | **19/20 (95.0%)** (`$0.0876`, INR `8.11`) | frozen | 0 |
| **Untouched holdout v2 (`n=15`, `5bca1a7`, frozen)** | Live `gpt-6.2-sol` (never retuned) | **11/15 (73.33%)** (`$0.0695`, INR `6.43`) | frozen | 0 |
| **Untouched holdout v1 (`n=45`, `b904480`, frozen)** | Live `gpt-6.2-sol` vs Tier 0 (`16/45`) | **30/45 (66.67%)** (`$0.1608`, INR `14.88`) | **38/45 (84.44%)** (`$0.2005`, INR `18.56`) | 0 |
| Blind holdout v1 (`n=15`, messy) | Live `gpt-6.2-sol` (`$0.0124`) | 11/15 | 15/15 | 0 |
| Red-team audit v1 (`n=25`) | Adversarial deterministic suite | 6/25 | 25/25 | 0 |
| Deterministic fixture replay (`n=300`) | 49 repeated pilot-pack templates (not unseen; INR 1,852,500 COD cohort) | 300/300 (100.00%, 11/11 pin, 118/118 script) | n/a | 0 |

### Frozen holdout checksums (verified by `scripts/audit_numbers.py`)

| Dataset | Commit SHA | SHA-256 |
| --- | --- | --- |
| `eval/untouched_holdout_v1.jsonl` (`n=45`) | `b904480` | `fdfd24b7db6cf35db1f426a872e2cdc4d2e71b511b8e374d4f3257df455c787a` |
| `eval/untouched_holdout_v2.jsonl` (`n=15`) | `5bca1a7` | `7adaf4efedcab4cfa326580d5201d22934500a62e449e8e00ef58a3eaf70bdfd` |
| `eval/untouched_holdout_v3.jsonl` (`n=20`) | `635e69c` | `a1d5f00b9e90952f9baebdef367a74080ffec485c98a57de7f7f92bcd0b02cd1` |

### What these numbers do not show

The `300/300` replay covers 49 repeated templates from the pilot pack. It does not measure how the agent handles unseen phrasing; use `v1`, `v2`, and `v3` above for that.

On `untouched_holdout_v1` (`eval/reports/routing_comparison_v1.json`), pure Tier 0 regex scored 16/45 (35.56%). Narrow Tier 0 paired with `gpt-6.2-sol` scored 38/45 (84.44%), a +48.88 pp lift. Four of the seven remaining misses are bare-pincode turns that stay paused in `AWAITING_INFO`.

Unit economics are scenario estimates at USD/INR = 92.59, giving INR 1.84 to 2.07 per modeled delivery. That range assumes INR `0.4549`/NDR channel cost, a `61.0%` fixture action rate, a `70%` target delivery rate, and the measured Tier 1/Tier 0 LLM mix, excluding desk labor and cloud infrastructure. External Dec 2026 rate cards put Meta WhatsApp India utility messages at INR `0.115`/msg excl. 18% GST (`0.1357` incl.), inbound at INR `0.00`, and Exotel outbound voice near INR `0.80`/min. The pure Tier 0 fixture baseline is INR `0.4549`/NDR, INR `0.7457`/actioned, and INR `1.0653`/delivered.

## AI usage log

I designed the architecture, state machine, TMS reliability rules, safety boundaries, and verification plan, and used AI tools selectively for speed on boilerplate and test data.

- Where AI helped: I used AI to scaffold FastAPI routes, Next.js pages, and Playwright specs. It also helped draft initial multilingual regexes, test fixtures, and unseen synthetic conversation phrasings for holdout testing.
- Where I checked and corrected it: During review and live testing, I caught reasoning-token double-billing in `compute_llm_cost_usd` that a circular test had hidden (+64% overcount on `gpt-6-luna`). Live smoke testing caught `PHONE_RE` rewriting `DLV8048100001` inside prepaid payment URLs to `DLV[phone masked]`, which I fixed with strict boundaries and URL/AWB stashing. I also fixed `UH3-17` plural Hinglish opt-out (`messages band karo`), `"STOP you idiots"` routing to abuse before opt-out, and Vercel's default `iad1` region causing `~3.1s` `/api/health` latency against Neon `ap-southeast-1` (pinned to `sin1`).
- Where I did not use AI: Core architecture and state transitions, `STOP` opt-out enforcement, IST/Sunday date-window validation, pincode serviceability gating, brand policy enforcement, shipment-level write locking, idempotency keys, and PII masking.

## TMS sandbox quirks and rate-limit math

- The active sandbox base URL is `https://d2fx6o52qv8n2b.cloudfront.net`. Older `d1koyi9gmfyw6w` links from early notes are dead.
- The `retry-after` header arrives lowercase, so `tms_client.py` parses headers case-insensitively and honors numeric seconds or HTTP-date values.
- `POST /v1/shipments/{awb}/address` keeps shipment `status` as `NDR` and does not book a delivery slot. The agent asks whether to schedule a slot in a separate turn.
- The sandbox allows 30 RPM per tenant key. `DBSlidingWindowRateLimiter` caps total throughput at 24 RPM with transaction-scoped `pg_advisory_xact_lock`, leaving a 6 RPM buffer. Background callers (polling and cron reminders) stop at 16 RPM so at least 8 RPM remain reserved for interactive customer writes and `/api/eval/*`.
- Idempotency keys include `action_seq` (`sha256(key_hash:awb:conversation_id:action_seq:action_type:canonical_json)`). Changing a date `A -> B -> A` mints distinct keys, while retrying the same confirmation replays the original key.
- Lost-response reconciliation inspects `GET /v1/shipments/{awb}` and never invents a `payment_link` if neither POST nor GET returns one.

## Local setup and verification

```bash
make setup
make build-web
make verify
```

| Verification Check | Result | Source / Command |
| --- | --- | --- |
| Backend, safety, concurrency, chaos, TTL & voice tests | **156/156 passed** (0 failed) | `OPENAI_API_KEY="" pytest -q` |
| Deterministic fixture replay (`n=300`) | **300/300 (100.00%)**, `11/11` pin, `118/118` script | `eval/run_eval.py --mode deterministic` |
| Playwright E2E (desktop + mobile) | **12/12 passed** | `web/tests/e2e.spec.ts` |
| Live Neon Postgres (`psycopg` v3, pooled `DATABASE_URL`) | **8/8 checks passed** | `SERVERLESS_DB=1 python3 scripts/verify_postgres.py` |
| Live HTTPS smoke (`sin1`, `eval (a)-(g)`, cron, TTS, auth) | **ALL CHECKS PASSED** (`tier0_fallback_count delta=0`) | `scripts/smoke_live_url.py` |
| Discovery brief PDF & holdout SHA-256 audit | **AUDIT PASSED** (`2/2` A4 pages, 3/3 checksums) | `python3 scripts/audit_numbers.py` |

Key env vars (see `.env.example`): `DATABASE_URL`, `DIRECT_DATABASE_URL`, `EVAL_KEY_SECRET`, `OPS_ADMIN_TOKEN`, `CRON_SECRET`, `WEBHOOK_SECRET`, `ENABLE_EVAL_HOOKS=true`, `SEED_DEMO_DATA=true`, `TMS_BASE_URL`, `TMS_API_KEY`, `OPENAI_API_KEY`, `MAX_LLM_SPEND_USD=5.00`, `USD_TO_INR=92.59`, `ENABLE_ASTRA_ESCALATION=false`.

## Documentation map

- `docs/discovery.md`: M1 discovery brief (`790` words, `2/2` A4 pages, Client Decision Table, COD-at-risk breakdown).
- `docs/CODE_MAP.md`: One-page request-to-TMS execution map.
- `docs/SCHEMAS.md`: Verified TMS API contract, `/payment-mode` replay probe, and DB schema.
- `docs/DECISIONS.md`: Architectural decisions D01 through D30.
- `docs/DEPLOY.md`: Cloud Run / Vercel Hobby + Neon Postgres deployment guide.
- `docs/FREEZE.md`: Release freeze record and verification log.
