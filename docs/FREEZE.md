# Release Freeze Record (Post-Audit Remediation)

Date: 2026-12-21  
Status: Frozen after red-team audit remediation, full `make verify`, and 9/9 live TMS sandbox pass.

## Milestone & Remediation Commit Map
| Milestone | Commit SHA | Summary |
| --- | --- | --- |
| M01 | `2a97755` | `docs/SCHEMAS.md`, live `/payment-mode` replay probe, verified baseline stats |
| M02 | `e736038` | `docs/discovery.md`, `docs/DECISIONS.md` (D01-D12), `docs/SWARM_PROGRESS.md` |
| M03 | `23a58cc` | `.gitignore`, config, SQLAlchemy 2.0 ORM, Fernet secret helpers, Makefile |
| M04 | `dd8da00` | `backend/app/tms_client.py` + 16 tests |
| M05 | `f1b2b99` | `brands.py`, reversible `pii.py` vault + log filter, 4-language `lang.py` + tests |
| M06 | `c75ae1d` | `llm.py` OpenAI tiered router + spend breaker, `voice.py` simulator/Twilio adapter + tests |
| M07 | `12fc988` | `agent.py` finite-state orchestrator + branch tests |
| M08 | `a9a1b64` | FastAPI routers, eval hooks, ops API, voice/webhook/cron routes, static export serving |
| M09 | `eb1a1e8` | `eval/run_eval.py`, 300-convo reports, `SCORECARD.md`, `ABLATION.md`, `COST_ANALYSIS.md` |
| M10 | `b06d6dc` | Next.js 15 static export Ops Console (`/`, `/chat`, `/brands`, `/analytics`) + Voice Modal |
| M11 | `ba8063b` | Favicon, mobile 4-column nav, icon/action polish, Playwright E2E suite |
| M12 | `9d9a12e` | Multi-stage Cloud Run `Dockerfile`, `api/index.py`, `vercel.json`, `docs/DEPLOY.md` |
| Fix | `37e5633` | Commit session before `TMSClient` calls to avoid SQLite write-lock deadlock |
| Fix | `a30b54e` | Broaden natural 4-language confirmations with negation guard |
| M13 | `cfaedcf` | `tests/test_live_sandbox.py` (gated by `RUN_LIVE_TMS=1`) |
| Fix | `88bba81` | Ignore `*.tsbuildinfo`, remove duplicate `data/sample_ndr_events.jsonl`, track `backend/app/__init__.py` |
| Fix | `99497d9` | Strip multilingual apology lead-ins (`"Sorry, "`) in address extraction |
| M14 | `4e45574` | Initial audit script, case study, walkthrough, freeze record, README |
| Rem-Doc | `2419f50` | Tighten `PIIVault` claim, clarify NDR-to-RTO denominator, append `D13-D21` |
| Rem-Infra | `5967090` | Fix reasoning billing, `psycopg[binary]` + Neon URLs + `NullPool`, tenant-scoped `NDREvent`, strict address reconcile, outbox `IntegrityError`, self-contained `make verify` |
| Rem-Core | `eb2d196` | Tamil RTO guard, script preservation, colloquial parsing, Sunday `pending_action_json`, LLM intent wiring, `TMSError` recovery, clause-scoped safety, brand policy enforcement, dynamic IST voice date |
| Rem-API | `6b72f6b` | Eval mirror sync, 25-case adversarial suite, ops eval isolation + optional auth/webhook HMAC, `DEMO_SIMULATED`, TwiML Gather, 3 unit-cost denominators |
| Rem-Web | `efeb3c1` | Backend-aligned status filter, unmasked manual address guard, IST date picker, Voice modal fixes, fixed RTO calculator, stricter E2E |
| Rem-QA | `e452ebd` | Expanded live TMS sandbox verification (9/9 scenarios) |

