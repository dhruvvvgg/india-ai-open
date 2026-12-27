# Architecture

Dellivery NDR Rescue is a single-origin web application and FastAPI service that handles failed cash-on-delivery (NDR) follow-ups across WhatsApp-style chat and outbound voice calls, writes confirmed outcomes back to the Dellivery Transport Management System (TMS), and exposes a live Operations Console.

## 1. System architecture

```mermaid
flowchart LR
    UI["Next.js Static Export (Ops Console, Chat & Voice Simulator)"] --> API["FastAPI Backend (Vercel sin1)"]
    Eval["Automated Grader (/api/eval/*)"] --> API
    Cron["Vercel Cron (/api/jobs/run-reminders)"] --> API

    subgraph Core["Hybrid NDR & Voice Engine"]
        API --> PII["PIIVault (Mask / Detokenize / Log Redact)"]
        PII --> Guard["Deterministic Safety Gates (STOP, Refund Block, IST Dates, Pincode)"]
        Guard --> LLM["OpenAI gpt-6.2-sol (Tier 1 Structured JSON)"]
        API --> Voice["Voice State Machine + gpt-4o-mini-tts (tts-1 / WAV Fallback)"]
    end

    Guard --> DB["Neon Postgres (ap-southeast-1, Pooled PgBouncer)"]
    LLM --> DB
    Voice --> DB
    Guard --> TMS["TMS Client (24 RPM Priority-Laned, Idempotent Outbox)"]
    TMS --> Sandbox["Dellivery Mock TMS Sandbox"]
```

- **Frontend:** Next.js 15 static export (`web/out`) served from the same origin across `/`, `/chat/`, `/brands/`, and `/analytics/`.
- **Backend:** FastAPI running in `sin1` (Singapore) next to Neon Postgres (`ap-southeast-1`), with `psycopg` v3 and `prepare_threshold=None` for PgBouncer transaction pooling.
- **Safety boundary:** Deterministic Python validators run both before and after `gpt-6.2-sol`. The model never calls TMS write endpoints directly.

## 2. Confirm-before-write and concurrency flow

```mermaid
sequenceDiagram
    participant C as Customer
    participant A as FastAPI Agent
    participant V as PIIVault
    participant G as Safety Gates & LLM
    participant D as Neon Postgres
    participant T as TMS API (24 RPM)

    C->>A: "kal subah bhej do" (or address / prepaid / RTO)
    A->>V: Mask phone, flat number, email, tokens
    V-->>A: Masked text + vault map
    A->>G: Check STOP, refund guard, IST Sunday rules, intent
    G-->>A: Propose action (no TMS write yet)
    A->>D: Save pending_action_json + pending_action_version
    A-->>C: Confirmation prompt (voice uses spoken wording)

    C->>A: "Yes" / "Haan" (bound to pending_action_version)
    A->>D: Short tx: pg_advisory_xact_lock + claim action_seq & Idempotency-Key
    D-->>A: Action claimed (IN_FLIGHT)
    A->>T: POST /v1/shipments/{awb}/... (Idempotency-Key)
    alt Response received
        T-->>A: 200 OK
        A->>D: Mark CONFIRMED + append timeline event
        A-->>C: Detokenized confirmation reply
    else Lost response / timeout
        A->>T: GET /v1/shipments/{awb} (reconcile state)
        A->>D: Mark CONFIRMED if verified, else NEEDS_RECONCILIATION
        A-->>C: Honest status reply (no blind retry)
    end
```

Idempotency keys are computed as `sha256("{tenant_key_hash}:{awb}:{conversation_id}:{action_seq}:{action_type}:{canonical_json(payload)}")`. A shipment locked in `IN_FLIGHT` or `NEEDS_RECONCILIATION` blocks any new write across all conversations for that tenant until reconciled.

## 3. Multi-turn voice state machine

```mermaid
stateDiagram-v2
    [*] --> CONNECTED: "POST /api/voice/calls"
    CONNECTED --> COMPLETED: "NEEDS_RECONCILIATION lock (immediate HANDOFF)"
    CONNECTED --> CONNECTED: "Mid-call confirmation (ended=false, outcome=null)"
    CONNECTED --> CONNECTED: "Repeat menu request"
    CONNECTED --> CONNECTED: "1st unclear / off-topic turn"
    CONNECTED --> COMPLETED: "2nd consecutive unclear turn (HANDOFF)"
    CONNECTED --> COMPLETED: "Spoken handoff / DTMF 0 (HANDOFF)"
    CONNECTED --> COMPLETED: "Spoken WhatsApp / DTMF 3 (WHATSAPP_LINK)"
    CONNECTED --> COMPLETED: "Confirmed REATTEMPT / ADDRESS_UPDATE / PREPAID_SWITCH / RTO / OPT_OUT"
    CONNECTED --> COMPLETED: "DTMF 1/2 (REATTEMPT) or DTMF 9 (OPT_OUT)"
    COMPLETED --> [*]
```

