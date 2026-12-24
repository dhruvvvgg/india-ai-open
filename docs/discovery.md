# Dellivery NDR Rescue Pilot: Discovery Brief

## Problem & Business Context

About 18% of Dellivery's cash-on-delivery (COD) orders fail on the first attempt. Today, a 40-person NDR desk in Gurugram works from spreadsheets and reaches roughly 35% of affected customers, often after the courier triggers return-to-origin (RTO). Each RTO costs the brand INR 150 to 200 in two-way freight.

Across the 2,000-event pilot pack (`ndr_events.jsonl`), all orders are COD with INR 1,852,500 at risk (INR 926.25 avg). Half (1,015; 50.75%) are already on `attempt_no=2`, and 613 (30.65%) have null `preferred_language`, requiring live detection across English, Hindi (Devanagari), Hinglish, and Tamil. COD at risk by reason code: `CUSTOMER_NOT_REACHABLE` n=757 (INR 690,343), `ADDRESS_ISSUE` n=462 (INR 435,088), `FUTURE_DELIVERY_REQUESTED` n=270 (INR 248,430), `CUSTOMER_REFUSED` n=266 (INR 245,934), and `COD_NOT_READY` n=245 (INR 232,705).

## Client Decision Table

| Stakeholder | Core Concern | Engineering Decision | Pilot Acceptance Test |
| :--- | :--- | :--- | :--- |
| **Ritu Malhotra** (Head of Last-Mile Ops) | RTO below 24%, >70% re-attempt success, <INR 10/rescue, zero surprise brand promises. | Track exact LLM spend (USD/INR cap), separate `actioned` vs `delivered` rescue, block refund/discount promises across 4 languages. | Weekly cohort scorecard confirms denominator, zero promise violations, and modeled cost under INR 10/rescue. |
| **Fatima** (NDR Desk Lead, 40 agents) | Angry/abusive customers, Hindi/Tamil script fidelity, incomplete addresses, and takeover speed. | Dynamic script mirroring, confirm-before-write, `Needs Attention` lane with owner/next action, instant human takeover pausing bot. | Desk agents clear `attempt_no=2` escalations with zero double-replies after takeover and >=95% script match. |
| **Karan** (TMS Engineer) | 30 RPM cap, 5xx spikes, dropped webhooks, and past double-booking penalty without idempotency. | DB sliding-window limiter (`<=24 RPM`), `pg_advisory_xact_lock`, durable `IN_FLIGHT` outbox reusing `Idempotency-Key`, polling catch-up. | Lost-response chaos test reconciles once with identical key; `NEEDS_RECONCILIATION` blocks blind retries. |

## Users & Pilot Goals

Additional users: **10 D2C brand partners** (enforcing per-brand tone, languages, and `allowed_actions`) and **COD customers** (rescheduling, fixing addresses, paying via UPI link, refusing, or sending `STOP`).

4-week targets: RTO rate from 31% to below 24%, re-attempt success above 70%, median resolve under 2 hours (first outreach within 30 minutes), and cost per rescued shipment under INR 10. **Denominator note:** Since first-attempt failure is 18% of COD orders, 31% likely measures NDR-to-RTO conversion (~5.58% of total COD orders: `18% x 31%`). Dropping 31% to 24% per 2,000 NDRs prevents 140 RTOs (INR 21,000 to 28,000 freight saved). Confirm the exact denominator with Ritu in Week 1.

## Unit Economics (Scenario Estimate)

- **Verified Dec 2026 rate cards:** Meta WhatsApp India utility INR 0.115/msg excl. 18% GST (~INR 0.1357 incl., effective 1 Oct 2026); inbound INR 0; Exotel outbound voice ~INR 0.80/min.
- **Scenario cost per modeled delivery:** **INR 1.84 to 2.07** under stated assumptions (INR 0.4549/NDR channel cost, 61.0% fixture action rate, 70% target delivery rate, measured Tier 1/Tier 0 LLM mix at USD/INR 92.59, excluding desk labor and cloud infra). Exact measured LLM spend per live run is tracked in `docs/generated/COST_ANALYSIS.md`.

## Scope vs Non-Scope

**In scope:** Webhook + paginated polling (`<=24 RPM`); WhatsApp-style simulator (English, Hindi, Hinglish, Tamil); TMS write-back (reattempt today to +3 IST excluding Sunday, address update after 6-digit + pincode check, prepaid link echo, RTO, `STOP` opt-out); reversible `PIIVault` masking known names, ASCII/Devanagari phones, emails, keys, and flat numbers (not open-domain NER) plus log/traceback redaction; Ops Console with takeover, `Needs Attention`, and honest metrics; browser voice simulator plus unit-tested TwiML handler (no live outbound telephony placed).

**Out of scope:** Payment collection or refunds, discount/free-delivery promises, >1 automated reminder, route optimization, and warehouse exceptions.

## Key Risks & Mitigations

1. **Double-booked re-attempts:** Atomic shipment lock (`version`, `action_seq`) claims `IN_FLIGHT` before POST, reuses `Idempotency-Key`, and blocks overlapping writes while `NEEDS_RECONCILIATION` is open.
2. **PII leakage:** `PIIVault` masks known PII before LLM calls; global log filters scrub tokens/phones/emails; tenant TMS keys are Fernet-encrypted.
3. **Bad pincodes:** Normalize Unicode/spaced pins, reject 5-digit codes locally, cache 24h; transient outages never cache as unserviceable.
4. **Compliance & abuse:** Clause-scoped `STOP` takes priority over paired actions; affirmative/future refund promises blocked; max 1 reminder; polite zero-write close on abuse.
5. **Flaky TMS:** 429 `Retry-After`, 5xx backoff within 20s sync budget (25s turn cap); non-429 4xx fail fast.

## Open Rollout Items (Before Live Production)

1. **Meta WhatsApp template approval & 24-hour session window:** Pre-approve localized utility templates for all 5 NDR opener reasons (and 1 reminder) in English, Hindi, and Tamil before switching off the web simulator; outside the 24-hour customer care window, outbound messages must use approved template IDs.
2. **DPDP Act consent & retention:** Record explicit opt-in/opt-out provenance per customer phone, publish data-retention TTL for transcripts and encrypted vaults, and wire automated purge jobs across Postgres and backups before onboarding full brand volume.
