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


def _process_voice_turn(
    db: Session,
    call: VoiceCall,
    conv: Conversation,
    *,
    dtmf_input: str | None,
    spoken_input: str | None,
) -> dict[str, Any]:
    client = _resolve_tms_client(conv)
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
    transcript = json_loads(call.transcript_json, []) or []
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

    agent_reply = str(
        result.get("spoken_reply")
        or (result.get("messages", [{}])[0].get("text") if result.get("messages") else "")
        or ""
    )
    transcript.append(
        {
            "speaker": "agent",
            "text": agent_reply,
            "dtmf": None,
            "timestamp": _iso(now),
        }
    )

    call.transcript_json = json_dumps(transcript)
    call.duration_sec = _elapsed_duration_sec(call, now)
    call.estimated_cost_inr = estimate_voice_cost_inr(call.duration_sec, load_settings())
    call.language = str(result.get("language") or call.language)
    if result.get("outcome"):
        call.outcome = str(result["outcome"])
    ended = bool(
        result.get("action_executed")
        or result.get("status") in ("RESOLVED", "RTO_CONFIRMED", "OPTED_OUT", "NEEDS_OPS")
        or dtmf_input in ("0", "1", "2", "3")
    )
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
        "outcome": call.outcome or result.get("outcome"),
        "ended": ended,
        "tms_action": result.get("action_executed"),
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
    """Form-encoded Twilio TwiML Gather webhook handler."""
    form = await request.form()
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

    settings = load_settings()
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


@router.get("/calls/{call_id}")
def get_voice_call(
    call_id: str,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    call = db.get(VoiceCall, call_id)
    if call is None:
        raise HTTPException(status_code=404, detail="Voice call not found")
    return _serialize_voice_call(call)
