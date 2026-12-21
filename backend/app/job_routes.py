"""Cron sweep endpoint for no-reply reminders, voice escalations, and failed opt-out retries."""

from __future__ import annotations

import logging
from datetime import timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from sqlalchemy.orm import Session

from .agent import handle_reminder
from .config import load_settings, now_utc
from .db import (
    BrandConfig,
    Conversation,
    TMSAction,
    TimelineEvent,
    decrypt_secret,
    get_db,
    get_session_factory,
    json_dumps,
)
from .tms_client import TMSClient, TMSError

logger = logging.getLogger("dellivery.jobs")

router = APIRouter(prefix="/api/ops/cron", tags=["jobs"])


def _verify_cron_secret(authorization: str | None, x_cron_secret: str | None) -> None:
    secret = load_settings().cron_secret
    if not secret:
        return
    token = ""
    if x_cron_secret:
        token = x_cron_secret.strip()
    elif authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
    if token != secret:
        raise HTTPException(status_code=401, detail="Invalid cron secret")


def _retry_failed_opt_outs(db: Session, limit: int) -> tuple[int, int]:
    """Retry any failed opt_out TMSAction rows for non-eval conversations."""
    settings = load_settings()
    rows = (
        db.query(TMSAction)
        .filter(
            TMSAction.action_type == "opt_out",
            TMSAction.status == "FAILED",
        )
        .order_by(TMSAction.updated_at.asc())
        .limit(limit)
        .all()
    )
    retried = 0
    succeeded = 0
    for action in rows:
        conv = db.get(Conversation, action.conversation_id) if action.conversation_id else None
        if conv is not None and conv.is_eval:
            continue
        key: str | None = None
        if conv is not None and conv.tms_api_key_enc:
            try:
                key = decrypt_secret(conv.tms_api_key_enc)
            except ValueError:
                key = None
        if not key and settings.tms_api_key:
            key = settings.tms_api_key
        if not key:
            continue
        retried += 1
        client = TMSClient(api_key=key, session_factory=get_session_factory())
        try:
            client.opt_out(
                action.awb,
                conversation_id=action.conversation_id,
                idempotency_key=action.idempotency_key,
            )
            succeeded += 1
            db.add(
                TimelineEvent(
                    conversation_id=action.conversation_id,
                    awb=action.awb,
                    source="cron",
                    event_type="OPT_OUT_RETRY_SUCCEEDED",
                    summary="Failed TMS opt-out write succeeded on cron retry",
                    payload_json=json_dumps({"idempotency_key": action.idempotency_key}),
                    occurred_at=now_utc(),
                )
            )
        except TMSError as exc:
            logger.warning("Opt-out retry failed for awb=%s: %s", action.awb, exc)
    return retried, succeeded


@router.post("/sweep")
def run_reminder_sweep(
    force: bool = Query(default=False),
    limit: int = Query(default=100, ge=1, le=500),
    authorization: str | None = Header(default=None),
    x_cron_secret: str | None = Header(default=None, alias="X-Cron-Secret"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Send at most 1 no-reply reminder; escalate non-responders; retry failed opt_out writes."""
    _verify_cron_secret(authorization, x_cron_secret)

    now = now_utc()
    opt_out_retried, opt_out_succeeded = _retry_failed_opt_outs(db, limit=limit)

    candidates = (
        db.query(Conversation)
        .filter(
            Conversation.is_eval.is_(False),
            Conversation.taken_over.is_(False),
            Conversation.opted_out.is_(False),
            Conversation.status.in_(["OPEN", "PENDING", "REMINDER_SENT"]),
        )
        .order_by(Conversation.attempt_no.desc(), Conversation.created_at.asc())
        .limit(limit)
        .all()
    )

    brand_delays: dict[str, int] = {
        row.brand: int(row.reminder_delay_min or 180)
        for row in db.query(BrandConfig).all()
    }

    reminded = 0
    escalated = 0
    voice_queued = 0
    skipped = 0
    details: list[dict[str, Any]] = []

    for conv in candidates:
        delay_min = brand_delays.get(conv.brand, 180)
        # Use last_customer_or_outreach_at so operator/takeover toggles never reset reminder delay.
        last_touch = (
            getattr(conv, "last_customer_or_outreach_at", None)
            or conv.last_reminder_at
            or conv.created_at
        )
        if not force and last_touch is not None:
            if last_touch.tzinfo is None:
                last_touch = last_touch.replace(tzinfo=timezone.utc)
            if (now - last_touch) < timedelta(minutes=delay_min):
                skipped += 1
                continue

        res = handle_reminder(db, conv.id, reference_utc=now)
        db.refresh(conv)

        if conv.status == "NEEDS_OPS":
            escalated += 1
            if conv.voice_queued:
                voice_queued += 1
        elif res.get("messages"):
            reminded += 1
        else:
            skipped += 1

        details.append(
            {
                "conversation_id": conv.id,
                "awb": conv.awb,
                "status": conv.status,
                "reminder_count": conv.reminder_count,
                "voice_queued": bool(conv.voice_queued),
            }
        )

    db.commit()
    logger.info(
        "Cron sweep complete scanned=%d reminded=%d escalated=%d voice_queued=%d skipped=%d opt_out_retried=%d/%d",
        len(candidates),
        reminded,
        escalated,
        voice_queued,
        skipped,
        opt_out_succeeded,
        opt_out_retried,
    )

    return {
        "scanned": len(candidates),
        "reminded": reminded,
        "escalated": escalated,
        "voice_queued": voice_queued,
        "skipped": skipped,
        "opt_out_retried": opt_out_retried,
        "opt_out_succeeded": opt_out_succeeded,
        "details": details[:50],
    }
