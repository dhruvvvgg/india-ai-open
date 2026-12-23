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

- **Verified Dec 2026 external rate cards:** Meta WhatsApp India utility costs INR 0.115/msg excl. 18% GST (~INR 0.1357 incl., effective 1 Oct 2026); inbound is INR 0. Exotel local outbound voice is ~INR 0.80/min (national ~INR 1.15/min, 60s pulse).
- **Tier 0 routing:** INR 0.00 LLM cost for explicit opt-out, exact yes/no confirmations, and 5-digit pincodes.
- **Scenario economics (USD/INR = 92.59; 61.0% actioned, 70% delivered):** 300-case fixture replay (49 repeated templates) hit 100% Tier 0 (`$0.00` LLM; INR `0.4549`/NDR, `0.7457`/actioned, `1.0653`/delivered). Messy 15-case holdout (25% Tier 1): `gpt-6.2-sol` `$0.0124` (blended INR `0.5314`/NDR), `gpt-6-luna` `$0.0012` (`0.4622`/NDR). Frozen 45-case holdout (`b904480`, 98.9% Tier 1): `gpt-6.2-sol` scored `30/45` raw (`$0.1608`, 0 safety violations).

## Scope vs Non-Scope

**In scope:**

- Paginated polling plus webhooks (`POST /api/webhooks/tms`, `POST /api/jobs/poll-ndr`), capped at `<= 24 req/min` per key.
- Multilingual chat (English, Hindi, Hinglish, Tamil) in a WhatsApp-style simulator within 30 minutes.
- Write-back: reattempt (today to +3 days IST, no Sundays), address update (after 6-digit and pincode checks), prepaid link echo, RTO on refusal, and `STOP` opt-out.
- Reversible `PIIVault` masking known names, ASCII/Devanagari phones, emails, payment IDs, keys, and flat numbers (not arbitrary third-party NER), plus log/traceback redaction.
- Ops console: conversations, human takeover, SLA status, and metrics excluding unverified writes, `PREPAID_PENDING`, and address-only edits.
- Voice fallback: browser simulator plus unit-tested TwiML adapter (no live telephony calls).

**Out of scope:**

- Payment collection/refunds (TMS issues `payment_link`).
- Refund, discount, or free-delivery promises.
- Multi-reminder campaigns (hard-capped at 1 reminder).
- Route optimization or warehouse exceptions.

## Key Risks & Mitigations

1. **Double-booked re-attempts:** Atomic `version`/`action_seq` claim logs `IN_FLIGHT` before POST, reuses `Idempotency-Key`, and reconciles lost responses via timestamp-checked `GET`.
2. **PII leakage:** `PIIVault` masks known PII before LLM calls; logs/tracebacks scrub PII globally; TMS keys are Fernet-encrypted.
3. **Bad pincodes:** `^\d{6}$` regex plus 24h `pincode_cache`; transient outages never cache as unserviceable.
4. **Compliance:** Deterministic `STOP` triggers `/opt-out` permanently; clause-scoped guard blocks promises; max 1 reminder.
5. **Flaky TMS:** Polling fallback, 429 `Retry-After`, 5xx backoff within 20s budget; non-429 4xx fail fast.
6. **Abuse/refusal:** Polite close with zero writes on abuse; RTO on insistent refusal.
