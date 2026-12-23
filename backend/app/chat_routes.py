"""Customer-facing WhatsApp-style simulator routes."""

from __future__ import annotations

import logging
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from .agent import handle_customer_message, handle_reminder, start_conversation
from .config import load_settings, now_utc
from .db import (
    Conversation,
    decrypt_secret,
    get_db,
    get_session_factory,
    hash_api_key,
)
from .ops_routes import serialize_conversation_summary, upsert_ndr_event
from .rate_limit import enforce_public_ip_rate_limit
from .tms_client import TMSClient, TMSError

logger = logging.getLogger("dellivery.chat")

router = APIRouter(
    prefix="/api/chat",
    tags=["chat"],
    dependencies=[Depends(enforce_public_ip_rate_limit)],
)

# Verified serviceable sample pincodes per pilot city for local demo mode only.
_CITY_DEFAULTS: dict[str, tuple[str, str, str]] = {
    "Bengaluru": ("Flat 101, Indiranagar 100ft Rd", "Near Metro Station", "560038"),
    "Mumbai": ("204, Nariman Point Residency", "Near Station Road", "400021"),
    "Delhi": ("B-17, Green Park Extension", "Near SBI ATM", "110016"),
    "Pune": ("Plot 9, Kothrud Lane 4", "Near City Pride", "411021"),
    "Hyderabad": ("12, Gachibowli Enclave", "Near Apollo Pharmacy", "500032"),
    "Chennai": ("14, Adyar Main Road", "Near Bus Stand", "600020"),
    "Coimbatore": ("8, RS Puram Cross", "Near Government School", "641012"),
    "Jaipur": ("45, Malviya Nagar", "Near Gaurav Tower", "302017"),
    "Lucknow": ("22, Gomti Nagar", "Near Reliance Fresh", "226010"),
    "Patna": ("11, Boring Road", "Near Kali Mandir", "800012"),
}

_REASON_REMARKS: dict[str, str] = {
    "CUSTOMER_NOT_REACHABLE": "Phone switched off, no answer at door",
    "ADDRESS_ISSUE": "Address incomplete, house number missing",
    "FUTURE_DELIVERY_REQUESTED": "Customer asked to come later",
    "COD_NOT_READY": "Customer did not have cash",
    "CUSTOMER_REFUSED": "Refused at door",
}


class SpawnRequest(BaseModel):
    reason_code: str = "CUSTOMER_NOT_REACHABLE"
    language: str | None = None
    brand: str | None = "The Souled Store"
    city: str | None = "Bengaluru"
    attempt_no: int = Field(default=1, ge=1, le=3)
    cod_amount: float = Field(default=899.0, ge=0.0)
    customer_name: str | None = None
    tms_api_key: str | None = None


class ChatMessageRequest(BaseModel):
    text: str = Field(..., min_length=1)


