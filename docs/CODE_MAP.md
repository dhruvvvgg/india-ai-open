# Code Map: Request-to-TMS Execution Path

One-page walkthrough map for navigating the core runtime path cold.

## 1. Entrypoints

- `POST /api/eval/conversations` -> `backend/app/eval_routes.py:create_eval_conversation`
  - Calls `_require_eval_enabled()`, builds a `TMSClient` with `max_retry_budget_sec=20.0`, reads shipment + NDR from the sandbox, stores `tms_api_key` Fernet-encrypted via `encrypt_secret()`, and invokes `start_conversation()`.
- `POST /api/eval/conversations/{id}/messages` -> `backend/app/eval_routes.py:send_eval_message`
  - Decrypts the stored `tms_api_key`, instantiates `TMSClient`, and executes `handle_customer_message()` synchronously so all validations, retries, reconciliation, and timeline writes finish before returning `{"messages": [{"text"}]}`.
- Public rate limiting: `backend/app/rate_limit.py:enforce_public_ip_rate_limit` caps `/api/chat/*` and `/api/voice/*` at 30 req/min per IP while leaving `/api/eval/*` exempt for the grader's single IP.
- Webhook + polling convergence: `POST /api/webhooks/tms` (`backend/app/webhook_routes.py`) and `POST /api/jobs/poll-ndr` (`backend/app/job_routes.py:poll_ndr_catchup`) both upsert by `(tenant_key_hash, awb)` so dropped webhooks are recovered without duplicates.

## 2. Atomic Lock, Safety, and Routing (`backend/app/agent.py`)

1. `handle_customer_message()` opens with `lock_conversation(session, conversation_id)` (`backend/app/db.py`), which executes `SELECT ... FOR UPDATE` on PostgreSQL and guards state transitions via `Conversation.version`.
2. Permanent stops run first: if `taken_over` is true, save inbound text and return zero bot replies; if `opted_out` is true, return zero replies.
3. Dynamic language detection runs via `detect_language()` (`backend/app/lang.py`), preserving `current_language` across digits, pincodes, and short confirmations.
4. `PIIVault` (`backend/app/pii.py`) masks known customer name, ASCII/formatted/Devanagari phone numbers, emails, payment IDs, Bearer/API secrets, and flat/house numbers before any LLM call while keeping locality, landmark, city, and pincode intact. `PIIRedactingLogFilter` scrubs structured logs and exception tracebacks.
5. **Narrow Tier 0 vs LLM boundary:**
   - When `LLMAdapter.has_budget_headroom(session)` is true (API key present and DB spend cap below `MAX_LLM_SPEND_USD`), Tier 0 handles only: (a) explicit `STOP` opt-out (`is_opt_out and not is_abuse`), (b) exact yes/no confirmation or rejection against an active `pending_action` with matching `pending_action_version`, and (c) malformed 5-digit pincode rejection.
   - All other natural language turns go to `LLMAdapter.classify_ambiguous_turn()` (`backend/app/llm.py`) using `gpt-6.2-sol` with strict `json_schema`, `reasoning_effort="low"`, `max_completion_tokens=600`, and an untrusted-data prompt-injection guard inside `SYSTEM_PROMPT_PREFIX`.
   - When `OPENAI_API_KEY` is absent, fails, or hits the spend cap, execution falls back seamlessly to `_run_deterministic_turn()`.

## 3. Hard Deterministic Validators (Post-LLM Boundary)

- **Spend reservation (`backend/app/llm.py`):** `_reserve_budget()` acquires `pg_advisory_xact_lock` on PostgreSQL and inserts an `LLMSpendReservation` row sized for worst-case output tokens before calling OpenAI; `_settle_or_release_budget()` settles to actual API usage (never double-billing `reasoning_tokens` inside `completion_tokens`) or releases on error.
- **IST date and Sunday rules (`backend/app/agent.py:_propose_reattempt_with_ist_guard`, `backend/app/lang.py:parse_date_and_slot`):** Enforces `[today_ist, today_ist + 3 days]` in `Asia/Kolkata`, rejects Sunday, and saves suggested alternatives into `pending_action_json` via `_set_pending_action()`.
- **Pincode serviceability (`backend/app/agent.py:_handle_address_candidate`):** Checks 6-digit format locally, hits `pincode_cache` (24h TTL), and separates unserviceable codes from transient `5xx`/`429` lookup outages (`PINCODE_LOOKUP_OUTAGE`, never cached as unserviceable).
- **Output safety (`backend/app/pii.py:enforce_output_safety`):** Clause-aware check blocking promises of refunds, discounts, cashback, coupons, or free delivery across English, Hinglish, Hindi Devanagari, and Tamil script.
- **Brand policy (`backend/app/agent.py:_load_brand_policy`):** Enforces `allowed_actions`, `languages`, `max_reminders=1`, and `voice_min_cod_inr`.

## 4. Durable Action Journal and TMS Reconciliation (`backend/app/tms_client.py`)

1. `_claim_action_for_dispatch()` runs an atomic compare-and-swap `UPDATE` on `Conversation` requiring matching `version`, `taken_over=false`, and `opted_out=false`, incrementing `action_seq` once and writing `TMSAction(status="IN_FLIGHT")` before HTTP dispatch.
2. `compute_idempotency_key()` hashes `tenant_key_hash:awb:conversation_id:action_seq:action_type:canonical_json(payload)` so retries reuse the exact payload and key even after a process restart.
3. Rate limiting uses `TokenBucket` (<= 24 req/min per key hash) locally and `DBSlidingWindowRateLimiter` (`tms_rate_hits`) on PostgreSQL/serverless deployments.
4. `_request_with_retry()` honors `Retry-After` on 429, backs off with jitter on 5xx/timeouts within `MAX_SYNC_RETRY_BUDGET_SEC`, and never retries non-429 4xx errors.
5. On dropped response after dispatch, `_reconcile_shipment()` fetches `GET /v1/shipments/{awb}` and checks timeline freshness against `action_created_at`. If genuinely ambiguous or if `payment_link` is missing, it marks `NEEDS_RECONCILIATION` and raises `TMSReconciliationNeededError` rather than faking confirmation or fabricating a payment link.

## 5. Ops Takeover, Opt-Out, and Honest Metrics (`backend/app/ops_routes.py`)

- `POST /api/ops/conversations/{id}/takeover` locks the conversation, increments `version`, pauses AI immediately, and reports any `PENDING`/`IN_FLIGHT` `TMSAction` rows honestly as non-cancellable dispatched writes.
- `POST /api/ops/conversations/{id}/action` enforces `taken_over`, `opted_out`, brand `allowed_actions`, unmasked street input, and live pincode serviceability; local demo mode logs `DEMO_SIMULATED` rather than fake `CONFIRMED`.
- `GET /api/ops/metrics` isolates `is_eval=true` rows by default and excludes unverified/in-flight/reconciliation-pending writes, `PREPAID_PENDING`, and address-only edits from `rescued_count`.
