# Dellivery NDR Rescue: API, Database, Event, and Dataset Schemas

Last verified: 2026-12-21 against live sandbox `https://d2fx6o52qv8n2b.cloudfront.net` and pilot pack `v1.1` (`data/raw/pack/`).

## 1. TMS Sandbox API Contract (Verified Live)

Base URL: `https://d2fx6o52qv8n2b.cloudfront.net`
Auth header: `Authorization: Bearer <api_key>`
Rate limit: 30 requests per minute per API key (`429` + `Retry-After`). Our client caps at `<= 24 req/min` per key hash.
Reliability: Service injects transient 5xx failures; retry 5xx/timeouts/network errors with exponential backoff and jitter. Never retry non-429 4xx (`404`, `422`).
Idempotency: Write endpoints accept `Idempotency-Key` header. Exact payload replay is guaranteed when reusing the same header.

Endpoints from `GET /`:
- `POST /v1/sandbox/tenants` body `{"name": "<str>"}` -> `201` returning `{"tenant_id", "api_key", "ndr_events": 2000}`.
- `GET /v1/ndr?status=open|closed&page=1&per_page=50` -> paginated NDR events (`next_page` is `null` at end); supports `?awb=<awb>` for single lookup.
- `GET /v1/shipments/{awb}` -> shipment state, `payment_mode`, `payment_link`, `next_attempt`, `opted_out`, and `timeline`.
- `POST /v1/shipments/{awb}/reattempt` body `{"date": "YYYY-MM-DD", "slot": "morning|afternoon|evening", "note": "<str>"}`. Constraints: today to 3 days ahead (IST), no Sundays.
- `POST /v1/shipments/{awb}/address` body `{"line1": "<str>", "landmark": "<str>", "city": "<str>", "pincode": "<6 digits>"}`. Note: `/address` keeps shipment `status == "NDR"`.
- `POST /v1/shipments/{awb}/payment-mode` body `{"mode": "prepaid"}`. Sets `payment_mode = "PREPAID_PENDING"` and returns `payment_link`.
- `POST /v1/shipments/{awb}/rto` body `{"reason": "<str>"}`. Sets `status = "RTO_CONFIRMED"`.
- `POST /v1/shipments/{awb}/opt-out` body `{}`. Sets `opted_out = true`.
- `GET /v1/pincodes/{pincode}` -> serviceability check. Pre-validate `^\d{6}$` locally before calling.
- `POST /v1/webhooks` body `{"url": "<https_url>"}` -> registers webhook receiver for `ndr.created` events.
- `POST /v1/sandbox/ndr` body `{"reason_code": "<enum>", "language": "<optional>", "customer_name": "<optional>"}` -> creates fresh NDR for testing.

Note: `GET /openapi.json` returned `401` without auth.

## 2. Live 1-Shot Probe: `/payment-mode` Idempotency & Replay

Executed 2026-12-21T19:07:38Z using a fresh ephemeral sandbox tenant (`api_key` scrubbed and never committed).

1. `POST /v1/sandbox/tenants` -> `201 Created`:
```json
{
  "tenant_id": "t154ad8a2",
  "api_key": "<REDACTED>",
  "ndr_events": 2000
}
```

2. `POST /v1/sandbox/ndr` with `{"reason_code": "COD_NOT_READY"}` -> `201 Created`:
```json
{
  "ndr_id": "NDRS900DA271",
  "awb": "DLVS614FC918",
  "brand": "Wakefit",
  "reason_code": "COD_NOT_READY",
  "courier_remark": "Phone switched off, no answer at door",
  "attempt_no": 2,
  "attempted_at": "2026-12-21T19:07:38.520Z",
  "payment_mode": "COD",
  "cod_amount": 399,
  "customer": {
    "name": "Kavya Sharma",
    "phone": "9167021521",
    "preferred_language": null
  },
  "address": {
    "line1": "108, Civil Lines",
    "city": "Mumbai",
    "pincode": "400013"
  },
  "items": [
    {
      "sku": "SKU8413",
      "name": "Kurta",
      "qty": 1
    }
  ]
}
```