@router.get("/conversations")
def list_chat_conversations(
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    convs = (
        db.query(Conversation)
        .filter(Conversation.is_eval.is_(False))
        .order_by(Conversation.updated_at.desc())
        .limit(limit)
        .all()
    )
    items = [serialize_conversation_summary(db, c, unmask=False) for c in convs]
    return {"conversations": items, "total": len(items)}


@router.post("/spawn")
def spawn_sandbox_ndr(
    body: SpawnRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    settings = load_settings()
    reason_code = body.reason_code.strip().upper()
    if reason_code not in _REASON_REMARKS:
        reason_code = "CUSTOMER_NOT_REACHABLE"

    explicit_key = (body.tms_api_key or "").strip()
    api_key = explicit_key or settings.tms_api_key
    is_demo = False
    tms_sync_note: str | None = None
    ndr_payload: dict[str, Any] | None = None
    client: TMSClient | None = None

    if api_key:
        client = TMSClient(api_key=api_key, session_factory=get_session_factory())
        try:
            ndr_payload = client.create_sandbox_ndr(
                reason_code=reason_code,
                language=body.language,
                customer_name=body.customer_name,
            )
            if body.brand and not ndr_payload.get("brand"):
                ndr_payload["brand"] = body.brand
            if body.attempt_no and not ndr_payload.get("attempt_no"):
                ndr_payload["attempt_no"] = body.attempt_no
            tms_sync_note = (
                "Spawned live NDR on TMS sandbox. Note: brand, city, and attempt selectors "
                "apply only to local demo NDRs."
            )
        except TMSError as exc:
            if explicit_key:
                raise HTTPException(status_code=502, detail=f"TMS sandbox spawn failed: {exc}") from exc
            logger.warning("Default TMS spawn failed (%s); falling back to local demo NDR", exc)
            ndr_payload = None
            client = None

    if ndr_payload is None:
        is_demo = True
        city = (body.city or "Bengaluru").strip()
        line1, landmark, pincode = _CITY_DEFAULTS.get(city, _CITY_DEFAULTS["Bengaluru"])
        suffix = uuid4().hex[:8].upper()
        awb = f"DEMO{suffix}"
        ndr_payload = {
            "ndr_id": f"NDRD{suffix}",
            "awb": awb,
            "brand": body.brand or "The Souled Store",
            "reason_code": reason_code,
            "courier_remark": _REASON_REMARKS[reason_code],
            "attempt_no": body.attempt_no,
            "attempted_at": now_utc().isoformat(),
            "payment_mode": "COD",
            "cod_amount": float(body.cod_amount),
            "customer": {
                "name": body.customer_name or "Demo Customer",
                # Synthetic placeholder phone for local demo mode (never a real subscriber number).
                "phone": "9000000000",
                "preferred_language": body.language,
            },
            "address": {
                "line1": line1,
                "landmark": landmark,
                "city": city,
                "pincode": pincode,
            },
            "items": [{"sku": "SKU-DEMO-1", "name": "Order Item", "qty": 1}],
        }
        tms_sync_note = "Local demo NDR (no live TMS_API_KEY configured). Writes are simulated locally."

    source = "demo" if is_demo else "chat_sandbox"
    key_hash = hash_api_key(api_key) if (api_key and not is_demo) else ""
    ndr_row = upsert_ndr_event(
        db,
        ndr_payload,
        source=source,
        is_eval=False,
        tenant_key_hash=key_hash,
    )
    if body.language:
        ndr_row.preferred_language = body.language

    try:
        result = start_conversation(
            db,
            ndr_row,
            tms_client=client,
            tms_api_key=(None if is_demo else api_key),
            is_eval=False,
            source=source,
        )
        db.commit()
    except TMSError as exc:
        db.rollback()
        raise HTTPException(status_code=502, detail=f"TMS error starting chat: {exc}") from exc

    return {
        "conversation_id": str(result["conversation_id"]),
        "awb": str(result["awb"]),
        "ndr_id": ndr_row.ndr_id,
        "brand": ndr_row.brand,
        "reason_code": ndr_row.reason_code,
        "language": str(result.get("language", "en")),
        "is_demo": is_demo,
        "status": str(result.get("status", "OPEN")),
        "messages": [{"text": str(m.get("text", "")), "language": m.get("language")} for m in result.get("messages", [])],
        "tms_sync_note": tms_sync_note,
    }


@router.post("/conversations/{conversation_id}/messages")
def send_chat_message(
    conversation_id: str,
    body: ChatMessageRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    conv = db.get(Conversation, conversation_id)
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found")

    client: TMSClient | None = None
    if conv.tms_api_key_enc:
        try:
            key = decrypt_secret(conv.tms_api_key_enc)
            if key:
                client = TMSClient(api_key=key, session_factory=get_session_factory())
        except ValueError:
            client = None
    elif conv.source != "demo" and not conv.is_eval:
        cfg_key = load_settings().tms_api_key
        if cfg_key:
            client = TMSClient(api_key=cfg_key, session_factory=get_session_factory())

    try:
        result = handle_customer_message(
            db,
            conversation_id,
            body.text,
            tms_client=client,
            channel="whatsapp",
        )
        db.commit()
    except TMSError as exc:
        db.rollback()
        logger.warning("Unexpected TMSError on chat message conversation=%s: %s", conversation_id, exc)
        raise HTTPException(status_code=502, detail=f"TMS upstream error: {exc}") from exc

    return result


@router.post("/conversations/{conversation_id}/reminder")
def trigger_chat_reminder(
    conversation_id: str,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    conv = db.get(Conversation, conversation_id)
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    result = handle_reminder(db, conversation_id)
    db.commit()
    return result
