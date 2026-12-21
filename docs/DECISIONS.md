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
