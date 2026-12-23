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


class EvalStartRequest(BaseModel):
    awb: str = Field(..., min_length=1)
    tms_api_key: str = Field(..., min_length=1)


class EvalMessageRequest(BaseModel):
    text: str = Field(..., min_length=1)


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


@router.post("/conversations")
def create_eval_conversation(
    body: EvalStartRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _require_eval_enabled()
    awb = body.awb.strip()
    api_key = body.tms_api_key.strip()
    if not awb or not api_key:
        raise HTTPException(status_code=400, detail="awb and tms_api_key are required")

    client = TMSClient(
        api_key=api_key,
        session_factory=get_session_factory(),
        max_retry_budget_sec=load_settings().max_sync_retry_budget_sec,
    )

    ndr: dict[str, Any] | None = None
    shipment: dict[str, Any] | None = None
    last_err: Exception | None = None

    try:
        ndr = client.get_ndr_by_awb(awb)
    except TMSNonRetryableError as exc:
        if exc.status_code in (401, 403):
            raise HTTPException(status_code=exc.status_code, detail="Invalid TMS API key") from exc
        last_err = exc
    except TMSError as exc:
        last_err = exc

    try:
        shipment = client.get_shipment(awb)
    except TMSNonRetryableError as exc:
        if exc.status_code in (401, 403):
            raise HTTPException(status_code=exc.status_code, detail="Invalid TMS API key") from exc
        if exc.status_code == 404 and ndr is None:
            raise HTTPException(status_code=404, detail=f"AWB {awb} not found in TMS") from exc
        last_err = exc
    except TMSError as exc:
        last_err = exc

    if ndr is None and shipment is None:
        detail = f"Failed to fetch NDR or shipment for AWB {awb}"
        if last_err is not None:
            detail = f"{detail}: {last_err}"
        raise HTTPException(status_code=502, detail=detail)

    ndr_payload = _merge_ndr_and_shipment(awb, ndr, shipment)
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
        raise HTTPException(status_code=502, detail=f"TMS error starting conversation: {exc}") from exc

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
    _require_eval_enabled()
    conv = db.get(Conversation, conversation_id)
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found")

    if not conv.tms_api_key_enc:
        raise HTTPException(
            status_code=400,
            detail="Conversation does not have an encrypted TMS API key bound",
        )

    try:
        api_key = decrypt_secret(conv.tms_api_key_enc)
    except ValueError as exc:
        logger.error("Failed to decrypt eval key for conversation %s", conversation_id)
        raise HTTPException(status_code=500, detail="Stored TMS key cannot be decrypted") from exc

    client = TMSClient(
        api_key=api_key,
        session_factory=get_session_factory(),
        max_retry_budget_sec=load_settings().max_sync_retry_budget_sec,
    )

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
        logger.warning("Unexpected TMSError on eval turn conversation=%s: %s", conversation_id, exc)
        raise HTTPException(status_code=502, detail=f"TMS upstream error: {exc}") from exc

    return {
        "messages": [{"text": str(m.get("text", ""))} for m in result.get("messages", [])],
    }
