# Judge & Reviewer Walkthrough

This guide walks through a 5-minute end-to-end demo of the Dellivery NDR Rescue Pilot running locally or on Cloud Run / Vercel.

## 1. Quick Start
```bash
make setup
make build-web
make run
```
FastAPI serves both the REST API (`/api/*`) and the static Next.js console (`web/out/`) from a single origin on `http://localhost:8000`.

Check health first:
```bash
curl -s http://localhost:8000/api/health | jq
```
Expected fields: `status: "ok"`, `db_dialect`, `llm_mode`, `eval_hooks_enabled: true`, and `budget`.

## 2. Ops Control Tower (`/`)
1. Open `http://localhost:8000/`.
2. Inspect the top KPI strip: Contacted, Resolved, Rescued %, RTO %, Median Time to Resolve, Human Takeover %, INR Cost / Rescued Shipment, and the OpenAI Spend Circuit Breaker meter.
3. Click **Sync NDRs from TMS** (or spawn a fresh sandbox NDR from `/chat` if running without a default `TMS_API_KEY`).
4. Filter the left queue by status, reason code, brand, city, language, or attempt number. `attempt_no=2` and SLA-aged rows sort to the top.
5. Select any conversation and inspect the three right-pane tabs:
   - **Conversation:** WhatsApp thread rendered across English, Hinglish, Hindi Devanagari, and Tamil script.
   - **Timeline:** Merged local audit trail and TMS events.
   - **Idempotency Outbox:** `tms_actions` rows showing deterministic `Idempotency-Key`, status (`PENDING`, `CONFIRMED`, `RECONCILED`, `FAILED`), and response payloads.
6. Toggle **Mask / Unmask PII** to inspect redacted vs operator view.
7. Click **Human Takeover** to pause AI automation, type an operator reply, and submit.

## 3. WhatsApp Chat & Voice Simulator (`/chat`)
1. Navigate to `http://localhost:8000/chat`.
2. Click **Spawn Fresh Sandbox NDR**, pick a reason code (e.g., `COD_NOT_READY` or `ADDRESS_ISSUE`) and language, and start the thread.
3. Try these live flows:
   - **Prepaid switch (`COD_NOT_READY`):** Ask for a UPI prepaid link, confirm with `Yes, please send the link`, and verify the exact payable `payment_link` card appears inline.
   - **Pincode guard (`ADDRESS_ISSUE`):** Send a malformed 5-digit pincode (e.g., `41102`) and confirm the bot rejects it before confirmation, then reply with a valid 6-digit pincode (e.g., `560038`).
   - **STOP compliance:** Reply `STOP` and confirm opt-out triggers once with zero subsequent messages.
   - **No-reply reminder cap:** Click **Simulate No-Reply Reminder** once (sends 1 reminder), then click a second time (escalates to `NEEDS_OPS` and queues voice fallback).
4. Click **Outbound Voice Call** to open the interactive modal: test localized spoken script output, press DTMF `1` (reattempt tomorrow morning), `2` (tomorrow evening), `3` (WhatsApp link), or `0` (human ops), or enter a free-text transcript to trigger real TMS write-back.

## 4. Brand Policy Configurator (`/brands`)
1. Navigate to `http://localhost:8000/brands`.
2. Review all 10 pilot brands plus `default`.
3. Update tone, allowed actions, supported languages, or voice fallback threshold, save, and hard-reload the page to confirm database persistence.

## 5. Eval Scorecard & Unit Economics (`/analytics`)
1. Navigate to `http://localhost:8000/analytics`.
2. Inspect live JSON served from `/api/ops/eval-report` and `/api/ops/metrics`:
   - 300/300 (100.00%) deterministic accuracy across all 4 languages and 9 gold actions.
   - 11/11 malformed pincode rejections and ablation comparison (96.33% without pincode guard).
   - 118/118 (100.00%) script fidelity and 0 safety violations.
   - Measured LLM cost (INR 0.00 in deterministic mode) separated cleanly from Dec 2026 Meta WhatsApp India (INR 0.115/msg + 18% GST) and Exotel outbound voice (INR 0.80/min) rate cards.
   - Interactive RTO savings calculator based on `n=2,000` baseline.

## 6. Automated Judge Eval Hooks
When `ENABLE_EVAL_HOOKS=true`:
```bash
# Start scoped evaluation conversation (api_key encrypted at rest in DB)
curl -X POST http://localhost:8000/api/eval/conversations \
  -H "Content-Type: application/json" \
  -d '{"awb":"DLV...","tms_api_key":"..."}'

# Send customer turn (runs agent + pincode guard + idempotent TMS write-back synchronously)
curl -X POST http://localhost:8000/api/eval/conversations/<CONVO_ID>/messages \
  -H "Content-Type: application/json" \
  -d '{"text":"Yes, please send the link"}'
```
Setting `ENABLE_EVAL_HOOKS=false` disables both endpoints and returns HTTP 404.
