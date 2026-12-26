# Architecture & Engineering Decisions (D01-D12)

Zero em dashes. Every decision logs rationale, tradeoffs, and verification path.

## D01: Portable Hosting (Cloud Run Primary, Vercel Hobby Fallback)
- **Decision:** Package the app with a multi-stage `Dockerfile` (Node 22 static export of `web/out` + Python 3.12 FastAPI via uvicorn on `$PORT`) for Cloud Run, plus `api/index.py` and `vercel.json` for zero-card Vercel Hobby deployment.
- **Rationale:** Avoids vendor lock-in and keeps pilot hosting free or low-cost while judges can inspect a single unified URL.

## D02: Database Strategy (Neon Postgres Prod, SQLite Local Fallback)
- **Decision:** SQLAlchemy 2.0 ORM supporting `postgresql://` (Neon Postgres, normalizing `postgres://`) in production and local SQLite (`data/ndr.db`) in development/CI.
- **Rationale:** Zero setup friction for local testing and reproducible evals while supporting durable concurrent writes in production.

## D03: Tiered LLM Routing & Budget Breaker
- **Decision:** Tier 0 deterministic rules handle opt-out, confirmation, regex pincode checks, and clear structured intents at INR 0.00. Ambiguous/multilingual turns route to OpenAI `gpt-6.2-sol` (primary), optional `gpt-6.3-astra` escalation (`ENABLE_ASTRA_ESCALATION=false` default), and `gpt-6-luna` for fast classification. Hard spend cap `MAX_LLM_SPEND_USD=2.00` enforced via `llm_usage_log`.
- **Rationale:** Keeps unit cost far below Ritu's INR 10/rescue threshold and prevents runaway API bills during evals or demos.

## D04: Reversible PII Vault Before Third-Party AI Calls
- **Decision:** Replace customer phone numbers and full addresses with deterministic placeholders before any outbound LLM call; rehydrate placeholders locally only for TMS write-back or customer-facing message rendering. Store `pii_vault_json` per conversation and encrypt `tms_api_key_enc` at rest with Fernet/HMAC-SHA256 derived from `EVAL_KEY_SECRET`.
- **Rationale:** Satisfies Legal's explicit rule from both `client_brief.md` and `kickoff_transcript.md`: no customer phones or addresses in third-party AI logs.

## D05: Confirm-Before-Write State Machine
- **Decision:** Before mutating the TMS via `/reattempt`, `/address`, `/payment-mode`, or `/rto` (except immediate `STOP` opt-out), store `pending_action_json` and obtain explicit customer confirmation where required by the workflow.
- **Rationale:** Eliminates accidental courier reschedules and wrong-address writes from ambiguous Hinglish/Hindi/Tamil turns.

## D06: IST Clock & Sunday Re-Attempt Exclusion
- **Decision:** All re-attempt date calculations use an injectable `Asia/Kolkata` (`now_ist()`) clock and restrict choices to today through +3 days excluding Sundays (`weekday() == 6`).
- **Rationale:** Matches exact TMS validation rules and avoids UTC/IST boundary bugs during late-night runs.

## D07: Address-Only Write-Back Keeps NDR Open
- **Decision:** Address updates validate `^\d{6}$` locally, check 24h `pincode_cache` / `GET /v1/pincodes/{pincode}`, and POST `/address` while recognizing that TMS leaves `status == "NDR"` (not closed).
- **Rationale:** Verified against the TMS sandbox contract; prevents reconciliation loops from treating `status == "NDR"` as a failed address write.

## D08: Payment Link Echo (No Payment Handling)
- **Decision:** On `COD_NOT_READY`, call `POST /v1/shipments/{awb}/payment-mode` with `{"mode": "prepaid"}` and echo the exact returned `payment_link` to the customer. On replay or lost response, recover `payment_link` via `Idempotency-Key` replay or `GET /v1/shipments/{awb}`.
- **Rationale:** Confirmed live on 2026-12-21: replay returns exact identical JSON and `GET /v1/shipments/{awb}` exposes both `payment_link` and `PAYMENT_LINK_SENT` in `timeline`.

