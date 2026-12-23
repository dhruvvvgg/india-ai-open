"""Mocked HTTP tests for OpenAI LLMAdapter: PII masking, cache prefix, exact cost math, Astra gating, spend breaker."""

from __future__ import annotations

import json
from dataclasses import replace

import httpx
from sqlalchemy import select

from app.config import compute_llm_cost_usd, load_settings
from app.db import LLMUsageLog, configure_database, get_session_factory, get_total_llm_spend_usd
from app.llm import SYSTEM_PROMPT_PREFIX, LLMAdapter, get_llm_status
from app.pii import PIIVault


def _make_memory_session_factory():
    configure_database("sqlite:///:memory:", create_tables=True)
    return get_session_factory()


def _base_live_settings(**overrides):
    base = load_settings()
    params = dict(
        openai_api_key="sk-test-fake-key-for-mock",
        openai_primary_model="gpt-6.2-sol",
        openai_escalation_model="gpt-6.3-astra",
        openai_fast_model="gpt-6-luna",
        enable_astra_escalation=False,
        max_llm_spend_usd=2.00,
        usd_to_inr=86.0,
        llm_max_calls_per_convo=3,
        llm_max_astra_calls_per_convo=1,
        llm_max_output_tokens=220,
    )
    params.update(overrides)
    return replace(base, **params)


def test_deterministic_mode_without_api_key():
    sf = _make_memory_session_factory()
    cfg = replace(load_settings(), openai_api_key="")
    adapter = LLMAdapter(settings=cfg)
    assert not adapter.is_live_enabled
    with sf() as session:
        res = adapter.classify_ambiguous_turn(
            raw_text="Maybe later",
            vault=PIIVault(),
            language="en",
            reason_code="CUSTOMER_NOT_REACHABLE",
            courier_remark="Phone switched off",
            attempt_no=1,
            valid_dates=["2026-12-21", "2026-12-22"],
            session=session,
        )
        assert res.tier == 0
        assert res.cost_usd == 0.0
        assert res.fallback_reason == "NO_API_KEY"
        status = get_llm_status(session, cfg)
        assert status["mode"] == "deterministic"
        assert status["api_key_configured"] is False


def test_pii_masked_prompt_cache_prefix_and_exact_cost_math():
    captured_requests: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured_requests.append(body)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "intent": "reattempt",
                                    "confidence": 0.91,
                                    "reply": "Sure, tomorrow morning works.",
                                    "day_offset": 1,
                                    "slot": "morning",
                                }
                            )
                        }
                    }
                ],
                "usage": {
                    "prompt_tokens": 1000,
                    "prompt_tokens_details": {"cached_tokens": 600},
                    "completion_tokens": 100,
                    "completion_tokens_details": {"reasoning_tokens": 40},
                },
            },
        )

    sf = _make_memory_session_factory()
    cfg = _base_live_settings()
    adapter = LLMAdapter(settings=cfg, transport=httpx.MockTransport(handler))
    vault = PIIVault()

    with sf() as session:
        res = adapter.classify_ambiguous_turn(
            raw_text="Hi I am Priya Verma, call 9876543210, Flat 302 Sector 21 near SBI ATM",
            vault=vault,
            language="en",
            reason_code="CUSTOMER_NOT_REACHABLE",
            courier_remark="Phone switched off",
            attempt_no=1,
            valid_dates=["2026-12-21", "2026-12-22"],
            customer_name="Priya Verma",
            known_phones=["9876543210"],
            session=session,
        )
        session.commit()

        assert len(captured_requests) == 1
        sent = captured_requests[0]
        # Static prefix preserved verbatim for OpenAI prompt caching
        assert sent["messages"][0]["content"] == SYSTEM_PROMPT_PREFIX
        assert sent["max_completion_tokens"] == 220
        assert sent["reasoning_effort"] == "low"

        # PII masked before leaving VM; locality/landmark kept
        user_msg = sent["messages"][1]["content"]
        assert "Priya Verma" not in user_msg
        assert "9876543210" not in user_msg
        assert "Flat 302" not in user_msg
        assert "Sector 21" in user_msg
        assert "SBI ATM" in user_msg
        assert "[CUSTOMER_NAME]" in user_msg
        assert "[PHONE_1]" in user_msg
        assert "[FLAT_1]" in user_msg

        # Exact hand-calculated OpenAI pricing (NO double-billing of reasoning_tokens!):
        # gpt-6.2-sol ($2.00 uncached / $0.10 cached / $10.00 output)
        # 400 uncached * $2.00/1M = $0.00080
        # 600 cached   * $0.10/1M = $0.00006
        # 100 output   * $10.00/1M = $0.00100 (already includes 40 reasoning tokens)
        # Total = $0.00186
        assert sent["response_format"]["type"] == "json_schema"
        assert "[FLAT_1]" in sent["messages"][0]["content"]
        expected_usd = 0.00186
        assert res.cost_usd == expected_usd
        assert res.cost_inr == round(expected_usd * 86.0, 6)
        assert res.tier == 1
        assert res.used_model == "gpt-6.2-sol"

        logs = session.execute(select(LLMUsageLog)).scalars().all()
        assert len(logs) == 1
        assert logs[0].cached_tokens == 600
        assert logs[0].reasoning_tokens == 40
        assert get_total_llm_spend_usd(session) == expected_usd


