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

## Post-Remediation & Phase 6 Verification Snapshot
- **`make verify`:** Exit 0 (auto-started uvicorn on `127.0.0.1:8765`, cleanly torn down).
- **Backend, adversarial & chaos tests (`pytest -v`):** **97/97 passed, 0 failed, 0 skipped**.
- **Unseen adversarial suite (`tests/test_adversarial_eval.py`):** **25/25 (100.0%)** (up from 6/25 pre-remediation).
- **300-conversation deterministic & live eval (`eval/run_eval.py`):** **300/300 (100.00%)**, `11/11` pincode rejections, `118/118` (100.00%) script fidelity, `0` safety violations, `499/499` Tier 0 turns (`$0.000000`).
- **15-case messy blind holdout (live OpenAI, USD/INR = 92.59):** `gpt-6.2-sol` **15/15** (`$0.012394` / INR `1.1476`, 3,066 ms median LLM); `gpt-6-luna` **15/15** (`$0.001189` / INR `0.1101`, 2,236 ms median LLM); 0 safety violations; total session spend `$0.032049` (INR `2.97`) vs `$1.80` cap.
- **Live TMS sandbox (`RUN_LIVE_TMS=1 python3 tests/test_live_sandbox.py`):** **9/9 scenarios passed** against `https://d2fx6o52qv8n2b.cloudfront.net`.
- **Playwright E2E (`CHROMIUM_PATH=/usr/bin/google-chrome`):** **12/12 passed** across desktop (`1440x900`) and mobile (`390x844`), zero console/page errors, zero 404s.
- **Hygiene & audit (`scripts/audit_numbers.py`):** `AUDIT PASSED`, eval mirror byte-identical, zero em/en dashes, zero tracked raw/secret/DB/tsbuildinfo files, zero AI attribution in git commits.

## Known Non-Blocking Notes
- Neon Postgres smoke test is skipped locally until `DATABASE_URL` is provisioned during deployment (driver normalization and `NullPool` covered by `tests/test_db_url.py`).
- Raw pilot pack stays local in gitignored `data/raw/pack/`; `eval/sample_conversations.jsonl`, `eval/adversarial_cases.jsonl`, and `eval/blind_holdout_cases.jsonl` are tracked for reproducible verification.
- Red-team audit summary is tracked in `docs/CRITIQUE_RESPONSE.md`.
- Switch GitHub repository visibility from private to public before final submission.
