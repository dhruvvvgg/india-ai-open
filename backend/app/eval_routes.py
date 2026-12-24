"""Evaluation hook endpoints gated by ENABLE_EVAL_HOOKS.

Provides the exact stateless contract used by automated graders:
- POST /api/eval/conversations {"awb": str, "tms_api_key": str}
- POST /api/eval/conversations/{conversation_id}/messages {"text": str}
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from .agent import handle_customer_message, start_conversation
from .config import load_settings
from .db import (
    Conversation,
    decrypt_secret,
    get_db,
    get_session_factory,
)
from .tms_client import TMSClient, TMSError, TMSNonRetryableError

logger = logging.getLogger("dellivery.eval")

router = APIRouter(prefix="/api/eval", tags=["eval"])


def _require_eval_enabled() -> None:
    if not load_settings().enable_eval_hooks:
        raise HTTPException(status_code=404, detail="Eval hooks are disabled")


_NO_REPLY_MARKERS = {"", "[no reply]", "[no_reply]", "__no_reply__", "no_reply"}


class EvalStartRequest(BaseModel):
    awb: str = Field(..., min_length=1, max_length=128)
    tms_api_key: str = Field(..., min_length=1, max_length=512)


class EvalMessageRequest(BaseModel):
    text: str = Field(default="")


def _merge_ndr_and_shipment(
    awb: str,
    ndr: dict[str, Any] | None,
    shipment: dict[str, Any] | None,
) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    if shipment:
        merged.update(shipment)
    if ndr:
        for key, value in ndr.items():
            if value is not None:
                merged[key] = value
    merged.setdefault("awb", awb)
    if ndr and isinstance(ndr.get("customer"), dict):
        merged["customer"] = ndr["customer"]
    elif shipment and isinstance(shipment.get("customer"), dict):
        merged["customer"] = shipment["customer"]
    if ndr and isinstance(ndr.get("address"), dict):
        addr = dict(shipment.get("address", {})) if shipment and isinstance(shipment.get("address"), dict) else {}
        addr.update({k: v for k, v in ndr["address"].items() if v is not None})
        merged["address"] = addr
    return merged


def _already_resolved_opener(awb: str, status: str, next_attempt: dict[str, Any] | None = None) -> str:
    st = (status or "").upper()
    if st == "RTO_CONFIRMED":
        return f"Order {awb} is already confirmed for return (RTO). No further action has been taken."
    if st in ("REATTEMPT", "REATTEMPT_SCHEDULED"):
        slot = (next_attempt or {}).get("slot") or ""
        dt = (next_attempt or {}).get("date") or ""
        detail = f" for {dt} ({slot})" if dt else ""
        return f"Order {awb} already has a delivery re-attempt scheduled{detail}. Please reply if you need help."
    return f"Order {awb} is already updated ({st}). No duplicate changes have been made."


@router.post("/conversations")
def create_eval_conversation(
    body: EvalStartRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from .agent import handle_reminder
    from .db import Message, hash_api_key

    _require_eval_enabled()
    awb = body.awb.strip()
    api_key = body.tms_api_key.strip()
    if not awb or not api_key:
        raise HTTPException(status_code=422, detail="awb and tms_api_key are required")

    key_hash = hash_api_key(api_key)
    existing = (
        db.query(Conversation)
        .filter(
            Conversation.is_eval.is_(True),
            Conversation.tms_key_hash == key_hash,
            Conversation.awb == awb,
            Conversation.status.in_(("OPEN", "AWAITING_CONFIRMATION", "AWAITING_INFO", "ESCALATED")),
        )
        .order_by(Conversation.created_at.desc())
        .first()
    )
    if existing is not None:
        first_msg = (
            db.query(Message)
            .filter(Message.conversation_id == existing.id, Message.direction == "outbound")
            .order_by(Message.id.asc())
            .first()
        )
        return {
            "conversation_id": str(existing.id),
            "messages": [{"text": str(first_msg.text)}] if first_msg else [],
        }

    settings = load_settings()
    client = TMSClient(
        api_key=api_key,
        session_factory=get_session_factory(),
        max_retry_budget_sec=min(settings.max_sync_retry_budget_sec, settings.max_turn_budget_sec),
    )

    ndr: dict[str, Any] | None = None
    shipment: dict[str, Any] | None = None
    last_err: Exception | None = None

    try:
        ndr = client.get_ndr_by_awb(awb)
    except TMSNonRetryableError as exc:
        if exc.status_code in (401, 403):
            raise HTTPException(status_code=401, detail="Invalid TMS API key") from exc
        last_err = exc
    except TMSError as exc:
        last_err = exc

    try:
        shipment = client.get_shipment(awb)
    except TMSNonRetryableError as exc:
        if exc.status_code in (401, 403):
            raise HTTPException(status_code=401, detail="Invalid TMS API key") from exc
        if exc.status_code == 404 and ndr is None:
            raise HTTPException(status_code=404, detail=f"AWB {awb} not found in TMS") from exc
        last_err = exc
    except TMSError as exc:
        last_err = exc

    if ndr is None and shipment is None:
        if isinstance(last_err, TMSNonRetryableError) and last_err.status_code == 404:
            raise HTTPException(status_code=404, detail=f"AWB {awb} not found in TMS") from last_err
        detail = f"Failed to fetch NDR or shipment for AWB {awb}"
        if last_err is not None:
            detail = f"{detail}: {last_err}"
        raise HTTPException(status_code=422, detail=detail)

    ndr_payload = _merge_ndr_and_shipment(awb, ndr, shipment)
    ship_status = str((shipment or {}).get("status") or "").upper()
    if ship_status in ("RTO_CONFIRMED", "REATTEMPT", "REATTEMPT_SCHEDULED", "DELIVERED"):
        from .db import encrypt_secret
        from .agent import _save_outbound
        from .pii import PIIVault

        conv = Conversation(
            awb=awb,
            ndr_id=str((ndr or {}).get("ndr_id") or f"NDR-{awb}"),
            brand=str(ndr_payload.get("brand") or "default"),
            reason_code=str(ndr_payload.get("reason_code") or "CUSTOMER_NOT_REACHABLE"),
            attempt_no=int(ndr_payload.get("attempt_no") or 1),
            city=str(((ndr_payload.get("address") or {}).get("city")) or ""),
            language="en",
            status="RESOLVED" if ship_status != "RTO_CONFIRMED" else "RTO_CONFIRMED",
            outcome="ALREADY_RESOLVED",
            state="CLOSED",
            tms_api_key_enc=encrypt_secret(api_key),
            tms_key_hash=key_hash,
            is_eval=True,
            source="eval",
        )
        db.add(conv)
        db.flush()
        msg = _save_outbound(
            db,
            conv,
            _already_resolved_opener(awb, ship_status, (shipment or {}).get("next_attempt")),
            vault=PIIVault(),
            customer_phone=None,
            channel="whatsapp",
            metadata={"kind": "already_resolved"},
        )
        db.commit()
        return {
            "conversation_id": str(conv.id),
            "messages": [{"text": str(msg["text"])}],
        }

    try:
        result = start_conversation(
            db,
            ndr_payload,
            tms_client=client,
            tms_api_key=api_key,
            is_eval=True,
            source="eval",
        )
        db.commit()
    except TMSError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=f"TMS error starting conversation: {exc}") from exc

    return {
        "conversation_id": str(result["conversation_id"]),
        "messages": [{"text": str(m.get("text", ""))} for m in result.get("messages", [])],
    }


@router.post("/conversations/{conversation_id}/messages")
def send_eval_message(
    conversation_id: str,
    body: EvalMessageRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from .agent import handle_reminder

    _require_eval_enabled()
    conv = db.get(Conversation, conversation_id)
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found")

    if not conv.tms_api_key_enc:
        raise HTTPException(
            status_code=422,
            detail="Conversation does not have an encrypted TMS API key bound",
        )

    raw_text = body.text or ""
    if len(raw_text) > 10000:
        raw_text = raw_text[:10000]

    # Synchronous no-reply markers: 1st silence sends 1 reminder, 2nd escalates with 0 messages
    if raw_text.strip().lower() in _NO_REPLY_MARKERS:
        res_rem = handle_reminder(db, conversation_id)
        db.commit()
        return {
            "messages": [{"text": str(m.get("text", ""))} for m in res_rem.get("messages", [])],
        }

    try:
        api_key = decrypt_secret(conv.tms_api_key_enc)
    except ValueError as exc:
        logger.error("Failed to decrypt eval key for conversation %s", conversation_id)
        raise HTTPException(status_code=401, detail="Stored TMS key cannot be decrypted") from exc

    settings = load_settings()
    client = TMSClient(
        api_key=api_key,
        session_factory=get_session_factory(),
        max_retry_budget_sec=min(settings.max_sync_retry_budget_sec, settings.max_turn_budget_sec),
    )

    try:
        result = handle_customer_message(
            db,
            conversation_id,
            raw_text,
            tms_client=client,
            channel="whatsapp",
            turn_budget_sec=settings.max_turn_budget_sec,
        )
        db.commit()
    except TMSError as exc:
        db.rollback()
        logger.warning("Handled TMSError on eval turn conversation=%s: %s", conversation_id, exc)
        return {
            "messages": [
                {
                    "text": "Sorry, we are checking the status of your previous request with our operations team to avoid duplicate updates."
                }
            ]
        }

    return {
        "messages": [{"text": str(m.get("text", ""))} for m in result.get("messages", [])],
    }