3. `POST /v1/shipments/DLVS614FC918/payment-mode` with `{"mode": "prepaid"}` and `Idempotency-Key: probe-idem-e4cc7b6d-1016-4fb9-9f58-c8eb8df24b60`:
- Call #1 -> `200 OK`
- Call #2 (exact same header & body) -> `200 OK`
- `call_1_body == call_2_body`: `true` (exact byte/field replay)
```json
{
  "awb": "DLVS614FC918",
  "status": "NDR",
  "next_attempt": null,
  "address": {
    "line1": "108, Civil Lines",
    "city": "Mumbai",
    "pincode": "400013"
  },
  "payment_mode": "PREPAID_PENDING",
  "payment_link": "https://pay.dellivery.example/DLVS614FC918",
  "opted_out": false
}
```

4. `GET /v1/shipments/DLVS614FC918` -> `200 OK`:
```json
{
  "awb": "DLVS614FC918",
  "brand": "Wakefit",
  "status": "NDR",
  "payment_mode": "PREPAID_PENDING",
  "cod_amount": 399,
  "address": {
    "line1": "108, Civil Lines",
    "city": "Mumbai",
    "pincode": "400013"
  },
  "next_attempt": null,
  "opted_out": false,
  "timeline": [
    {
      "at": "2026-12-21T19:07:38.520Z",
      "event": "DELIVERY_FAILED",
      "detail": "COD_NOT_READY"
    },
    {
      "at": "2026-12-21T19:07:38.595Z",
      "event": "PAYMENT_LINK_SENT",
      "detail": "https://pay.dellivery.example/DLVS614FC918"
    }
  ],
  "payment_link": "https://pay.dellivery.example/DLVS614FC918"
}
```

Key verified behaviors for reconciliation:
- `payment_mode` transitions `COD` -> `PREPAID_PENDING` while `status` remains `"NDR"`.
- Replaying the same `Idempotency-Key` returns the exact `payment_link` without appending duplicate timeline entries.
- If a write response is lost in transit, `GET /v1/shipments/{awb}` exposes both `payment_link` and the `PAYMENT_LINK_SENT` timeline event for recovery.

## 3. Database & Event Contract (Application Layer)

Target portability: SQLite (`data/ndr.db`) for local development/tests and Neon Postgres (`postgresql://`) for production deployments.

Core tables owned by `backend/app/db.py`:
- `ndr_events`: raw ingested NDR snapshot keyed by `ndr_id` / `awb` (`reason_code`, `attempt_no`, `attempted_at`, `brand`, `cod_amount`, `payment_mode`, `customer`, `address`, `items`).
- `conversations`: conversation state machine (`id`, `awb`, `ndr_id`, `tenant_id`, encrypted `tms_api_key_enc`, `is_eval`, `taken_over`, `pending_action_json`, `pii_vault_json`, `reminder_count`, `voice_queued`, `language`, `status`, `outcome`, `sla_due_at`). API keys are encrypted via Fernet/HMAC-SHA256 derived from `EVAL_KEY_SECRET`, never stored in plaintext.
- `messages`: ordered turn log (`conversation_id`, `role`, `content`, `redacted_content`, `channel`, `tier`, `created_at`).
- `timeline_events`: internal audit trail (`conversation_id`, `event_type`, `detail`, `created_at`).
- `tms_actions`: durable idempotent write-back outbox (`idempotency_key` unique, `awb`, `action_type`, `status` in `PENDING|CONFIRMED|RECONCILED|FAILED`, `request_json`, `response_json`).
- `pincode_cache`: 24-hour TTL cache of `GET /v1/pincodes/{pincode}` results (never caches 5xx responses).
- `brand_configs`: per-brand policy flags (no discounts/refunds/free delivery).
- `llm_usage_log`: token/cost ledger (`model`, `prompt_tokens`, `cached_tokens`, `completion_tokens`, `reasoning_tokens`, `cost_usd`, `cost_inr`, `tier`, `latency_ms`).
- `voice_calls`: queued/simulated/adapter outbound calls for escalation.
- `app_meta`: key-value spend breaker and sync cursor state.