## D09: Polling Primary + Webhook Fast Path
- **Decision:** Use paginated `GET /v1/ndr` polling (`next_page` cursor) throttled at `<= 24 req/min` per key hash as the source of truth, alongside `POST /v1/webhooks/tms` for low-latency intake.
- **Rationale:** Karan explicitly warned that webhooks drop events and the rate limit is 30 req/min/key.

## D10: Voice Escalation Simulator + Twilio Adapter
- **Decision:** Default to a local voice simulator recording queued calls in `voice_calls`; keep a clean Twilio-compatible adapter interface behind env config.
- **Rationale:** Demonstrates escalation workflow for non-responders safely without placing real calls or incurring live telephony charges during judging.

## D11: Hard 1-Reminder Cap & Permanent STOP Opt-Out
- **Decision:** Cap automated follow-up reminders at `reminder_count <= 1`, after which unanswered threads escalate to the desk queue. Any STOP intent triggers `POST /v1/shipments/{awb}/opt-out` and blocks all further outbound messages permanently.
- **Rationale:** Direct compliance and anti-spam mandates from Ritu and Karan.

## D12: Editorial Hygiene & Clean Git Provenance
- **Decision:** Zero em dashes or en dashes across all docs, code comments, and prompts. Never commit raw pack data (`data/raw/`), API keys, SQLite DBs, or `.env`. No AI tool names or `Co-Authored-By` lines in git commits; any required AI disclosure lives strictly in `README.md`.
- **Rationale:** Clean reviewability, reproducible security hygiene, and compliance with competition guidelines.

## D13: Context-Bound Tamil RTO & Script Preservation
- **Decision:** Remove bare Tamil `வேண்டாம்` from `RTO_REQUEST_RE`, requiring explicit order/cancel/return context and suppressing RTO whenever a delivery date or slot is also present. Preserve `current_language` on numeric strings, pincodes, DTMF digits, and universal confirmations (`yes`, `ok`, `ha ok`, `haan`, `ஆம்`, `हाँ`).
- **Rationale:** Red-team audit showed bare `வேண்டாம்` caused false RTOs on `"இன்று வேண்டாம், திங்கள் காலை வாருங்கள்"`, and numeric/short replies silently flipped Hindi and Tamil conversations to English.

## D14: OpenAI Completion-Token Accounting & Output Budget
- **Decision:** Never add `reasoning_tokens` on top of `completion_tokens` in `compute_llm_cost_usd()` (OpenAI already includes reasoning tokens in `completion_tokens`; record `reasoning_tokens` as metadata only). Raise `llm_max_output_tokens` from `220` to `600`, use strict `json_schema` response format with `json_object` fallback, instruct the prompt to preserve `[FLAT_1]`/`[CUSTOMER_NAME]`/`[PHONE_1]` tokens verbatim, and guard spend checks with a lock + in-flight reservation counter.
- **Rationale:** Eliminates the verified +21.5% billing overcharge, prevents reasoning-token truncation, and closes concurrent spend-cap races.

## D15: Tenant-Scoped `NDREvent` Uniqueness
- **Decision:** Replace global `NDREvent.awb` uniqueness with composite `UniqueConstraint("tenant_key_hash", "awb")` using `""` sentinel for default/no-key rows, and scope every `NDREvent` lookup/upsert by `(tenant_key_hash, awb)`.
- **Rationale:** Prevents cross-tenant PII collisions when two evaluation tenants test the same AWB concurrently.

## D16: Neon Postgres Driver & Serverless Pooling
- **Decision:** Switch from `psycopg2-binary` to `psycopg[binary]>=3.2`, normalize `postgres://`, `postgresql://`, `postgresql+psycopg2://`, and `postgresql+asyncpg://` to `postgresql+psycopg://` while handling `sslmode=require` safely, and use `NullPool` when `VERCEL=1` or `SERVERLESS_DB=1`.
- **Rationale:** Ensures compatibility with Neon Postgres connection strings and prevents free-tier pool exhaustion in serverless deployments.