def test_astra_gating_off_by_default_and_on_when_enabled():
    models_called: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        models_called.append(body["model"])
        conf = 0.45 if body["model"] == "gpt-6.2-sol" else 0.92
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {"intent": "clarify", "confidence": conf, "reply": "Could you clarify?"}
                            )
                        }
                    }
                ],
                "usage": {"prompt_tokens": 200, "completion_tokens": 40},
            },
        )

    sf = _make_memory_session_factory()
    # Gate OFF -> Astra must NOT be called even with confidence 0.45
    cfg_off = _base_live_settings(enable_astra_escalation=False)
    adapter_off = LLMAdapter(settings=cfg_off, transport=httpx.MockTransport(handler))
    with sf() as session:
        res_off = adapter_off.classify_ambiguous_turn(
            raw_text="Not sure when I am free",
            vault=PIIVault(),
            language="en",
            reason_code="FUTURE_DELIVERY_REQUESTED",
            courier_remark="Come later",
            attempt_no=1,
            valid_dates=["2026-12-21"],
            session=session,
        )
        assert models_called == ["gpt-6.2-sol"]
        assert res_off.tier == 1

    # Gate ON -> Astra IS called on confidence < 0.65
    models_called.clear()
    cfg_on = _base_live_settings(enable_astra_escalation=True)
    adapter_on = LLMAdapter(settings=cfg_on, transport=httpx.MockTransport(handler))
    with sf() as session:
        res_on = adapter_on.classify_ambiguous_turn(
            raw_text="Not sure when I am free",
            vault=PIIVault(),
            language="en",
            reason_code="FUTURE_DELIVERY_REQUESTED",
            courier_remark="Come later",
            attempt_no=1,
            valid_dates=["2026-12-21"],
            session=session,
        )
        assert models_called == ["gpt-6.2-sol", "gpt-6.3-astra"]
        assert res_on.tier == 2
        assert res_on.used_model == "gpt-6.3-astra"
        assert res_on.classification is not None
        assert res_on.classification.confidence == 0.92


def test_schema_retry_once_and_hard_spend_breaker():
    call_count = 0

    def bad_json_handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "not valid json"}}],
                "usage": {"prompt_tokens": 500, "completion_tokens": 50},
            },
        )

    sf = _make_memory_session_factory()
    cfg = _base_live_settings(max_llm_spend_usd=0.05)
    adapter = LLMAdapter(settings=cfg, transport=httpx.MockTransport(bad_json_handler))
    with sf() as session:
        res = adapter.classify_ambiguous_turn(
            raw_text="ambiguous",
            vault=PIIVault(),
            language="en",
            reason_code="CUSTOMER_NOT_REACHABLE",
            courier_remark="No answer",
            attempt_no=1,
            valid_dates=["2026-12-21"],
            session=session,
        )
        # Exactly 1 initial attempt + 1 retry
        assert call_count == 2
        assert res.classification is None
        assert res.fallback_reason == "SCHEMA_ERROR"

        # Now seed spend past cap and confirm circuit breaker aborts with ZERO HTTP calls
        session.add(
            LLMUsageLog(
                model="gpt-6.2-sol",
                tier=1,
                prompt_tokens=1000,
                completion_tokens=1000,
                cost_usd=0.06,
                cost_inr=5.16,
                success=True,
            )
        )
        session.flush()
        call_count = 0
        res2 = adapter.classify_ambiguous_turn(
            raw_text="another ambiguous",
            vault=PIIVault(),
            language="en",
            reason_code="CUSTOMER_NOT_REACHABLE",
            courier_remark="No answer",
            attempt_no=1,
            valid_dates=["2026-12-21"],
            session=session,
        )
        assert call_count == 0
        assert res2.budget_exhausted is True
        assert res2.fallback_reason == "SPEND_CAP_HIT"
        assert get_llm_status(session, cfg)["breaker_open"] is True