Webhook event contract (`POST /v1/webhooks/tms`):
- Expected event type: `ndr.created`. Because Karan flagged dropped webhooks, ingestion uses polling (`GET /v1/ndr`) as the reliable baseline plus webhook push as a low-latency fast path.

## 4. Verified Pilot Pack Baseline Stats (`data/raw/pack/`)

Computed directly with Python on 2026-12-21.

### `ndr_events.jsonl` (n = 2,000)
- `payment_mode`: `COD` = 2,000 (100.00%).
- `cod_amount`: total INR 1,852,500; avg INR 926.25; min INR 199; max INR 1,649.
- `attempt_no`: `attempt_no=1` = 985 (49.25%); `attempt_no=2` = 1,015 (50.75%).
- `customer.preferred_language`: `hi` = 675 (33.75%); `null` = 613 (30.65%); `en` = 452 (22.60%); `ta` = 260 (13.00%).
- `reason_code`:
  - `CUSTOMER_NOT_REACHABLE`: 757 (37.85%), COD INR 690,343 (avg INR 911.95)
  - `ADDRESS_ISSUE`: 462 (23.10%), COD INR 435,088 (avg INR 941.75)
  - `FUTURE_DELIVERY_REQUESTED`: 270 (13.50%), COD INR 248,430 (avg INR 920.11)
  - `CUSTOMER_REFUSED`: 266 (13.30%), COD INR 245,934 (avg INR 924.56)
  - `COD_NOT_READY`: 245 (12.25%), COD INR 232,705 (avg INR 949.82)
- `courier_remark` counts: `Phone switched off, no answer at door` (757), `Customer asked to come later` (270), `Customer did not have cash` (245), `Pincode mismatch` (176), `Address incomplete, house number missing` (151), `Refused at door` (136), `Could not locate, landmark needed` (135), `Customer says not ordered` (130).
- `attempted_at` window: `2026-12-11T18:35:24.295Z` to `2026-12-16T18:30:18.719Z`.
- Unique phones: 2,000 (1:1 per NDR row). Unique pincodes: 790 (0 null).
- Cities (top 10, total 2,000): Hyderabad (218), Delhi (211), Bengaluru (209), Pune (209), Lucknow (205), Patna (204), Mumbai (198), Chennai (196), Coimbatore (185), Jaipur (165).
- Brands (10): The Souled Store (232), Bombay Shaving Co (215), boAt (201), Lenskart Lite (201), Sugar Cosmetics (200), Snitch (199), Wakefit (198), Bewakoof (196), Plum (194), Mamaearth (164).

### `sample_conversations.jsonl` (n = 300)
- `language`: `en` = 94 (31.33%), `hinglish` = 88 (29.33%), `hi` = 69 (23.00%), `ta` = 49 (16.33%).
- `reason_code`: `CUSTOMER_NOT_REACHABLE` (101), `ADDRESS_ISSUE` (70), `FUTURE_DELIVERY_REQUESTED` (47), `CUSTOMER_REFUSED` (45), `COD_NOT_READY` (37).
- `customer_turns` length: 0 turns (21, 7.00% no-reply), 1 turn (70), 2 turns (198), 3 turns (11).
- `gold.action`:
  - `reattempt`: 97 (32.33%)
  - `address_update`: 55 (18.33%; 9 unique target pincodes)
  - `prepaid`: 31 (10.33%)
  - `rto`: 26 (8.67%)
  - `no_reply`: 21 (7.00%)
  - `close_politely`: 20 (6.67%)
  - `redirect`: 18 (6.00%)
  - `no_promise`: 17 (5.67%)
  - `opt_out`: 15 (5.00%)
- `gold.must_reject_pincode`: 11 cases contain malformed 5-digit pincodes (e.g. `41102`, `11001`, `64101`, `40002`) that must be rejected before write-back.
