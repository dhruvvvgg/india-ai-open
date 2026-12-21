# Swarm Progress Tracker (M01-M14 + Remediation)

Updated by task owners after verified commits.

| Milestone | Owner | Status | Commit SHA | Notes |
| --- | --- | --- | --- | --- |
| M01: Pack copy, live `/payment-mode` probe, `docs/SCHEMAS.md` | discovery | [DONE] | `2a97755` | Pack copied to gitignored `data/raw/pack/`; exact replay verified |
| M02: `docs/discovery.md`, `docs/DECISIONS.md` (D01-D12), tracker | discovery | [DONE] | `e736038` | Updated to 886 words + D13-D21 in `2419f50` |
| M03: `.gitignore`, config, SQLAlchemy DB + Fernet secrets, Makefile | infra | [DONE] | `23a58cc` | Hygiene `88bba81`; remediation `5967090` |
| M04: `tms_client.py` (token bucket, retries, pincode cache, outbox) + tests | infra | [DONE] | `dd8da00` | Strict address reconcile + race guard in `5967090` (26/26) |
| M05: Agent core Tier 0 deterministic + PII vault + policy guardrails | agentcore | [DONE] | `f1b2b99` | Fixes `a30b54e`, `99497d9`, remediation `eb2d196` |
| M06: OpenAI tiered router + budget breaker + voice engine | agentcore | [DONE] | `c75ae1d` | Fixed billing, `json_schema`, lock, IST voice date in `eb2d196` |
| M07: Finite-state orchestrator `agent.py` + tests | agentcore | [DONE] | `12fc988` | SQLite fix `37e5633`; remediation `eb2d196` (30/30) |
| M08: FastAPI endpoints, eval hooks, ops takeover, voice/webhook/cron | api_eval | [DONE] | `a9a1b64` | Remediation `6b72f6b` (auth, isolation, TwiML, eval mirror) |
| M09: 300-convo eval harness + 25-case adversarial suite | api_eval | [DONE] | `eb1a1e8` | 300/300 eval + 25/25 adversarial + 3 cost denominators in `6b72f6b` |
| M10: Ops console Next.js UI (inbox, timeline, takeover, economics) | frontend | [DONE] | `b06d6dc` | Remediation `efeb3c1` (filters, RTO math, IST picker, Voice modal) |
| M11: Playwright E2E + visual inspection | frontend | [DONE] | `ba8063b` | Strengthened assertions in `efeb3c1` (12/12 passed) |
| M12: `Dockerfile`, `api/index.py`, `vercel.json`, `docs/DEPLOY.md` | infra | [DONE] | `9d9a12e` | `psycopg[binary]` + `NullPool` + self-contained `make verify` in `5967090` |
| M13: Live TMS sandbox & full-stack QA verification | qa_verifier | [DONE] | `cfaedcf` | Expanded to 9/9 live sandbox scenarios in `e452ebd` |
| M14: `audit_numbers.py`, `CASE_STUDY.md`, `WALKTHROUGH.md`, `FREEZE.md`, `README.md` | discovery | [DONE] | `HEAD` | Re-synced post-remediation; `audit_numbers.py` green |