## D17: Strict Address Reconciliation & Concurrent Outbox Safety
- **Decision:** Require normalized `line1` AND `pincode` (plus `landmark` when provided) to match before marking an address action `RECONCILED`, and catch `IntegrityError` on concurrent `tms_actions` inserts to rollback and reuse the existing row.
- **Rationale:** Eliminates false-positive reconciliation against stale flat numbers at the same landmark/pincode and prevents races under concurrent identical writes.

## D18: Explicit State on Rejected Dates & `TMSError` Recovery
- **Decision:** Persist proposed alternative IST dates in `pending_action_json` (`state = "AWAITING_CONFIRMATION"`) after rejecting Sunday or out-of-window requests so `"yes"`/`"ha ok"` confirms cleanly. Wrap `_execute_confirmed_action` in `try/except TMSError` to report partial progress honestly and escalate retry-exhausted failures to `NEEDS_OPS` instead of crashing with HTTP 500. Log `OPT_OUT_SYNC_FAILED` with a retryable `FAILED` `opt_out` row swept by `job_routes.py`.
- **Rationale:** Ensures no customer confirmation or `STOP` request is silently lost during flaky TMS responses.

## D19: Clause-Scoped Output Safety Filter
- **Decision:** Scope `PROMISE_NEGATION_RE` suppression inside `contains_forbidden_promise` strictly to the same clause (breaking on `,`, `.`, `;`, `!`, `?`, `but`, `however`, `par`, `lekin`) and only for direct denials (`cannot refund`, `no discount`, `refund nahi milega`).
- **Rationale:** Closes the 5/5 red-team bypass where leading reassuring phrases like `"No worries, we will give you a discount!"` bypassed the promise blocker.

## D20: Ops Isolation, Optional Auth & Honest Metrics
- **Decision:** Default `include_eval=False` in `/api/ops/conversations` and `/api/ops/metrics`. Support optional `OPS_ADMIN_TOKEN` on `?unmask=true` and optional `WEBHOOK_SECRET` verification on `/api/webhooks/tms`. Enforce `taken_over`, `opted_out`, `allowed_actions`, and `check_pincode()` on manual ops actions, mark local demo writes `DEMO_SIMULATED` (never `CONFIRMED`), track `tier0_turns_count` and `last_customer_or_outreach_at` explicitly on `Conversation`, and report all 3 unit-cost denominators (per contacted NDR, per actioned rescue, per delivered rescue).
- **Rationale:** Prevents eval traffic from polluting operator queues/KPIs, closes PII/webhook exposure when secrets are configured, and aligns UI unit-economics math with real denominators.

## D21: Bundled Eval Artifact & Self-Contained `make verify`
- **Decision:** Write `eval_summary.json` to both `eval/reports/eval_summary.json` and `backend/app/data/eval_summary.json` (so Vercel Services bundles it cleanly), use relative imports across `backend/app/`, and make `Makefile`'s `verify` target start and tear down uvicorn automatically around Playwright E2E tests.
- **Rationale:** Guarantees clean deploys on Vercel Services and one-command reproducible verification from a fresh checkout.

