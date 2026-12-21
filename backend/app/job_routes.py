"""Cron sweep endpoint for no-reply reminders and voice escalations."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from sqlalchemy.orm import Session

from .agent import handle_reminder
from .config import load_settings, now_utc
from .db import BrandConfig, Conversation, get_db

logger = logging.getLogger("dellivery.jobs")

router = APIRouter(prefix="/api/ops/cron", tags=["jobs"])

_ACTIVE_STATES = {"OPEN", "AWAITING_INTENT", "AWAITING_CONFIRM", "AWAITING_ADDRESS", "AWAITING_SLOT", "REMINDER_SENT"}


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


@router.post("/sweep")
def run_reminder_sweep(
    force: bool = Query(default=False),
    limit: int = Query(default=100, ge=1, le=500),
    authorization: str | None = Header(default=None),
    x_cron_secret: str | None = Header(default=None, alias="X-Cron-Secret"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Send at most 1 no-reply reminder; escalate attempt_no>=2 non-responders to voice queue."""
    _verify_cron_secret(authorization, x_cron_secret)

    now = now_utc()
    candidates = (
        db.query(Conversation)
        .filter(
            Conversation.is_eval.is_(False),
            Conversation.taken_over.is_(False),
            Conversation.opted_out.is_(False),
            Conversation.status.in_(["OPEN", "PENDING", "REMINDER_SENT"]),
        )
        .order_by(Conversation.attempt_no.desc(), Conversation.updated_at.asc())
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
        last_touch = conv.last_reminder_at or conv.updated_at or conv.created_at
        if not force and last_touch is not None:
            if last_touch.tzinfo is None:
                from datetime import timezone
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
        "Cron sweep complete scanned=%d reminded=%d escalated=%d voice_queued=%d skipped=%d",
        len(candidates),
        reminded,
        escalated,
        voice_queued,
        skipped,
    )

    return {
        "scanned": len(candidates),
        "reminded": reminded,
        "escalated": escalated,
        "voice_queued": voice_queued,
        "skipped": skipped,
        "details": details[:50],
    }
