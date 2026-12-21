"""Interactive outbound voice simulator and Twilio adapter routes."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from .agent import handle_voice_input
from .config import load_settings, now_utc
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
from .tms_client import TMSClient
from .voice import (
    estimate_voice_cost_inr,
    get_voice_greeting_script,
    get_voice_provider,
)

logger = logging.getLogger("dellivery.voice_routes")

router = APIRouter(prefix="/api/voice", tags=["voice"])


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
    return {
        "id": call.id,
        "call_id": call.id,
        "conversation_id": call.conversation_id,
        "awb": call.awb,
        "provider": call.provider,
        "external_call_sid": call.external_call_sid,
        "status": call.status,
        "language": call.language,
        "transcript": json_loads(call.transcript_json, []) or [],
        "dtmf_digits": call.dtmf_digits,
        "outcome": call.outcome,
        "duration_sec": int(call.duration_sec or 0),
        "estimated_cost_inr": float(call.estimated_cost_inr or 0.0),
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

    ndr = db.query(NDREvent).filter(NDREvent.awb == conv.awb).one_or_none()
    lang = (body.language or conv.language or "en").strip().lower()
    if lang not in ("en", "hinglish", "hi", "ta"):
        lang = "en"

    cod_amount = float(ndr.cod_amount) if ndr else 0.0
    phone = ndr.customer_phone if ndr else ""
    greeting = get_voice_greeting_script(
        language=lang,
        brand=conv.brand,
        awb=conv.awb,
        cod_amount=cod_amount,
    )

    settings = load_settings()
    provider = get_voice_provider(settings)
    callback_url = f"{settings.webhook_base_url.rstrip('/')}/api/voice/calls" if settings.webhook_base_url else None
    placed = provider.place_call(phone, greeting, lang, callback_url=callback_url)

    now = now_utc()
    transcript = [
        {
            "speaker": "agent",
            "text": greeting,
            "dtmf": None,
            "timestamp": _iso(now),
        }
    ]
    call = VoiceCall(
        conversation_id=conv.id,
        awb=conv.awb,
        provider=str(placed.get("provider") or "simulator"),
        external_call_sid=placed.get("external_call_sid"),
        language=lang,
        status=str(placed.get("status") or "CONNECTED"),
        transcript_json=json_dumps(transcript),
        dtmf_digits="",
        outcome=None,
        duration_sec=15,
        estimated_cost_inr=estimate_voice_cost_inr(15, settings),
        created_at=now,
        updated_at=now,
    )
    db.add(call)
    db.add(
        TimelineEvent(
            conversation_id=conv.id,
            awb=conv.awb,
            source="voice",
            event_type="VOICE_CALL_STARTED",
            summary=f"Outbound {call.provider} voice call initiated ({lang})",
            payload_json=json_dumps({"provider": call.provider, "language": lang}),
            occurred_at=now,
        )
    )
    db.commit()
    db.refresh(call)

    payload = _serialize_voice_call(call)
    payload["spoken_script"] = greeting
    payload["agent_text"] = greeting
    return payload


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

    client = _resolve_tms_client(conv)
    result = handle_voice_input(
        db,
        conv.id,
        dtmf=dtmf_input,
        transcript=spoken_input,
        tms_client=client,
    )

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
    call.duration_sec = int(call.duration_sec or 15) + 20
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
    }


@router.get("/calls/{call_id}")
def get_voice_call(
    call_id: str,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    call = db.get(VoiceCall, call_id)
    if call is None:
        raise HTTPException(status_code=404, detail="Voice call not found")
    return _serialize_voice_call(call)
