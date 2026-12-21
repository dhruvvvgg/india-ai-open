# Swarm Progress Tracker (M01-M14)

Updated by task owners after verified commits.

| Milestone | Owner | Status | Commit SHA | Notes |
| --- | --- | --- | --- | --- |
| M01: Pack copy, live `/payment-mode` probe, `docs/SCHEMAS.md` | discovery | [DONE] | `2a97755` | Pack copied to gitignored `data/raw/pack/`; exact replay verified |
| M02: `docs/discovery.md` (<= 2 pages), `docs/DECISIONS.md` (D01-D12), tracker | discovery | [DONE] | `e736038` | `discovery.md` = 823 words; zero em/en dashes |
| M03: `.gitignore`, config, SQLAlchemy DB + Fernet secrets, Makefile | infra | [PENDING] | - | Wait for infra post |
| M04: `tms_client.py` (token bucket, retries, pincode cache, outbox) + tests | infra | [PENDING] | - | Wait for infra post |
| M05: Agent core Tier 0 deterministic + PII vault + policy guardrails | agentcore | [PENDING] | - | Wait for agentcore post |
| M06: OpenAI tiered router + budget breaker + eval hooks | agentcore | [PENDING] | - | Wait for agentcore post |
| M07: FastAPI endpoints, SSE/polling, ops takeover, voice simulator | api_eval | [PENDING] | - | Wait for api_eval post |
| M08: 300-conversation deterministic eval harness & metrics | api_eval | [PENDING] | - | Wait for api_eval post |
| M09: Live OpenAI API-key benchmark (if key provided) | api_eval | [PENDING] | - | Pending API key |
| M10: Ops console Next.js UI (inbox, timeline, takeover, economics) | frontend | [PENDING] | - | Wait for frontend post |
| M11: Playwright E2E + visual inspection | frontend | [PENDING] | - | Wait for frontend post |
| M12: `Dockerfile`, `api/index.py`, `vercel.json`, `docs/DEPLOY.md` | infra | [PENDING] | - | Wait for infra post |
| M13: Full `make verify` pass & cross-check | coordinator | [PENDING] | - | Pending M01-M12 |
| M14: `scripts/audit_numbers.py`, `CASE_STUDY.md`, `WALKTHROUGH.md`, `FREEZE.md`, `README.md` | discovery | [PENDING] | - | Starts after M01-M13 |
