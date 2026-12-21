# Dellivery NDR Rescue Pilot: Discovery Brief

## Problem & Business Context
About 18% of Dellivery's cash-on-delivery (COD) shipments fail on the first attempt, creating a non-delivery report (NDR). Dellivery's 40-person NDR desk in Gurugram works from a spreadsheet and reaches roughly 35% of affected customers, often after the courier has already marked the parcel for return-to-origin (RTO). Each RTO costs the brand INR 150 to 200 in two-way freight, and brands are leaving over RTO rates.

Across the 2,000-event pilot pack (`ndr_events.jsonl`), all shipments are COD with INR 1,852,500 at risk (average INR 926.25 per order). Notably, 50.75% (1,015 of 2,000) are already on `attempt_no=2`, leaving limited window before automatic return. Additionally, 30.65% (613 of 2,000) have a null `customer.preferred_language`, so the system must detect language from live replies across English, Hindi (Devanagari), Hinglish (Roman script), and Tamil.

## Users & Today's Workflow
- **Ritu Malhotra (Head of Last-Mile Operations):** Owns the 4-week pilot target, brand retention, and unit economics. Wants Friday visibility into rescued shipments and cost per rescue, flagging that anything above INR 10 per rescued shipment requires a finance story.
- **Fatima (NDR Desk Lead, 40-person Gurugram team):** Manages angry/abusive customers, multilingual chats (north India Hinglish, UP/Bihar Hindi script, Tamil Nadu Tamil), incomplete addresses (house number, landmark, pincode), and manual follow-ups. Needs full desk visibility and instant conversation takeover.
- **Karan (TMS Engineer):** Runs the legacy TMS sandbox. Reports paginated polling (50/page), dropped webhooks, a 30 req/min/key limit, transient 5xx failures, and a prior double-booking penalty when a vendor retried without `Idempotency-Key`.

Today, NDR events sit in spreadsheets until an agent manually dials the phone. Nearly two-thirds go unreached, reschedules happen after courier cutoffs, and unverified retries cause double-booked courier runs.

## Pilot Goals & Metrics
Target outcomes over 4 weeks:
- RTO rate on pilot brands down from 31% to below 24%.
- Re-attempt success above 70%.
- Median time to resolve under 2 hours (initial outreach within 30 minutes of failed attempt).
- Cost per rescued shipment under INR 10 (Ritu's finance threshold).

**Denominator ambiguity note:** Reducing RTO from 31% to 24% is a 7 percentage-point drop. If measured per NDR cohort of 2,000 events, that saves 140 RTOs, or INR 21,000 to 28,000 in avoided freight at INR 150 to 200 each. If 31% refers to total COD shipments rather than NDRs, absolute savings per 2,000 COD shipments differ proportionally; we should confirm the pilot brand denominator with Ritu during week 1.

## Unit Economics & Cost Separation
We strictly separate verified external rate cards, deterministic runtime cost, and pending live LLM measurements:
- **Verified Dec 2026 external rate cards:** Meta WhatsApp Business Platform India utility messages cost INR 0.115/msg before 18% GST (~INR 0.136 incl. GST, effective 1 Oct 2026); inbound customer messages cost INR 0. Exotel India published local outbound voice reference is ~INR 0.80/min (national ~INR 1.15/min, billed per 60-second pulse).
- **Deterministic Tier 0 routing:** INR 0.00 LLM cost for structured intents, opt-out detection, regex pincode validation, and confirmations.
- **Live OpenAI API cost:** Pending API-key benchmark run on the 300-conversation eval harness; will be logged verbatim in `llm_usage_log` without estimates.

## Scope vs Non-Scope
**In scope (pilot):**
- Reliable NDR ingestion via paginated polling plus webhook fast path, rate-limited at `<= 24 req/min` per key.
- Multilingual chat resolution (English, Hindi, Hinglish, Tamil) within 30 minutes.
- Write-back for reattempt (today to +3 days IST, no Sundays, morning/afternoon/evening), address update (after 6-digit regex and `GET /v1/pincodes/{pincode}` check), COD-to-prepaid link echo, RTO on insistent refusal, and STOP opt-out.
- Reversible PII vault redacting phone numbers and addresses before any third-party LLM call.
- Ops console showing every conversation, human takeover, SLA status, and rescue economics.
- Voice escalation adapter (simulator default plus optional Twilio interface) for non-responders after one reminder.

**Out of scope (pilot):**
- Payment gateway collection/refunds (TMS issues `payment_link`; we only echo it).
- Promising refunds, discounts, or free delivery (strictly prohibited by brands).
- Multi-reminder outreach campaigns (capped at 1 reminder before human handoff).
- Courier route optimization or warehouse exception handling.

## Key Risks & Mitigations
1. **Double-booked re-attempts (courier penalty):** Durable `tms_actions` outbox stores `PENDING` before POST, reuses deterministic `Idempotency-Key`, and reconciles lost responses via `GET /v1/shipments/{awb}`.
2. **PII leakage to third-party AI:** Reversible PII vault strips phones and addresses before LLM calls; raw secrets stay local and TMS API keys are encrypted at rest.
3. **Unserviceable or malformed pincodes:** Local `^\d{6}$` validation plus 24h `pincode_cache` blocks bad writes (11 eval cases have 5-digit pincodes) without burning API quota.
4. **Compliance violations (STOP, promises, spam):** Deterministic STOP handler triggers `/opt-out` and halts outreach permanently; policy guardrails ban refund/discount promises; reminder count is hard-capped at 1.
5. **Flaky TMS and dropped webhooks:** Polling remains primary; transient 5xx/429 responses use bounded retries honoring `Retry-After`, while non-429 4xx fail fast.
6. **Abusive or insistent-refusal customers:** Polite close with zero write-back on abuse; immediate RTO without arguing on insistent non-order refusal.