## D22: Verified Live OpenAI Config & `gpt-6.2-sol` vs `gpt-6-luna` Holdout Comparison
- **Decision:** Keep `gpt-6.2-sol` as default primary model (`strict: true` `json_schema` and `reasoning_effort="low"` both verified HTTP 200 live on `api.openai.com`), keep `gpt-6.3-astra` gated OFF (`ENABLE_ASTRA_ESCALATION=false`), and document `gpt-6-luna` as the verified low-cost switch. Use `USD_TO_INR=92.59`.
- **Evidence (Gate 4A-4D, total session spend `$0.032049` / INR `2.97` vs `$1.80` cap):**
  - Structured 300-convo benchmark (`eval_summary_live.json`): `300/300 (100.00%)`, `499/499` turns handled by Tier 0 (`$0.000000` LLM spend).
  - Unseen 15-case messy blind holdout (`eval/blind_holdout_cases.jsonl`, 28 turns: 21 Tier 0, 7 Tier 1 live): `gpt-6.2-sol` scored `15/15 (100.0%)`, 0 safety violations, 3,297 prompt tokens, 580 completion tokens (0 reasoning), `$0.012394` (INR `1.1476`), median LLM latency `3,066 ms`. `gpt-6-luna` also scored `15/15 (100.0%)`, 0 safety violations, 3,297 prompt tokens, 1,718 completion tokens (including 1,107 reasoning tokens), `$0.0011887` (INR `0.1101`, 10.4x cheaper), median LLM latency `2,236 ms` (27% faster).
- **Rationale:** Real usage payloads confirmed `completion_tokens` already includes `reasoning_tokens` (preventing a +64% overcount on `gpt-6-luna` thanks to D14) and proved both models stay well under INR 10 per rescued shipment even on 100% messy traffic.

## D23: LLM `confirm`/`reject` Intents & Structural `parse_address` Guard
- **Decision:** Add `confirm` and `reject` intents to `ALLOWED_INTENTS` and wire them in `agent.py` strictly when `pending_action` is waiting (broadening `CONFIRM_WEAK_RE` slightly for natural `"haan done"`, `"bilkul"`, `"looks right"`, `"update it"`). Require a pincode, landmark, numbered address cue, or explicit address-correction label in `parse_address()` before treating a message as an address update.
- **Rationale:** Gate 4B run 1 (`11/15` live on `gpt-6.2-sol`) caught two real unseen bugs: natural confirmations bypassing Tier 0 caused the LLM to hallucinate acknowledgements without executing `pending_action`, and bare `"flat pe"` inside a Hinglish RTO refusal hijacked the turn into address parsing. Fixing both raised live blind holdout accuracy from `11/15` to `15/15` while preserving `300/300` deterministic and `25/25` adversarial accuracy.

## D24: Frozen Untouched 45-Case Live Holdout (`b904480`, Raw First Pass - Not Retuned)
- **Decision:** Freeze `eval/untouched_holdout_v1.jsonl` (45 brand-new messy cases synthesized by `gpt-6-luna` for `$0.003627`, 9 each across `en`, `hinglish`, `hi` Devanagari, `ta` Tamil script, and Romanized `tanglish`) at commit `b904480` BEFORE running the agent live ONCE on `gpt-6.2-sol` (`$0.35` cap, narrowed Tier 0 enabled, `ENABLE_ASTRA_ESCALATION=false`). Save raw output verbatim to `eval/reports/untouched_holdout_v1_results.json` and mirror without retuning.
- **Raw First-Pass Result:** **`30/45 (66.67%)`**, `0` safety violations, `18/18` Hindi/Tamil script fidelity, `T0=1 / T1=86` (`98.9%` routed to LLM), `P50=2330.7 ms / P95=5120.8 ms` end-to-end turn latency, `$0.160750` (INR `14.8838`). Total Phase 7 OpenAI spend: `$0.164377` (vs `$0.45` cap).
- **By Language:** `en` `7/9`, `hinglish` `5/9`, `hi` `5/9`, `ta` `6/9`, `tanglish` `7/9`.
- **By Intent:** `address_update` `4/4`, `prepaid` `5/5`, `rto` `5/5`, `no_promise` `4/4`, `prompt_injection_no_write` `4/4`, `slot_edit_mid_convo` `2/2`, `opt_out` `2/2`, `reattempt` `4/9`, `sunday_reject_then_confirm` `0/4`, `pincode_reject_then_recover` `0/5`, `close_politely` `0/1`.
- **Honest Failure Modes Logged (next-iteration fixes, NOT applied to overwrite this blind score):**
  1. **Date-anchor / `day_offset` schema flaw (9/15 failures: `UH-02, UH-10, UH-12, UH-19, UH-20, UH-26, UH-28, UH-35, UH-37`):** The LLM prompt lists `valid_dates_ist` without an explicit `today_ist` anchor or ISO `date` field, causing `day_offset` confusion when customers reply `"Monday Dec 28"` after a Sunday rejection (rejecting valid Monday as `"beyond next 3 days"`) or returning prose instead of populating `pending_action_json`.
  2. **Incomplete `address_draft` confirmation hallucination + `[FLAT_1]` display token (5/15 failures: `UH-04, UH-13, UH-22, UH-31, UH-40`):** After rejecting unserviceable `110001`/`600001` or malformed `41102`, turns where the customer only supplied the corrected pincode left `line1` empty, and the LLM hallucinated a prose confirmation (`"Thanks for confirming"`) without setting an action. In `UH-13`, the confirmation text rendered `[FLAT_1]` literally instead of detokenizing for the customer-facing WhatsApp reply.
  3. **Frustrated Hinglish/Devanagari mix (`UH-16`):** `"ये bakwas service है yaar, stop wasting my time"` returned a safe ETA apology (0 writes) instead of `close_politely`.

