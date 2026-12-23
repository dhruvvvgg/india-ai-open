"""Startup demo seed data (8 realistic NDRs) so Ops Console is never empty for reviewers."""

from __future__ import annotations

import logging
from datetime import timedelta

from sqlalchemy.orm import Session

from .agent import start_conversation
from .config import now_utc
from .db import Conversation, Message, NDREvent, TMSAction, TimelineEvent, json_dumps
from .tms_client import compute_idempotency_key

logger = logging.getLogger("dellivery.seed")


def seed_demo_conversations(session: Session) -> int:
    """Seed 8 clearly labeled demo NDRs when non-eval conversation count is 0."""
    existing_non_eval = (
        session.query(Conversation)
        .filter(Conversation.is_eval.is_(False))
        .count()
    )
    if existing_non_eval > 0:
        return 0

    now = now_utc()
    specs = [
        {
            "awb": "DEMO-1001",
            "brand": "boAt",
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "courier_remark": "Phone switched off on 2nd attempt",
            "attempt_no": 2,
            "cod_amount": 1499.0,
            "city": "Bengaluru",
            "pincode": "560038",
            "line1": "Flat 402, Indiranagar 100ft Rd",
            "landmark": "Near Metro Station",
            "name": "Aarav Menon",
            "phone": "9000000101",
            "language": "en",
            "target_status": "OPEN",
            "customer_reply": "Missed the call, I will be home tomorrow evening.",
            "agent_reply": "Please confirm: should I schedule your delivery for tomorrow in the evening (4-8 PM)? Reply Yes to confirm or No to change.",
        },
        {
            "awb": "DEMO-1002",
            "brand": "Snitch",
            "reason_code": "ADDRESS_ISSUE",
            "courier_remark": "Pincode mismatch reported by rider",
            "attempt_no": 2,
            "cod_amount": 1199.0,
            "city": "Pune",
            "pincode": "411021",
            "line1": "205 Baner Plaza",
            "landmark": "Near DMart",
            "name": "Rohan Kulkarni",
            "phone": "9000000102",
            "language": "hinglish",
            "target_status": "RESOLVED",
            "outcome": "ADDRESS_UPDATE",
            "action_type": "address",
            "action_status": "DEMO_SIMULATED",
            "customer_reply": "205 Baner Plaza, DMart ke samne, 411021",
            "agent_reply": "Demo simulation: address updated locally with pincode 411021 (no live TMS key bound).",
        },
        {
            "awb": "DEMO-1003",
            "brand": "Mamaearth",
            "reason_code": "FUTURE_DELIVERY_REQUESTED",
            "courier_remark": "Customer asked for next-day delivery",
            "attempt_no": 1,
            "cod_amount": 749.0,
            "city": "Lucknow",
            "pincode": "226010",
            "line1": "22 Gomti Nagar Extension",
            "landmark": "Near Reliance Fresh",
            "name": "Priya Verma",
            "phone": "9000000103",
            "language": "hi",
            "target_status": "RESOLVED",
            "outcome": "REATTEMPT",
            "action_type": "reattempt",
            "action_status": "DEMO_SIMULATED",
            "customer_reply": "कल सुबह डिलीवरी कर दीजिए।",
            "agent_reply": "धन्यवाद। डेमो सिमुलेशन में आपकी डिलीवरी कल सुबह के लिए दर्ज की गई है।",
        },
        {
            "awb": "DEMO-1004",
            "brand": "Lenskart Lite",
            "reason_code": "COD_NOT_READY",
            "courier_remark": "Customer did not have cash ready",
            "attempt_no": 2,
            "cod_amount": 1850.0,
            "city": "Chennai",
            "pincode": "600020",
            "line1": "14 Adyar Main Road",
            "landmark": "Near Bus Stand",
            "name": "Karthik Subramanian",
            "phone": "9000000104",
            "language": "ta",
            "target_status": "OPEN",
            "outcome": "PREPAID_PENDING",
            "action_type": "payment_mode",
            "action_status": "DEMO_SIMULATED",
            "customer_reply": "பணம் இல்லை, ஆன்லைன் பேமெண்ட் இணைப்பு அனுப்பவும்.",
            "agent_reply": "நன்றி. டெமோ முறை: https://pay.dellivery.example/DEMO-1004 (உண்மையான கட்டணம் இல்லை).",
            "payment_link": "https://pay.dellivery.example/DEMO-1004",
        },
        {
            "awb": "DEMO-1005",
            "brand": "The Souled Store",
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "courier_remark": "No reply after reminder",
            "attempt_no": 2,
            "cod_amount": 1299.0,
            "city": "Mumbai",
            "pincode": "400021",
            "line1": "204 Nariman Point Residency",
            "landmark": "Near Station Road",
            "name": "Neha Shah",
            "phone": "9000000105",
            "language": "en",
            "target_status": "NEEDS_OPS",
            "outcome": "NO_REPLY",
            "reminder_count": 1,
            "voice_queued": True,
        },
        {
            "awb": "DEMO-1006",
            "brand": "Bewakoof",
            "reason_code": "CUSTOMER_REFUSED",
            "courier_remark": "Customer says not ordered",
            "attempt_no": 1,
            "cod_amount": 699.0,
            "city": "Delhi",
            "pincode": "110016",
            "line1": "B-17 Green Park",
            "landmark": "Near SBI ATM",
            "name": "Vikram Gill",
            "phone": "9000000106",
            "language": "hinglish",
            "target_status": "RTO_CONFIRMED",
            "outcome": "RTO",
            "action_type": "rto",
            "action_status": "DEMO_SIMULATED",
            "customer_reply": "Maine order hi nahi kiya, cancel kar do.",
            "agent_reply": "Demo simulation: order RTO_CONFIRMED ke roop mein mark kiya gaya.",
        },
        {
            "awb": "DEMO-1007",
            "brand": "Wakefit",
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "courier_remark": "Customer opted out",
            "attempt_no": 1,
            "cod_amount": 2499.0,
            "city": "Hyderabad",
            "pincode": "500032",
            "line1": "12 Gachibowli Enclave",
            "landmark": "Near Apollo Pharmacy",
            "name": "Suresh Reddy",
            "phone": "9000000107",
            "language": "en",
            "target_status": "OPTED_OUT",
            "outcome": "OPT_OUT",
            "opted_out": True,
            "customer_reply": "STOP",
            "agent_reply": "You have been opted out of further automated messages for this shipment.",
        },
        {
            "awb": "DEMO-1008",
            "brand": "Sugar Cosmetics",
            "reason_code": "FUTURE_DELIVERY_REQUESTED",
            "courier_remark": "Timeout waiting for TMS write response",
            "attempt_no": 2,
            "cod_amount": 949.0,
            "city": "Jaipur",
            "pincode": "302017",
            "line1": "45 Malviya Nagar",
            "landmark": "Near Gaurav Tower",
            "name": "Meera Joshi",
            "phone": "9000000108",
            "language": "hinglish",
            "target_status": "NEEDS_OPS",
            "outcome": "NEEDS_RECONCILIATION",
            "action_type": "reattempt",
            "action_status": "NEEDS_RECONCILIATION",
            "customer_reply": "Kal dopahar bhej do, confirm.",
            "agent_reply": "Main aapke order DEMO-1008 ke update ka status verify kar raha hoon. Double booking avoid karne ke liye ise ops team ko flag kar diya hai.",
        },
    ]

    created = 0
    for idx, sp in enumerate(specs):
        ts = now - timedelta(minutes=30 * (len(specs) - idx))
        ndr = NDREvent(
            ndr_id=f"NDR-SEED-{idx+1}",
            awb=sp["awb"],
            brand=sp["brand"],
            reason_code=sp["reason_code"],
            courier_remark=sp["courier_remark"],
            attempt_no=sp["attempt_no"],
            attempted_at=ts,
            payment_mode="COD",
            cod_amount=sp["cod_amount"],
            customer_name=sp["name"],
            customer_phone=sp["phone"],
            preferred_language=sp["language"],
            address_line1=sp["line1"],
            address_landmark=sp["landmark"],
            address_city=sp["city"],
            address_pincode=sp["pincode"],
            items_json=json_dumps([{"sku": f"DEMO-SKU-{idx+1}", "name": "Demo Item", "qty": 1}]),
            raw_json=json_dumps({"awb": sp["awb"], "demo": True}),
            source="demo",
            is_eval=False,
            tenant_key_hash="",
            created_at=ts,
            updated_at=ts,
        )
        session.add(ndr)
        session.flush()

        res = start_conversation(session, ndr, is_eval=False, source="demo", reference_utc=ts)
        conv = session.get(Conversation, res["conversation_id"])
        assert conv is not None

        if sp.get("customer_reply"):
            session.add(
                Message(
                    conversation_id=conv.id,
                    direction="inbound",
                    role="customer",
                    channel="whatsapp",
                    text=sp["customer_reply"],
                    masked_text=sp["customer_reply"],
                    language=sp["language"],
                    created_at=ts + timedelta(minutes=4),
                )
            )
        if sp.get("agent_reply"):
            session.add(
                Message(
                    conversation_id=conv.id,
                    direction="outbound",
                    role="agent",
                    channel="whatsapp",
                    text=sp["agent_reply"],
                    masked_text=sp["agent_reply"],
                    language=sp["language"],
                    created_at=ts + timedelta(minutes=5),
                )
            )

        conv.status = sp["target_status"]
        conv.outcome = sp.get("outcome")
        conv.opted_out = bool(sp.get("opted_out", False))
        conv.voice_queued = bool(sp.get("voice_queued", False))
        conv.reminder_count = int(sp.get("reminder_count", 0))
        conv.payment_link = sp.get("payment_link")
        if conv.status in ("RESOLVED", "RTO_CONFIRMED", "OPTED_OUT"):
            conv.resolved_at = ts + timedelta(minutes=6)
            conv.state = "CLOSED"
        elif conv.status == "NEEDS_OPS":
            conv.state = "CLOSED"

        if sp.get("action_type"):
            payload = {"demo": True, "action": sp["action_type"]}
            idem_key = compute_idempotency_key(
                "demo",
                conv.awb,
                sp["action_type"],
                payload,
                conversation_id=conv.id,
                action_seq=1,
            )
            conv.action_seq = 1
            session.add(
                TMSAction(
                    conversation_id=conv.id,
                    awb=conv.awb,
                    action_type=sp["action_type"],
                    action_seq=1,
                    idempotency_key=idem_key,
                    status=sp["action_status"],
                    request_json=json_dumps(payload),
                    response_json=json_dumps({"demo_mode": True, "status": sp["action_status"]}),
                    attempts=1 if sp["action_status"] == "NEEDS_RECONCILIATION" else 0,
                    error_message="Simulated lost response requiring reconciliation"
                    if sp["action_status"] == "NEEDS_RECONCILIATION"
                    else None,
                    tenant_key_hash="demo",
                    created_at=ts + timedelta(minutes=5),
                    updated_at=ts + timedelta(minutes=5),
                )
            )

        if sp.get("action_status") == "NEEDS_RECONCILIATION":
            session.add(
                TimelineEvent(
                    conversation_id=conv.id,
                    awb=conv.awb,
                    source="local",
                    event_type="TMS_NEEDS_RECONCILIATION",
                    summary="Demo example: ambiguous write outcome flagged for ops reconciliation",
                    payload_json=json_dumps({"demo": True}),
                    occurred_at=ts + timedelta(minutes=5),
                )
            )

        created += 1

    session.commit()
    logger.info("Seeded %d demo NDR conversations", created)
    return created