Every spoken turn runs `detect_language()` first so English-opener calls adapt immediately if the caller switches to Hinglish, Hindi Devanagari, or Tamil. Chat copy is converted to spoken phrasing (`likhein` to `bolein`, `Reply Yes` to `Say Yes`), rupee amounts become explicit English words (`INR 1199` to `one thousand one hundred ninety nine rupees`), and 6-digit pincodes and AWB tails are spaced out for TTS clarity.

## 4. Postgres data model

```mermaid
erDiagram
    NDR_EVENTS ||--o{ CONVERSATIONS : "tracks"
    CONVERSATIONS ||--o{ MESSAGES : "contains"
    CONVERSATIONS ||--o{ TIMELINE_EVENTS : "logs"
    CONVERSATIONS ||--o{ TMS_ACTIONS : "dispatches"
    CONVERSATIONS ||--o{ VOICE_CALLS : "places"

    NDR_EVENTS {
        int id PK
        string tenant_key_hash
        string awb
        string reason_code
        string brand
        string city
        string pincode
        float cod_amount
        int attempt_no
    }
    CONVERSATIONS {
        string id PK
        string tenant_key_hash
        string awb
        string language
        string status
        string outcome
        string pending_action_json
        int pending_action_version
        int action_seq
        int version
        bool opted_out
        bool taken_over
        bool is_eval
    }
    MESSAGES {
        int id PK
        string conversation_id FK
        string direction
        string role
        string channel
        string text
        string masked_text
    }
    TIMELINE_EVENTS {
        int id PK
        string conversation_id FK
        string awb
        string source
        string event_type
        string summary
    }
    TMS_ACTIONS {
        int id PK
        string conversation_id FK
        string awb
        string action_type
        int action_seq
        string idempotency_key UK
        string status
    }
    VOICE_CALLS {
        string id PK
        string conversation_id FK
        string awb
        string provider
        string language
        string status
        string outcome
        int duration_sec
    }
    BRAND_CONFIGS {
        string brand PK
        string tone
        float voice_min_cod_inr
        bool voice_fallback_enabled
        string allowed_actions_json
        string languages_json
    }
    LLM_USAGE_LOG {
        int id PK
        string conversation_id
        string model
        int prompt_tokens
        int cached_tokens
        int completion_tokens
        int reasoning_tokens
        float cost_usd
        float cost_inr
    }
```

- **Isolation:** `NDREvent` enforces `UniqueConstraint("tenant_key_hash", "awb")` so parallel eval tenants testing the same AWB never collide. Eval runs write with `is_eval=True` and are excluded from `/api/ops/metrics` unless `include_eval=true`.
- **Advisory locks:** Postgres uses transaction-scoped `pg_advisory_xact_lock` inside short transactions so PgBouncer transaction pooling never leaks session locks.

## 5. Engineering trade-offs

| Decision | Chosen approach | Rejected alternative | Why |
| --- | --- | --- | --- |
| Intent & safety execution | Hybrid: deterministic gates before and after `gpt-6.2-sol` | Pure LLM tool-calling | Keeps `STOP` opt-out, Sunday IST rules, pincode serviceability, and refund blocking deterministic even under prompt injection or LLM outage. |
| Locking & rate limiting | Postgres `pg_advisory_xact_lock` + `tms_rate_hits` table (16 background / 8 live RPM) | External Redis cluster | Avoids an extra managed service and keeps atomic outbox claims and rate-limit admission inside one ACID database. |
| Speech synthesis (TTS) | `gpt-4o-mini-tts` (`coral`) -> `tts-1` (`alloy`) -> offline WAV fallback + SHA-256 cache | Single external TTS vendor | Removes single-provider downtime risk, avoids extra vendor keys, and reports the exact model via `X-TTS-Model`. |
| Live console access | Open read-only UI + fail-closed `OPS_ADMIN_TOKEN` on writes (`PUT /api/ops/brands/{brand}`, `?unmask=true`, cron) | Full login wall on all pages | Reviewers can inspect all 4 routes immediately in incognito mode while privileged mutations stay protected. |
