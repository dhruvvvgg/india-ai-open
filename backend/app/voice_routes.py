"""Interactive outbound voice simulator and Twilio TwiML Gather adapter routes."""

from __future__ import annotations

import html
import logging
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from .agent import handle_voice_input
from .config import IST, load_settings, now_utc, valid_reattempt_dates_ist
from .db import (
    Conversation,
    NDREvent,
    TimelineEvent,
    VoiceCall,
    decrypt_secret,
    get_db,
    get_session_factory,
    json_dumps,
    json_loads,
)
from .ops_routes import _iso
from .rate_limit import enforce_public_ip_rate_limit
from .tms_client import TMSClient, TMSError
from .voice import (
    build_twiml_gather,
    estimate_voice_cost_inr,
    get_next_valid_delivery_info,
    get_voice_greeting_script,
    get_voice_provider,
)

logger = logging.getLogger("dellivery.voice_routes")

router = APIRouter(
    prefix="/api/voice",
    tags=["voice"],
    dependencies=[Depends(enforce_public_ip_rate_limit)],
)


def _next_valid_ist_date_and_label(lang: str) -> tuple[str, str]:
    iso_date, label, _offset, _shifted = get_next_valid_delivery_info(language=lang)
    return iso_date, label


def _elapsed_duration_sec(call: VoiceCall, now: datetime) -> int:
    if call.created_at is None:
        return 0
    created = call.created_at if call.created_at.tzinfo else call.created_at.replace(tzinfo=timezone.utc)
    return max(0, int(round((now - created).total_seconds())))


def _resolve_tms_client(conv: Conversation) -> TMSClient | None:
    key: str | None = None
    if conv.tms_api_key_enc:
        try:
            key = decrypt_secret(conv.tms_api_key_enc)
        except ValueError:
            key = None
    if not key and conv.source != "demo" and not conv.is_eval:
        cfg_key = load_settings().tms_api_key
        if cfg_key:
            key = cfg_key
    if not key:
        return None
    return TMSClient(api_key=key, session_factory=get_session_factory())


def _serialize_voice_call(call: VoiceCall) -> dict[str, Any]:
    lang = call.language or "en"
    next_iso, next_label = _next_valid_ist_date_and_label(lang)
    return {
        "id": call.id,
        "call_id": call.id,
        "conversation_id": call.conversation_id,
        "awb": call.awb,
        "provider": call.provider,
        "external_call_sid": call.external_call_sid,
        "status": call.status,
        "language": lang,
        "transcript": json_loads(call.transcript_json, []) or [],
        "dtmf_digits": call.dtmf_digits,
        "outcome": call.outcome,
        "duration_sec": int(call.duration_sec or 0),
        "estimated_cost_inr": float(call.estimated_cost_inr or 0.0),
        "next_iso_date": next_iso,
        "next_date_label": next_label,
        "created_at": _iso(call.created_at),
        "ended_at": _iso(call.updated_at) if call.status == "COMPLETED" else None,
    }


class StartVoiceCallRequest(BaseModel):
    conversation_id: str
    language: str | None = None


class VoiceTurnRequest(BaseModel):
    dtmf: str | None = None
    transcript: str | None = None
    text: str | None = None


