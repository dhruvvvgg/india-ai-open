# Dellivery NDR Rescue Pilot

Automated, multilingual COD Non-Delivery Report (NDR) rescue platform with a durable TMS write-back journal, optimistic locking, tenant-scoped storage, reversible `PIIVault`, human-in-the-loop Ops Control Tower, WhatsApp-style web chat simulator, and interactive browser voice simulator plus unit-tested TwiML adapter.

## Architecture Overview
- **Backend (`backend/app/`):** FastAPI + SQLAlchemy 2.0 (local SQLite fallback; Neon Postgres via `psycopg[binary]>=3.2`, `prepare_threshold=None`, and `NullPool` in serverless). Handles paginated TMS polling (`<= 24 req/min` per key via `TokenBucket` locally or `DBSlidingWindowRateLimiter` on Postgres/serverless), webhook plus polling convergence (`POST /api/webhooks/tms` and `POST /api/jobs/poll-ndr`), atomic `Conversation.version`/`action_seq` claim before dispatch, `tms_actions` outbox (`IN_FLIGHT` -> `CONFIRMED`/`RECONCILED`/`NEEDS_RECONCILIATION`) with timestamp-checked reconciliation, tenant-scoped `(tenant_key_hash, awb)` `NDREvent` rows, reversible `PIIVault` plus log/traceback redaction, clause-scoped promise blocker, Fernet-encrypted tenant API keys, per-IP 30 req/min rate limit on `/api/chat/*` and `/api/voice/*` (`/api/eval/*` exempt), startup demo seeding (8 labeled NDRs), narrowed Tier 0 routing when live OpenAI is active, `LLMSpendReservation` (`pg_advisory_xact_lock`) under `MAX_LLM_SPEND_USD=2.00`, and unit-tested TwiML `<Gather>` voice webhook.
- **Frontend (`web/`):** Next.js 15 static export (`web/out/`) served directly by FastAPI on a single origin with 4 views: Ops Control Tower (`/`), WhatsApp-Style Chat & Voice Simulator (`/chat`), Brand Policy Configurator (`/brands`), and Eval Scorecard & Unit Economics (`/analytics`). Voice runs as an interactive browser simulator plus unit-tested TwiML adapter (no live outbound telephony call executed).
- **Evaluation (`eval/`):** 300-conversation deterministic fixture replay (`eval/run_eval.py`, 49 repeated templates), permanent 25-case red-team suite (`eval/adversarial_cases.jsonl`), 15-case messy holdout (`eval/blind_holdout_cases.jsonl`), and frozen untouched 45-case live holdout (`eval/untouched_holdout_v1.jsonl`, committed at `b904480` before first live run).

## Verified Metrics & Honest Generalization Progression
| Metric | Value | Notes / Source |
| --- | --- | --- |
| Baseline COD at risk (`n=2,000`) | INR 1,852,500 (`50.75%` at `attempt_no=2`, `30.65%` null language) | `docs/SCHEMAS.md` |
| Backend, safety, concurrency & chaos tests (`pytest`) | 117/117 passed (0 skipped) | `tests/` (incl. `test_phase8_fixes.py`) |
| Live PostgreSQL 16 compatibility (`psycopg` v3) | 8/8 checks passed (Docker temp container) | `scripts/verify_postgres.py` (`prepare_threshold=None`) |
| Deterministic fixture replay (`n=300`, 49 templates) | 300/300 (100.00%), 11/11 pincodes, 118/118 script | `docs/generated/SCORECARD.md` (fixture replay, not unseen!) |
| Red-team audit v1 (`n=25`) | **6/25 raw -> 25/25 regression** (100.0%) | `tests/test_adversarial_eval.py` |
| Blind holdout v1 (`n=15`, messy) | **11/15 raw -> 15/15 regression** (`gpt-6.2-sol`: `$0.0124`; `gpt-6-luna`: `$0.0012`) | `eval/reports/blind_holdout_live.json` |
| **Untouched holdout v1 (`n=45`, `b904480`)** | **30/45 raw -> 35/45 regression** (`$0.18` cap hit at `UH-40`; 0 safety violations) | `untouched_holdout_v1_results.json` / `..._postfix_regression.json` |
| **Untouched holdout v2 (`n=15`, `5bca1a7`, frozen)** | **11/15 (73.33%) raw first-pass**, 0 safety violations, 6/6 script | `eval/reports/untouched_holdout_v2_results.json` (not retuned) |
| Live TMS sandbox scenarios | 9/9 passed | `tests/test_live_sandbox.py` |
| Playwright E2E (desktop + mobile) | 12/12 passed | `web/tests/e2e.spec.ts` |

See `docs/DECISIONS.md` (`D24`, `D26`) for exact failure details:
- On **v1 post-fix regression** (`35/45`, capped at `$0.18` at `UH-40`), all 9 targeted live failures (`UH-10, 12, 13, 16, 19, 26, 28, 35, 37`) flipped to PASS, zero `[FLAT_1]` bracket tokens leaked, and `UH-04/22/31` safely stayed in `AWAITING_INFO` without a street address.
- On **frozen v2** (`11/15` raw first-pass, not retuned), Sunday shifts scored `4/4`, mixed-script abuse `3/3`, prompt injection `1/1`, and pincode recovery `3/4` (`UH2-06` updated `560038` cleanly but missed `rejected_pincode` flag). `UH2-12, 13, 15` were single-turn generator fixtures where the agent rightly waited at the confirm-before-write gate.

