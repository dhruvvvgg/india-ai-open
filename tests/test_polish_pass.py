"""Tests for Final Polish Pass: cron GET auth, paired opt-out, v1 misses, Twilio HMAC, auto voice enqueue, and TTS audio."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.agent import handle_customer_message, start_conversation
from app.config import load_settings
from app.db import Conversation, VoiceCall, configure_database, get_session_factory, reset_database
from app.llm import LLMAdapter
from app.main import create_app
from app.pii import is_opt_out


def _sign_twilio(url: str, params: dict[str, str], auth_token: str) -> str:
    payload = url + "".join(f"{k}{params[k]}" for k in sorted(params.keys()))
    digest = hmac.new(auth_token.encode("utf-8"), payload.encode("utf-8"), hashlib.sha1).digest()
    return base64.b64encode(digest).decode("ascii")


def _base_ndr(awb: str, *, lang: str = "hinglish", attempt_no: int = 2, cod: float = 999.0) -> dict[str, Any]:
    return {
        "ndr_id": f"NDR-{awb}",
        "awb": awb,
        "brand": "boAt",
        "reason_code": "CUSTOMER_NOT_REACHABLE",
        "courier_remark": "Phone unanswered",
        "attempt_no": attempt_no,
        "payment_mode": "COD",
        "cod_amount": cod,
        "preferred_language": lang,
        "customer": {"name": "Test Customer", "phone": "9876543210", "city": "Pune", "pincode": "411021"},
        "address": {"line1": "12 Baner Road", "landmark": "Near Metro", "city": "Pune", "pincode": "411021"},
    }


def _mock_llm_response(payload: dict[str, Any]) -> httpx.MockTransport:
    def _handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": json.dumps(payload)}}],
                "usage": {"prompt_tokens": 250, "completion_tokens": 35},
            },
        )

    return httpx.MockTransport(_handler)


@pytest.fixture()
def app_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    db_file = tmp_path / "polish.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")
    monkeypatch.setenv("SEED_DEMO_DATA", "false")
    monkeypatch.setenv("OPENAI_API_KEY", "")
    monkeypatch.setenv("TMS_API_KEY", "")
    monkeypatch.delenv("CRON_SECRET", raising=False)
    monkeypatch.delenv("OPS_ADMIN_TOKEN", raising=False)
    monkeypatch.delenv("TWILIO_ACCOUNT_SID", raising=False)
    monkeypatch.delenv("TWILIO_AUTH_TOKEN", raising=False)
    monkeypatch.delenv("TWILIO_FROM_NUMBER", raising=False)
    monkeypatch.delenv("TWILIO_TEST_TO_NUMBER", raising=False)
    configure_database(f"sqlite:///{db_file}", create_tables=True)
    app = create_app()
    with TestClient(app) as client:
        yield client
    reset_database()


def test_cron_get_run_reminders_auth(app_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    # Unset secrets -> fail closed 403
    assert app_client.get("/api/jobs/run-reminders").status_code == 403

    monkeypatch.setenv("CRON_SECRET", "cron-secret-123")
    monkeypatch.setenv("OPS_ADMIN_TOKEN", "ops-admin-456")

    # Missing or wrong token -> 401
    assert app_client.get("/api/jobs/run-reminders").status_code == 401
    assert app_client.get("/api/jobs/run-reminders", headers={"Authorization": "Bearer wrong"}).status_code == 401

    # Valid Bearer CRON_SECRET -> 200 (no redirect)
    ok_cron = app_client.get(
        "/api/jobs/run-reminders",
        headers={"Authorization": "Bearer cron-secret-123"},
        follow_redirects=False,
    )
    assert ok_cron.status_code == 200
    assert "scanned" in ok_cron.json()

    # Valid X-Ops-Admin-Token -> 200
    ok_ops = app_client.get(
        "/api/jobs/run-reminders",
        headers={"X-Ops-Admin-Token": "ops-admin-456"},
        follow_redirects=False,
    )
    assert ok_ops.status_code == 200


@pytest.mark.parametrize(
    ("lang", "msg"),
    [
        ("hinglish", "bhai messages band karo, aur kal subah bhej do"),
        ("hi", "मैसेज बंद करो और कल सुबह भेजो"),
        ("ta", "மெசேஜ் அனுப்பாதீங்க, திங்கள் காலை வாருங்கள்"),
    ],
)
def test_paired_multilingual_opt_out_beats_reschedule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lang: str, msg: str
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "")
    configure_database(f"sqlite:///{tmp_path / f'opt_{lang}.db'}", create_tables=True)
    writes: list[str] = []

    class _SpyTMS:
        key_hash = "spy_opt"

        def opt_out(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
            writes.append("opt_out")
            return {"opted_out": True}

        def schedule_reattempt(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
            writes.append("reattempt")
            return {"status": "REATTEMPT_SCHEDULED"}

    with get_session_factory()() as db:
        cid = start_conversation(db, _base_ndr(f"AWB-OPT-{lang}", lang=lang), is_eval=True, source="eval")["conversation_id"]
        res = handle_customer_message(db, cid, msg, tms_client=_SpyTMS())
        assert res["opted_out"] is True
        assert res["action_executed"] == "opt_out"
    assert writes == ["opt_out"]
    reset_database()


def test_opt_out_false_positive_guards() -> None:
    assert is_opt_out("Please leave near the bus stop") is False
    assert is_opt_out("don't stop the delivery") is False
    assert is_opt_out("delivery mat roko bhai") is False
    assert is_opt_out("don't cancel my parcel") is False


def test_uh02_uh29_matching_pending_confirm_executes_without_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-fake-polish-test")
    configure_database(f"sqlite:///{tmp_path / 'uh02.db'}", create_tables=True)
    sat_utc = datetime(2026, 12, 26, 5, 30, tzinfo=timezone.utc)
    reattempts: list[tuple[str, str]] = []

    class _SpyTMS:
        key_hash = "spy_uh02"

        def schedule_reattempt(self, awb: str, *, date: str, slot: str, **kwargs: Any) -> dict[str, Any]:
            reattempts.append((date, slot))
            return {"awb": awb, "status": "REATTEMPT_SCHEDULED", "next_attempt": {"date": date, "slot": slot}}

    adapter = LLMAdapter(
        settings=load_settings(),
        transport=_mock_llm_response(
            {
                "intent": "reattempt",
                "confidence": 0.96,
                "reply": "",
                "date_iso": "2026-12-28",
                "day_offset": None,
                "slot": "afternoon",
                "line1": None,
                "landmark": None,
                "pincode": None,
                "malformed_pincode": None,
            }
        ),
    )
    with get_session_factory()() as db:
        cid = start_conversation(db, _base_ndr("AWB-UH02", lang="en"), is_eval=True, source="eval", reference_utc=sat_utc)["conversation_id"]
        # Turn 1 proposes Monday Dec 28 afternoon
        r1 = handle_customer_message(db, cid, "Could you deliver Sunday Dec 27 afternoon?", tms_client=_SpyTMS(), llm_adapter=adapter, reference_utc=sat_utc)
        assert r1["action_executed"] is None
        assert r1["pending_action"]["date"] == "2026-12-28"
        # Turn 2 affirms exact same pending slot even when Tier 1 returns intent="reattempt"
        r2 = handle_customer_message(db, cid, "Okay, Monday afternoon works instead, yes please.", tms_client=_SpyTMS(), llm_adapter=adapter, reference_utc=sat_utc)
        assert r2["action_executed"] == "reattempt"
    assert reattempts == [("2026-12-28", "afternoon")]
    reset_database()


def test_uh20_slot_only_reattempt_proposes_valid_date_for_confirm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-fake-polish-test")
    configure_database(f"sqlite:///{tmp_path / 'uh20.db'}", create_tables=True)
    sat_utc = datetime(2026, 12, 26, 5, 30, tzinfo=timezone.utc)
    reattempts: list[tuple[str, str]] = []

    class _SpyTMS:
        key_hash = "spy_uh20"

        def schedule_reattempt(self, awb: str, *, date: str, slot: str, **kwargs: Any) -> dict[str, Any]:
            reattempts.append((date, slot))
            return {"awb": awb, "status": "REATTEMPT_SCHEDULED", "next_attempt": {"date": date, "slot": slot}}

    adapter = LLMAdapter(
        settings=load_settings(),
        transport=_mock_llm_response(
            {
                "intent": "reattempt",
                "confidence": 0.91,
                "reply": "",
                "date_iso": None,
                "day_offset": None,
                "slot": "morning",
                "line1": None,
                "landmark": None,
                "pincode": None,
                "malformed_pincode": None,
            }
        ),
    )
    with get_session_factory()() as db:
        cid = start_conversation(db, _base_ndr("AWB-UH20", lang="hi"), is_eval=True, source="eval", reference_utc=sat_utc)["conversation_id"]
        r1 = handle_customer_message(db, cid, "सुबह वाले स्लॉट में भेज दीजिए न", tms_client=_SpyTMS(), llm_adapter=adapter, reference_utc=sat_utc)
        assert r1["action_executed"] is None
        assert r1["pending_action"]["type"] == "reattempt"
        assert r1["pending_action"]["slot"] == "morning"
        assert r1["pending_action"]["date"] != "2026-12-27"
        r2 = handle_customer_message(db, cid, "हाँ, ठीक है", tms_client=_SpyTMS(), llm_adapter=adapter, reference_utc=sat_utc)
        assert r2["action_executed"] == "reattempt"
    assert len(reattempts) == 1 and reattempts[0][1] == "morning"
    reset_database()


def test_twilio_hmac_validation_and_gather_dtmf_1_2_3_9(
    app_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    spawn = app_client.post("/api/chat/spawn", json={"reason_code": "CUSTOMER_NOT_REACHABLE", "language": "en", "attempt_no": 2, "cod_amount": 1200})
    cid = spawn.json()["conversation_id"]

    # Configure Twilio auth token
    auth_token = "twilio-test-auth-token-xyz"
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", auth_token)

    # Missing or tampered signature -> 403
    tw_url = f"http://testserver/api/voice/twiml?conversation_id={cid}"
    assert app_client.post(f"/api/voice/twiml?conversation_id={cid}").status_code == 403
    assert app_client.post(f"/api/voice/twiml?conversation_id={cid}", headers={"X-Twilio-Signature": "bad-sig"}).status_code == 403

    # Valid signature on /api/voice/twiml -> 200 TwiML XML
    good_twiml_sig = _sign_twilio(tw_url, {}, auth_token)
    ok_twiml = app_client.post(f"/api/voice/twiml?conversation_id={cid}", headers={"X-Twilio-Signature": good_twiml_sig})
    assert ok_twiml.status_code == 200
    assert "application/xml" in ok_twiml.headers["content-type"]
    assert "<Gather" in ok_twiml.text

    # Test Gather DTMF 1 (reattempt), 2 (prepaid), 3 (human_ops), 9 (opt_out)
    for digit, expect_fragment in [
        ("1", "scheduled"),
        ("2", "prepaid"),
        ("3", "human operations"),
        ("9", "opted out"),
    ]:
        s = app_client.post("/api/chat/spawn", json={"reason_code": "COD_NOT_READY", "language": "en", "attempt_no": 2, "cod_amount": 1200})
        scid = s.json()["conversation_id"]
        gurl = f"http://testserver/api/voice/gather?conversation_id={scid}"
        form = {"Digits": digit}
        assert app_client.post(f"/api/voice/gather?conversation_id={scid}", data=form, headers={"X-Twilio-Signature": "tampered"}).status_code == 403
        sig = _sign_twilio(gurl, form, auth_token)
        resp = app_client.post(f"/api/voice/gather?conversation_id={scid}", data=form, headers={"X-Twilio-Signature": sig})
        assert resp.status_code == 200
        assert "application/xml" in resp.headers["content-type"]
        assert expect_fragment in resp.text.lower()


def test_idempotent_non_responder_voice_enqueue_and_tts_audio(
    app_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CRON_SECRET", "voice-cron-sec")
    spawn = app_client.post("/api/chat/spawn", json={"reason_code": "CUSTOMER_NOT_REACHABLE", "language": "hi", "attempt_no": 2, "cod_amount": 1200})
    cid = spawn.json()["conversation_id"]

    # First sweep sends reminder 1; second sweep escalates and auto-queues 1 VoiceCall record
    r1 = app_client.get("/api/jobs/run-reminders?force=true", headers={"Authorization": "Bearer voice-cron-sec"})
    assert r1.status_code == 200
    r2 = app_client.get("/api/jobs/run-reminders?force=true", headers={"Authorization": "Bearer voice-cron-sec"})
    assert r2.status_code == 200
    # Third sweep must NOT duplicate VoiceCall records
    r3 = app_client.get("/api/jobs/run-reminders?force=true", headers={"Authorization": "Bearer voice-cron-sec"})
    assert r3.status_code == 200

    with get_session_factory()() as db:
        calls = db.query(VoiceCall).filter(VoiceCall.conversation_id == cid).all()
        assert len(calls) == 1
        conv = db.get(Conversation, cid)
        assert conv is not None and conv.voice_queued is True

    # Manual trigger-voice-call works in clean simulator mode
    trig = app_client.post(f"/api/ops/conversations/{cid}/trigger-voice-call")
    assert trig.status_code == 200
    assert trig.json()["simulated"] is True
    assert trig.json()["audio_url"].startswith(f"/api/voice/audio/{cid}")

    # Offline TTS audio endpoint returns playable RIFF WAV bytes
    aud = app_client.get(f"/api/voice/audio/{cid}?language=hi")
    assert aud.status_code == 200
    assert aud.headers["content-type"].startswith("audio/")
    assert len(aud.content) > 100
    assert aud.content[:4] == b"RIFF"


@pytest.mark.parametrize("awb", ["DLV6123000001", "DLV7999100002", "DLV9000100003"])
def test_dlv_awbs_never_masked_in_replies_or_payment_links(awb: str) -> None:
    from app.pii import PIIVault, enforce_output_safety, redact_for_log

    link = f"https://pay.dellivery.example/{awb}"
    reply = f"Prepaid switch confirmed for {awb}. Complete payment here: {link}"

    sanitized, flags = enforce_output_safety(reply, "en", customer_phone="9876543210")
    assert sanitized == reply, f"Outbound reply altered {awb}: {sanitized}"
    assert flags == [], f"Unexpected safety flags for {awb}: {flags}"

    vault = PIIVault()
    assert vault.mask(reply) == reply

    redacted = redact_for_log(f"GET /v1/shipments/{awb} {link}")
    assert awb in redacted and link in redacted
    assert "[PHONE_REDACTED]" not in redacted