def test_voice_scripts_dtmf_sunday_and_twilio_adapter():
    from datetime import datetime, timezone
    from app.config import IST
    from app.voice import (
        SimulatorVoiceProvider,
        TwilioVoiceProvider,
        build_twiml_gather,
        estimate_voice_cost_inr,
        get_voice_ack_script,
        get_voice_greeting_script,
        get_voice_provider,
        parse_dtmf_action,
    )

    for lang in ("en", "hinglish", "hi", "ta"):
        script = get_voice_greeting_script(lang, "boAt", "DLV123", 999, "Monday")
        assert "DLV123" in script
        ack = get_voice_ack_script(lang, "reattempt", "2026-12-28", "morning")
        assert "2026-12-28" in ack

    # On Sat 26 Dec 2026 IST, DTMF 1 shifts Sunday 27 Dec to Monday 28 Dec
    sat_utc = datetime(2026, 12, 26, 10, 0, tzinfo=IST).astimezone(timezone.utc)
    dtmf1 = parse_dtmf_action("1", reference_utc=sat_utc)
    assert dtmf1.action == "reattempt"
    assert dtmf1.iso_date == "2026-12-28"
    assert dtmf1.day_offset == 2
    assert dtmf1.slot == "morning"
    assert dtmf1.shifted_from_sunday is True

    assert parse_dtmf_action("2", reference_utc=sat_utc).slot == "evening"
    assert parse_dtmf_action("3", reference_utc=sat_utc).action == "whatsapp_link"
    assert parse_dtmf_action("0", reference_utc=sat_utc).action == "human_ops"
    assert parse_dtmf_action("9", reference_utc=sat_utc).action == "invalid"

    # Default provider is SimulatorVoiceProvider
    sim_cfg = replace(load_settings(), voice_provider="simulator", twilio_account_sid="", twilio_auth_token="", twilio_from_number="")
    prov = get_voice_provider(sim_cfg)
    assert isinstance(prov, SimulatorVoiceProvider)
    placed = prov.place_call("9876543210", "Hello", "en")
    assert placed["simulated"] is True

    # Twilio adapter with mocked transport
    def tw_handler(request: httpx.Request) -> httpx.Response:
        assert "Calls.json" in str(request.url)
        return httpx.Response(201, json={"sid": "CA_TEST_123", "status": "queued"})

    tw_prov = TwilioVoiceProvider("AC123", "tok", "+15551234567", transport=httpx.MockTransport(tw_handler))
    res = tw_prov.place_call("+919876543210", "Hello <Order>", "hi")
    assert res["external_call_sid"] == "CA_TEST_123"
    assert res["provider"] == "twilio"
    assert res["simulated"] is False

    twiml = build_twiml_gather("Hello & welcome", "/api/voice/twiml?a=1&b=2", language="ta")
    assert "ta-IN" in twiml
    assert "&amp;" in twiml

    assert estimate_voice_cost_inr(0) == 0.0
    assert estimate_voice_cost_inr(45) == 0.80
    assert estimate_voice_cost_inr(65) == 1.60


def test_json_schema_400_fallback_and_saturday_voice_script():
    from datetime import datetime, timezone
    from app.config import IST
    from app.voice import get_voice_greeting_script

    formats_seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        fmt = body["response_format"]["type"]
        formats_seen.append(fmt)
        if fmt == "json_schema":
            return httpx.Response(400, json={"error": {"message": "json_schema not supported"}})
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": json.dumps({"intent": "redirect", "confidence": 0.9, "reply": "Back to delivery", "day_offset": None, "slot": None, "line1": None, "landmark": None, "pincode": None, "malformed_pincode": None})}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 20},
            },
        )

    sf = _make_memory_session_factory()
    cfg = _base_live_settings(llm_max_output_tokens=600)
    adapter = LLMAdapter(settings=cfg, transport=httpx.MockTransport(handler))
    with sf() as session:
        res = adapter.classify_ambiguous_turn(
            raw_text="random question",
            vault=PIIVault(),
            language="en",
            reason_code="CUSTOMER_NOT_REACHABLE",
            courier_remark="No answer",
            attempt_no=1,
            valid_dates=["2026-12-26"],
            session=session,
        )
        assert formats_seen == ["json_schema", "json_object"]
        assert res.classification is not None
        assert res.classification.intent == "redirect"

    # Saturday 26 Dec 2026 voice greeting must NOT say "tomorrow" (Sunday is skipped)
    sat_utc = datetime(2026, 12, 26, 10, 0, tzinfo=IST).astimezone(timezone.utc)
    script = get_voice_greeting_script("en", "boAt", "DLVSAT", 850, reference_utc=sat_utc)
    assert "day after tomorrow (Mon 28 Dec)" in script
    assert "re-attempt tomorrow (" not in script