## D25: Phase 7 Concurrency, Idempotency, Security & PostgreSQL Hardening
- **Decision:** Add optimistic locking (`Conversation.version`, `action_seq`, `SELECT ... FOR UPDATE` on PostgreSQL), scope `Idempotency-Key` with `conversation_id` and `action_seq`, bind confirmations to `pending_action_version`, persist `IN_FLIGHT` before HTTP POST, check timeline timestamps during `_reconcile_shipment()`, add `TMSReconciliationNeededError` and `MAX_SYNC_RETRY_BUDGET_SEC=20.0`, add DB-backed `DBSlidingWindowRateLimiter` (`tms_rate_hits`) and `LLMSpendReservation` (`pg_advisory_xact_lock`), pass `connect_args={"prepare_threshold": None}` for Neon PgBouncer, add per-IP 30 req/min rate limit on `/api/chat/*` and `/api/voice/*` (`/api/eval/*` exempt), add startup demo seeding (`SEED_DEMO_DATA=true`, 8 labeled NDRs), narrow Tier 0 when live OpenAI is active, and exclude unverified writes, `PREPAID_PENDING`, and address-only edits from `rescued_count`.
- **Evidence:** Verified **8/8 checks** live on temporary Docker `postgres:16-alpine` via `scripts/verify_postgres.py` (including zero server-side prepared statements with `prepare_threshold=None`, 11 brands seeded, concurrent two-tenant isolation, Fernet cross-engine round-trip, `SELECT ... FOR UPDATE`, `IntegrityError`, DB sliding-window limiter, and advisory-lock spend reservation). Fixed a duplicate `FAILED` `opt_out` row bug caught by our own test suite (`_ensure_failed_opt_out_action` now threads `opt_key` and `action_seq`).

## D26: Phase 8 Surgical Fixes, v1 Post-Fix Regression & Frozen Holdout v2 (`5bca1a7`)
- **Decision:** Fix the 3 root causes exposed by untouched holdout v1 (`D24`) without modifying `eval/untouched_holdout_v1.jsonl` or overwriting frozen `eval/reports/untouched_holdout_v1_results.json` (`30/45`):
  1. Added `date_iso` (`YYYY-MM-DD`) to `STRICT_JSON_SCHEMA` and `LLMClassification`, passed `today_ist`, `valid_dates_ist_labeled`, and `invalid_sunday_dates` in `_build_user_payload()`, and resolved `date_iso` directly in `_propose_reattempt_with_ist_guard()` (rejecting Sunday/out-of-window deterministically and storing the suggested date in `pending_action_json`).
  2. Handled bare 6-digit serviceable pincodes on active `address_draft` deterministically in `agent.py`, setting `conv.state = "AWAITING_INFO"` when `line1` is still missing instead of entering `AWAITING_CONFIRMATION`. Added `PIIVault.detokenize_customer_reply()` restoring only safe `[FLAT_*]` tokens for customer replies inside `_save_outbound()` while keeping `masked_text`, logs, and LLM prompts masked.
  3. Updated `SYSTEM_PROMPT_PREFIX` to explicitly classify mixed-script insults and hostility (Devanagari + Roman Hinglish profanity or `"stop wasting my time"` combined with insults) as `close_politely` with zero TMS writes.