@router.post("/calls")
def start_voice_call(
    body: StartVoiceCallRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    conv = db.get(Conversation, body.conversation_id)
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found")

    key_hash = conv.tms_key_hash or ""
    ndr = (
        db.query(NDREvent)
        .filter(NDREvent.tenant_key_hash == key_hash, NDREvent.awb == conv.awb)
        .one_or_none()
    )
    if ndr is None:
        ndr = db.query(NDREvent).filter(NDREvent.awb == conv.awb).first()

    lang = (body.language or conv.language or "en").strip().lower()
    if lang not in ("en", "hinglish", "hi", "ta"):
        lang = "en"

    cod_amount = float(ndr.cod_amount) if ndr else 0.0
    phone = ndr.customer_phone if ndr else ""
    next_iso, next_label = _next_valid_ist_date_and_label(lang)
    greeting = get_voice_greeting_script(
        language=lang,
        brand=conv.brand,
        awb=conv.awb,
        cod_amount=cod_amount,
        next_date_label=next_label,
    )

    now = now_utc()
    call = VoiceCall(
        conversation_id=conv.id,
        awb=conv.awb,
        provider="simulator",
        external_call_sid=None,
        language=lang,
        status="INITIATING",
        transcript_json=json_dumps([]),
        dtmf_digits="",
        outcome=None,
        duration_sec=0,
        estimated_cost_inr=0.0,
        created_at=now,
        updated_at=now,
    )
    db.add(call)
    db.flush()

    settings = load_settings()
    provider = get_voice_provider(settings)
    callback_url = (
        f"{settings.webhook_base_url.rstrip('/')}/api/voice/twilio/gather?call_id={call.id}"
        if settings.webhook_base_url
        else None
    )
    placed = provider.place_call(phone, greeting, lang, callback_url=callback_url)

    call.provider = str(placed.get("provider") or "simulator")
    call.external_call_sid = placed.get("external_call_sid")
    call.status = str(placed.get("status") or "CONNECTED")
    transcript = [
        {
            "speaker": "agent",
            "text": greeting,
            "dtmf": None,
            "timestamp": _iso(now),
        }
    ]
    call.transcript_json = json_dumps(transcript)

    db.add(
        TimelineEvent(
            conversation_id=conv.id,
            awb=conv.awb,
            source="voice",
            event_type="VOICE_CALL_STARTED",
            summary=f"Outbound {call.provider} voice call initiated ({lang})",
            payload_json=json_dumps(
                {"provider": call.provider, "language": lang, "next_iso_date": next_iso}
            ),
            occurred_at=now,
        )
    )
    db.commit()
    db.refresh(call)

    payload = _serialize_voice_call(call)
    payload["spoken_script"] = greeting
    payload["agent_text"] = greeting
    payload["next_iso_date"] = next_iso
    payload["next_date_label"] = next_label
    return payload


def _map_executed_action_to_voice_outcome(action_executed: str | None) -> str | None:
    """Map only an action actually executed on THIS turn to a terminal voice outcome."""
    mapping = {
        "reattempt": "REATTEMPT",
        "address_update": "ADDRESS_UPDATE",
        "prepaid": "PREPAID_SWITCH",
        "rto": "RTO",
        "opt_out": "OPT_OUT",
        "handoff": "HANDOFF",
        "whatsapp_link": "WHATSAPP_LINK",
    }
    if not action_executed:
        return None
    return mapping.get(str(action_executed).strip().lower())


def _consecutive_unclear_count(transcript: list[dict[str, Any]]) -> int:
    """Count trailing consecutive unclear agent turns on this call."""
    count = 0
    for entry in reversed(transcript):
        speaker = str(entry.get("speaker") or "")
        if speaker == "customer" or speaker == "dtmf":
            continue
        if speaker == "agent":
            if entry.get("kind") == "voice_unclear":
                count += 1
            else:
                break
    return count


def _process_voice_turn(
    db: Session,
    call: VoiceCall,
    conv: Conversation,
    *,
    dtmf_input: str | None,
    spoken_input: str | None,
) -> dict[str, Any]:
    from .agent import _log_timeline, _msg_reminder, _save_outbound
    from .pii import PIIVault
    from .voice import (
        adapt_text_for_voice,
        classify_voice_intent,
        get_voice_ack_script,
        get_voice_reconciliation_script,
        get_voice_repeat_menu_script,
        get_voice_unclear_script,
    )

    client = _resolve_tms_client(conv)
    now = now_utc()
    transcript = json_loads(call.transcript_json, []) or []
    lang = str(call.language or conv.language or "en").strip().lower()
    if lang not in ("en", "hinglish", "hi", "ta"):
        lang = "en"

    # If shipment is locked in NEEDS_RECONCILIATION, do not offer automated rescheduling.
    if conv.outcome == "NEEDS_RECONCILIATION":
        if dtmf_input:
            transcript.append({"speaker": "dtmf", "text": f"Pressed {dtmf_input}", "dtmf": dtmf_input, "timestamp": _iso(now)})
            call.dtmf_digits = (call.dtmf_digits or "") + dtmf_input
        elif spoken_input:
            transcript.append({"speaker": "customer", "text": spoken_input, "dtmf": None, "timestamp": _iso(now)})
        agent_reply = get_voice_reconciliation_script(lang, conv.awb)
        transcript.append({"speaker": "agent", "text": agent_reply, "dtmf": None, "timestamp": _iso(now)})
        call.transcript_json = json_dumps(transcript)
        call.duration_sec = _elapsed_duration_sec(call, now)
        call.estimated_cost_inr = estimate_voice_cost_inr(call.duration_sec, load_settings())
        call.outcome = "HANDOFF"
        call.status = "COMPLETED"
        call.updated_at = now
        _log_timeline(db, conv, "VOICE_RECONCILIATION_HANDOFF", f"Voice call escalated shipment locked in NEEDS_RECONCILIATION ({conv.awb})")
        db.commit()
        next_iso, next_label = _next_valid_ist_date_and_label(lang)
        return {
            "call_id": call.id,
            "status": call.status,
            "language": lang,
            "agent_text": agent_reply,
            "spoken_script": agent_reply,
            "outcome": "HANDOFF",
            "ended": True,
            "tms_action": None,
            "transcript": transcript,
            "duration_sec": call.duration_sec,
            "estimated_cost_inr": call.estimated_cost_inr,
            "next_iso_date": next_iso,
            "next_date_label": next_label,
        }

    # Spoken intent routing BEFORE falling into the chat NDR reducer
    if not dtmf_input and spoken_input:
        from .lang import detect_language

        detected_lang = detect_language(spoken_input, current_language=lang)
        if detected_lang in ("en", "hinglish", "hi", "ta"):
            lang = detected_lang
            call.language = lang
        intent = classify_voice_intent(
            spoken_input,
            lang,
            has_pending_action=bool(conv.pending_action_json),
        )
        prior_unclear = _consecutive_unclear_count(transcript)
        if intent == "handoff":
            transcript.append({"speaker": "customer", "text": spoken_input, "dtmf": None, "timestamp": _iso(now)})
            conv.status = "NEEDS_OPS"
            conv.outcome = "HUMAN_HANDOFF"
            conv.state = "CLOSED"
            conv.pending_action_json = None
            agent_reply = get_voice_ack_script(lang, "human_ops")
            transcript.append({"speaker": "agent", "text": agent_reply, "dtmf": None, "timestamp": _iso(now)})
            call.transcript_json = json_dumps(transcript)
            call.duration_sec = _elapsed_duration_sec(call, now)
            call.estimated_cost_inr = estimate_voice_cost_inr(call.duration_sec, load_settings())
            call.outcome = "HANDOFF"
            call.status = "COMPLETED"
            call.updated_at = now
            _log_timeline(db, conv, "VOICE_SPOKEN_HANDOFF", f"Voice caller requested human ops: {spoken_input[:80]}")
            db.commit()
            next_iso, next_label = _next_valid_ist_date_and_label(lang)
            return {
                "call_id": call.id,
                "status": call.status,
                "language": lang,
                "agent_text": agent_reply,
                "spoken_script": agent_reply,
                "outcome": "HANDOFF",
                "ended": True,
                "tms_action": None,
                "transcript": transcript,
                "duration_sec": call.duration_sec,
                "estimated_cost_inr": call.estimated_cost_inr,
                "next_iso_date": next_iso,
                "next_date_label": next_label,
            }

        if intent == "whatsapp_link":
            transcript.append({"speaker": "customer", "text": spoken_input, "dtmf": None, "timestamp": _iso(now)})
            vault = PIIVault.from_json(conv.pii_vault_json)
            ndr = db.query(NDREvent).filter(NDREvent.awb == conv.awb).first()
            phone = (ndr.customer_phone if ndr else "") or ""
            _save_outbound(
                db,
                conv,
                _msg_reminder(lang, conv.brand, conv.awb),
                vault=vault,
                customer_phone=phone,
                channel="whatsapp",
                metadata={"kind": "voice_whatsapp_followup"},
            )
            conv.pii_vault_json = vault.to_json()
            agent_reply = get_voice_ack_script(lang, "whatsapp_link")
            transcript.append({"speaker": "agent", "text": agent_reply, "dtmf": None, "timestamp": _iso(now)})
            call.transcript_json = json_dumps(transcript)
            call.duration_sec = _elapsed_duration_sec(call, now)
            call.estimated_cost_inr = estimate_voice_cost_inr(call.duration_sec, load_settings())
            call.outcome = "WHATSAPP_LINK"
            call.status = "COMPLETED"
            call.updated_at = now
            _log_timeline(db, conv, "VOICE_SPOKEN_WHATSAPP", "Voice caller requested WhatsApp follow-up link")
            db.commit()
            next_iso, next_label = _next_valid_ist_date_and_label(lang)
            return {
                "call_id": call.id,
                "status": call.status,
                "language": lang,
                "agent_text": agent_reply,
                "spoken_script": agent_reply,
                "outcome": "WHATSAPP_LINK",
                "ended": True,
                "tms_action": None,
                "transcript": transcript,
                "duration_sec": call.duration_sec,
                "estimated_cost_inr": call.estimated_cost_inr,
                "next_iso_date": next_iso,
                "next_date_label": next_label,
            }

        if intent == "repeat_menu":
            next_iso, next_label = _next_valid_ist_date_and_label(lang)
            transcript.append({"speaker": "customer", "text": spoken_input, "dtmf": None, "timestamp": _iso(now)})
            agent_reply = get_voice_repeat_menu_script(lang, next_label)
            transcript.append({"speaker": "agent", "text": agent_reply, "dtmf": None, "timestamp": _iso(now)})
            call.transcript_json = json_dumps(transcript)
            call.duration_sec = _elapsed_duration_sec(call, now)
            call.estimated_cost_inr = estimate_voice_cost_inr(call.duration_sec, load_settings())
            call.outcome = None
            call.status = "CONNECTED"
            call.updated_at = now
            db.commit()
            return {
                "call_id": call.id,
                "status": call.status,
                "language": lang,
                "agent_text": agent_reply,
                "spoken_script": agent_reply,
                "outcome": None,
                "ended": False,
                "tms_action": None,
                "transcript": transcript,
                "duration_sec": call.duration_sec,
                "estimated_cost_inr": call.estimated_cost_inr,
                "next_iso_date": next_iso,
                "next_date_label": next_label,
            }

        if intent == "off_topic":
            transcript.append({"speaker": "customer", "text": spoken_input, "dtmf": None, "timestamp": _iso(now)})
            attempt = prior_unclear + 1
            agent_reply = get_voice_unclear_script(lang, attempt=attempt)
            if attempt >= 2:
                conv.status = "NEEDS_OPS"
                conv.outcome = "HUMAN_HANDOFF"
                conv.state = "CLOSED"
                conv.pending_action_json = None
                transcript.append({"speaker": "agent", "text": agent_reply, "dtmf": None, "timestamp": _iso(now)})
                call.outcome = "HANDOFF"
                call.status = "COMPLETED"
                ended = True
                _log_timeline(db, conv, "VOICE_UNCLEAR_HANDOFF", "Escalated to human ops after 2 consecutive unclear voice turns")
            else:
                transcript.append({"speaker": "agent", "text": agent_reply, "kind": "voice_unclear", "dtmf": None, "timestamp": _iso(now)})
                call.outcome = None
                call.status = "CONNECTED"
                ended = False
            call.transcript_json = json_dumps(transcript)
            call.duration_sec = _elapsed_duration_sec(call, now)
            call.estimated_cost_inr = estimate_voice_cost_inr(call.duration_sec, load_settings())
            call.updated_at = now
            db.commit()
            next_iso, next_label = _next_valid_ist_date_and_label(lang)
            return {
                "call_id": call.id,
                "status": call.status,
                "language": lang,
                "agent_text": agent_reply,
                "spoken_script": agent_reply,
                "outcome": call.outcome,
                "ended": ended,
                "tms_action": None,
                "transcript": transcript,
                "duration_sec": call.duration_sec,
                "estimated_cost_inr": call.estimated_cost_inr,
                "next_iso_date": next_iso,
                "next_date_label": next_label,
            }

    # Standard DTMF or spoken NDR action path
    try:
        result = handle_voice_input(
            db,
            conv.id,
            dtmf=dtmf_input,
            transcript=spoken_input,
            tms_client=client,
        )
    except TMSError as exc:
        db.rollback()
        logger.warning("Unexpected TMSError on voice turn call=%s: %s", call.id, exc)
        raise HTTPException(status_code=502, detail=f"TMS upstream error: {exc}") from exc

    now = now_utc()
    if dtmf_input:
        transcript.append(
            {
                "speaker": "dtmf",
                "text": f"Pressed {dtmf_input}",
                "dtmf": dtmf_input,
                "timestamp": _iso(now),
            }
        )
        call.dtmf_digits = (call.dtmf_digits or "") + dtmf_input
    elif spoken_input:
        transcript.append(
            {
                "speaker": "customer",
                "text": spoken_input,
                "dtmf": None,
                "timestamp": _iso(now),
            }
        )

    raw_reply = str(
        result.get("spoken_reply")
        or (result.get("messages", [{}])[0].get("text") if result.get("messages") else "")
        or ""
    )
    resolved_lang = str(result.get("language") or lang)
    agent_reply = adapt_text_for_voice(raw_reply, resolved_lang)
    transcript.append(
        {
            "speaker": "agent",
            "text": agent_reply,
            "dtmf": None,
            "timestamp": _iso(now),
        }
    )

    # STRICT terminal-only outcome & ended semantics: never inherit stale conv.outcome/status!
    action_executed = result.get("action_executed")
    terminal_outcome: str | None = _map_executed_action_to_voice_outcome(action_executed)
    ended = False

    if dtmf_input == "0":
        terminal_outcome = "HANDOFF"
        ended = True
    elif dtmf_input == "3":
        terminal_outcome = "WHATSAPP_LINK"
        ended = True
    elif dtmf_input in ("1", "2"):
        terminal_outcome = terminal_outcome or "REATTEMPT"
        ended = True
    elif dtmf_input == "9":
        terminal_outcome = "OPT_OUT"
        ended = True
    elif terminal_outcome is not None:
        ended = True
    else:
        # Mid-call confirmation, clarification, or off-topic redirect -> keep call open!
        terminal_outcome = None
        ended = False

    call.transcript_json = json_dumps(transcript)
    call.duration_sec = _elapsed_duration_sec(call, now)
    call.estimated_cost_inr = estimate_voice_cost_inr(call.duration_sec, load_settings())
    call.language = resolved_lang
    call.outcome = terminal_outcome
    call.status = "COMPLETED" if ended else "CONNECTED"
    call.updated_at = now
    db.commit()

    next_iso, next_label = _next_valid_ist_date_and_label(call.language)
    return {
        "call_id": call.id,
        "status": call.status,
        "language": call.language,
        "agent_text": agent_reply,
        "spoken_script": agent_reply,
        "outcome": terminal_outcome,
        "ended": ended,
        "tms_action": action_executed if ended else None,
        "transcript": transcript,
        "duration_sec": call.duration_sec,
        "estimated_cost_inr": call.estimated_cost_inr,
        "next_iso_date": next_iso,
        "next_date_label": next_label,
    }


@router.post("/calls/{call_id}/turn")
def submit_voice_turn(
    call_id: str,
    body: VoiceTurnRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    call = db.get(VoiceCall, call_id)
    if call is None:
        raise HTTPException(status_code=404, detail="Voice call not found")

    conv = db.get(Conversation, call.conversation_id)
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found")

    spoken_input = (body.transcript or body.text or "").strip() or None
    dtmf_input = (body.dtmf or "").strip() or None
    if not spoken_input and not dtmf_input:
        raise HTTPException(status_code=400, detail="Provide dtmf or transcript")

    return _process_voice_turn(
        db,
        call,
        conv,
        dtmf_input=dtmf_input,
        spoken_input=spoken_input,
    )


@router.post("/twilio/gather")
async def twilio_gather_callback(
    request: Request,
    call_id: str = Query(default=""),
    db: Session = Depends(get_db),
) -> Response:
    """Form-encoded Twilio TwiML Gather webhook handler (legacy simulator mapping)."""
    form = await request.form()
    params = {str(k): str(v) for k, v in form.items()}
    settings = load_settings()
    if settings.twilio_auth_token:
        from .voice import verify_twilio_signature

        sig = request.headers.get("X-Twilio-Signature")
        if not verify_twilio_signature(str(request.url), params, sig, settings.twilio_auth_token):
            raise HTTPException(status_code=403, detail="Invalid X-Twilio-Signature")

    digits = str(form.get("Digits") or "").strip() or None
    speech = str(form.get("SpeechResult") or "").strip() or None
    ext_sid = str(form.get("CallSid") or "").strip() or None

    call = db.get(VoiceCall, call_id) if call_id else None
    if call is None and ext_sid:
        call = db.query(VoiceCall).filter(VoiceCall.external_call_sid == ext_sid).first()

    if call is None:
        twiml = '<?xml version="1.0" encoding="UTF-8"?><Response><Say>Sorry, we could not locate your delivery call.</Say><Hangup/></Response>'
        return Response(content=twiml, media_type="application/xml")

    conv = db.get(Conversation, call.conversation_id)
    if conv is None:
        twiml = '<?xml version="1.0" encoding="UTF-8"?><Response><Say>Sorry, order details are unavailable.</Say><Hangup/></Response>'
        return Response(content=twiml, media_type="application/xml")

    action_url = (
        f"{settings.webhook_base_url.rstrip('/')}/api/voice/twilio/gather?call_id={call.id}"
        if settings.webhook_base_url
        else f"/api/voice/twilio/gather?call_id={call.id}"
    )

    if not digits and not speech:
        next_iso, next_label = _next_valid_ist_date_and_label(call.language or conv.language or "en")
        ndr = (
            db.query(NDREvent)
            .filter(NDREvent.tenant_key_hash == (conv.tms_key_hash or ""), NDREvent.awb == conv.awb)
            .one_or_none()
        )
        greeting = get_voice_greeting_script(
            language=call.language or conv.language or "en",
            brand=conv.brand,
            awb=conv.awb,
            cod_amount=float(ndr.cod_amount) if ndr else 0.0,
            next_date_label=next_label,
        )
        _ = next_iso
        xml = build_twiml_gather(greeting, action_url, language=call.language or "en")
        return Response(content=xml, media_type="application/xml")

    turn = _process_voice_turn(db, call, conv, dtmf_input=digits, spoken_input=speech)
    reply_text = str(turn.get("agent_text") or "Thank you.")
    if turn.get("ended"):
        xml = f'<?xml version="1.0" encoding="UTF-8"?><Response><Say>{html.escape(reply_text)}</Say><Hangup/></Response>'
    else:
        xml = build_twiml_gather(reply_text, action_url, language=call.language or "en")
    return Response(content=xml, media_type="application/xml")


def _build_conversation_voice_script(db: Session, conv: Conversation, lang: str) -> tuple[str, str]:
    key_hash = conv.tms_key_hash or ""
    ndr = (
        db.query(NDREvent)
        .filter(NDREvent.tenant_key_hash == key_hash, NDREvent.awb == conv.awb)
        .one_or_none()
    )
    if ndr is None:
        ndr = db.query(NDREvent).filter(NDREvent.awb == conv.awb).first()
    cod_amount = float(ndr.cod_amount) if ndr else 0.0
    next_iso, next_label = _next_valid_ist_date_and_label(lang)
    script = get_voice_greeting_script(
        language=lang,
        brand=conv.brand,
        awb=conv.awb,
        cod_amount=cod_amount,
        next_date_label=next_label,
    )
    return script, next_iso


@router.api_route("/twiml", methods=["GET", "POST"])
async def voice_twiml_webhook(
    request: Request,
    conversation_id: str = Query(default=""),
    db: Session = Depends(get_db),
) -> Response:
    """Return signed Twilio TwiML <Gather> prompt for an outbound NDR call."""
    settings = load_settings()
    params: dict[str, str] = {}
    if request.method == "POST":
        form = await request.form()
        params = {str(k): str(v) for k, v in form.items()}
    if settings.twilio_auth_token:
        from .voice import verify_twilio_signature

        sig = request.headers.get("X-Twilio-Signature")
        if not verify_twilio_signature(str(request.url), params, sig, settings.twilio_auth_token):
            raise HTTPException(status_code=403, detail="Invalid X-Twilio-Signature")

    conv = db.get(Conversation, conversation_id) if conversation_id else None
    if conv is None:
        conv = db.query(Conversation).filter(Conversation.is_eval.is_(False)).order_by(Conversation.created_at.desc()).first()
    if conv is None:
        xml = '<?xml version="1.0" encoding="UTF-8"?><Response><Say>No pending shipment found.</Say><Hangup/></Response>'
        return Response(content=xml, media_type="application/xml")

    lang = conv.language or "en"
    script, _next_iso = _build_conversation_voice_script(db, conv, lang)
    base = settings.webhook_base_url.rstrip("/") if settings.webhook_base_url else ""
    action_url = f"{base}/api/voice/gather?conversation_id={conv.id}"
    xml = build_twiml_gather(script, action_url, language=lang)
    return Response(content=xml, media_type="application/xml")


@router.post("/gather")
async def voice_gather_webhook(
    request: Request,
    conversation_id: str = Query(default=""),
    db: Session = Depends(get_db),
) -> Response:
    """Signed Twilio <Gather> handler mapping 1=reattempt, 2=prepaid, 3=human_ops, 9=opt_out."""
    from .agent import _execute_confirmed_action, _handle_opt_out
    from .pii import PIIVault
    from .voice import get_voice_ack_script, parse_twilio_gather_dtmf, verify_twilio_signature

    form = await request.form()
    params = {str(k): str(v) for k, v in form.items()}
    settings = load_settings()
    if settings.twilio_auth_token:
        sig = request.headers.get("X-Twilio-Signature")
        if not verify_twilio_signature(str(request.url), params, sig, settings.twilio_auth_token):
            raise HTTPException(status_code=403, detail="Invalid X-Twilio-Signature")

    digits = str(form.get("Digits") or "").strip()
    conv = db.get(Conversation, conversation_id) if conversation_id else None
    if conv is None:
        xml = '<?xml version="1.0" encoding="UTF-8"?><Response><Say>Shipment not found.</Say><Hangup/></Response>'
        return Response(content=xml, media_type="application/xml")

    lang = conv.language or "en"
    action = parse_twilio_gather_dtmf(digits)
    vault = PIIVault.from_json(conv.pii_vault_json)
    ndr = db.query(NDREvent).filter(NDREvent.awb == conv.awb).first()
    phone = (ndr.customer_phone if ndr else "") or ""
    client = _resolve_tms_client(conv)
    now = now_utc()

    if action.action == "reattempt" and action.iso_date:
        msg, executed = _execute_confirmed_action(
            db,
            conv,
            {"type": "reattempt", "date": action.iso_date, "day_offset": action.day_offset, "slot": action.slot or "morning"},
            vault=vault,
            tms_client=client,
            customer_phone=phone,
            channel="voice",
        )
        say_text = get_voice_ack_script(lang, "reattempt", iso_date=action.iso_date, slot=action.slot or "morning") if executed else msg["text"]
        db.add(TimelineEvent(conversation_id=conv.id, awb=conv.awb, source="voice", event_type="TWILIO_DTMF_REATTEMPT", summary=f"Twilio DTMF 1 scheduled {action.iso_date} {action.slot}", payload_json=json_dumps({"digit": "1", "executed": executed}), occurred_at=now))
    elif action.action == "prepaid":
        msg, executed = _execute_confirmed_action(
            db,
            conv,
            {"type": "prepaid"},
            vault=vault,
            tms_client=client,
            customer_phone=phone,
            channel="voice",
        )
        say_text = msg["text"] if executed else msg["text"]
        db.add(TimelineEvent(conversation_id=conv.id, awb=conv.awb, source="voice", event_type="TWILIO_DTMF_PREPAID", summary="Twilio DTMF 2 requested prepaid payment link", payload_json=json_dumps({"digit": "2", "executed": executed}), occurred_at=now))
    elif action.action == "human_ops":
        conv.status = "NEEDS_OPS"
        conv.outcome = "HUMAN_HANDOFF"
        conv.state = "CLOSED"
        say_text = get_voice_ack_script(lang, "human_ops")
        db.add(TimelineEvent(conversation_id=conv.id, awb=conv.awb, source="voice", event_type="TWILIO_DTMF_OPS", summary="Twilio DTMF 3 escalated call to human ops", payload_json=json_dumps({"digit": "3"}), occurred_at=now))
    elif action.action == "opt_out":
        res = _handle_opt_out(db, conv, vault=vault, tms_client=client, customer_phone=phone, channel="voice", source_note="Twilio DTMF 9")
        say_text = res["messages"][0]["text"] if res.get("messages") else "You have been opted out."
    else:
        say_text = "Sorry, invalid selection. Please press 1 to reschedule, 2 for prepaid link, 3 for human support, or 9 to opt out."

    conv.pii_vault_json = vault.to_json()
    db.commit()
    xml = f'<?xml version="1.0" encoding="UTF-8"?><Response><Say>{html.escape(say_text)}</Say><Hangup/></Response>'
    return Response(content=xml, media_type="application/xml")


@router.get("/audio/{conversation_id}")
def get_voice_audio(
    conversation_id: str,
    language: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> Response:
    """Return playable TTS audio (cached OpenAI TTS when live, lightweight WAV fallback offline)."""
    from .voice import synthesize_voice_audio_with_model

    conv = db.get(Conversation, conversation_id)
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    lang = (language or conv.language or "en").strip().lower()
    if lang not in ("en", "hinglish", "hi", "ta"):
        lang = "en"
    script, _next_iso = _build_conversation_voice_script(db, conv, lang)
    audio_bytes, media_type, source, model_used = synthesize_voice_audio_with_model(
        script, lang, load_settings()
    )
    return Response(
        content=audio_bytes,
        media_type=media_type,
        headers={
            "X-TTS-Source": source,
            "X-TTS-Model": model_used,
            "Cache-Control": "public, max-age=3600",
        },
    )


class VoiceTTSRequest(BaseModel):
    text: str
    language: str | None = "en"


@router.post("/tts")
def synthesize_tts_text(
    body: VoiceTTSRequest,
) -> Response:
    """Synthesize spoken audio for a short IVR reply (max 500 chars) using the cached TTS pipeline."""
    from .pii import enforce_output_safety, redact_for_log
    from .voice import synthesize_voice_audio_with_model

    raw = (body.text or "").strip()
    if not raw:
        raise HTTPException(status_code=400, detail="Text is required")
    if len(raw) > 500:
        raise HTTPException(status_code=422, detail="Text exceeds 500 character limit")

    lang = (body.language or "en").strip().lower()
    if lang not in ("en", "hinglish", "hi", "ta"):
        lang = "en"

    safe_text, _blocked = enforce_output_safety(raw, lang)
    safe_text = redact_for_log(safe_text)
    audio_bytes, media_type, source, model_used = synthesize_voice_audio_with_model(
        safe_text, lang, load_settings()
    )
    return Response(
        content=audio_bytes,
        media_type=media_type,
        headers={
            "X-TTS-Source": source,
            "X-TTS-Model": model_used,
            "Cache-Control": "public, max-age=3600",
        },
    )


@router.get("/calls/{call_id}")
def get_voice_call(
    call_id: str,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    call = db.get(VoiceCall, call_id)
    if call is None:
        raise HTTPException(status_code=404, detail="Voice call not found")
    return _serialize_voice_call(call)

