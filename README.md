# Dellivery NDR Rescue Pilot

Automated, multilingual COD Non-Delivery Report (NDR) rescue platform with a resilient TMS write-back outbox, reversible PII vault, human-in-the-loop Ops Control Tower, and interactive voice fallback simulator.

## Architecture Overview
- **Backend (`backend/app/`):** FastAPI + SQLAlchemy 2.0 (SQLite local fallback, Neon Postgres production). Handles paginated TMS polling (`<= 24 req/min` per key), idempotent write-back outbox (`tms_actions`) with lost-response reconciliation, reversible PII vault + redacting log filter, Fernet-encrypted tenant API keys at rest, 4-language (`en`, `hinglish`, `hi` Devanagari, `ta` Tamil) finite-state orchestrator, tiered OpenAI router (`gpt-6.2-sol`, gated `gpt-6.3-astra`, `gpt-6-luna`) with a `$2.00` spend circuit breaker, voice simulator/Twilio adapter, webhook intake, and cron sweep.
- **Frontend (`web/`):** Next.js 15 static export (`web/out/`) served directly by FastAPI on a single origin with 4 views: Ops Control Tower (`/`), WhatsApp Chat & Voice Simulator (`/chat`), Brand Policy Configurator (`/brands`), and Eval Scorecard & Unit Economics (`/analytics`).
- **Evaluation (`eval/`):** Reproducible 300-conversation benchmark (`eval/run_eval.py`) generating `eval/reports/eval_summary.json`, `docs/generated/SCORECARD.md`, `docs/generated/ABLATION.md`, and `docs/generated/COST_ANALYSIS.md`.

## Verified Metrics
| Metric | Value | Source |
| --- | --- | --- |
| Baseline COD at risk (`n=2,000`) | INR 1,852,500 (`50.75%` at `attempt_no=2`, `30.65%` null language) | `docs/SCHEMAS.md` |
| Backend & chaos tests (`pytest -v`) | 50/50 passed (0 skipped) | `tests/` |
| Deterministic eval (`n=300`) | 300/300 (100.00%) | `docs/generated/SCORECARD.md` |
| Malformed pincode rejections | 11/11 | `eval/reports/eval_summary.json` |
| Script fidelity (`hi` Devanagari, `ta` Tamil) | 118/118 (100.00%) | `eval/reports/eval_summary.json` |
| Safety violations | 0 | `eval/reports/eval_summary.json` |
| Live TMS sandbox checks | 5/5 passed | `tests/test_live_sandbox.py` |
| Playwright E2E (desktop + mobile) | 12/12 passed | `web/tests/e2e.spec.ts` |
| External WhatsApp India utility rate | INR 0.115/msg before GST (INR 0.1357 incl. 18% GST) | Dec 2026 rate card |
| Projected cost / rescued shipment (deterministic) | INR 0.6499 (at 70% rescue rate, INR 0.00 LLM spend) | `docs/generated/COST_ANALYSIS.md` |

Live OpenAI API cost is pending an `OPENAI_API_KEY` benchmark run (`eval/run_eval.py --mode live`).

## Quickstart
```bash
make setup
make build-web
make run
```
Open `http://localhost:8000` (see `docs/WALKTHROUGH.md` for a full demo script).

Run all verification checks:
```bash
make verify
```
Run optional live TMS sandbox suite (creates an ephemeral tenant; never commits API keys):
```bash
RUN_LIVE_TMS=1 python3 tests/test_live_sandbox.py
```

## Key Environment Variables
Copy `.env.example` to `.env`:
- `DATABASE_URL`: Optional Neon Postgres URL (`postgresql://...`). Defaults to local SQLite (`data/ndr.db`).
- `EVAL_KEY_SECRET`: Secret used to derive Fernet encryption keys for stored `tms_api_key_enc`.
- `ENABLE_EVAL_HOOKS`: `true` enables `/api/eval/conversations` and `/api/eval/conversations/{id}/messages` (`false` returns HTTP 404).
- `TMS_BASE_URL` / `TMS_API_KEY`: Target TMS sandbox URL and optional default key for ops sync.
- `OPENAI_API_KEY`: Optional. When unset, the app runs seamlessly in deterministic Tier 0 mode (INR 0.00 LLM cost).
- `MAX_LLM_SPEND_USD`: Hard circuit breaker cap (default `2.00`).
- `ENABLE_ASTRA_ESCALATION`: Default `false` (keeps `gpt-6.3-astra` gated off).

## Deployment
See `docs/DEPLOY.md` for both:
- **Primary:** Cloud Run (multi-stage `Dockerfile`, Node 22 + Python 3.12) + Neon Postgres.
- **Zero-card fallback:** Vercel Hobby (`api/index.py` + `vercel.json`) + Neon Postgres.

## Documentation Map
- `docs/discovery.md`: M1 discovery brief (users, constraints, baseline metrics, unit economics, risks).
- `docs/SCHEMAS.md`: Verified TMS API contract, live `/payment-mode` replay probe, DB schema, dataset stats.
- `docs/DECISIONS.md`: Architectural decisions D01 through D12.
- `docs/CASE_STUDY.md`: End-to-end case study and honest limitations.
- `docs/WALKTHROUGH.md`: Step-by-step reviewer demo walkthrough.
- `docs/DEPLOY.md`: Hosting and smoke-test instructions.
- `docs/FREEZE.md`: Release freeze record and commit map.

## AI Assistance Disclosure
AI coding and writing assistants were used during development, test authoring, and documentation drafting. Every metric, API contract, live TMS write-back, and test result reported in this repository was executed and verified directly by local test suites, live sandbox requests, and `scripts/audit_numbers.py`.