def test_llm_confirm_and_reject_intents_drive_pending_action():
    from app.agent import handle_customer_message, start_conversation
    from app.db import configure_database, get_session_factory, reset_database
    from app.llm import STRICT_JSON_SCHEMA
    import tempfile
    from pathlib import Path

    enum_vals = set(STRICT_JSON_SCHEMA["json_schema"]["schema"]["properties"]["intent"]["enum"])
    assert {"confirm", "reject"}.issubset(enum_vals)

    payload_seq = iter([
        {"intent": "reattempt", "confidence": 0.95, "reply": "", "day_offset": 1, "slot": "morning", "line1": None, "landmark": None, "pincode": None, "malformed_pincode": None},
        {"intent": "confirm", "confidence": 0.95, "reply": "", "day_offset": None, "slot": None, "line1": None, "landmark": None, "pincode": None, "malformed_pincode": None},
        {"intent": "reattempt", "confidence": 0.95, "reply": "", "day_offset": 1, "slot": "evening", "line1": None, "landmark": None, "pincode": None, "malformed_pincode": None},
        {"intent": "reject", "confidence": 0.95, "reply": "", "day_offset": None, "slot": None, "line1": None, "landmark": None, "pincode": None, "malformed_pincode": None},
    ])

    def handler(request: httpx.Request) -> httpx.Response:
        body = next(payload_seq)
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": json.dumps(body)}}],
                "usage": {"prompt_tokens": 300, "completion_tokens": 40},
            },
        )

    with tempfile.TemporaryDirectory() as td:
        configure_database(f"sqlite:///{Path(td)/'confirm.db'}", create_tables=True)
        sf = get_session_factory()
        cfg = _base_live_settings(max_llm_spend_usd=1.0)
        adapter = LLMAdapter(settings=cfg, transport=httpx.MockTransport(handler))
        ndr = {
            "ndr_id": "NDR-LLM-C1",
            "awb": "AWB_LLM_C1",
            "brand": "boAt",
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "attempt_no": 1,
            "payment_mode": "COD",
            "cod_amount": 799,
            "customer": {"name": "Asha", "phone": "9876543210", "preferred_language": "en"},
            "address": {"line1": "10 Main St", "landmark": "Park", "city": "Bengaluru", "pincode": "560038"},
        }
        with sf() as s:
            st = start_conversation(s, ndr, is_eval=True, source="eval")
            cid = st["conversation_id"]
            # Propose reattempt (narrowed live Tier 0 routes this to the LLM)
            res_prop = handle_customer_message(s, cid, "tomorrow morning", llm_adapter=adapter)
            assert res_prop["state"] == "AWAITING_CONFIRMATION"
            # Natural phrasing that falls past Tier 0 -> LLM returns "confirm"
            res_ok = handle_customer_message(s, cid, "yup ship it at that time", llm_adapter=adapter)
            assert res_ok["action_executed"] == "reattempt"
            assert res_ok["outcome"] == "REATTEMPT"

            st2 = start_conversation(s, {**ndr, "ndr_id": "NDR-LLM-C2", "awb": "AWB_LLM_C2"}, is_eval=True, source="eval")
            cid2 = st2["conversation_id"]
            res_prop2 = handle_customer_message(s, cid2, "tomorrow evening", llm_adapter=adapter)
            assert res_prop2["state"] == "AWAITING_CONFIRMATION"
            res_no = handle_customer_message(s, cid2, "actually skip that slot", llm_adapter=adapter)
            assert res_no["action_executed"] is None
            assert res_no["pending_action"] is None
            assert res_no["state"] == "AWAITING_INTENT"
        reset_database()

