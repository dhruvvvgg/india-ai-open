# Dellivery NDR Rescue Pilot: Discovery Brief

## Problem & Business Context

About 18% of Dellivery's cash-on-delivery (COD) shipments fail on the first attempt, creating a non-delivery report (NDR). Dellivery's 40-person NDR desk in Gurugram works from a spreadsheet and reaches roughly 35% of affected customers, often after the courier has already marked the parcel for return-to-origin (RTO). Each RTO costs the brand INR 150 to 200 in two-way freight, and brands are leaving over RTO rates.

Across the 2,000-event pilot pack (`ndr_events.jsonl`), all shipments are COD with INR 1,852,500 at risk (average INR 926.25 per order). Notably, 50.75% (1,015 of 2,000) are already on `attempt_no=2`, leaving limited window before automatic return. Additionally, 30.65% (613 of 2,000) have a null `customer.preferred_language`, so the system must detect language from live replies across English, Hindi (Devanagari), Hinglish (Roman script), and Tamil.

## Users & Today's Workflow

- **Ritu Malhotra (Head of Last-Mile Operations):** Owns the 4-week pilot target, brand retention, and unit economics. Wants Friday visibility into rescued shipments and cost per rescue, noting that anything above INR 10 per rescued shipment requires a finance story.
- **Fatima (NDR Desk Lead, 40-person Gurugram team):** Manages angry or abusive customers, multilingual chats (north India Hinglish, UP/Bihar Hindi script, Tamil Nadu Tamil), incomplete addresses (house number, landmark, pincode), and manual follow-ups. Needs full desk visibility and instant takeover.
- **Karan (TMS Engineer):** Runs the legacy TMS sandbox. Reports paginated polling (50/page), dropped webhooks, a 30 req/min/key limit, transient 5xx failures, and a prior double-booking penalty when a vendor retried without `Idempotency-Key`.
- **D2C Brand Partners (10 pilot brands):** Bear INR 150 to 200 freight per RTO and strictly prohibit unauthorized discounts, refunds, or free-delivery promises.
- **COD Customers:** Receive outreach in their own language and script to confirm a delivery slot, correct an address, switch to prepaid, request RTO, or opt out via `STOP`.

Today, NDR events sit in spreadsheets until an agent dials the phone. Nearly two-thirds go unreached, reschedules happen after courier cutoffs, and unverified retries cause double-booked courier runs.

## Pilot Goals & Metrics

Target outcomes over 4 weeks:

- RTO rate on pilot brands down from 31% to below 24%.
- Re-attempt success above 70%.
- Median time to resolve under 2 hours (initial outreach within 30 minutes of failed attempt).
- Cost per rescued shipment under INR 10 (Ritu's finance threshold).

**Denominator clarification:** Since first-attempt failure is 18% of COD orders, a 31% RTO rate almost certainly measures NDR-to-RTO conversion (~5.58% of total COD orders: `18% x 31%`), not total COD orders. On a per-NDR cohort of 2,000 events, dropping from 31% to 24% (-7 pp) prevents 140 RTOs, saving INR 21,000 to 28,000 in freight. Confirm the exact pilot brand denominator with Ritu during Week 1.

## Unit Economics & Cost Separation

- **Verified Dec 2026 external rate cards:** Meta WhatsApp Business Platform India utility messages cost INR 0.115/msg before 18% GST (~INR 0.1357 incl. GST, effective 1 Oct 2026); inbound messages cost INR 0. Exotel India published local outbound voice reference is ~INR 0.80/min (national ~INR 1.15/min, 60-second pulse).
- **Deterministic Tier 0 routing:** INR 0.00 LLM cost for structured intents, opt-out detection, regex pincode checks, and confirmations.
- **Live OpenAI API cost (measured, USD/INR = 92.59, `$1.80` session cap):** Structured 300-convo live run hit 100% Tier 0 offload (`$0.00` LLM; INR `0.4549`/NDR, INR `0.7457`/actioned rescue at 61.0%, INR `1.0653`/delivered rescue at 42.7%). On the messy 15-case blind holdout (25% Tier 1 live), `gpt-6.2-sol` measured `$0.0124` (INR `0.0765`/NDR; blended INR `0.5314`/NDR, INR `0.8711`/actioned, INR `1.2445`/delivered) and `gpt-6-luna` measured `$0.0012` (INR `0.0073`/NDR; blended INR `0.4622`/NDR, INR `0.7577`/actioned, INR `1.0824`/delivered), both scoring 15/15.

## Scope vs Non-Scope

**In scope (pilot):**

- Reliable NDR ingestion via paginated polling plus webhook fast path, rate-limited at `<= 24 req/min` per key.
- Multilingual chat resolution (English, Hindi, Hinglish, Tamil) within 30 minutes.
- Write-back for reattempt (today to +3 days IST, no Sundays), address update (after 6-digit regex and `GET /v1/pincodes/{pincode}` check), COD-to-prepaid link echo, RTO on insistent refusal, and `STOP` opt-out.
- Reversible `PIIVault` masking customer name, phone, email, payment IDs, API keys, and flat/house numbers before LLM calls while keeping locality, landmark, city, and pincode parseable for extraction, plus global redaction of raw addresses and PII from application logs.
- Ops console showing every conversation, human takeover, SLA status, and rescue economics.
- Voice escalation adapter (simulator default plus TwiML Twilio adapter) for non-responders after one reminder.

**Out of scope (pilot):**

- Payment gateway collection or refunds (TMS issues `payment_link`; we only echo it).
- Promising refunds, discounts, or free delivery (strictly prohibited by brands).
- Multi-reminder outreach campaigns (capped at 1 reminder before human handoff).
- Courier route optimization or warehouse exception handling.

## Key Risks & Mitigations

1. **Double-booked re-attempts:** Durable `tms_actions` outbox stores `PENDING` before POST, reuses `Idempotency-Key`, and reconciles lost responses via `GET /v1/shipments/{awb}`.
2. **PII leakage to third-party AI:** `PIIVault` strips names, phones, emails, payment IDs, API keys, and flat/house numbers prior to LLM calls (preserving locality, landmark, city, and pincode for parsing). Application logs redact raw addresses and PII globally; TMS API keys are Fernet-encrypted at rest.
3. **Unserviceable or malformed pincodes:** Local `^\d{6}$` validation plus 24h `pincode_cache` blocks bad writes without wasting API quota.
4. **Compliance violations (STOP, promises, spam):** Deterministic `STOP` handler triggers `/opt-out` and halts outreach permanently; clause-scoped safety guard blocks refund/discount promises; reminder count is hard-capped at 1.
5. **Flaky TMS and dropped webhooks:** Polling remains primary; bounded retries honor `Retry-After` on 429 and backoff on 5xx; non-429 4xx fail fast.
6. **Abusive or insistent-refusal customers:** Polite close with zero write-back on abuse; immediate RTO without arguing on insistent refusal.
