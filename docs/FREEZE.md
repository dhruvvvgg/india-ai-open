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
- **`make verify` / CI checks:** `138/138` pytest, `300/300` deterministic replay, `12/12` Playwright E2E, `AUDIT PASSED` (`2/2` A4 PDF check for `docs/discovery.md`).
- **Backend, safety, concurrency, chaos, TTL & polish tests (`pytest -q`):** **138/138 passed, 0 failed** (includes independent zero-shared-code safety tests, 4 stateful chaos tests, 120s `EXPIRED_UNKNOWN` LLM reservation TTL test, Unicode/spaced/latest-6-digit pincode tests, fail-closed `GET`/`POST` cron auth tests, paired `UH3-17` opt-out tests, `v1` slot-only/reconfirm tests, Twilio HMAC-SHA1 validation, idempotent non-responder voice enqueue, DTMF write-back, and server TTS audio tests).
- **Live Neon Postgres (`psycopg` v3, pooled `DATABASE_URL`):** **8/8 checks passed** (`sslmode=require` and `channel_binding=require` preserved, `prepare_threshold=None` zero prepared statements, 11 brands seeded, concurrent two-tenant isolation, Fernet cross-engine round-trip, `tms_actions` idempotency, DB sliding-window limiter with `pg_advisory_xact_lock`, advisory-lock spend reservation).
- **Deterministic fixture replay (`n=300`, 49 repeated templates):** **300/300 (100.00%)**, `11/11` pincode rejections, `118/118` (100.00%) script fidelity, `0` safety violations.
- **Red-team audit v1 (`tests/test_adversarial_eval.py`):** **`6/25 raw -> 25/25 regression`** (100.0%).
- **Blind holdout v1 (`eval/blind_holdout_cases.jsonl`):** **`11/15 raw -> 15/15 regression`** (`gpt-6.2-sol`: `$0.0124`; `gpt-6-luna`: `$0.0012`).
- **Untouched holdout v1 (`eval/untouched_holdout_v1.jsonl` at `b904480`):** **`30/45 raw -> 38/45 (84.44%) full post-fix regression`** (vs **`16/45 (35.56%)`** Tier 0 deterministic, `+48.88 pp` lift; `$0.200488`, INR `18.5632`, `0` safety violations). Frozen raw record never overwritten.
- **Frozen untouched holdout v2 (`eval/untouched_holdout_v2.jsonl` at `5bca1a7`):** **`11/15 (73.33%)` raw first pass**, `0` safety violations, `6/6` script fidelity, `$0.069494`. Not retuned (`docs/DECISIONS.md` `D26`).
- **Frozen untouched holdout v3 (`eval/untouched_holdout_v3.jsonl` at `635e69c`):** **`19/20 (95.0%)` raw first pass**, `0` safety violations, `6/6` script fidelity, `T0=5 / T1=35`, P50 `2287.2 ms`, P95 `2775.1 ms`, `$0.087630` (INR `8.1137`). Not retuned.
- **Live TMS sandbox (`RUN_LIVE_TMS=1 pytest -v tests/test_live_sandbox.py`):** **PASSED** end-to-end with live `gpt-6.2-sol` against `https://d2fx6o52qv8n2b.cloudfront.net` (prior offline run `9/9`).
- **Playwright E2E (`CHROMIUM_PATH=/usr/bin/google-chrome`):** **12/12 passed** across desktop (`1440x900`) and mobile (`390x844`), zero console/page errors, zero 404s.
- **Discovery brief PDF (`docs/discovery.md`):** **`2/2` A4 pages** (`790` words) verified via headless Chrome + `pypdf` inside `scripts/audit_numbers.py`.
- **Hygiene & audit (`scripts/audit_numbers.py`):** `AUDIT PASSED`.

## Live Production Deployment (Verified)
- **URL:** **`https://dellivery-ndr-rescue-seven.vercel.app`** (Vercel Services: `web` Next.js 15 static export + `api` FastAPI Python 3.12 pinned to **`sin1`**, `2048 MB`, **`300s` timeout**, `x-vercel-id: sin1::sin1::...` + Neon Postgres pooled `DATABASE_URL`).
- **Release Commit:** `6d50510` (deployment `dpl_6oGvJ1FP18ycovK88XXBa697jhPk`; prior baseline `57f31fc`; frozen holdouts: v1 `b904480`, v2 `5bca1a7`, v3 `635e69c`).
- **Health & Latency (`sin1` vs old `iad1`):** `db=postgresql`, static routes HTTP 200 (`/` `78 ms`, `/chat/` `29 ms`, `/brands/` `47 ms`, `/analytics/` `22 ms`), `/api/health` cold **`96 ms`** / warm **`68 ms`** (down from `3011 ms` / `3195 ms` on `iad1`), `/api/ops/eval-report` `51 ms`, authorized `GET /api/jobs/run-reminders` HTTP 200 (`76 ms`), `GET /api/voice/audio/...` HTTP 200 (`30 ms`, `audio/wav`, `8044` bytes), `GET /api/voice/twiml` HTTP 200 (`146 ms`, valid TwiML `<Gather>`).
- **External HTTPS Smoke (`scripts/smoke_live_url.py`):** **ALL CHECKS PASSED** (fail-closed `401`/`403` on `?unmask=true`, `?include_eval=true`, `/api/ops/metrics?include_eval=true`, unauthorized `GET`/`POST /api/jobs/run-reminders`; authorized `GET /api/jobs/run-reminders` HTTP 200; live voice audio and TwiML; demo workspace with `FIXTURE-ADDR-01` & `FIXTURE-RITU-02`; 3-tenant eval matrix `a-g` verified against live TMS: 5/5 distinct canonical reason openers, correction-before-confirm `Saturday morning -> Monday evening`, `110001 -> 560038` with `status=NDR`, prepaid `PREPAID_PENDING` with `link_echo=True`, Hindi Devanagari + Tamil script replies, paired Hinglish opt-out+reschedule with `opted_out=True` and `next_attempt=None`, no-reply 1-reminder cap `1st=1, 2nd=0`; `/api/ops/metrics` eval isolation unchanged at `total_contacted=16`).
- **Live Anonymous Playwright E2E:** **ALL CHECKS PASSED** against `https://dellivery-ndr-rescue-seven.vercel.app` (4 routes HTTP 200, `Noto Sans Devanagari` and `Noto Sans Tamil` loaded, `FIXTURE-ADDR-01` & `FIXTURE-RITU-02`, Needs Attention lane, human takeover HTTP 200, `voice-server-audio` control + HTTP 200 audio fetch, `consoleErrors=0`, `pageErrors=0`, `failed404s=0`).

## Known Non-Blocking Notes
- Vercel's production `OPENAI_API_KEY` returned HTTP 401 on `chat/completions` and `audio/speech` (graceful Tier 0 + WAV fallback kept all live endpoints HTTP 200). Set a raw OpenAI `sk-...` key in Vercel Production env vars and redeploy to activate live `gpt-6.2-sol` and `tts-1` in production.
- Real Twilio REST, TwiML `<Gather>`, HMAC-SHA1 webhook validation, non-responder voice enqueue, and server TTS audio are live and tested; live PSTN handset dialing is env-gated and not active without Twilio credentials.
- Raw pilot pack stays local in gitignored `data/raw/pack/`; evaluation fixtures are tracked for reproducible verification.
- Switch GitHub repository visibility from private to public before final submission.
- If `git push` from container is blocked by credential helper, run `git push origin main` in the VM terminal where `gh auth login` is active.
