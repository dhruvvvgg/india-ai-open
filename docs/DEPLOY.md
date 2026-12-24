# Deployment Guide: Dellivery NDR Rescue

This repository supports two free-tier production deployment paths backed by a shared **Neon Postgres** database:

1. **Primary**: Google Cloud Run (single container running FastAPI + static `web/out`) + Neon Postgres.
2. **Zero-card fallback**: Vercel Hobby (Vercel Services or Vercel Python `api/index.py` fallback) + Neon Postgres.

Local development and tests run without external databases by defaulting to SQLite (`data/ndr.db`).

## 1. Provision Neon Postgres (Shared by Both Paths)

1. Create a free project at https://neon.tech (choose `aws-ap-south-1` Mumbai if available for low latency to India).
2. Copy the pooled connection string (`postgresql://user:pass@host/dbname?sslmode=require`).
3. Legacy `postgres://` URLs are automatically normalized to `postgresql://` by `backend/app/config.py`.
4. Tables are created automatically on app startup via `init_db()` (SQLAlchemy `Base.metadata.create_all`).

## 2. Primary Path: Google Cloud Run (Single Container)

The root `Dockerfile` uses a multi-stage build:
- Stage 1 (`node:22-alpine`): installs `web/` dependencies and runs `npm run build` to produce `web/out`.
- Stage 2 (`python:3.12-slim`): installs `backend/requirements.txt`, copies `backend/`, `eval/`, and `web/out`, and runs `uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8080}`.

Build and deploy with `gcloud`:

```bash
PROJECT_ID="your-gcp-project-id"
REGION="asia-south1"
SERVICE="dellivery-ndr-rescue"

gcloud builds submit \
  --project "$PROJECT_ID" \
  --tag "${REGION}-docker.pkg.dev/${PROJECT_ID}/cloud-run-source-deploy/${SERVICE}:latest" .

gcloud run deploy "$SERVICE" \
  --project "$PROJECT_ID" \
  --region "$REGION" \
  --image "${REGION}-docker.pkg.dev/${PROJECT_ID}/cloud-run-source-deploy/${SERVICE}:latest" \
  --allow-unauthenticated \
  --port 8080 \
  --memory 1Gi \
  --min-instances 0 \
  --max-instances 3 \
  --set-env-vars "ENABLE_EVAL_HOOKS=true,TMS_BASE_URL=https://d2fx6o52qv8n2b.cloudfront.net,TMS_RATE_LIMIT_PER_MIN=24,TMS_MAX_RETRIES=5,OPENAI_PRIMARY_MODEL=gpt-6.2-sol,OPENAI_ESCALATION_MODEL=gpt-6.3-astra,OPENAI_FAST_MODEL=gpt-6-luna,ENABLE_ASTRA_ESCALATION=false,MAX_LLM_SPEND_USD=5.00,USD_TO_INR=92.59,VOICE_PROVIDER=simulator" \
  --set-secrets "DATABASE_URL=ndr-database-url:latest,EVAL_KEY_SECRET=ndr-eval-key-secret:latest"
```

Optional secrets (only if enabling live OpenAI, cron auth, or Twilio voice):
- `OPENAI_API_KEY`: when unset, Tier 0 deterministic mode runs at INR 0.00 with zero errors.
- `CRON_SECRET`: protects `POST /api/ops/cron/sweep` when set.
- `TMS_API_KEY`: optional default sandbox key for Ops Console demo sync (eval hooks pass per-request keys and encrypt them using `EVAL_KEY_SECRET`).
- `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_FROM_NUMBER`: switches voice adapter from simulator to Twilio when configured.

## 3. Zero-Card Fallback: Vercel Hobby + Neon Postgres

### Option A: Vercel Services (Active `vercel.json`)

The committed `vercel.json` uses the Vercel Services schema (`services.web` pointing to `web/` with `"framework": "nextjs"` and `services.api` pointing to `backend/` with `"entrypoint": "main:app"`), routing `/api/(.*)` to FastAPI (`backend/main.py`) and all other paths to Next.js (`web/`).

Why this choice:
- Matches the monorepo layout cleanly with zero duplication.
- Reuses `backend/main.py` directly on Vercel's Python runtime.
- Keeps frontend and API on the exact same origin so `/api/...` calls need zero CORS setup.

### Option B: Classic Vercel Python Entrypoint Fallback (`api/index.py`)

If deploying on an account or CLI version where Vercel Services is disabled, `api/index.py` is already wired to add `backend/` to `sys.path` and re-export `app` from `app.main`. Replace `vercel.json` with:

```json
{
  "buildCommand": "cd web && npm ci && npm run build",
  "outputDirectory": "web/out",
  "rewrites": [
    { "source": "/api/(.*)", "destination": "/api/index.py" },
    { "source": "/chat", "destination": "/chat/index.html" },
    { "source": "/brands", "destination": "/brands/index.html" },
    { "source": "/analytics", "destination": "/analytics/index.html" }
  ]
}
```

Ensure `requirements.txt` deps are available at the root or via `pyproject.toml` (already present at repo root).

Important Vercel database note: if `DATABASE_URL` is omitted on Vercel, `config.py` logs a warning and falls back to ephemeral `/tmp/dellivery_ndr.db`. Always configure `DATABASE_URL` to Neon Postgres for persistent eval hooks across cold starts and serverless invocations.

## 4. Environment Variable Reference