## Scenario Unit Economics (USD/INR = 92.59)
Assumptions: 61.0% fixture action rate (`183/300`), 70% target delivery success rate, dated Dec 2026 external rate cards (Meta WhatsApp India utility INR `0.115`/msg before 18% GST / INR `0.1357` incl. GST, inbound INR `0.00`; Exotel local outbound voice ~INR `0.80`/min).
- Per contacted NDR (`n=300`, deterministic Tier 0): **INR 0.4549**
- Per actioned rescue (`183/300 = 61.0%`): **INR 0.7457**
- Per delivered rescue (`42.7%` at 70% delivery): **INR 1.0653**
- Phase 6 live session spend (`gpt-6.2-sol` + `gpt-6-luna`): `$0.032049` (INR `2.97`). Phase 7 frozen holdout spend (`gpt-6-luna` gen `$0.003627` + `gpt-6.2-sol` run `$0.160750`): `$0.164377` (INR `15.22`, well under `$0.45` cap).

## Quickstart & Verification
```bash
make setup
make build-web
make verify
```
`make verify` runs `pytest -v`, `eval/run_eval.py --mode deterministic`, auto-starts uvicorn on `127.0.0.1:8765` for Playwright E2E (and tears it down via `trap`), and runs `scripts/audit_numbers.py`.

## Key Environment Variables
Copy `.env.example` to `.env`:
- `DATABASE_URL`: Optional Neon Postgres URL (`postgres://`, `postgresql://`, `postgresql+asyncpg://` normalized to `postgresql+psycopg://` with `prepare_threshold=None`). Defaults to local SQLite (`data/ndr.db`).
- `EVAL_KEY_SECRET`: Secret used to derive Fernet encryption keys for stored `tms_api_key_enc`.
- `ENABLE_EVAL_HOOKS`: `true` enables `/api/eval/conversations` and `/api/eval/conversations/{id}/messages` (`false` returns HTTP 404).
- `SEED_DEMO_DATA`: Default `true` seeds 8 labeled demo NDRs when non-eval conversation count is 0.
- `OPS_ADMIN_TOKEN`: Optional admin token required on `GET /api/ops/conversations/{id}?unmask=true`.
- `WEBHOOK_SECRET`: Optional HMAC/secret checked on `POST /api/webhooks/tms`.
- `TMS_BASE_URL` / `TMS_API_KEY`: Target TMS sandbox URL and optional default key for ops sync / `POST /api/jobs/poll-ndr`.
- `OPENAI_API_KEY`: Optional. When set with headroom, Tier 0 narrows strictly to `STOP`, exact confirm/reject, and 5-digit malformed pincodes. When unset or capped, runs seamlessly in deterministic mode (INR `0.00` LLM cost).
- `MAX_LLM_SPEND_USD`: Hard circuit breaker cap (default `2.00`), enforced atomically via `llm_spend_reservations`.
- `USD_TO_INR`: Exchange rate for INR reporting (default `92.59`).
- `ENABLE_ASTRA_ESCALATION`: Default `false` (keeps `gpt-6.3-astra` gated off).

## Documentation Map
- `docs/CODE_MAP.md`: One-page walkthrough map of the exact request-to-TMS execution path.
- `docs/discovery.md`: M1 discovery brief (users, constraints, NDR-to-RTO denominator note, `PIIVault` scope, scenario economics).
- `docs/SCHEMAS.md`: Verified TMS API contract, live `/payment-mode` replay probe, DB schema, dataset stats.
- `docs/DECISIONS.md`: Architectural decisions D01 through D25 (including raw `30/45` untouched holdout analysis).
- `docs/CRITIQUE_RESPONSE.md`: Red-team audit findings and remediation ledger.
- `docs/CASE_STUDY.md`: End-to-end case study and generalization progression.
- `docs/WALKTHROUGH.md`: Step-by-step reviewer demo walkthrough.
- `docs/DEPLOY.md`: Hosting and smoke-test instructions (Cloud Run or Vercel Hobby + Neon Postgres).
- `docs/FREEZE.md`: Release freeze record and commit map.

## AI Tool Disclosure
AI coding agents assisted with scaffolding, refactoring, test generation, and documentation drafting. Every metric, API contract, Postgres check, live TMS write-back, and test suite in this repository was executed and verified by runnable code, independent tests, and `scripts/audit_numbers.py`. Automated review and testing caught several concrete agent-introduced bugs that were fixed directly:
- Reasoning-token double-billing in `compute_llm_cost_usd` that was initially hidden by a circular unit test (would have overcounted `gpt-6-luna` cost by +64%).
- Bare Tamil negation word (`வேண்டாம்`) triggering false RTO confirmations on valid reschedule requests.
- Bare `"flat pe"` phrase hijacking Hinglish RTO refusals into address parsing, and missing `confirm`/`reject` intents in the initial LLM schema (`11/15 -> 15/15`).
- Duplicate `FAILED` `opt_out` journal row created when `_ensure_failed_opt_out_action` recomputed an idempotency key without `action_seq`.
- Date-anchor / `day_offset` confusion and `[FLAT_1]` display token surfaced by the frozen `30/45` untouched holdout (documented honestly in `D24`, not hidden or retuned).
