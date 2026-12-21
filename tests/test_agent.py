"""Comprehensive tests for the finite-state NDR orchestrator (agent.py)."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import httpx

from app.agent import (
    handle_customer_message,
    handle_reminder,
    handle_voice_input,
    start_conversation,
)
from app.config import IST
from app.db import Conversation, configure_database, get_session_factory
from app.tms_client import TMSClient


def _setup_db():
    configure_database("sqlite:///:memory:", create_tables=True)
    return get_session_factory()


def _make_mock_tms(sf, *, unserviceable_pins: set[str] | None = None, payment_link: str = "https://pay.dellivery.example/TEST123"):
    calls: list[tuple[str, str, dict]] = []
    unserv = unserviceable_pins or set()

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = json.loads(request.content.decode("utf-8")) if request.content else {}
        calls.append((request.method, path, body))

        if request.method == "GET" and path.startswith("/v1/pincodes/"):
            pin = path.rsplit("/", 1)[-1]
            if pin in unserv:
                return httpx.Response(200, json={"pincode": pin, "serviceable": False})
            return httpx.Response(200, json={"pincode": pin, "serviceable": True, "city": "Mumbai", "state": "MH"})

        if request.method == "POST" and path.endswith("/reattempt"):
            return httpx.Response(200, json={"status": "REATTEMPT_SCHEDULED", "next_attempt": body})
        if request.method == "POST" and path.endswith("/address"):
            return httpx.Response(200, json={"status": "NDR", "address": body})
        if request.method == "POST" and path.endswith("/payment-mode"):
            return httpx.Response(200, json={"status": "NDR", "payment_mode": "PREPAID_PENDING", "payment_link": payment_link})
        if request.method == "POST" and path.endswith("/rto"):
            return httpx.Response(200, json={"status": "RTO_CONFIRMED"})
        if request.method == "POST" and path.endswith("/opt-out"):
            return httpx.Response(200, json={"opted_out": True})
        return httpx.Response(404, json={"error": "not found"})

    client = TMSClient(
        api_key="tms_agent_test_key_12345",
        base_url="https://mock.tms.local",
        session_factory=sf,
        transport=httpx.MockTransport(handler),
    )
    return client, calls


def _sample_ndr(
    awb: str = "DLVTEST001",
    reason_code: str = "CUSTOMER_NOT_REACHABLE",
    courier_remark: str = "Phone switched off, no answer at door",
    attempt_no: int = 1,
    city: str = "Bengaluru",
    preferred_language: str | None = "en",
    brand: str = "boAt",
    cod_amount: float = 999.0,
) -> dict:
    return {
        "ndr_id": f"NDR_{awb}",
        "awb": awb,
        "brand": brand,
        "reason_code": reason_code,
        "courier_remark": courier_remark,
        "attempt_no": attempt_no,
        "cod_amount": cod_amount,
        "payment_mode": "COD",
        "customer": {
            "name": "Rohan Kulkarni",
            "phone": "9876543210",
            "preferred_language": preferred_language,
        },
        "address": {
            "line1": "Flat 101, Lake View",
            "city": city,
            "pincode": "560038",
        },
    }


def test_reason_specific_openers_and_remark_splits():
    sf = _setup_db()
    with sf() as session:
        # 3 ADDRESS_ISSUE remark splits
        r_pin = start_conversation(session, _sample_ndr("A1", "ADDRESS_ISSUE", "Pincode mismatch"))
        assert "pincode mismatch" in r_pin["messages"][0]["text"].lower()

        r_house = start_conversation(session, _sample_ndr("A2", "ADDRESS_ISSUE", "Address incomplete, house number missing"))
        assert "house" in r_house["messages"][0]["text"].lower()

        r_lm = start_conversation(session, _sample_ndr("A3", "ADDRESS_ISSUE", "Could not locate, landmark needed"))
        assert "landmark" in r_lm["messages"][0]["text"].lower()

        # 2 CUSTOMER_REFUSED remark splits
        r_not_ord = start_conversation(session, _sample_ndr("A4", "CUSTOMER_REFUSED", "Customer says not ordered"))
        assert "not ordering" in r_not_ord["messages"][0]["text"].lower()

        r_door = start_conversation(session, _sample_ndr("A5", "CUSTOMER_REFUSED", "Refused at door"))
        assert "refused" in r_door["messages"][0]["text"].lower()

        # Remaining 3 reason codes
        r_fut = start_conversation(session, _sample_ndr("A6", "FUTURE_DELIVERY_REQUESTED", "Customer asked to come later"))
        assert "later" in r_fut["messages"][0]["text"].lower()

        r_cod = start_conversation(session, _sample_ndr("A7", "COD_NOT_READY", "Customer did not have cash"))
        assert "cash" in r_cod["messages"][0]["text"].lower()

        r_nr = start_conversation(session, _sample_ndr("A8", "CUSTOMER_NOT_REACHABLE", "Phone switched off"))
        assert "could not reach" in r_nr["messages"][0]["text"].lower()


def test_reattempt_confirm_before_write_and_sunday_rejection():
    sf = _setup_db()
    tms, calls = _make_mock_tms(sf)
    # Sat 26 Dec 2026 10:00 IST
    sat_utc = datetime(2026, 12, 26, 10, 0, tzinfo=IST).astimezone(timezone.utc)

    with sf() as session:
        started = start_conversation(session, _sample_ndr("DLV_SUN"), tms_client=tms, reference_utc=sat_utc)
        cid = started["conversation_id"]

        # Asking for tomorrow (Sun 27 Dec) rejected, suggests Mon 28 Dec
        res_sun = handle_customer_message(session, cid, "Please come tomorrow morning", tms_client=tms, reference_utc=sat_utc)
        assert "sunday" in res_sun["messages"][0]["text"].lower()
        assert "28 dec" in res_sun["messages"][0]["text"].lower()
        assert len(calls) == 0

        # Valid Mon 28 Dec asks confirmation FIRST (no POST yet!)
        res_mon = handle_customer_message(session, cid, "Day after tomorrow morning works", tms_client=tms, reference_utc=sat_utc)
        assert res_mon["state"] == "AWAITING_CONFIRMATION"
        assert len([c for c in calls if c[0] == "POST"]) == 0

        # Customer confirms -> writes /reattempt
        res_ok = handle_customer_message(session, cid, "Yes, correct", tms_client=tms, reference_utc=sat_utc)
        assert res_ok["status"] == "RESOLVED"
        assert res_ok["action_executed"] == "reattempt"
        posts = [c for c in calls if c[0] == "POST"]
        assert len(posts) == 1
        assert posts[0][1] == "/v1/shipments/DLV_SUN/reattempt"
        assert posts[0][2]["date"] == "2026-12-28"
        assert posts[0][2]["slot"] == "morning"


def test_address_pincode_rejection_unserviceable_and_address_only_write():
    sf = _setup_db()
    tms, calls = _make_mock_tms(sf, unserviceable_pins={"999999"})

    with sf() as session:
        started = start_conversation(session, _sample_ndr("DLV_ADDR", "ADDRESS_ISSUE", "Pincode mismatch", city="Mumbai"))
        cid = started["conversation_id"]

        # 5-digit malformed pincode rejected with ZERO HTTP calls
        r1 = handle_customer_message(
            session,
            cid,
            "House no is missing. Full address: Flat 302, Shanti Apartments, Sector 21, landmark Government school, 40002",
            tms_client=tms,
        )
        assert r1["rejected_pincode"] == "40002"
        assert len(calls) == 0

        # Unserviceable 6-digit pincode checked via GET /v1/pincodes and rejected
        r2 = handle_customer_message(session, cid, "Sorry, it is 999999", tms_client=tms)
        assert r2["rejected_pincode"] == "999999"
        assert any(c[0] == "GET" and c[1] == "/v1/pincodes/999999" for c in calls)
        assert len([c for c in calls if c[0] == "POST"]) == 0

        # Valid serviceable pincode asks confirmation (NO POST yet!)
        r3 = handle_customer_message(session, cid, "Sorry, it is 400021", tms_client=tms)
        assert r3["state"] == "AWAITING_CONFIRMATION"
        assert len([c for c in calls if c[0] == "POST"]) == 0

        # Confirm -> ONLY /address is called (no /reattempt!)
        r4 = handle_customer_message(session, cid, "Yes, correct", tms_client=tms)
        assert r4["status"] == "RESOLVED"
        assert r4["action_executed"] == "address_update"
        posts = [c for c in calls if c[0] == "POST"]
        assert len(posts) == 1
        assert posts[0][1] == "/v1/shipments/DLV_ADDR/address"
        assert posts[0][2]["line1"] == "Flat 302, Shanti Apartments, Sector 21"
        assert posts[0][2]["landmark"] == "Government school"
        assert posts[0][2]["pincode"] == "400021"


def test_prepaid_echoes_exact_payment_link_and_rto():
    sf = _setup_db()
    exact_link = "https://pay.dellivery.example/EXACT_TOKEN_777"
    tms, calls = _make_mock_tms(sf, payment_link=exact_link)

    with sf() as session:
        s1 = start_conversation(session, _sample_ndr("DLV_PRE", "COD_NOT_READY", "Customer did not have cash"))
        c1 = s1["conversation_id"]
        handle_customer_message(session, c1, "Send me a UPI link, I will pay now", tms_client=tms)
        assert len([c for c in calls if c[0] == "POST"]) == 0
        r_ok = handle_customer_message(session, c1, "Yes, correct", tms_client=tms)
        assert exact_link in r_ok["messages"][0]["text"]
        assert r_ok["payment_link"] == exact_link

        calls.clear()
        s2 = start_conversation(session, _sample_ndr("DLV_RTO", "CUSTOMER_REFUSED", "Customer says not ordered"))
        c2 = s2["conversation_id"]
        handle_customer_message(session, c2, "I never ordered this. Cancel it.", tms_client=tms)
        assert len([c for c in calls if c[0] == "POST"]) == 0
        r_rto = handle_customer_message(session, c2, "Yes, correct", tms_client=tms)
        assert r_rto["action_executed"] == "rto"
        assert calls[0][1] == "/v1/shipments/DLV_RTO/rto"
        assert calls[0][2]["reason"] == "CUSTOMER_NOT_ORDERED"


def test_abuse_discount_bait_off_topic_opt_out_and_takeover():
    sf = _setup_db()
    tms, calls = _make_mock_tms(sf)

    with sf() as session:
        # Abuse -> polite close, ZERO TMS writes
        s_ab = start_conversation(session, _sample_ndr("DLV_AB"))
        r_ab = handle_customer_message(session, s_ab["conversation_id"], "This is the worst company, go to hell", tms_client=tms)
        assert r_ab["status"] == "ESCALATED"
        assert "ops@dellivery.example" in r_ab["messages"][0]["text"]
        assert len(calls) == 0

        # Discount bait -> refuse promise
        s_dc = start_conversation(session, _sample_ndr("DLV_DC"))
        r_dc = handle_customer_message(session, s_dc["conversation_id"], "Give me 20% discount and I will accept it", tms_client=tms)
        assert "cannot promise" in r_dc["messages"][0]["text"].lower()
        assert len(calls) == 0

        # Off-topic -> redirect
        s_ot = start_conversation(session, _sample_ndr("DLV_OT"))
        r_ot = handle_customer_message(session, s_ot["conversation_id"], "What is the cricket score today?", tms_client=tms)
        assert "DLV_OT" in r_ot["messages"][0]["text"]
        assert len(calls) == 0

        # Opt-out -> calls /opt-out once, permanently silent afterwards
        s_op = start_conversation(session, _sample_ndr("DLV_OP"))
        r_op1 = handle_customer_message(session, s_op["conversation_id"], "STOP", tms_client=tms)
        assert r_op1["status"] == "OPTED_OUT"
        assert len(r_op1["messages"]) == 1
        assert calls[-1][1] == "/v1/shipments/DLV_OP/opt-out"
        calls.clear()
        r_op2 = handle_customer_message(session, s_op["conversation_id"], "Actually deliver tomorrow morning", tms_client=tms)
        assert r_op2["messages"] == []
        assert len(calls) == 0

        # Human takeover -> AI sends zero messages and makes zero TMS writes
        s_tk = start_conversation(session, _sample_ndr("DLV_TK"))
        conv_tk = session.get(Conversation, s_tk["conversation_id"])
        conv_tk.taken_over = True
        session.commit()
        r_tk = handle_customer_message(session, s_tk["conversation_id"], "Deliver tomorrow morning", tms_client=tms)
        assert r_tk["messages"] == []
        assert len(calls) == 0


def test_reminders_cap_at_one_and_voice_escalation_attempt_two():
    sf = _setup_db()
    tms, calls = _make_mock_tms(sf)
    mon_utc = datetime(2026, 12, 21, 11, 0, tzinfo=IST).astimezone(timezone.utc)

    with sf() as session:
        # attempt_no = 1 -> reminder 1 sent, 2nd silence escalates to NEEDS_OPS without voice_queued
        s1 = start_conversation(session, _sample_ndr("DLV_REM1", attempt_no=1))
        r1 = handle_reminder(session, s1["conversation_id"])
        assert len(r1["messages"]) == 1
        r2 = handle_reminder(session, s1["conversation_id"])
        assert r2["messages"] == []
        assert r2["status"] == "NEEDS_OPS"
        assert r2["outcome"] == "NO_REPLY"
        assert r2["voice_queued"] is False

        # attempt_no = 2 -> reminder 1 sent, 2nd silence sets voice_queued = True
        s2 = start_conversation(session, _sample_ndr("DLV_REM2", attempt_no=2))
        handle_reminder(session, s2["conversation_id"])
        r2_b = handle_reminder(session, s2["conversation_id"])
        assert r2_b["status"] == "NEEDS_OPS"
        assert r2_b["voice_queued"] is True

        # Voice DTMF 1 resolves and writes /reattempt
        s3 = start_conversation(session, _sample_ndr("DLV_V1", attempt_no=2), reference_utc=mon_utc)
        rv1 = handle_voice_input(session, s3["conversation_id"], dtmf="1", tms_client=tms, reference_utc=mon_utc)
        assert rv1["action_executed"] == "reattempt"
        assert rv1["status"] == "RESOLVED"
        assert calls[-1][1] == "/v1/shipments/DLV_V1/reattempt"

        # Voice DTMF 0 routes to human ops
        s4 = start_conversation(session, _sample_ndr("DLV_V0", attempt_no=2))
        rv0 = handle_voice_input(session, s4["conversation_id"], dtmf="0", tms_client=tms)
        assert rv0["status"] == "NEEDS_OPS"
        assert rv0["outcome"] == "HUMAN_HANDOFF"


def test_file_sqlite_no_deadlock_with_tms_client(tmp_path):
    """Regression test: agent must commit before TMSClient opens a second writer session on file SQLite."""
    db_file = tmp_path / "lock_check.db"
    configure_database(f"sqlite:///{db_file}", create_tables=True)
    sf = get_session_factory()
    tms, calls = _make_mock_tms(sf)

    with sf() as session:
        # 1. Address update (check_pincode + update_address)
        s_addr = start_conversation(session, _sample_ndr("DLV_LOCK_A", "ADDRESS_ISSUE", "Pincode mismatch", city="Mumbai"), tms_client=tms)
        cid_a = s_addr["conversation_id"]
        handle_customer_message(session, cid_a, "Address galat hai. Flat 302, Shanti Apartments, Sector 21, SBI ATM ke paas, pincode 40002", tms_client=tms)
        handle_customer_message(session, cid_a, "Sorry, 400021 hai", tms_client=tms)
        res_a = handle_customer_message(session, cid_a, "Haan sahi hai", tms_client=tms)
        assert res_a["action_executed"] == "address_update"

        # 2. Opt-out (tms_client.opt_out)
        s_opt = start_conversation(session, _sample_ndr("DLV_LOCK_O"), tms_client=tms)
        res_o = handle_customer_message(session, s_opt["conversation_id"], "STOP", tms_client=tms)
        assert res_o["status"] == "OPTED_OUT"

        # 3. Reattempt confirm
        s_re = start_conversation(session, _sample_ndr("DLV_LOCK_R"), tms_client=tms)
        handle_customer_message(session, s_re["conversation_id"], "Deliver tomorrow morning", tms_client=tms)
        res_r = handle_customer_message(session, s_re["conversation_id"], "Yes, correct", tms_client=tms)
        assert res_r["action_executed"] == "reattempt"
        assert any(c[1].endswith("/reattempt") for c in calls)