## Post-Remediation & Final Release Verification Snapshot
- **`make verify`:** Exit 0 (auto-started uvicorn on `127.0.0.1:8765`, cleanly torn down).
- **Backend, safety, concurrency, chaos & TTL tests (`pytest -q`):** **129/129 passed, 0 failed** (includes independent zero-shared-code safety tests, 4 stateful chaos tests, 120s `EXPIRED_UNKNOWN` LLM reservation TTL test, Unicode/spaced/latest-6-digit pincode tests, and fail-closed auth tests).
- **Live Neon Postgres (`psycopg` v3, pooled `DATABASE_URL`):** **8/8 checks passed** (`sslmode=require` and `channel_binding=require` preserved, `prepare_threshold=None` zero prepared statements, 11 brands seeded, concurrent two-tenant isolation, Fernet cross-engine round-trip, `tms_actions` idempotency, DB sliding-window limiter with `pg_advisory_xact_lock`, advisory-lock spend reservation).
- **Deterministic fixture replay (`n=300`, 49 repeated templates):** **300/300 (100.00%)**, `11/11` pincode rejections, `118/118` (100.00%) script fidelity, `0` safety violations.
- **Red-team audit v1 (`tests/test_adversarial_eval.py`):** **`6/25 raw -> 25/25 regression`** (100.0%).
- **Blind holdout v1 (`eval/blind_holdout_cases.jsonl`):** **`11/15 raw -> 15/15 regression`** (`gpt-6.2-sol`: `$0.0124`; `gpt-6-luna`: `$0.0012`).
- **Untouched holdout v1 (`eval/untouched_holdout_v1.jsonl` at `b904480`):** **`30/45 raw -> 38/45 (84.44%) full post-fix regression`** (vs **`16/45 (35.56%)`** Tier 0 deterministic, `+48.88 pp` lift; `$0.200488`, INR `18.5632`, `0` safety violations). Frozen raw record never overwritten.
- **Frozen untouched holdout v2 (`eval/untouched_holdout_v2.jsonl` at `5bca1a7`):** **`11/15 (73.33%)` raw first pass**, `0` safety violations, `6/6` script fidelity, `$0.069494`. Not retuned (`docs/DECISIONS.md` `D26`).
- **Frozen untouched holdout v3 (`eval/untouched_holdout_v3.jsonl` at `635e69c`):** **`19/20 (95.0%)` raw first pass**, `0` safety violations, `6/6` script fidelity, `T0=5 / T1=35`, P50 `2287.2 ms`, P95 `2775.1 ms`, `$0.087630` (INR `8.1137`). Not retuned.
- **Live TMS sandbox (`RUN_LIVE_TMS=1 pytest -v tests/test_live_sandbox.py`):** **PASSED** end-to-end with live `gpt-6.2-sol` against `https://d2fx6o52qv8n2b.cloudfront.net` (prior offline run `9/9`).
- **Playwright E2E (`CHROMIUM_PATH=/usr/bin/google-chrome`):** **12/12 passed** across desktop (`1440x900`) and mobile (`390x844`), zero console/page errors, zero 404s.
- **Hygiene & audit (`scripts/audit_numbers.py`):** `AUDIT PASSED`.

## Live Production Deployment (Verified)
- **URL:** **`https://dellivery-ndr-rescue-seven.vercel.app`** (Vercel Services: `web` Next.js 15 static export + `api` FastAPI Python 3.12 + Neon Postgres pooled `DATABASE_URL`).
- **Release Commit:** `85d12d7` (frozen holdouts: v1 `b904480`, v2 `5bca1a7`, v3 `635e69c`).
- **Health & Latency:** `db=postgresql`, `llm=live`, static routes HTTP 200 (`/` `67 ms`, `/chat/` `23 ms`, `/brands/` `286 ms`, `/analytics/` `29 ms`), `/api/health` cold `3011 ms` / warm `3195 ms`, `/api/ops/eval-report` `518 ms`.
- **External HTTPS Smoke (`scripts/smoke_live_url.py`):** **ALL CHECKS PASSED** (fail-closed `401`/`403` on `?unmask=true`, `?include_eval=true`, `/api/ops/metrics?include_eval=true`, `/api/jobs/run-reminders`; demo workspace populated with `FIXTURE-ADDR-01` & `FIXTURE-RITU-02`; 5/5 ephemeral-tenant eval flows verified against live TMS `GET /v1/shipments/{awb}`: reattempt, `110001 -> 560038`, prepaid + `payment_link` echo, Hindi script, `STOP` opt-out; `/api/ops/metrics` eval isolation unchanged at `total_contacted=12`).

## Known Non-Blocking Notes
- Voice runs as an interactive browser simulator plus unit-tested TwiML adapter (no live outbound telephony call executed).
- Raw pilot pack stays local in gitignored `data/raw/pack/`; evaluation fixtures are tracked for reproducible verification.
- Switch GitHub repository visibility from private to public before final submission.
- If `git push` from container is blocked by credential helper, run `git push origin main` in the VM terminal where `gh auth login` is active.