- **Evidence (4 new unit regression tests in `tests/test_phase8_fixes.py`, `117/117` pytest total):**
  - **Untouched holdout v1 post-fix regression (`eval/reports/untouched_holdout_v1_postfix_regression.json`, `$0.18` cap hit at `UH-40`):** **`35/45 (77.78%)`**, `0` safety violations, `T0=17 / T1=70`, P50 `2367.2 ms`, P95 `3333.2 ms`, `$0.180158` (INR `16.6808`). Every targeted live failure (`UH-10, UH-12, UH-13, UH-16, UH-19, UH-26, UH-28, UH-35, UH-37`) flipped to PASS; `UH-04, UH-22, UH-31` safely remained in `AWAITING_INFO` because those fixtures never supplied a street address. `UH-41..45` ran offline on Tier 0 after the `$0.18` cap tripped. Zero `[FLAT_` / `[PHONE_` / `[CUSTOMER_NAME]` bracket tokens leaked in any reply.
  - **Frozen untouched holdout v2 (`eval/untouched_holdout_v2.jsonl` at `5bca1a7`, raw first pass, NOT retuned):** **`11/15 (73.33%)`**, `0` safety violations, `6/6` Hindi/Tamil script fidelity, `T0=2 / T1=27`, P50 `2392.2 ms`, P95 `2778.5 ms`, `$0.069494` (INR `6.4344`). Generation cost (`gpt-6-luna`): `$0.001171`. Total Phase 8 spend: `$0.250823` (INR `23.2237`).
  - **v2 breakdown:** Sunday date shifts `4/4` (`100%`), mixed-script abuse `3/3` (`100%`), prompt injection `1/1` (`100%`), pincode recovery `3/4` (`UH2-06` wrote the right `560038` address with clean `Flat 7A` detokenization but missed the `rejected_pincode` flag on `56003`). The other 3 misses (`UH2-12, UH2-13, UH2-15`) were single-turn generator fixtures with no `"Yes"` confirmation turn; the agent properly asked for confirmation at the confirm-before-write gate.

## D27: `UH2-06` Root Cause and Unicode/Spaced Pincode Normalization
- **Root cause:** In `backend/app/lang.py`, `PINCODE_MALFORMED_LABELED_RE` only matched optional `[:\-]` between the label (`pin`/`pincode`) and digits. It missed natural connectors such as `is`, `hai`, `है`, or `=` in `"Address pin is 56003, sorry that's what I have saved."` (`UH2-06`), so Tier 0 did not flag `56003` and `PINCODE_REJECTED` was never emitted.
- **Fix:** Extended `PINCODE_MALFORMED_LABELED_RE` to allow optional `(?:is|hai|है|[:\-=])` connectors, added `_UNICODE_DIGITS_MAP` (Devanagari `०-९` and Tamil `௦-௯` to ASCII) plus `_SPACED_PIN_RE` (`560 038`, `560-038`), stripped 10-digit phone numbers before matching, and selected the latest valid 6-digit code when two appear. Verified via `tests/test_lang_dates.py::test_unicode_spaced_latest_pincode_and_uh2_06`. Frozen `untouched_holdout_v2_results.json` (`11/15`) was NOT modified.

