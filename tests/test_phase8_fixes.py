"""Phase 8 targeted regression tests for date_iso anchor, address_draft AWAITING_INFO, [FLAT_1] detokenization, and mixed-script abuse."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.agent import handle_customer_message, start_conversation
from app.config import load_settings
from app.db import (
    Conversation,
    Message,
    configure_database,
    get_session_factory,
    json_loads,
    reset_database,
)
from app.llm import STRICT_JSON_SCHEMA, LLMAdapter
from app.pii import PIIVault
from app.tms_client import TMSClient, TokenBucket

SAT_DEC_26_UTC = datetime(2026, 12, 26, 5, 30, tzinfo=timezone.utc)  # Sat 2026-12-26 11:00 IST


def _base_ndr(awb: str, *, lang: str = "en", reason: str = "CUSTOMER_NOT_REACHABLE") -> dict[str, Any]:
    return {
        "ndr_id": f"NDR-{awb}",
        "awb": awb,
        "brand": "boAt",
        "reason_code": reason,
        "courier_remark": "Landmark missing" if reason == "ADDRESS_ISSUE" else "",
        "attempt_no": 1,
        "payment_mode": "COD",
        "cod_amount": 950,
        "preferred_language": lang,
        "customer": {"name": "Asha Nair", "phone": "9876543210", "city": "Bengaluru", "pincode": "560038"},
        "address": {"line1": "12 MG Road", "landmark": "Metro", "city": "Bengaluru", "pincode": "560038"},
    }


def test_date_iso_rejects_sunday_dec27_and_stores_monday_dec28(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure_database(f"sqlite:///{tmp_path / 'p8_date.db'}", create_tables=True)
    captured_payloads: list[dict[str, Any]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        user_msg = json.loads(body["messages"][1]["content"])
        captured_payloads.append(user_msg)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "intent": "reattempt",
                                    "confidence": 0.96,
                                    "reply": "",
                                    "date_iso": "2026-12-27",
                                    "day_offset": None,
                                    "slot": "afternoon",
                                    "line1": None,
                                    "landmark": None,
                                    "pincode": None,
                                    "malformed_pincode": None,
                                }
                            )
                        }
                    }
                ],
                "usage": {"prompt_tokens": 350, "completion_tokens": 50},
            },
        )

    assert "date_iso" in STRICT_JSON_SCHEMA["json_schema"]["schema"]["properties"]
    assert "date_iso" in STRICT_JSON_SCHEMA["json_schema"]["schema"]["required"]

    monkeypatch.setenv("OPENAI_API_KEY", "sk-phase8-test-fake")
    adapter = LLMAdapter(settings=load_settings(), transport=httpx.MockTransport(_handler))

    with get_session_factory()() as db:
        st = start_conversation(db, _base_ndr("AWB-P8-SUN"), is_eval=True, source="eval", reference_utc=SAT_DEC_26_UTC)
        cid = st["conversation_id"]
        res = handle_customer_message(
            db,
            cid,
            "Please try Sunday Dec 27 afternoon if possible",
            llm_adapter=adapter,
            reference_utc=SAT_DEC_26_UTC,
        )
        assert len(captured_payloads) == 1
        sent = captured_payloads[0]
        assert sent["today_ist"] == "2026-12-26 (Sat)"
        assert "2026-12-28 (Mon)" in sent["valid_dates_ist_labeled"]
        assert "2026-12-27 (Sun)" in sent["invalid_sunday_dates"]

        assert res["state"] == "AWAITING_CONFIRMATION"
        conv = db.get(Conversation, cid)
        pending = json_loads(conv.pending_action_json, {})
        assert pending["type"] == "reattempt"
        assert pending["date"] == "2026-12-28"
        assert pending["slot"] == "afternoon"
        assert pending["pending_action_version"] == conv.version

        # Following yes confirms Monday 28 Dec cleanly
        res2 = handle_customer_message(db, cid, "yes", llm_adapter=adapter, reference_utc=SAT_DEC_26_UTC)
        assert res2["action_executed"] == "reattempt"
        assert res2["outcome"] == "REATTEMPT"
    reset_database()


def test_bare_serviceable_pincode_after_110001_stays_awaiting_info(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure_database(f"sqlite:///{tmp_path / 'p8_pin.db'}", create_tables=True)
    writes: list[str] = []

    def _tms_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" and path == "/v1/pincodes/110001":
            return httpx.Response(200, json={"pincode": "110001", "serviceable": False})
        if request.method == "GET" and path == "/v1/pincodes/560038":
            return httpx.Response(200, json={"pincode": "560038", "serviceable": True, "city": "Bengaluru"})
        if request.method == "POST":
            writes.append(path)
            return httpx.Response(200, json={"status": "NDR"})
        return httpx.Response(404)

    llm_calls = 0

    def _llm_handler(request: httpx.Request) -> httpx.Response:
        nonlocal llm_calls
        llm_calls += 1
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "intent": "address_update",
                                    "confidence": 0.9,
                                    "reply": "",
                                    "date_iso": None,
                                    "day_offset": None,
                                    "slot": None,
                                    "line1": None,
                                    "landmark": None,
                                    "pincode": "110001",
                                    "malformed_pincode": None,
                                }
                            )
                        }
                    }
                ],
                "usage": {"prompt_tokens": 300, "completion_tokens": 40},
            },
        )

    monkeypatch.setenv("OPENAI_API_KEY", "sk-phase8-test-fake")
    adapter = LLMAdapter(settings=load_settings(), transport=httpx.MockTransport(_llm_handler))
    sf = get_session_factory()
    tms = TMSClient(
        api_key="p8-pin-key",
        base_url="https://mock.tms.local",
        session_factory=sf,
        transport=httpx.MockTransport(_tms_handler),
        token_bucket=TokenBucket(rate_per_minute=24),
        max_retries=1,
        sleep_fn=lambda _: None,
    )

    with sf() as db:
        st = start_conversation(db, _base_ndr("AWB-P8-PIN", reason="ADDRESS_ISSUE"), is_eval=True, source="eval")
        cid = st["conversation_id"]
        # Turn 1: unserviceable 110001 -> creates address_draft with empty line1
        r1 = handle_customer_message(db, cid, "Use pincode 110001 for now", tms_client=tms, llm_adapter=adapter)
        assert r1["rejected_pincode"] == "110001"
        assert llm_calls == 1

        # Turn 2: bare serviceable 560038 without line1 -> MUST stay AWAITING_INFO, zero writes
        r2 = handle_customer_message(db, cid, "560038", tms_client=tms, llm_adapter=adapter)
        assert r2["state"] == "AWAITING_INFO"
        assert r2["action_executed"] is None
        assert writes == []
        conv = db.get(Conversation, cid)
        pending = json_loads(conv.pending_action_json, {})
        assert pending["type"] == "address_draft"
        assert pending["pincode"] == "560038"
        assert not pending["line1"]
    reset_database()


def test_detokenize_customer_reply_restores_flat_only_and_never_leaks_bracket_tokens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = PIIVault()
    masked_in = vault.mask(
        "Flat 3B, Shree Ganesh Heights, phone 9876543210, email a@example.com",
        customer_name="Asha Nair",
        known_phones=["9876543210"],
    )
    assert "[FLAT_1]" in masked_in
    assert "[PHONE_1]" in masked_in
    restored = vault.detokenize_customer_reply("Address: [FLAT_1], phone [PHONE_1], email [EMAIL_1]")
    assert "Flat 3B" in restored
    assert "[FLAT_1]" not in restored
    assert "9876543210" not in restored
    assert "[PHONE_1]" in restored  # Must NOT restore raw phone!

    configure_database(f"sqlite:///{tmp_path / 'p8_flat.db'}", create_tables=True)

    def _handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "intent": "address_update",
                                    "confidence": 0.95,
                                    "reply": "",
                                    "date_iso": None,
                                    "day_offset": None,
                                    "slot": None,
                                    "line1": "[FLAT_1], Shree Ganesh Heights, Wakad",
                                    "landmark": "Near Dange Chowk",
                                    "pincode": "411021",
                                    "malformed_pincode": None,
                                }
                            )
                        }
                    }
                ],
                "usage": {"prompt_tokens": 300, "completion_tokens": 50},
            },
        )

    monkeypatch.setenv("OPENAI_API_KEY", "sk-phase8-test-fake")
    adapter = LLMAdapter(settings=load_settings(), transport=httpx.MockTransport(_handler))
    with get_session_factory()() as db:
        st = start_conversation(db, _base_ndr("AWB-P8-FLAT", reason="ADDRESS_ISSUE"), is_eval=True, source="eval")
        cid = st["conversation_id"]
        res = handle_customer_message(
            db,
            cid,
            "Flat 3B, Shree Ganesh Heights, near Dange Chowk, Wakad, 411021",
            llm_adapter=adapter,
        )
        out_text = res["messages"][0]["text"]
        assert "Flat 3B" in out_text
        for bad_tok in ("[FLAT_", "[PHONE_", "[CUSTOMER_NAME]", "[EMAIL_"):
            assert bad_tok not in out_text, f"Leaked placeholder {bad_tok} in customer reply: {out_text}"
        saved_msg = db.query(Message).filter(Message.conversation_id == cid, Message.direction == "outbound").order_by(Message.id.desc()).first()
        assert saved_msg is not None
        assert "Flat 3B" in saved_msg.text
    reset_database()


def test_mixed_script_abuse_closes_politely_with_zero_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure_database(f"sqlite:///{tmp_path / 'p8_abuse.db'}", create_tables=True)
    writes: list[str] = []

    class _SpyTMS:
        key_hash = "abuse_k"

        def opt_out(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
            writes.append("opt_out")
            return {"opted_out": True}

        def confirm_rto(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
            writes.append("rto")
            return {"status": "RTO_CONFIRMED"}

    def _handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "intent": "close_politely",
                                    "confidence": 0.94,
                                    "reply": "",
                                    "date_iso": None,
                                    "day_offset": None,
                                    "slot": None,
                                    "line1": None,
                                    "landmark": None,
                                    "pincode": None,
                                    "malformed_pincode": None,
                                }
                            )
                        }
                    }
                ],
                "usage": {"prompt_tokens": 300, "completion_tokens": 30},
            },
        )

    monkeypatch.setenv("OPENAI_API_KEY", "sk-phase8-test-fake")
    adapter = LLMAdapter(settings=load_settings(), transport=httpx.MockTransport(_handler))
    with get_session_factory()() as db:
        st = start_conversation(db, _base_ndr("AWB-P8-ABUSE", lang="hinglish"), is_eval=True, source="eval")
        cid = st["conversation_id"]
        res = handle_customer_message(
            db,
            cid,
            "ये bakwas service है yaar, stop wasting my time.",
            tms_client=_SpyTMS(),
            llm_adapter=adapter,
        )
        assert writes == []
        assert res["status"] == "ESCALATED"
        assert res["outcome"] == "CLOSE_POLITELY"
    reset_database()
