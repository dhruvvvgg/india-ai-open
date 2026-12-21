# Judge & Reviewer Walkthrough

This guide walks through a 5-minute end-to-end demo of the Dellivery NDR Rescue Pilot running locally or on Cloud Run / Vercel.

## 1. One-Command Verification & Quick Start
```bash
make setup
make build-web
make verify
```
`make verify` runs `pytest -v` (95/95), `eval/run_eval.py --mode deterministic` (300/300), auto-starts uvicorn on `127.0.0.1:8765` to run Playwright E2E (12/12) and tears it down cleanly, and executes `scripts/audit_numbers.py`.

To run the app interactively:
```bash
make run
```
FastAPI serves both the REST API (`/api/*`) and the static Next.js console (`web/out/`) from a single origin on `http://localhost:8000`.

Check health:
```bash
curl -s http://localhost:8000/api/health | jq
```

## 2. Ops Control Tower (`/`)
1. Open `http://localhost:8000/`.
2. Inspect the compact KPI strip (eval rows are excluded by default; toggle `?include_eval=true` via API if auditing eval traffic).
3. Click **Sync NDRs from TMS** or spawn a fresh NDR from `/chat`.
4. Filter by real backend statuses (`OPEN`, `RESOLVED`, `RTO_CONFIRMED`, `OPTED_OUT`, `ESCALATED`, `NEEDS_OPS`), reason code, brand, city, language, or attempt number, or search by AWB, customer name, or pincode.
5. Inspect **Conversation**, **Timeline**, and **Idempotency Outbox** (`tms_actions`) tabs, toggle **Mask / Unmask PII** (protected by optional `OPS_ADMIN_TOKEN`), and test **Human Takeover** + operator reply.

## 3. WhatsApp Chat & Voice Simulator (`/chat`)
1. Navigate to `http://localhost:8000/chat`.
2. Click **Spawn Fresh Sandbox NDR** (note: brand/city/attempt selectors apply in local demo mode; live TMS `/v1/sandbox/ndr` assigns those fields).
3. Test live flows:
   - **Prepaid switch (`COD_NOT_READY`):** Ask for a UPI link, confirm with `Yes, please send the link`, and verify the exact payable `payment_link` card appears.
   - **Pincode guard (`ADDRESS_ISSUE`):** Send `41102` (rejected locally) or unserviceable `110001` (rejected via TMS), then reply with valid `560038`.
   - **STOP compliance:** Reply `STOP` to trigger opt-out once with zero subsequent replies.
   - **1-reminder cap:** Click **Simulate No-Reply Reminder** once (sends 1 reminder), then a second time (escalates to `NEEDS_OPS`).
4. Click **Outbound Voice Call** to open the interactive modal showing the real next valid IST delivery date (never hardcoding Saturday as tomorrow), DTMF `1`/`2`/`3`/`0` controls (disabled after call end), structured confirmation card, and browser audio fallback indicator.

## 4. Brand Policy Configurator (`/brands`)
1. Navigate to `http://localhost:8000/brands`.
2. Review all 10 pilot brands plus `default`, update policy fields (`languages`, `allowed_actions`, `voice_min_cod_inr`), save, and hard-reload to confirm persistence.

## 5. Eval Scorecard & Unit Economics (`/analytics`)
1. Navigate to `http://localhost:8000/analytics`.
2. Inspect live JSON served from `/api/ops/eval-report` (bundled at `backend/app/data/eval_summary.json` and mirrored at `eval/reports/eval_summary.json`):
   - 300/300 (100.00%) deterministic accuracy, 11/11 malformed pincode rejections, 118/118 (100.00%) script fidelity, and 0 safety violations.
   - 25/25 unseen adversarial cases verified in `tests/test_adversarial_eval.py`.
   - Three unit-cost denominators (`INR 0.4549` per contacted NDR, `INR 0.7457` per actioned rescue, `INR 1.0653` per delivered rescue) vs the INR 10.00 ceiling, plus interactive RTO savings calculator.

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
