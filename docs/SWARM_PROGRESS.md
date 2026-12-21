# Swarm Progress Tracker (M01-M14)

Updated by task owners after verified commits.

| Milestone | Owner | Status | Commit SHA | Notes |
| --- | --- | --- | --- | --- |
| M01: Pack copy, live `/payment-mode` probe, `docs/SCHEMAS.md` | discovery | [DONE] | `2a97755` | Pack copied to gitignored `data/raw/pack/`; exact replay verified |
| M02: `docs/discovery.md` (<= 2 pages), `docs/DECISIONS.md` (D01-D12), tracker | discovery | [DONE] | `e736038` | `discovery.md` = 823 words; zero em/en dashes |
| M03: `.gitignore`, config, SQLAlchemy DB + Fernet secrets, Makefile | infra | [DONE] | `23a58cc` | Also hygiene fix `88bba81` |
| M04: `tms_client.py` (token bucket, retries, pincode cache, outbox) + tests | infra | [DONE] | `dd8da00` | 16/16 pytest passing |
| M05: Agent core Tier 0 deterministic + PII vault + policy guardrails | agentcore | [DONE] | `f1b2b99` | Also confirmation fix `a30b54e` and prefix fix `99497d9` |
| M06: OpenAI tiered router + budget breaker + voice engine | agentcore | [DONE] | `c75ae1d` | Mocked HTTP budget breaker & Astra gating verified |
| M07: Finite-state orchestrator `agent.py` + tests | agentcore | [DONE] | `12fc988` | SQLite deadlock fix `37e5633` |
| M08: FastAPI endpoints, eval hooks, ops takeover, voice/webhook/cron | api_eval | [DONE] | `a9a1b64` | Static export serving + 404 JSON on unknown `/api/*` |
| M09: 300-conversation deterministic eval harness & metrics | api_eval | [DONE] | `eb1a1e8` | 300/300 (100.00%), 11/11 pincode, 118/118 script, 0 safety violations |
| M10: Ops console Next.js UI (inbox, timeline, takeover, economics) | frontend | [DONE] | `b06d6dc` | Offline fonts, Phosphor icons, Light/Dark toggle |
| M11: Playwright E2E + visual inspection | frontend | [DONE] | `ba8063b` | 12/12 passed desktop + mobile, zero console errors/404s |
| M12: `Dockerfile`, `api/index.py`, `vercel.json`, `docs/DEPLOY.md` | infra | [DONE] | `9d9a12e` | Cloud Run multi-stage + Vercel Hobby fallback |
| M13: 3-loop QA & live TMS sandbox verification | qa_verifier | [DONE] | `cfaedcf` | 50/50 pytest, 300/300 eval, 5/5 live TMS, 12/12 Playwright |
| M14: `scripts/audit_numbers.py`, `CASE_STUDY.md`, `WALKTHROUGH.md`, `FREEZE.md`, `README.md` | discovery | [DONE] | `HEAD` | Verified via `make verify` and clean `git status` |
