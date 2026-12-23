# Judge & Reviewer Walkthrough

This guide walks through a 5-minute end-to-end demo of the Dellivery NDR Rescue Pilot running locally or on Cloud Run / Vercel. Start with `docs/CODE_MAP.md` for the exact 1-page request-to-TMS call graph.

## 1. One-Command Verification & Quick Start
```bash
make setup
make build-web
make verify
```
`make verify` runs `pytest -v` (117/117), `eval/run_eval.py --mode deterministic` (300/300 fixture replay over 49 templates), auto-starts uvicorn on `127.0.0.1:8765` to run Playwright E2E (12/12) and tears it down cleanly, and executes `scripts/audit_numbers.py`.

To run the app interactively:
```bash
make run
```
FastAPI serves both the REST API (`/api/*`) and the static Next.js console (`web/out/`) from a single origin on `http://localhost:8000`. Startup seeds 8 labeled demo NDRs (`DEMO-1001` through `DEMO-1008`) when non-eval count is zero.

Check health:
```bash
curl -s http://localhost:8000/api/health | jq
```

## 2. Ops Control Tower (`/`)
1. Open `http://localhost:8000/`.
2. Inspect the compact KPI strip (eval rows are excluded by default; unverified writes, `PREPAID_PENDING`, and address-only edits are excluded from `rescued_count`).
3. Click **Sync NDRs from TMS** (or use `POST /api/webhooks/tms` plus `POST /api/jobs/poll-ndr` for webhook + polling convergence).
4. Filter by real backend statuses (`OPEN`, `RESOLVED`, `RTO_CONFIRMED`, `OPTED_OUT`, `ESCALATED`, `NEEDS_OPS`), reason code, brand, city, language, or attempt number, or search by AWB, customer name, or pincode.
5. Inspect **Conversation**, **Timeline**, and **Idempotency Outbox** (`tms_actions`) tabs, toggle **Mask / Unmask PII** (protected by optional `OPS_ADMIN_TOKEN`), and test **Human Takeover** + operator reply (reports any in-flight TMS writes honestly).

## 3. WhatsApp-Style Chat & Voice Simulator (`/chat`)
1. Navigate to `http://localhost:8000/chat`.
2. Click **Spawn Fresh Sandbox NDR** (brand/city/attempt selectors apply in local demo mode; live TMS `/v1/sandbox/ndr` assigns those fields).
3. Test live flows:
   - **Prepaid switch (`COD_NOT_READY`):** Ask for a UPI link, confirm with `Yes, please send the link`, and verify the exact payable `payment_link` card appears.
   - **Pincode guard (`ADDRESS_ISSUE`):** Send `41102` (rejected locally) or unserviceable `110001` (rejected via TMS), then reply with valid `560038`.
   - **STOP compliance:** Reply `STOP` to trigger opt-out once with zero subsequent replies.
   - **1-reminder cap:** Click **Simulate No-Reply Reminder** once (sends 1 reminder), then a second time (escalates to `NEEDS_OPS`).
4. Click **Outbound Voice Call** to open the interactive browser voice simulator (plus unit-tested TwiML adapter; no live outbound telephony call executed) showing the real next valid IST delivery date, DTMF `1`/`2`/`3`/`0` controls (disabled after call end), and structured confirmation card.

## 4. Brand Policy Configurator (`/brands`)
1. Navigate to `http://localhost:8000/brands`.
2. Review all 10 pilot brands plus `default`, update policy fields (`languages`, `allowed_actions`, `voice_min_cod_inr`), save, and hard-reload to confirm persistence.

## 5. Eval Scorecard & Unit Economics (`/analytics`)
1. Navigate to `http://localhost:8000/analytics`.
2. Inspect live JSON served from `/api/ops/eval-report`:
   - 300/300 deterministic fixture replay (49 repeated templates), 11/11 malformed pincode rejections, 118/118 script fidelity, 0 safety violations.
   - Generalization progression: `6/25 -> 25/25` red-team audit v1, `11/15 -> 15/15` blind holdout v1, `30/45 -> 35/45` untouched holdout v1 (`b904480`, capped at `$0.18` on regression), and **`11/15` raw first-pass** on frozen untouched holdout v2 (`5bca1a7`).
   - Scenario unit economics (`INR 0.4549` per contacted NDR, `INR 0.7457` per actioned rescue at 61.0%, `INR 1.0653` per delivered rescue at 70% delivery) vs the INR 10.00 ceiling, plus interactive RTO savings calculator.

## 6. Automated Judge Eval Hooks
When `ENABLE_EVAL_HOOKS=true`:
```bash
curl -X POST http://localhost:8000/api/eval/conversations \
  -H "Content-Type: application/json" \
  -d '{"awb":"DLV...","tms_api_key":"..."}'

curl -X POST http://localhost:8000/api/eval/conversations/<CONVO_ID>/messages \
  -H "Content-Type: application/json" \
  -d '{"text":"Yes, please send the link"}'
```
Setting `ENABLE_EVAL_HOOKS=false` disables both endpoints and returns HTTP 404.

