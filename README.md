# Dellivery NDR Rescue Pilot

Automated, multilingual COD Non-Delivery Report (NDR) rescue platform with a resilient TMS write-back outbox, tenant-scoped storage, reversible `PIIVault`, human-in-the-loop Ops Control Tower, and interactive voice fallback simulator.

## Architecture Overview
- **Backend (`backend/app/`):** FastAPI + SQLAlchemy 2.0 (local SQLite fallback, Neon Postgres via `psycopg[binary]>=3.2` + `NullPool` in serverless). Handles paginated TMS polling (`<= 24 req/min` per key), durable idempotency outbox (`tms_actions`) with strict reconciliation and `IntegrityError` race handling, tenant-scoped `(tenant_key_hash, awb)` `NDREvent` rows, reversible `PIIVault` + redacting log filter, clause-scoped promise blocker, Fernet-encrypted tenant API keys at rest, 4-language (`en`, `hinglish`, `hi` Devanagari, `ta` Tamil) orchestrator, tiered OpenAI router (`gpt-6.2-sol`, gated `gpt-6.3-astra`, `gpt-6-luna`) with locked `$2.00` spend circuit breaker, voice simulator/TwiML `<Gather>` adapter, HMAC-capable webhook intake, and cron sweep retrying failed opt-outs.
- **Frontend (`web/`):** Next.js 15 static export (`web/out/`) served directly by FastAPI on a single origin with 4 views: Ops Control Tower (`/`), WhatsApp Chat & Voice Simulator (`/chat`), Brand Policy Configurator (`/brands`), and Eval Scorecard & Unit Economics (`/analytics`).
- **Evaluation (`eval/`):** Reproducible 300-conversation benchmark (`eval/run_eval.py`) mirrored to both `eval/reports/eval_summary.json` and `backend/app/data/eval_summary.json` (for Vercel Services bundling), plus a permanent 25-case unseen adversarial suite (`eval/adversarial_cases.jsonl`).

## Verified Metrics (Post-Audit Remediation)
| Metric | Value | Source |
| --- | --- | --- |
| Baseline COD at risk (`n=2,000`) | INR 1,852,500 (`50.75%` at `attempt_no=2`, `30.65%` null language) | `docs/SCHEMAS.md` |
| Backend, adversarial & chaos tests (`pytest -v`) | 97/97 passed (0 skipped) | `tests/` |
| Unseen adversarial suite (`n=25`) | 25/25 (100.0%) | `tests/test_adversarial_eval.py` |
| Deterministic & live eval (`n=300`) | 300/300 (100.00%) | `docs/generated/SCORECARD.md` |
| Live OpenAI blind holdout (`n=15`, messy) | 15/15 (`gpt-6.2-sol`: `$0.0124`; `gpt-6-luna`: `$0.0012`) | `eval/reports/blind_holdout_live.json` |
| Malformed pincode rejections | 11/11 | `eval/reports/eval_summary.json` |
| Script fidelity (`hi` Devanagari, `ta` Tamil) | 118/118 (100.00%) | `eval/reports/eval_summary.json` |
| Safety violations | 0 | `eval/reports/eval_summary.json` |
| Live TMS sandbox scenarios | 9/9 passed | `tests/test_live_sandbox.py` |
| Playwright E2E (desktop + mobile) | 12/12 passed | `web/tests/e2e.spec.ts` |
| External WhatsApp India utility rate | INR 0.115/msg before GST (INR 0.1357 incl. 18% GST) | Dec 2026 rate card |
| Cost per contacted NDR (`n=300`, deterministic) | INR 0.4549 | `docs/generated/COST_ANALYSIS.md` |
| Cost per actioned rescue (`183/300 = 61.0%`) | INR 0.7457 | `docs/generated/COST_ANALYSIS.md` |
| Cost per delivered rescue (`42.7%` at 70% delivery) | INR 1.0653 | `docs/generated/COST_ANALYSIS.md` |

Verified live OpenAI session spend (Gates 4A-4D, `USD_TO_INR=92.59`, `$1.80` cap): `$0.032049` (INR `2.97`).

## Quickstart & Verification
```bash
make setup
make build-web
make verify
```
`make verify` runs `pytest -v`, `eval/run_eval.py --mode deterministic`, auto-starts uvicorn on `127.0.0.1:8765` for Playwright E2E (and tears it down via `trap`), and runs `scripts/audit_numbers.py`.

Run the server interactively:
```bash
make run
```
Open `http://localhost:8000` (see `docs/WALKTHROUGH.md`).

Run optional live TMS sandbox suite (creates an ephemeral tenant; never commits API keys):
```bash
RUN_LIVE_TMS=1 python3 tests/test_live_sandbox.py
```

## Key Environment Variables
Copy `.env.example` to `.env`:
- `DATABASE_URL`: Optional Neon Postgres URL (`postgres://`, `postgresql://`, `postgresql+asyncpg://` normalized to `postgresql+psycopg://`). Defaults to local SQLite (`data/ndr.db`).
- `EVAL_KEY_SECRET`: Secret used to derive Fernet encryption keys for stored `tms_api_key_enc`.
- `ENABLE_EVAL_HOOKS`: `true` enables `/api/eval/conversations` and `/api/eval/conversations/{id}/messages` (`false` returns HTTP 404).
- `OPS_ADMIN_TOKEN`: Optional admin token required on `GET /api/ops/conversations/{id}?unmask=true` when configured.
- `WEBHOOK_SECRET`: Optional HMAC/secret checked on `POST /api/webhooks/tms` when configured.
- `TMS_BASE_URL` / `TMS_API_KEY`: Target TMS sandbox URL and optional default key for ops sync.
- `OPENAI_API_KEY`: Optional. When unset, runs seamlessly in deterministic Tier 0 mode (INR 0.00 LLM cost).
- `MAX_LLM_SPEND_USD`: Hard circuit breaker cap (default `2.00`).
- `USD_TO_INR`: Exchange rate for INR reporting (default `92.59`).
- `ENABLE_ASTRA_ESCALATION`: Default `false` (keeps `gpt-6.3-astra` gated off).

## Deployment
See `docs/DEPLOY.md` for both:
- **Primary:** Cloud Run (multi-stage `Dockerfile`, Node 22 + Python 3.12) + Neon Postgres.
- **Zero-card fallback:** Vercel Hobby (`api/index.py` + `vercel.json`) + Neon Postgres.

## Documentation Map
- `docs/discovery.md`: M1 discovery brief (users, constraints, NDR-to-RTO denominator note, `PIIVault` scope, unit economics).
- `docs/SCHEMAS.md`: Verified TMS API contract, live `/payment-mode` replay probe, DB schema, dataset stats.
- `docs/DECISIONS.md`: Architectural decisions D01 through D23.
- `docs/CRITIQUE_RESPONSE.md`: Red-team audit findings and remediation ledger.
- `docs/CASE_STUDY.md`: End-to-end case study, remediation summary, and live OpenAI benchmark.
- `docs/WALKTHROUGH.md`: Step-by-step reviewer demo walkthrough.
- `docs/DEPLOY.md`: Hosting and smoke-test instructions.
- `docs/FREEZE.md`: Release freeze record and commit map.

## AI Assistance Disclosure
AI coding and writing assistants were used during development, test authoring, and documentation drafting. Every metric, API contract, live TMS write-back, and test result reported in this repository was executed and verified directly by local test suites, live sandbox requests, and `scripts/audit_numbers.py`.