| Variable | Default | Notes |
| --- | --- | --- |
| `ENABLE_EVAL_HOOKS` | `true` | Must remain `true` on live submission URL; returns HTTP 404 when `false`. |
| `DATABASE_URL` | local SQLite | Required in production (Neon Postgres pooled URL). |
| `EVAL_KEY_SECRET` | dev fallback (warns) | Strong random string used to derive Fernet key encrypting per-conversation TMS API keys. |
| `TMS_BASE_URL` | `https://d2fx6o52qv8n2b.cloudfront.net` | Dellivery TMS sandbox base URL. |
| `TMS_API_KEY` | empty | Optional default tenant key for Ops Console sync. |
| `TMS_RATE_LIMIT_PER_MIN` | `24` | Hard-capped at `<= 24` per SHA-256 key hash. |
| `TMS_MAX_RETRIES` | `5` | Retries on 429 (`Retry-After`), 5xx, and transport failures. |
| `OPENAI_API_KEY` | empty | Optional; omit for INR 0.00 deterministic mode. |
| `OPENAI_PRIMARY_MODEL` | `gpt-6.2-sol` | Primary model ($2.00/$0.10/$10.00 per 1M tokens). |
| `OPENAI_ESCALATION_MODEL` | `gpt-6.3-astra` | Escalation model ($8.00/$0.40/$40.00 per 1M tokens). |
| `OPENAI_FAST_MODEL` | `gpt-6-luna` | Fast model ($0.10/$0.01/$0.50 per 1M tokens). |
| `ENABLE_ASTRA_ESCALATION` | `false` | Safety gate keeping expensive escalation disabled by default. |
| `MAX_LLM_SPEND_USD` | `5.00` | Hard DB-backed spend circuit breaker. |
| `USD_TO_INR` | `92.59` | Conversion factor for INR cost reporting. |
| `WHATSAPP_COST_PER_MSG_INR` | `0.115` | Meta WhatsApp India utility rate before 18% GST (~INR 0.136 incl. GST). |
| `WHATSAPP_GST_RATE` | `0.18` | GST applied to WhatsApp utility messages. |
| `VOICE_COST_PER_MIN_INR` | `0.80` | Exotel India local outbound voice benchmark rate. |
| `CRON_SECRET` | empty | Optional Bearer token required by `POST /api/ops/cron/sweep`. |
| `WEBHOOK_BASE_URL` | empty | Public HTTPS origin registered with `POST /v1/webhooks`. |
| `VOICE_PROVIDER` | `simulator` | Browser Web Speech/DTMF simulator by default; Twilio adapter optional. |
| `ALLOWED_ORIGINS` | `http://localhost:3000,http://127.0.0.1:3000` | Comma-separated CORS origins for local dev. |

## 5. Scheduled Sweep (Cron) Note

Because NDR follow-ups need a single reminder after silence and voice escalation for `attempt_no >= 2` non-responders, trigger `POST /api/ops/cron/sweep` externally every 15 to 30 minutes:

- **Cloud Run**: use Google Cloud Scheduler targeting `https://<SERVICE_URL>/api/ops/cron/sweep` with header `Authorization: Bearer <CRON_SECRET>`.
- **Vercel Hobby**: Hobby plan limits built-in Vercel Cron frequency to once daily, so use an external free scheduler (such as GitHub Actions schedule or cron-job.org) with `Authorization: Bearer <CRON_SECRET>` for 15-minute sweeps.

## 6. Post-Deploy Smoke Tests

Replace `BASE_URL` with your Cloud Run or Vercel URL:

```bash
BASE_URL="https://your-deployed-url"

# 1. Health & DB check (verify db_dialect is postgresql and is_ephemeral_db is false)
curl -sf "${BASE_URL}/api/health" | python3 -m json.tool

# 2. Hard-reload checks for all 4 frontend routes (expect HTTP 200)
for path in "/" "/chat/" "/brands/" "/analytics/"; do
  code=$(curl -s -o /dev/null -w "%{http_code}" "${BASE_URL}${path}")
  echo "${path} -> HTTP ${code}"
  test "$code" -eq 200
done

# 3. Missing API path must return HTTP 404 JSON, never index.html
curl -i -s "${BASE_URL}/api/does-not-exist" | head -n 10

# 4. Eval hook contract check (returns 200 with conversation_id using a fresh tenant key)
TENANT_JSON=$(curl -sf -X POST "https://d2fx6o52qv8n2b.cloudfront.net/v1/sandbox/tenants" \
  -H "Content-Type: application/json" -d '{"name":"smoke-check"}')
TMS_KEY=$(echo "$TENANT_JSON" | python3 -c "import sys,json; print(json.load(sys.stdin)['api_key'])")
AWB=$(curl -sf -X POST "https://d2fx6o52qv8n2b.cloudfront.net/v1/sandbox/ndr" \
  -H "Authorization: Bearer ${TMS_KEY}" -H "Content-Type: application/json" \
  -d '{"reason_code":"CUSTOMER_NOT_REACHABLE"}' | python3 -c "import sys,json; print(json.load(sys.stdin)['awb'])")

curl -sf -X POST "${BASE_URL}/api/eval/conversations" \
  -H "Content-Type: application/json" \
  -d "{\"awb\":\"${AWB}\",\"tms_api_key\":\"${TMS_KEY}\"}" | python3 -m json.tool

# 5. Eval scorecard endpoint
curl -sf "${BASE_URL}/api/ops/eval-report" | head -c 500
echo ""
```
