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
    NDREvent,
    TMSAction,
    TimelineEvent,
    VoiceCall,
    decrypt_secret,
    get_db,
    get_session_factory,
    json_dumps,
)
from .tms_client import TMSClient, TMSError

logger = logging.getLogger("dellivery.jobs")

router = APIRouter(prefix="/api/ops/cron", tags=["jobs"])


import hmac
import os


def _verify_cron_secret(
    authorization: str | None,
    x_cron_secret: str | None,
    x_ops_admin_token: str | None = None,
) -> None:
    cron_secret = load_settings().cron_secret.strip()
    ops_secret = os.getenv("OPS_ADMIN_TOKEN", "").strip()
    if not cron_secret and not ops_secret:
        raise HTTPException(
            status_code=403,
            detail="CRON_SECRET or OPS_ADMIN_TOKEN must be configured to invoke jobs",
        )
    token = ""
    if x_cron_secret:
        token = x_cron_secret.strip()
    elif x_ops_admin_token:
        token = x_ops_admin_token.strip()
    elif authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
    if not token:
        raise HTTPException(status_code=401, detail="Missing CRON_SECRET or OPS_ADMIN_TOKEN")
    valid = (cron_secret and hmac.compare_digest(token, cron_secret)) or (
        ops_secret and hmac.compare_digest(token, ops_secret)
    )
    if not valid:
        raise HTTPException(status_code=401, detail="Invalid cron or ops admin token")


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


def _is_trai_quiet_hours_ist(now_dt: datetime) -> bool:
    """Return True during TRAI DND quiet hours: 21:00 <= hour_IST or hour_IST < 09:00."""
    from .config import IST

    ist_dt = now_dt.astimezone(IST) if now_dt.tzinfo else now_dt.replace(tzinfo=timezone.utc).astimezone(IST)
    return ist_dt.hour >= 21 or ist_dt.hour < 9