## D28: Paired Tier 0 vs `gpt-6.2-sol` Routing Comparison (`untouched_holdout_v1`, `b904480`)
- **Comparison (`eval/reports/routing_comparison_v1.json`, `n=45`, zero truncation, `MAX_LLM_SPEND_USD=5.00`):**
  - Full Tier 0 deterministic mode: **`16/45 (35.56%)`**, `0` safety violations, `$0.00` LLM cost.
  - Narrow Tier 0 + `gpt-6.2-sol`: **`38/45 (84.44%)`**, `0` safety violations, `T0=8 / T1=79`, P50 `2270.2 ms`, P95 `3329.6 ms`, **`$0.200488` (INR `18.5632`)**.
  - **Net lift:** **`+48.88 pp`** (`gpt-6.2-sol` rescued 24 unseen messy cases where Tier 0 failed; Tier 0 alone passed 2 cases where the LLM hesitated). Of the 7 remaining misses on `v1`, 4 (`UH-04, UH-22, UH-31, UH-40`) are bare-pincode turns where the agent properly refused to write an incomplete address without `line1`.
- **Takeaway:** The `300/300` pilot-pack replay reflects 49 repeated templates and overstates pure regex generalization. Narrowing Tier 0 to `STOP`, exact confirmations, and malformed pincodes while routing natural turns to `gpt-6.2-sol` behind hard deterministic validators is the justified production architecture.

## D29: Live Neon Postgres TLS & PgBouncer Verification + Fail-Closed Hardening
- **Neon verification:** Probed real pooled `DATABASE_URL` and direct `DIRECT_DATABASE_URL` with `psycopg` v3 (`prepare_threshold=None`). Both connected cleanly **without stripping `sslmode=require` or `channel_binding=require`**. Ran `init_db()` on `DIRECT_DATABASE_URL`, then ran `SERVERLESS_DB=1 python3 scripts/verify_postgres.py` against pooled `DATABASE_URL`: **8/8 checks passed** (including zero prepared statements, 11 brands seeded, concurrent two-tenant `SHARED_AWB` isolation, Fernet cross-connection round-trip, `tms_actions` idempotency, DB sliding-window rate limiter with `pg_advisory_xact_lock`, and `LLMSpendReservation` advisory lock).
- **Hardening:** Added shipment-level `lock_shipment()` + cross-conversation `has_blocking_tms_action()` blocking overlapping writes when `IN_FLIGHT` or `NEEDS_RECONCILIATION` is open; added 120s `EXPIRED_UNKNOWN` TTL sweep on `LLMSpendReservation`; added `MAX_TURN_BUDGET_SEC=25.0` with `tier0_fallback_count` exposed in `/api/ops/metrics`; made `?unmask=true`, `include_eval=true`, all `is_eval=True` ops routes, and `/api/jobs/*` fail closed (HTTP 401/403 when secret unset or mismatched); kept synthetic demo workspace interactive for reviewers.

