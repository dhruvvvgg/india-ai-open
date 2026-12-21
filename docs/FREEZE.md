# Release Freeze Record (M14)

Date: 2026-12-21  
Status: Frozen after full 3-loop QA and final verification.

## Milestone Commit Map
| Milestone | Commit SHA | Summary |
| --- | --- | --- |
| M01 | `2a97755` | `docs/SCHEMAS.md`, live `/payment-mode` replay probe, verified baseline stats |
| M02 | `e736038` | `docs/discovery.md` (823 words), `docs/DECISIONS.md` (D01-D12), `docs/SWARM_PROGRESS.md` |
| M03 | `23a58cc` | `.gitignore`, config, SQLAlchemy 2.0 ORM, Fernet secret helpers, Makefile |
| M04 | `dd8da00` | `backend/app/tms_client.py` (token bucket, retries, pincode cache, outbox) + 16 tests |
| M05 | `f1b2b99` | `brands.py`, reversible `pii.py` vault + log filter, 4-language `lang.py` + tests |
| M06 | `c75ae1d` | `llm.py` OpenAI tiered router + spend breaker, `voice.py` simulator/Twilio adapter + tests |
| M07 | `12fc988` | `agent.py` finite-state orchestrator + branch tests |
| M08 | `a9a1b64` | FastAPI routers, eval hooks, ops API, voice/webhook/cron routes, static export serving + tests |
| M09 | `eb1a1e8` | `eval/run_eval.py`, 300-convo reports, `SCORECARD.md`, `ABLATION.md`, `COST_ANALYSIS.md` |
| M10 | `b06d6dc` | Next.js 15 static export Ops Console (`/`, `/chat`, `/brands`, `/analytics`) + Voice Modal |
| M11 | `ba8063b` | Favicon, mobile 4-column nav, icon/action polish, Playwright E2E suite (12/12) |
| M12 | `9d9a12e` | Multi-stage Cloud Run `Dockerfile`, `api/index.py`, `vercel.json`, `docs/DEPLOY.md` |
| Fix | `37e5633` | Commit session before `TMSClient` calls to avoid SQLite write-lock deadlock |
| Fix | `a30b54e` | Broaden natural 4-language confirmations (`"Yes, please send the link"`) with negation guard |
| M13 | `cfaedcf` | `tests/test_live_sandbox.py` (gated by `RUN_LIVE_TMS=1`), 3-loop QA passed |
| Fix | `88bba81` | `.gitignore` ignores `*.tsbuildinfo`, remove duplicate `data/sample_ndr_events.jsonl`, track `backend/app/__init__.py` |
| Fix | `99497d9` | Strip multilingual apology lead-ins (`"Sorry, "`) in address extraction |

## Verification Snapshot
- **Backend & chaos tests (`pytest -v`):** 50/50 passed, 0 failed, 0 skipped.
- **300-conversation deterministic eval (`eval/run_eval.py --mode deterministic`):** 300/300 (100.00%), `11/11` pincode rejections, `118/118` (100.00%) script fidelity, `0` safety violations, `$0.000000` measured LLM spend.
- **Live TMS sandbox (`RUN_LIVE_TMS=1 python3 tests/test_live_sandbox.py`):** 5/5 passed against `https://d2fx6o52qv8n2b.cloudfront.net` (reattempt, 5-digit reject + 6-digit address update, prepaid exact `payment_link`, RTO, STOP opt-out).
- **Playwright E2E (`CHROMIUM_PATH=/usr/bin/google-chrome`):** 12/12 passed across desktop (`1440x900`) and mobile (`390x844`), zero console/page errors, zero 404s.
- **Hygiene & audit (`scripts/audit_numbers.py`):** Zero em/en dashes, zero tracked raw pack/secret/DB files, zero AI attribution in git commits, doc numbers consistent.

## Known Non-Blocking Notes
- Live OpenAI API benchmark (`eval/run_eval.py --mode live`) is pending an `OPENAI_API_KEY`; deterministic mode runs cleanly at INR 0.00 LLM cost.
- Raw pilot pack stays local in gitignored `data/raw/pack/`; `eval/sample_conversations.jsonl` is tracked so `make eval` works from a fresh clone.