@router.post("/sweep")
def run_reminder_sweep(
    force: bool = Query(default=False),
    limit: int = Query(default=100, ge=1, le=500),
    authorization: str | None = Header(default=None),
    x_cron_secret: str | None = Header(default=None, alias="X-Cron-Secret"),
    x_ops_admin_token: str | None = Header(default=None, alias="X-Ops-Admin-Token"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Send at most 1 no-reply reminder; escalate non-responders; retry failed opt_out writes."""
    _verify_cron_secret(authorization, x_cron_secret, x_ops_admin_token)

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

    # TRAI quiet hours (21:00-09:00 IST) apply strictly to proactive cron outreach, never inbound/eval.
    if not force and _is_trai_quiet_hours_ist(now):
        deferred = len(candidates)
        logger.info("Cron sweep deferred for TRAI quiet hours (21:00-09:00 IST) deferred=%d", deferred)
        return {
            "scanned": deferred,
            "reminded": 0,
            "escalated": 0,
            "voice_queued": 0,
            "skipped": 0,
            "quiet_hours_deferred": deferred,
            "opt_out_retried": opt_out_retried,
            "opt_out_succeeded": opt_out_succeeded,
            "details": [],
        }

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
                _enqueue_voice_call_idempotent(db, conv, now)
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
        "quiet_hours_deferred": 0,
        "opt_out_retried": opt_out_retried,
        "opt_out_succeeded": opt_out_succeeded,
        "details": details[:50],
    }


def _enqueue_voice_call_idempotent(db: Session, conv: Conversation, now: Any) -> bool:
    """Create at most one automatic VoiceCall record for a non-responder conversation."""
    from .voice import get_next_valid_delivery_info, get_voice_greeting_script, get_voice_provider

    if conv.opted_out or conv.taken_over or conv.status == "OPTED_OUT":
        return False
    existing = db.query(VoiceCall).filter(VoiceCall.conversation_id == conv.id).first()
    if existing is not None:
        return False

    key_hash = conv.tms_key_hash or ""
    ndr = (
        db.query(NDREvent)
        .filter(NDREvent.tenant_key_hash == key_hash, NDREvent.awb == conv.awb)
        .one_or_none()
    )
    if ndr is None:
        ndr = db.query(NDREvent).filter(NDREvent.awb == conv.awb).first()
    lang = conv.language or "en"
    cod_amount = float(ndr.cod_amount) if ndr else 0.0
    phone = (ndr.customer_phone if ndr else "") or ""
    next_iso, next_label, _off, _shifted = get_next_valid_delivery_info(language=lang)
    script = get_voice_greeting_script(
        language=lang,
        brand=conv.brand,
        awb=conv.awb,
        cod_amount=cod_amount,
        next_date_label=next_label,
    )
    settings = load_settings()
    to_number = settings.twilio_test_to_number or phone
    provider = get_voice_provider(settings)
    base_url = settings.webhook_base_url or "https://dellivery-ndr-rescue-seven.vercel.app"
    twiml_url = f"{base_url.rstrip('/')}/api/voice/twiml?conversation_id={conv.id}"
    try:
        placed = provider.place_call(to_number, script, lang, callback_url=twiml_url)
    except Exception as exc:
        logger.warning("Twilio placement failed for conv=%s; logging queued simulator record: %s", conv.id, exc)
        placed = {"provider": "simulator", "external_call_sid": None, "status": "QUEUED", "simulated": True}

    db.add(
        VoiceCall(
            conversation_id=conv.id,
            awb=conv.awb,
            provider=str(placed.get("provider") or "simulator"),
            external_call_sid=placed.get("external_call_sid"),
            language=lang,
            status=str(placed.get("status") or "QUEUED"),
            transcript_json=json_dumps([{"speaker": "agent", "text": script}]),
            dtmf_digits="",
            outcome=None,
            duration_sec=0,
            estimated_cost_inr=0.0,
            created_at=now,
            updated_at=now,
        )
    )
    db.add(
        TimelineEvent(
            conversation_id=conv.id,
            awb=conv.awb,
            source="voice",
            event_type="VOICE_CALL_AUTO_QUEUED",
            summary=f"Auto-queued {placed.get('provider', 'simulator')} voice call after unanswered reminder",
            payload_json=json_dumps(
                {
                    "provider": placed.get("provider", "simulator"),
                    "call_sid": placed.get("external_call_sid"),
                    "simulated": bool(placed.get("simulated", True)),
                    "next_iso_date": next_iso,
                }
            ),
            occurred_at=now,
        )
    )
    db.flush()
    return True


jobs_poll_router = APIRouter(prefix="/api/jobs", tags=["jobs"])


@jobs_poll_router.api_route("/run-reminders", methods=["GET", "POST"])
def run_reminders_job(
    force: bool = Query(default=False),
    limit: int = Query(default=100, ge=1, le=500),
    authorization: str | None = Header(default=None),
    x_cron_secret: str | None = Header(default=None, alias="X-Cron-Secret"),
    x_ops_admin_token: str | None = Header(default=None, alias="X-Ops-Admin-Token"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Vercel Cron-compatible reminder sweep endpoint (GET or POST)."""
    _verify_cron_secret(authorization, x_cron_secret, x_ops_admin_token)
    return run_reminder_sweep(
        force=force,
        limit=limit,
        authorization=authorization,
        x_cron_secret=x_cron_secret,
        x_ops_admin_token=x_ops_admin_token,
        db=db,
    )


@jobs_poll_router.post("/poll-ndr")
def poll_ndr_catchup(
    status: str = Query(default="open"),
    limit: int = Query(default=100, ge=1, le=500),
    authorization: str | None = Header(default=None),
    x_cron_secret: str | None = Header(default=None, alias="X-Cron-Secret"),
    x_ops_admin_token: str | None = Header(default=None, alias="X-Ops-Admin-Token"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Catch up dropped webhooks by polling paginated /v1/ndr idempotently."""
    from .agent import start_conversation
    from .db import hash_api_key
    from .ops_routes import upsert_ndr_event

    _verify_cron_secret(authorization, x_cron_secret, x_ops_admin_token)
    settings = load_settings()
    api_key = settings.tms_api_key.strip()
    if not api_key:
        raise HTTPException(status_code=400, detail="TMS_API_KEY is not configured")

    client = TMSClient(api_key=api_key, session_factory=get_session_factory())
    max_pages = max(1, (limit + 49) // 50)
    try:
        items = client.list_ndrs(status=status, per_page=50, max_pages=max_pages)
    except TMSError as exc:
        raise HTTPException(status_code=502, detail=f"TMS polling failed: {exc}") from exc

    key_hash = hash_api_key(api_key)
    created_convs = 0
    existing_convs = 0
    for ndr_dict in items[:limit]:
        awb = str(ndr_dict.get("awb") or "").strip()
        if not awb:
            continue
        ndr_row = upsert_ndr_event(
            db,
            ndr_dict,
            source="poll",
            is_eval=False,
            tenant_key_hash=key_hash,
        )
        conv = (
            db.query(Conversation)
            .filter(
                Conversation.awb == awb,
                Conversation.is_eval.is_(False),
                Conversation.tms_key_hash == key_hash,
            )
            .order_by(Conversation.created_at.desc())
            .first()
        )
        if conv is None:
            start_conversation(
                db,
                ndr_row,
                tms_api_key=api_key,
                is_eval=False,
                source="poll",
            )
            created_convs += 1
        else:
            existing_convs += 1

    db.commit()
    return {
        "fetched": len(items[:limit]),
        "created_conversations": created_convs,
        "already_present": existing_convs,
    }