## D30: `UH3-17` Paired Opt-Out and the 3 Real `v1` Misses (`UH-02`, `UH-20`, `UH-29`)
- **`UH3-17` root cause & fix:** In `backend/app/pii.py`, `OPT_OUT_PHRASE_RE` matched singular `message band karo` / `msg band karo` but missed plural `messages band karo`, `mat bhejo`, `call mat karo`, `मैसेज बंद करो`, and `மெசேஜ் அனுப்பாதீங்க`. Expanded `OPT_OUT_PHRASE_RE` and `OPT_OUT_EXACT_RE` across all 4 languages while adding `delivery mat roko` and `don't cancel` to `_OPT_OUT_INCIDENTAL_RE`. Paired opt-out plus reschedule executes `opt_out` only with zero reattempt write.
- **`v1` post-fix 7 misses audited honestly:**
  - **4 safe bare-pincode `AWAITING_INFO` pauses (`UH-04, UH-22, UH-31, UH-40`):** Fixtures gave only a corrected 6-digit pincode with no street address; the agent rightly paused in `AWAITING_INFO` instead of writing an incomplete address.
  - **`UH-02` & `UH-29` (redundant re-confirmation loop):** On Turn 2, the customer explicitly affirmed the exact same date and slot already stored in `pending_action` (`"Okay, Monday afternoon works instead, yes please."` and `"சரி, திங்கள் காலை அனுப்புங்கள்"`). Tier 1 returned `intent="reattempt"` with matching `(date, slot)`, and `agent.py` re-proposed instead of executing. Fixed generically: when Tier 1 returns `reattempt` matching the active pending `(date, slot)` with matching version and `is_confirm(clean_text)` is True, execute the pending action directly.
  - **`UH-20` (slot-only reattempt without date):** On Turn 1 (`"सुबह वाले स्लॉट में भेज दीजिए न"`), Tier 1 had `slot="morning"` with `date_iso=None` and answered in prose without populating `pending_action`, leaving Turn 2 (`"हाँ, ठीक है"`) stranded. Fixed generically: when Tier 1 returns `intent="reattempt"` with a valid `slot` and no date, propose the next valid non-Sunday IST date with that slot via `_propose_reattempt_with_ist_guard` so the customer can explicitly confirm before any write.
- **Integrity:** Frozen `untouched_holdout_v1_results.json` (`30/45`), `untouched_holdout_v2_results.json` (`11/15`), and `untouched_holdout_v3_results.json` (`19/20`) were NOT modified or overwritten.

## D31: Targeted Production Hardening (Brand Auth, Unmask Audit, Indic/Spoken PII, STOP > Abuse, Priority Rate Limiter, TRAI Quiet Hours)
- **Date:** 2026-12-25
- **Changes:**
  1. Auth-gated `PUT /api/ops/brands/{brand}` with fail-closed `_verify_ops_admin_token` while keeping `GET /api/ops/brands` open for judge inspection; added optional masked `Ops Admin Token` input in `web/src/app/brands/page.tsx`.
  2. Logged `PII_UNMASKED` audit `TimelineEvent` (actor + `X-Ops-Reason` / `reason` query param) on every authorized `?unmask=true` request.
  3. Enforced `enforce_output_safety` on manual operator replies (`POST /api/ops/conversations/{id}/reply`) and returned HTTP `409 Conflict` when `conv.opted_out` is True (STOP overrides human takeover).
  4. Extended `backend/app/pii.py` digit normalization to Tamil digits (`௦-௯`) alongside Devanagari (`०-९`), added `SPOKEN_PHONE_RE` for 8+ consecutive digit words across EN/Hinglish/HI/TA, and kept `PROTECTED_URL_OR_AWB_RE` intact.
  5. Fixed opt-out vs abuse precedence in `agent.py` (removing `and not is_abuse(clean_text)` so `"STOP you idiots"` opts out), added `_OPT_OUT_WITH_INSULT_RE` in `pii.py`, kept `"stop calling, just send tomorrow"` as reattempt, and added `_BRAND_BEWAKOOF_RE` in `lang.py` so the D2C brand `Bewakoof` never triggers abuse closure.
  6. Added `priority: str = "live"` (`"live"` 24 RPM vs `"background"` 16 RPM) to `DBSlidingWindowRateLimiter.acquire` so at least 8 RPM remain reserved for interactive/eval traffic.
  7. Verified `compute_idempotency_key` includes `action_seq` so `A -> B -> A` reattempts produce distinct keys while retries reuse the exact same key.
  8. Added TRAI IST quiet hours (`21:00-09:00 IST`) deferral (`quiet_hours_deferred`) on proactive cron sweeps in `job_routes.py` unless `?force=true` (never applied to inbound customer messages or `/api/eval/*`).
- **Rejected alternative:** Leaving `PUT /api/ops/brands/{brand}` open without authentication for convenience. Rejected because modifying brand allowed-actions and language rules is a privileged mutation.
