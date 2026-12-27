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


@pytest.fixture(autouse=True)
def _reset_ip_rate_limiter() -> None:
    from app.rate_limit import IP_RATE_LIMITER

    IP_RATE_LIMITER.reset()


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


def test_operator_reply_blocks_post_stop_409_and_sanitizes_promises(
    app_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    spawn = app_client.post("/api/chat/spawn", json={"reason_code": "CUSTOMER_NOT_REACHABLE", "language": "en"})
    cid = spawn.json()["conversation_id"]
    assert app_client.post(f"/api/ops/conversations/{cid}/takeover", json={"taken_over": True, "operator": "Lead"}).status_code == 200

    # Promise in manual operator reply is blocked by enforce_output_safety
    rep = app_client.post(
        f"/api/ops/conversations/{cid}/reply",
        json={"text": "We will give you a 20% discount and refund your order.", "operator": "Lead"},
    )
    assert rep.status_code == 200
    body = rep.json()
    assert "FORBIDDEN_PROMISE_BLOCKED" in body["safety_flags"]
    assert "20% discount" not in body["text"].lower()

    # After STOP/opt-out, operator reply MUST return 409 Conflict (STOP > human takeover)
    with get_session_factory()() as db:
        conv = db.get(Conversation, cid)
        assert conv is not None
        conv.opted_out = True
        conv.status = "OPTED_OUT"
        db.commit()

    blocked = app_client.post(
        f"/api/ops/conversations/{cid}/reply",
        json={"text": "Checking in about delivery.", "operator": "Lead"},
    )
    assert blocked.status_code == 409


def test_authorized_unmask_persists_audit_timeline_event(
    app_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPS_ADMIN_TOKEN", "audit-tok-123")
    spawn = app_client.post("/api/chat/spawn", json={"reason_code": "CUSTOMER_NOT_REACHABLE", "language": "en"})
    cid = spawn.json()["conversation_id"]

    # Unauthorized unmask rejected
    assert app_client.get(f"/api/ops/conversations/{cid}?unmask=true").status_code == 401

    # Authorized unmask succeeds and appends PII_UNMASKED timeline event
    ok = app_client.get(
        f"/api/ops/conversations/{cid}?unmask=true",
        headers={"X-Ops-Admin-Token": "audit-tok-123", "X-Ops-Reason": "escalation_ticket_42"},
    )
    assert ok.status_code == 200
    with get_session_factory()() as db:
        from app.db import TimelineEvent

        ev = (
            db.query(TimelineEvent)
            .filter(TimelineEvent.conversation_id == cid, TimelineEvent.event_type == "PII_UNMASKED")
            .one_or_none()
        )
        assert ev is not None
        assert "escalation_ticket_42" in ev.summary


def test_priority_lane_rate_limiter_reserves_live_capacity(tmp_path: Path) -> None:
    from app.db import configure_database, get_session_factory, reset_database
    from app.tms_client import DBSlidingWindowRateLimiter, TMSRetryExhaustedError

    configure_database(f"sqlite:///{tmp_path / 'prio_rl.db'}", create_tables=True)
    limiter = DBSlidingWindowRateLimiter(get_session_factory(), "tenant_prio_hash", rate_per_minute=24)

    # Background can consume 16 slots, then is throttled
    for _ in range(16):
        limiter.acquire(max_wait_sec=0.0, priority="background")
    with pytest.raises(TMSRetryExhaustedError):
        limiter.acquire(max_wait_sec=0.0, priority="background")

    # Live lane still has 8 reserved slots (17..24)
    for _ in range(8):
        limiter.acquire(max_wait_sec=0.0, priority="live")
    with pytest.raises(TMSRetryExhaustedError):
        limiter.acquire(max_wait_sec=0.0, priority="live")
    reset_database()


def test_aba_idempotency_keys_distinct_while_retry_identical() -> None:
    from app.tms_client import compute_idempotency_key

    day_a = {"date": "2026-12-26", "slot": "morning"}
    day_b = {"date": "2026-12-28", "slot": "evening"}

    k1 = compute_idempotency_key("t1", "AWB1", "reattempt", day_a, conversation_id="c1", action_seq=1)
    k1_retry = compute_idempotency_key("t1", "AWB1", "reattempt", day_a, conversation_id="c1", action_seq=1)
    k2 = compute_idempotency_key("t1", "AWB1", "reattempt", day_b, conversation_id="c1", action_seq=2)
    k3_back_to_a = compute_idempotency_key("t1", "AWB1", "reattempt", day_a, conversation_id="c1", action_seq=3)

    assert k1 == k1_retry
    assert k1 != k2
    assert k1 != k3_back_to_a
    assert k2 != k3_back_to_a


def test_trai_ist_quiet_hours_defers_proactive_cron_unless_forced(
    app_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.job_routes as jr

    monkeypatch.setenv("CRON_SECRET", "quiet-cron-sec")
    spawn = app_client.post("/api/chat/spawn", json={"reason_code": "CUSTOMER_NOT_REACHABLE", "language": "en"})
    assert spawn.status_code == 200

    # 22:30 IST = 17:00 UTC (inside quiet hours 21:00-09:00 IST)
    quiet_utc = datetime(2026, 12, 25, 17, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(jr, "now_utc", lambda: quiet_utc)
    deferred = app_client.get("/api/jobs/run-reminders", headers={"Authorization": "Bearer quiet-cron-sec"})
    assert deferred.status_code == 200
    assert deferred.json()["quiet_hours_deferred"] >= 1
    assert deferred.json()["reminded"] == 0

    # force=true overrides quiet hours for explicit admin runs
    forced = app_client.get("/api/jobs/run-reminders?force=true", headers={"Authorization": "Bearer quiet-cron-sec"})
    assert forced.status_code == 200
    assert forced.json()["quiet_hours_deferred"] == 0

    # 11:00 IST = 05:30 UTC (active hours)
    active_utc = datetime(2026, 12, 26, 5, 30, tzinfo=timezone.utc)
    monkeypatch.setattr(jr, "now_utc", lambda: active_utc)
    active = app_client.get("/api/jobs/run-reminders", headers={"Authorization": "Bearer quiet-cron-sec"})
    assert active.status_code == 200
    assert active.json()["quiet_hours_deferred"] == 0


def test_expand_spoken_months_and_tts_payload(monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx
    from app.config import load_settings
    from app.voice import (
        TTS_FALLBACK_MODEL,
        TTS_PRIMARY_MODEL,
        TTS_PRIMARY_VOICE,
        _TTS_CACHE,
        expand_spoken_months,
        synthesize_voice_audio,
    )

    assert expand_spoken_months("Re-attempt on Mon 28 Dec") == "Re-attempt on Monday 28 December"
    assert expand_spoken_months("COD INR 399 due on 28 Dec, Rs. 150 fee, ₹99") == (
        "COD three hundred ninety nine rupees due on 28 December, one hundred fifty rupees fee, ninety nine rupees"
    )
    assert expand_spoken_months("5 Jan, 14 Feb, 22 Mar, 9 Apr, 11 Jun, 7 Jul, 15 Aug, 3 Sep, 20 Oct, 30 Nov, 25 Dec") == (
        "5 January, 14 February, 22 March, 9 April, 11 June, 7 July, 15 August, 3 September, 20 October, 30 November, 25 December"
    )

    seen_payloads: list[dict[str, object]] = []

    def _mock_tts(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_payloads.append(body)
        return httpx.Response(200, content=b"ID3" + b"\x00" * 256, headers={"Content-Type": "audio/mpeg"})

    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-tts-months")
    _TTS_CACHE.clear()
    data, media_type, source = synthesize_voice_audio(
        "Please expect delivery on Mon 28 Dec morning for INR 399.",
        "en",
        settings=load_settings(),
        transport=httpx.MockTransport(_mock_tts),
    )
    assert media_type == "audio/mpeg" and source == "openai_tts" and len(data) > 128
    assert seen_payloads[0]["model"] == TTS_PRIMARY_MODEL
    assert seen_payloads[0]["voice"] == TTS_PRIMARY_VOICE
    assert "instructions" in seen_payloads[0]
    assert seen_payloads[0]["input"] == "Please expect delivery on Monday 28 December morning for three hundred ninety nine rupees."

    # Cache hit returns without re-calling OpenAI
    data2, media_type2, source2 = synthesize_voice_audio(
        "Please expect delivery on Mon 28 Dec morning for INR 399.",
        "en",
        settings=load_settings(),
        transport=httpx.MockTransport(_mock_tts),
    )
    assert data2 == data and media_type2 == "audio/mpeg" and source2 == "openai_tts"
    assert len(seen_payloads) == 1

    # Verify fallback to tts-1 when gpt-4o-mini-tts returns 400
    fallback_models: list[str] = []

    def _mock_fallback(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        fallback_models.append(body["model"])
        if body["model"] == TTS_PRIMARY_MODEL:
            return httpx.Response(400, json={"error": "model unsupported"})
        return httpx.Response(200, content=b"ID3" + b"\x01" * 256, headers={"Content-Type": "audio/mpeg"})

    _TTS_CACHE.clear()
    data3, media_type3, source3 = synthesize_voice_audio(
        "Confirmed for Tue 29 Dec.",
        "en",
        settings=load_settings(),
        transport=httpx.MockTransport(_mock_fallback),
    )
    assert fallback_models == [TTS_PRIMARY_MODEL, TTS_FALLBACK_MODEL]
    assert media_type3 == "audio/mpeg" and source3 == "openai_tts" and len(data3) > 128


def test_post_voice_tts_endpoint_and_limit(app_client: TestClient) -> None:
    ok = app_client.post("/api/voice/tts", json={"text": "Your order for INR 399 is set for 28 Dec.", "language": "en"})
    assert ok.status_code == 200
    assert ok.headers["content-type"].startswith("audio/")
    assert ok.headers.get("x-tts-source") in ("openai_tts", "wav_fallback")
    assert ok.headers.get("x-tts-model") in ("gpt-4o-mini-tts", "tts-1", "wav_fallback")
    assert len(ok.content) > 100

    empty = app_client.post("/api/voice/tts", json={"text": "   ", "language": "en"})
    assert empty.status_code == 400

    too_long = app_client.post("/api/voice/tts", json={"text": "a" * 501, "language": "en"})
    assert too_long.status_code == 422


def test_voice_multiturn_rto_spoken_phrasing_and_no_stale_outcome(app_client: TestClient) -> None:
    spawn = app_client.post(
        "/api/chat/spawn",
        json={"reason_code": "CUSTOMER_NOT_REACHABLE", "language": "hinglish"},
    )
    cid = spawn.json()["conversation_id"]
    # Simulate stale prior outcome on conversation to prove voice turn never inherits it
    with get_session_factory()() as db:
        conv = db.get(Conversation, cid)
        assert conv is not None
        conv.outcome = "REATTEMPT"
        db.commit()

    start = app_client.post("/api/voice/calls", json={"conversation_id": cid, "language": "hinglish"})
    assert start.status_code == 200
    call_id = start.json()["call_id"]

    # Turn 1: ask to cancel -> confirmation prompt, ended=False, outcome=None, spoken 'bolein' not 'likhein'
    t1 = app_client.post(f"/api/voice/calls/{call_id}/turn", json={"text": "cancel hi kar do order"})
    assert t1.status_code == 200
    b1 = t1.json()
    assert b1["ended"] is False
    assert b1["outcome"] is None
    assert "likhein" not in b1["agent_text"].lower()
    assert "bolein" in b1["agent_text"].lower()

    # Turn 2: confirm -> executes RTO, ended=True, outcome="RTO"
    t2 = app_client.post(f"/api/voice/calls/{call_id}/turn", json={"text": "haan"})
    assert t2.status_code == 200
    b2 = t2.json()
    assert b2["ended"] is True
    assert b2["outcome"] == "RTO"


def test_voice_spoken_handoff_routes_to_needs_ops(app_client: TestClient) -> None:
    spawn = app_client.post(
        "/api/chat/spawn",
        json={"reason_code": "CUSTOMER_NOT_REACHABLE", "language": "hinglish"},
    )
    cid = spawn.json()["conversation_id"]
    call_id = app_client.post("/api/voice/calls", json={"conversation_id": cid, "language": "hinglish"}).json()["call_id"]

    turn = app_client.post(f"/api/voice/calls/{call_id}/turn", json={"text": "human se baat karwado"})
    assert turn.status_code == 200
    body = turn.json()
    assert body["ended"] is True
    assert body["outcome"] == "HANDOFF"

    with get_session_factory()() as db:
        conv = db.get(Conversation, cid)
        assert conv is not None and conv.status == "NEEDS_OPS"


def test_voice_english_call_hinglish_handoff_matches_caller_language(app_client: TestClient) -> None:
    spawn = app_client.post(
        "/api/chat/spawn",
        json={"reason_code": "CUSTOMER_NOT_REACHABLE", "language": "en"},
    )
    cid = spawn.json()["conversation_id"]
    call_id = app_client.post("/api/voice/calls", json={"conversation_id": cid, "language": "en"}).json()["call_id"]

    turn = app_client.post(f"/api/voice/calls/{call_id}/turn", json={"text": "human se baat karwado"})
    assert turn.status_code == 200
    body = turn.json()
    assert body["ended"] is True
    assert body["outcome"] == "HANDOFF"
    assert body["language"] == "hinglish"
    assert "human ops team" in body["agent_text"].lower()
    assert "aapko" in body["agent_text"].lower()


def test_voice_two_consecutive_off_topic_escalates_to_handoff(app_client: TestClient) -> None:
    spawn = app_client.post(
        "/api/chat/spawn",
        json={"reason_code": "CUSTOMER_NOT_REACHABLE", "language": "en"},
    )
    cid = spawn.json()["conversation_id"]
    call_id = app_client.post("/api/voice/calls", json={"conversation_id": cid, "language": "en"}).json()["call_id"]

    t1 = app_client.post(f"/api/voice/calls/{call_id}/turn", json={"text": "What is the cricket score right now?"})
    assert t1.status_code == 200
    assert t1.json()["ended"] is False
    assert t1.json()["outcome"] is None

    t2 = app_client.post(f"/api/voice/calls/{call_id}/turn", json={"text": "Tell me a joke about penguins"})
    assert t2.status_code == 200
    assert t2.json()["ended"] is True
    assert t2.json()["outcome"] == "HANDOFF"


def test_voice_tts_number_words_pincode_and_landmark_formatting() -> None:
    from app.voice import _normalize_for_tts, format_landmark

    normalized = _normalize_for_tts("COD INR 1199 for order DEMO-1008 at pincode 411021.")
    assert "one thousand one hundred ninety nine rupees" in normalized
    assert "4 1 1 0 2 1" in normalized
    assert "DEMO 1 0 0 8" in normalized

    assert format_landmark("DMart ke samne") == ", DMart ke samne"
    assert "near" not in format_landmark("DMart ke samne").lower()
    assert format_landmark("Near Metro Station") == ", Near Metro Station"
    assert format_landmark("Apollo Pharmacy") == ", near Apollo Pharmacy"


