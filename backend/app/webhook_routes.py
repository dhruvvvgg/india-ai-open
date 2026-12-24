"""Idempotent TMS webhook receiver for ndr.created events with optional HMAC/secret auth."""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from sqlalchemy.orm import Session

from .agent import start_conversation
from .config import load_settings
from .db import Conversation, NDREvent, get_db, hash_api_key, json_dumps
from .ops_routes import upsert_ndr_event

logger = logging.getLogger("dellivery.webhook")

router = APIRouter(prefix="/api/webhooks", tags=["webhooks"])


def _verify_webhook_secret(
    raw_body: bytes,
    x_webhook_secret: str | None,
    x_webhook_signature: str | None,
) -> None:
    secret = os.getenv("WEBHOOK_SECRET", "").strip()
    require_auth = os.getenv("WEBHOOK_REQUIRE_AUTH", "").strip().lower() in ("1", "true", "yes")
    if not secret:
        if require_auth:
            raise HTTPException(
                status_code=403,
                detail="WEBHOOK_SECRET is not configured while WEBHOOK_REQUIRE_AUTH=true",
            )
        return

    if x_webhook_secret and hmac.compare_digest(x_webhook_secret.strip(), secret):
        return

    if x_webhook_signature:
        sig = x_webhook_signature.strip()
        if sig.lower().startswith("sha256="):
            sig = sig[7:].strip()
        expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
        if hmac.compare_digest(sig.lower(), expected.lower()):
            return

    raise HTTPException(status_code=401, detail="Invalid webhook secret or signature")


@router.post("/tms")
async def receive_tms_webhook(
    request: Request,
    x_webhook_secret: str | None = Header(default=None, alias="X-Webhook-Secret"),
    x_webhook_signature: str | None = Header(default=None, alias="X-Webhook-Signature"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    raw_body = await request.body()
    _verify_webhook_secret(raw_body, x_webhook_secret, x_webhook_signature)

    try:
        import json

        body = json.loads(raw_body.decode("utf-8"))
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Invalid JSON payload") from exc

    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Expected JSON object")

    event_name = str(body.get("event") or body.get("type") or "ndr.created").strip()
    data = body.get("data") if isinstance(body.get("data"), dict) else body
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="Missing NDR event data")

    awb = str(data.get("awb") or "").strip()
    ndr_id = str(data.get("ndr_id") or "").strip()
    if not awb:
        raise HTTPException(status_code=400, detail="Missing awb in webhook payload")

    settings = load_settings()
    key_hash = hash_api_key(settings.tms_api_key) if settings.tms_api_key else ""

    existing_ndr = None
    if ndr_id:
        existing_ndr = (
            db.query(NDREvent)
            .filter(NDREvent.tenant_key_hash == key_hash, NDREvent.ndr_id == ndr_id)
            .one_or_none()
        )
    if existing_ndr is None:
        existing_ndr = (
            db.query(NDREvent)
            .filter(NDREvent.tenant_key_hash == key_hash, NDREvent.awb == awb)
            .one_or_none()
        )

    existing_conv = (
        db.query(Conversation)
        .filter(
            Conversation.awb == awb,
            Conversation.is_eval.is_(False),
            (Conversation.tms_key_hash == key_hash) if key_hash else Conversation.tms_key_hash.is_(None),
        )
        .order_by(Conversation.created_at.desc())
        .first()
    )

    if existing_ndr is not None and existing_conv is not None:
        return {
            "accepted": True,
            "duplicate": True,
            "event": event_name,
            "awb": awb,
            "ndr_id": existing_ndr.ndr_id,
            "conversation_id": existing_conv.id,
        }

    ndr_row = upsert_ndr_event(
        db,
        data,
        source="webhook",
        is_eval=False,
        tenant_key_hash=key_hash,
    )

    conversation_id = existing_conv.id if existing_conv is not None else None
    if conversation_id is None and event_name in ("ndr.created", "ndr.updated", ""):
        res = start_conversation(
            db,
            ndr_row,
            tms_api_key=settings.tms_api_key or None,
            is_eval=False,
            source="webhook",
        )
        conversation_id = str(res["conversation_id"])
    else:
        ndr_row.raw_json = json_dumps(data)

    db.commit()
    logger.info("Processed TMS webhook event=%s awb=%s duplicate=false", event_name, awb)

    return {
        "accepted": True,
        "duplicate": False,
        "event": event_name,
        "awb": awb,
        "ndr_id": ndr_row.ndr_id,
        "conversation_id": conversation_id,
    }
