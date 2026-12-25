"""Ops Console REST API routes, analytics metrics, brand config editor, and eval report."""

from __future__ import annotations

import hmac
import logging
import os
import re
import statistics
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from .agent import handle_reminder, start_conversation
from .brands import DEFAULT_BRAND_CONFIGS, get_default_brand_config
from .config import ROOT_DIR, load_settings, now_utc
from .db import (
    BrandConfig,
    Conversation,
    LLMUsageLog,
    Message,
    NDREvent,
    TMSAction,
    TimelineEvent,
    VoiceCall,
    decrypt_secret,
    encrypt_secret,
    get_db,
    get_session_factory,
    hash_api_key,
    json_dumps,
    json_loads,
    lock_conversation,
)
from .llm import get_llm_status
from .pii import mask_address_display, mask_phone_display
from .tms_client import TMSClient, TMSError, TMSReconciliationNeededError, compute_idempotency_key

logger = logging.getLogger("dellivery.ops")

router = APIRouter(prefix="/api/ops", tags=["ops"])

_RESOLVED_STATUSES = {"RESOLVED", "RESCUED", "RTO_CONFIRMED", "OPTED_OUT", "CLOSED"}
_RESCUED_OUTCOMES = {"reattempt", "address_update", "address", "prepaid", "payment_mode", "RESCUED"}
_RTO_OUTCOMES = {"rto", "RTO_CONFIRMED"}
_PINCODE_RE = re.compile(r"^\d{6}$")


def _parse_dt(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    return None


def _iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    aware = dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    return aware.astimezone(timezone.utc).isoformat()


def _verify_ops_admin_token(
    authorization: str | None,
    x_ops_admin_token: str | None,
    *,
    reason: str = "privileged ops access",
) -> None:
    secret = os.getenv("OPS_ADMIN_TOKEN", "").strip()
    if not secret:
        raise HTTPException(
            status_code=403,
            detail=f"OPS_ADMIN_TOKEN is not configured; refusing {reason}",
        )
    token = ""
    if x_ops_admin_token:
        token = x_ops_admin_token.strip()
    elif authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
    if not token or not hmac.compare_digest(token, secret):
        raise HTTPException(status_code=401, detail=f"Valid OPS_ADMIN_TOKEN required for {reason}")


def _find_ndr_for_convo(session: Session, conv: Conversation) -> NDREvent | None:
    key_hash = conv.tms_key_hash or ""
    ndr = (
        session.query(NDREvent)
        .filter(NDREvent.tenant_key_hash == key_hash, NDREvent.awb == conv.awb)
        .one_or_none()
    )
    if ndr is None and key_hash == "":
        ndr = (
            session.query(NDREvent)
            .filter(NDREvent.awb == conv.awb)
            .order_by(NDREvent.id.desc())
            .first()
        )
    return ndr


def upsert_ndr_event(
    session: Session,
    payload: dict[str, Any],
    *,
    source: str = "tms_sync",
    is_eval: bool = False,
    tenant_key_hash: str | None = None,
) -> NDREvent:
    """Create or update an NDREvent scoped by (tenant_key_hash, awb)."""
    awb = str(payload.get("awb") or "").strip()
    if not awb:
        raise ValueError("NDR payload missing awb")
    ndr_id = str(payload.get("ndr_id") or f"NDR-{awb}").strip()
    key_hash = (tenant_key_hash or "").strip()
    customer = payload.get("customer") if isinstance(payload.get("customer"), dict) else {}
    address = payload.get("address") if isinstance(payload.get("address"), dict) else {}
    items = payload.get("items") if isinstance(payload.get("items"), list) else []

    row = (
        session.query(NDREvent)
        .filter(NDREvent.tenant_key_hash == key_hash, NDREvent.awb == awb)
        .one_or_none()
    )
    if row is None and ndr_id:
        row = (
            session.query(NDREvent)
            .filter(NDREvent.tenant_key_hash == key_hash, NDREvent.ndr_id == ndr_id)
            .one_or_none()
        )

    attempted_at = _parse_dt(payload.get("attempted_at")) or now_utc()

    if row is None:
        row = NDREvent(
            ndr_id=ndr_id,
            awb=awb,
            brand=str(payload.get("brand") or "default"),
            reason_code=str(payload.get("reason_code") or "CUSTOMER_NOT_REACHABLE"),
            courier_remark=str(payload.get("courier_remark") or ""),
            attempt_no=int(payload.get("attempt_no") or 1),
            attempted_at=attempted_at,
            payment_mode=str(payload.get("payment_mode") or "COD"),
            cod_amount=float(payload.get("cod_amount") or 0.0),
            customer_name=str(customer.get("name") or payload.get("customer_name") or "Customer"),
            customer_phone=str(customer.get("phone") or payload.get("customer_phone") or ""),
            preferred_language=customer.get("preferred_language") or payload.get("preferred_language"),
            address_line1=str(address.get("line1") or payload.get("address_line1") or ""),
            address_landmark=address.get("landmark") or payload.get("address_landmark"),
            address_city=str(address.get("city") or payload.get("city") or ""),
            address_pincode=str(address.get("pincode") or payload.get("pincode") or ""),
            items_json=json_dumps(items),
            raw_json=json_dumps(payload),
            tms_status=str(payload.get("status") or "NDR"),
            source=source,
            is_eval=is_eval,
            tenant_key_hash=key_hash,
        )
        session.add(row)
        session.flush()
    else:
        row.brand = str(payload.get("brand") or row.brand)
        row.reason_code = str(payload.get("reason_code") or row.reason_code)
        if payload.get("courier_remark"):
            row.courier_remark = str(payload["courier_remark"])
        if payload.get("attempt_no") is not None:
            row.attempt_no = int(payload["attempt_no"])
        if payload.get("payment_mode"):
            row.payment_mode = str(payload["payment_mode"])
        if payload.get("cod_amount") is not None:
            row.cod_amount = float(payload["cod_amount"])
        if address:
            if address.get("line1"):
                row.address_line1 = str(address["line1"])
            if "landmark" in address:
                row.address_landmark = address.get("landmark")
            if address.get("city"):
                row.address_city = str(address["city"])
            if address.get("pincode"):
                row.address_pincode = str(address["pincode"])
        if items:
            row.items_json = json_dumps(items)
        row.raw_json = json_dumps(payload)
        row.tenant_key_hash = key_hash
        session.flush()

    return row


def _urgency_score(conv: Conversation, now: datetime) -> float:
    score = 0.0
    if conv.status not in _RESOLVED_STATUSES:
        score += 1000.0
    if conv.status in ("NEEDS_OPS", "ESCALATED"):
        score += 500.0
    if conv.attempt_no >= 2:
        score += 300.0
    if conv.voice_queued:
        score += 150.0
    if conv.sla_due_at is not None:
        due = conv.sla_due_at if conv.sla_due_at.tzinfo else conv.sla_due_at.replace(tzinfo=timezone.utc)
        hours_until_due = (due - now).total_seconds() / 3600.0
        score += max(-100.0, min(200.0, 48.0 - hours_until_due))
    elif conv.created_at is not None:
        created = conv.created_at if conv.created_at.tzinfo else conv.created_at.replace(tzinfo=timezone.utc)
        score += min(100.0, (now - created).total_seconds() / 3600.0)
    return round(score, 2)


def _mask_name(name: str) -> str:
    clean = (name or "").strip()
    if not clean:
        return "Customer"
    parts = clean.split()
    return " ".join(p[0] + "***" if len(p) > 1 else p for p in parts)


def _derive_pincode_status(
    session: Session,
    conv: Conversation,
    msgs: list[Message] | None = None,
    actions: list[TMSAction] | None = None,
) -> tuple[str | None, str | None]:
    rejected_pincode: str | None = None
    verified = False

    pending = json_loads(conv.pending_action_json, None)
    if isinstance(pending, dict) and pending.get("type") in ("address_update", "address"):
        if pending.get("pincode"):
            return "verified", None

    if actions is None:
        actions = (
            session.query(TMSAction)
            .filter(TMSAction.conversation_id == conv.id, TMSAction.action_type == "address")
            .all()
        )
    for act in actions:
        if act.action_type == "address" and act.status in ("CONFIRMED", "RECONCILED", "DEMO_SIMULATED"):
            verified = True

    if msgs is None:
        msgs = (
            session.query(Message)
            .filter(Message.conversation_id == conv.id)
            .order_by(Message.id.asc())
            .all()
        )
    for m in msgs:
        meta = json_loads(m.metadata_json, {}) or {}
        if meta.get("rejected_pincode"):
            rejected_pincode = str(meta["rejected_pincode"])
        if meta.get("pincode_status") in ("rejected", "unserviceable", "malformed") and meta.get("pincode_checked"):
            rejected_pincode = str(meta["pincode_checked"])
        if meta.get("pincode_status") in ("verified", "valid"):
            verified = True

    if verified:
        return "verified", rejected_pincode
    if rejected_pincode:
        return "rejected", rejected_pincode
    if conv.reason_code == "ADDRESS_ISSUE" and conv.status not in _RESOLVED_STATUSES:
        return "pending", None
    return None, None


def serialize_conversation_summary(
    session: Session,
    conv: Conversation,
    ndr: NDREvent | None = None,
    *,
    unmask: bool = False,
    last_msg: Message | None = None,
    msg_count: int | None = None,
) -> dict[str, Any]:
    if ndr is None:
        ndr = _find_ndr_for_convo(session, conv)

    if last_msg is None:
        last_msg = (
            session.query(Message)
            .filter(Message.conversation_id == conv.id)
            .order_by(Message.id.desc())
            .first()
        )
    if msg_count is None:
        msg_count = int(
            session.query(func.count(Message.id))
            .filter(Message.conversation_id == conv.id)
            .scalar()
            or 0
        )

    raw_name = ndr.customer_name if ndr else "Customer"
    raw_phone = ndr.customer_phone if ndr else ""
    display_name = raw_name if unmask else _mask_name(raw_name)
    display_phone = raw_phone if unmask else mask_phone_display(raw_phone)
    is_demo = conv.source == "demo" or (ndr is not None and ndr.source == "demo")

    return {
        "id": conv.id,
        "conversation_id": conv.id,
        "awb": conv.awb,
        "ndr_id": conv.ndr_id or (ndr.ndr_id if ndr else None),
        "brand": conv.brand,
        "reason_code": conv.reason_code,
        "courier_remark": ndr.courier_remark if ndr else None,
        "attempt_no": int(conv.attempt_no or 1),
        "attempted_at": _iso(ndr.attempted_at) if ndr else None,
        "sla_due_at": _iso(conv.sla_due_at),
        "city": conv.city or (ndr.address_city if ndr else ""),
        "pincode": ndr.address_pincode if ndr else None,
        "cod_amount": float(ndr.cod_amount if ndr else 0.0),
        "payment_mode": ndr.payment_mode if ndr else "COD",
        "customer_name": display_name,
        "customer_phone": display_phone,
        "language": conv.language,
        "status": conv.status,
        "outcome": conv.outcome,
        "state": conv.state,
        "taken_over": bool(conv.taken_over),
        "taken_over_by": conv.taken_over_by,
        "reminder_count": int(conv.reminder_count or 0),
        "voice_queued": bool(conv.voice_queued),
        "opted_out": bool(conv.opted_out),
        "is_eval": bool(conv.is_eval),
        "is_demo": is_demo,
        "source": conv.source,
        "message_count": msg_count,
        "last_message": (last_msg.text if unmask else (last_msg.masked_text or last_msg.text)) if last_msg else None,
        "last_message_at": _iso(last_msg.created_at) if last_msg else None,
        "created_at": _iso(conv.created_at),
        "updated_at": _iso(conv.updated_at),
        "resolved_at": _iso(conv.resolved_at),
        "urgency_score": _urgency_score(conv, now_utc()),
        "payment_link": conv.payment_link,
    }


def _resolve_tms_client_for_convo(conv: Conversation) -> TMSClient | None:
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


def serialize_conversation_detail(
    session: Session,
    conv: Conversation,
    *,
    unmask: bool = False,
    fetch_tms: bool = False,
) -> dict[str, Any]:
    ndr = _find_ndr_for_convo(session, conv)
    summary = serialize_conversation_summary(session, conv, ndr=ndr, unmask=unmask)

    address: dict[str, Any] | None = None
    items: list[dict[str, Any]] = []
    if ndr is not None:
        items = json_loads(ndr.items_json, []) or []
        if unmask:
            address = {
                "line1": ndr.address_line1,
                "landmark": ndr.address_landmark or "",
                "city": ndr.address_city,
                "pincode": ndr.address_pincode,
            }
        else:
            address = {
                "line1": mask_address_display(ndr.address_line1, ndr.address_city, ndr.address_pincode),
                "landmark": "***" if ndr.address_landmark else "",
                "city": ndr.address_city,
                "pincode": ndr.address_pincode,
            }

    msgs = (
        session.query(Message)
        .filter(Message.conversation_id == conv.id)
        .order_by(Message.id.asc())
        .all()
    )
    msg_rows = [
        {
            "id": m.id,
            "direction": m.direction,
            "role": "assistant" if m.role == "agent" else m.role,
            "channel": m.channel,
            "text": m.text if unmask else (m.masked_text or m.text),
            "language": m.language,
            "safety_flags": json_loads(m.safety_flags_json, []) or [],
            "metadata": json_loads(m.metadata_json, {}) or {},
            "created_at": _iso(m.created_at),
        }
        for m in msgs
    ]

    local_events = (
        session.query(TimelineEvent)
        .filter(TimelineEvent.conversation_id == conv.id)
        .order_by(TimelineEvent.occurred_at.asc(), TimelineEvent.id.asc())
        .all()
    )
    timeline: list[dict[str, Any]] = [
        {
            "id": f"local-{ev.id}",
            "source": ev.source or "local",
            "event_type": ev.event_type,
            "summary": ev.summary or ev.event_type,
            "details": json_loads(ev.payload_json, {}) or {},
            "timestamp": _iso(ev.occurred_at) or _iso(ev.created_at) or "",
        }
        for ev in local_events
    ]

    tms_sync_note: str | None = None
    if fetch_tms:
        client = _resolve_tms_client_for_convo(conv)
        if client is not None:
            try:
                shipment = client.get_shipment(conv.awb)
                tms_tl = shipment.get("timeline") if isinstance(shipment.get("timeline"), list) else []
                for idx, item in enumerate(tms_tl):
                    if isinstance(item, dict):
                        timeline.append(
                            {
                                "id": f"tms-{idx}-{item.get('at', '')}",
                                "source": "tms",
                                "event_type": str(item.get("event") or "TMS_EVENT"),
                                "summary": str(item.get("detail") or item.get("event") or "TMS update"),
                                "details": item,
                                "timestamp": str(item.get("at") or ""),
                            }
                        )
            except TMSError as exc:
                tms_sync_note = f"Live TMS timeline fetch unavailable: {exc}"
        elif conv.source == "demo":
            tms_sync_note = "Local demo NDR (no live TMS key bound)"

    timeline.sort(key=lambda t: t.get("timestamp") or "")

    actions = (
        session.query(TMSAction)
        .filter(TMSAction.conversation_id == conv.id)
        .order_by(TMSAction.id.desc())
        .all()
    )
    action_rows = [
        {
            "id": a.id,
            "idempotency_key": a.idempotency_key,
            "action_type": a.action_type,
            "status": a.status,
            "request_payload": json_loads(a.request_json, {}) or {},
            "response_payload": json_loads(a.response_json, None),
            "http_status": a.http_status,
            "attempts": a.attempts,
            "reconciled": bool(a.reconciled),
            "last_error": a.error_message,
            "created_at": _iso(a.created_at),
            "updated_at": _iso(a.updated_at),
        }
        for a in actions
    ]

    calls = (
        session.query(VoiceCall)
        .filter(VoiceCall.conversation_id == conv.id)
        .order_by(VoiceCall.created_at.desc())
        .all()
    )
    call_rows = [
        {
            "id": c.id,
            "conversation_id": c.conversation_id,
            "awb": c.awb,
            "provider": c.provider,
            "status": c.status,
            "language": c.language,
            "transcript": json_loads(c.transcript_json, []) or [],
            "dtmf_digits": c.dtmf_digits,
            "outcome": c.outcome,
            "duration_sec": int(c.duration_sec or 0),
            "estimated_cost_inr": float(c.estimated_cost_inr or 0.0),
            "created_at": _iso(c.created_at),
            "updated_at": _iso(c.updated_at),
        }
        for c in calls
    ]

    usage = (
        session.query(LLMUsageLog)
        .filter(LLMUsageLog.conversation_id == conv.id)
        .order_by(LLMUsageLog.created_at.desc())
        .all()
    )
    usage_rows = [
        {
            "id": u.id,
            "model": u.model,
            "tier": str(u.tier),
            "prompt_tokens": int(u.prompt_tokens or 0),
            "cached_tokens": int(u.cached_tokens or 0),
            "completion_tokens": int(u.completion_tokens or 0),
            "reasoning_tokens": int(u.reasoning_tokens or 0),
            "cost_usd": float(u.cost_usd or 0.0),
            "cost_inr": float(u.cost_inr or 0.0),
            "latency_ms": int(u.latency_ms or 0),
            "success": bool(u.success),
            "error_code": u.error_code,
            "created_at": _iso(u.created_at),
        }
        for u in usage
    ]

    pincode_status, rejected_pincode = _derive_pincode_status(
        session, conv, msgs=msgs, actions=actions
    )

    return {
        **summary,
        "address": address,
        "items": items,
        "pending_action": json_loads(conv.pending_action_json, None),
        "pincode_status": pincode_status,
        "rejected_pincode": rejected_pincode,
        "masked": not unmask,
        "tms_sync_note": tms_sync_note,
        "messages": msg_rows,
        "timeline": timeline,
        "tms_actions": action_rows,
        "voice_calls": call_rows,
        "llm_usage": usage_rows,
    }


@router.get("/conversations")
def list_conversations(
    status: str | None = Query(default=None),
    reason_code: str | None = Query(default=None),
    brand: str | None = Query(default=None),
    city: str | None = Query(default=None),
    language: str | None = Query(default=None),
    attempt_no: int | None = Query(default=None),
    search: str | None = Query(default=None),
    include_eval: bool = Query(default=False),
    limit: int = Query(default=200, ge=1, le=1000),
    authorization: str | None = Header(default=None),
    x_ops_admin_token: str | None = Header(default=None, alias="X-Ops-Admin-Token"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    if include_eval:
        _verify_ops_admin_token(authorization, x_ops_admin_token, reason="eval record access")
    q = db.query(Conversation)
    if not include_eval:
        q = q.filter(Conversation.is_eval.is_(False))
    if status and status.lower() != "all":
        q = q.filter(func.upper(Conversation.status) == status.upper())
    if reason_code and reason_code.lower() != "all":
        q = q.filter(Conversation.reason_code == reason_code)
    if brand and brand.lower() != "all":
        q = q.filter(func.lower(Conversation.brand) == brand.lower())
    if city and city.lower() != "all":
        q = q.filter(func.lower(Conversation.city) == city.lower())
    if language and language.lower() != "all":
        q = q.filter(func.lower(Conversation.language) == language.lower())
    if attempt_no is not None:
        q = q.filter(Conversation.attempt_no == attempt_no)

    convs = q.all()
    ndr_map: dict[str, NDREvent | None] = {}
    if search and search.strip():
        needle = search.strip().lower()
        filtered: list[Conversation] = []
        for c in convs:
            ndr = _find_ndr_for_convo(db, c)
            ndr_map[c.id] = ndr
            haystack = " ".join(
                [
                    c.awb or "",
                    c.ndr_id or "",
                    c.brand or "",
                    c.city or "",
                    c.reason_code or "",
                    c.id or "",
                    (ndr.customer_name if ndr else "") or "",
                    (ndr.address_pincode if ndr else "") or "",
                ]
            ).lower()
            if needle in haystack:
                filtered.append(c)
        convs = filtered

    now = now_utc()
    convs.sort(key=lambda c: _urgency_score(c, now), reverse=True)
    convs = convs[:limit]

    items = [
        serialize_conversation_summary(db, c, ndr=ndr_map.get(c.id), unmask=False)
        for c in convs
    ]
    return {"conversations": items, "total": len(items)}


@router.get("/conversations/{conversation_id}")
def get_conversation_detail(
    conversation_id: str,
    unmask: bool = Query(default=False),
    fetch_tms: bool = Query(default=False),
    reason: str | None = Query(default=None),
    authorization: str | None = Header(default=None),
    x_ops_admin_token: str | None = Header(default=None, alias="X-Ops-Admin-Token"),
    x_ops_reason: str | None = Header(default=None, alias="X-Ops-Reason"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    if unmask:
        _verify_ops_admin_token(authorization, x_ops_admin_token, reason="unmasking PII")
    conv = db.get(Conversation, conversation_id)
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    if conv.is_eval:
        _verify_ops_admin_token(authorization, x_ops_admin_token, reason="eval record access")
    if unmask:
        audit_reason = (x_ops_reason or reason or "ops_review").strip()[:160]
        db.add(
            TimelineEvent(
                conversation_id=conv.id,
                awb=conv.awb,
                source="ops",
                event_type="PII_UNMASKED",
                summary=f"Authorized PII reveal ({audit_reason})",
                payload_json=json_dumps({"actor": "ops_admin", "reason": audit_reason}),
                occurred_at=now_utc(),
            )
        )
        db.commit()
    return serialize_conversation_detail(db, conv, unmask=unmask, fetch_tms=fetch_tms)


class TakeoverRequest(BaseModel):
    taken_over: bool
    operator: str = "Ops Lead"


@router.post("/conversations/{conversation_id}/takeover")
def set_takeover(
    conversation_id: str,
    body: TakeoverRequest,
    authorization: str | None = Header(default=None),
    x_ops_admin_token: str | None = Header(default=None, alias="X-Ops-Admin-Token"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    conv = lock_conversation(db, conversation_id)
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    if conv.is_eval:
        _verify_ops_admin_token(authorization, x_ops_admin_token, reason="eval record takeover")

    in_flight_rows = (
        db.query(TMSAction)
        .filter(
            TMSAction.conversation_id == conv.id,
            TMSAction.status.in_(("PENDING", "IN_FLIGHT")),
        )
        .all()
    )
    in_flight_actions = [
        {"id": a.id, "action_type": a.action_type, "status": a.status, "idempotency_key": a.idempotency_key}
        for a in in_flight_rows
    ]

    conv.taken_over = body.taken_over
    conv.version = int(conv.version or 1) + 1
    if body.taken_over:
        conv.taken_over_by = body.operator.strip() or "Ops Lead"
        conv.taken_over_at = now_utc()
        if in_flight_actions:
            summary = (
                f"Human takeover enabled by {conv.taken_over_by} "
                f"({len(in_flight_actions)} TMS write(s) already in flight; cannot cancel dispatched request)"
            )
        else:
            summary = f"Human takeover enabled by {conv.taken_over_by}"
    else:
        summary = f"Returned to AI agent by {body.operator.strip() or 'Ops Lead'}"
        conv.taken_over_by = None
        conv.taken_over_at = None
    conv.updated_at = now_utc()

    db.add(
        TimelineEvent(
            conversation_id=conv.id,
            awb=conv.awb,
            source="ops",
            event_type="HUMAN_TAKEOVER" if body.taken_over else "AI_RESUMED",
            summary=summary,
            payload_json=json_dumps(
                {
                    "taken_over": body.taken_over,
                    "operator": body.operator,
                    "in_flight_actions": in_flight_actions,
                }
            ),
            occurred_at=now_utc(),
        )
    )
    db.commit()
    return {
        "conversation_id": conv.id,
        "taken_over": bool(conv.taken_over),
        "taken_over_by": conv.taken_over_by,
        "in_flight_actions": in_flight_actions,
        "version": int(conv.version or 1),
    }


class OperatorReplyRequest(BaseModel):
    text: str = Field(..., min_length=1)
    operator: str = "Ops Lead"


@router.post("/conversations/{conversation_id}/reply")
def send_operator_reply(
    conversation_id: str,
    body: OperatorReplyRequest,
    authorization: str | None = Header(default=None),
    x_ops_admin_token: str | None = Header(default=None, alias="X-Ops-Admin-Token"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    conv = db.get(Conversation, conversation_id)
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    if conv.is_eval:
        _verify_ops_admin_token(authorization, x_ops_admin_token, reason="eval record reply")
    if conv.opted_out:
        raise HTTPException(
            status_code=409,
            detail="Cannot send manual reply: customer has opted out (STOP overrides human takeover)",
        )
    if not conv.taken_over:
        raise HTTPException(
            status_code=409,
            detail="Conversation must be taken over by an operator before replying",
        )
    from .pii import enforce_output_safety

    raw_text = body.text.strip()
    ndr = (
        db.query(NDREvent)
        .filter(NDREvent.tenant_key_hash == (conv.tms_key_hash or ""), NDREvent.awb == conv.awb)
        .one_or_none()
    )
    customer_phone = ndr.customer_phone if ndr is not None else None
    text, safety_flags = enforce_output_safety(raw_text, conv.language, customer_phone=customer_phone)
    now = now_utc()
    msg = Message(
        conversation_id=conv.id,
        direction="outbound",
        role="operator",
        channel="whatsapp",
        text=text,
        masked_text=text,
        language=conv.language,
        metadata_json=json_dumps({"operator": body.operator, "safety_flags": safety_flags}),
        created_at=now,
    )
    db.add(msg)
    conv.updated_at = now
    if hasattr(conv, "last_customer_or_outreach_at"):
        conv.last_customer_or_outreach_at = now
    db.add(
        TimelineEvent(
            conversation_id=conv.id,
            awb=conv.awb,
            source="ops",
            event_type="OPERATOR_REPLY_SANITIZED" if safety_flags else "OPERATOR_REPLY",
            summary=(
                f"Operator {body.operator} reply sanitized ({','.join(safety_flags)})"
                if safety_flags
                else f"Operator {body.operator} sent WhatsApp reply"
            ),
            payload_json=json_dumps({"operator": body.operator, "safety_flags": safety_flags}),
            occurred_at=now,
        )
    )
    db.commit()
    return {
        "id": msg.id,
        "conversation_id": conv.id,
        "role": "operator",
        "text": msg.text,
        "safety_flags": safety_flags,
        "created_at": _iso(msg.created_at),
    }


def _load_allowed_actions_for_brand(db: Session, brand: str | None) -> set[str]:
    defaults = get_default_brand_config(brand)
    raw_actions = list(defaults.get("allowed_actions", []))
    if brand:
        row = db.get(BrandConfig, brand)
        if row is not None:
            raw_actions = json_loads(row.allowed_actions_json, raw_actions) or []
    normalized: set[str] = {"opt_out"}
    for act in raw_actions:
        a = str(act).strip().lower()
        if a in ("address", "address_update"):
            normalized.add("address")
        elif a in ("prepaid", "payment_mode"):
            normalized.add("payment_mode")
        else:
            normalized.add(a)
    return normalized


class ManualActionRequest(BaseModel):
    action_type: str = Field(..., min_length=1)
    payload: dict[str, Any] = Field(default_factory=dict)
    operator: str = "Ops Lead"


@router.post("/conversations/{conversation_id}/action")
def execute_manual_action(
    conversation_id: str,
    body: ManualActionRequest,
    authorization: str | None = Header(default=None),
    x_ops_admin_token: str | None = Header(default=None, alias="X-Ops-Admin-Token"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    conv = lock_conversation(db, conversation_id)
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    if conv.is_eval:
        _verify_ops_admin_token(authorization, x_ops_admin_token, reason="eval record action")

    action_raw = body.action_type.strip().lower()
    action_map = {
        "reattempt": "reattempt",
        "address": "address",
        "address_update": "address",
        "prepaid": "payment_mode",
        "payment_mode": "payment_mode",
        "rto": "rto",
        "opt_out": "opt_out",
    }
    norm_action = action_map.get(action_raw)
    if not norm_action:
        raise HTTPException(status_code=400, detail=f"Unsupported action_type: {body.action_type}")

    if not conv.taken_over:
        raise HTTPException(
            status_code=409,
            detail="Conversation must be taken over before executing manual ops actions",
        )

    if conv.opted_out and norm_action != "opt_out":
        raise HTTPException(
            status_code=409,
            detail="Customer has opted out; only opt_out is allowed",
        )

    allowed = _load_allowed_actions_for_brand(db, conv.brand)
    if norm_action not in allowed:
        raise HTTPException(
            status_code=403,
            detail=f"Action '{norm_action}' is disabled by brand policy for {conv.brand}",
        )

    payload = dict(body.payload or {})
    if norm_action == "address":
        pin = str(payload.get("pincode") or "").strip()
        line1 = str(payload.get("line1") or "").strip()
        if not line1 or "(masked)" in line1.lower() or "****" in line1:
            raise HTTPException(status_code=400, detail="Provide a valid unmasked street address in line1")
        if not _PINCODE_RE.fullmatch(pin):
            raise HTTPException(status_code=422, detail=f"Invalid pincode '{pin}': must be exactly 6 digits")

    client = _resolve_tms_client_for_convo(conv)
    result: dict[str, Any]
    now = now_utc()
    needs_reconciliation = False

    next_seq = int(conv.action_seq or 0) + 1
    conv.action_seq = next_seq
    conv.version = int(conv.version or 1) + 1
    db.flush()

    if client is not None:
        if norm_action == "address":
            pin = str(payload.get("pincode") or "").strip()
            try:
                pin_check = client.check_pincode(pin)
            except TMSError as exc:
                raise HTTPException(status_code=502, detail=f"Pincode check failed (transient outage): {exc}") from exc
            if not pin_check.get("serviceable"):
                raise HTTPException(
                    status_code=422,
                    detail=f"Pincode {pin} is not serviceable",
                )
        try:
            if norm_action == "reattempt":
                result = client.schedule_reattempt(
                    conv.awb,
                    str(payload.get("date") or ""),
                    str(payload.get("slot") or "morning"),
                    note=str(payload.get("note") or f"Manual ops update by {body.operator}"),
                    conversation_id=conv.id,
                    action_seq=next_seq,
                )
            elif norm_action == "address":
                result = client.update_address(
                    conv.awb,
                    str(payload.get("line1") or "").strip(),
                    str(payload.get("landmark") or "").strip(),
                    str(payload.get("city") or conv.city),
                    str(payload.get("pincode") or "").strip(),
                    conversation_id=conv.id,
                    action_seq=next_seq,
                )
            elif norm_action == "payment_mode":
                result = client.switch_to_prepaid(
                    conv.awb,
                    conversation_id=conv.id,
                    action_seq=next_seq,
                )
            elif norm_action == "rto":
                result = client.confirm_rto(
                    conv.awb,
                    str(payload.get("reason") or "Confirmed by ops operator"),
                    conversation_id=conv.id,
                    action_seq=next_seq,
                )
            else:
                result = client.opt_out(
                    conv.awb,
                    conversation_id=conv.id,
                    action_seq=next_seq,
                )
        except TMSReconciliationNeededError as exc:
            needs_reconciliation = True
            result = {
                "awb": conv.awb,
                "action": norm_action,
                "status": "NEEDS_RECONCILIATION",
                "detail": str(exc),
            }
        except TMSError as exc:
            raise HTTPException(status_code=502, detail=f"TMS write-back failed: {exc}") from exc
    else:
        # Local demo mode is strictly labeled DEMO_SIMULATED, never fake CONFIRMED.
        idem_key = compute_idempotency_key(
            "demo",
            conv.awb,
            norm_action,
            payload,
            conversation_id=conv.id,
            action_seq=next_seq,
        )
        existing = db.query(TMSAction).filter(TMSAction.idempotency_key == idem_key).one_or_none()
        if existing is None:
            result = {
                "awb": conv.awb,
                "action": norm_action,
                "status": "DEMO_SIMULATED",
                "demo_mode": True,
                "payment_link": f"https://pay.dellivery.example/{conv.awb}" if norm_action == "payment_mode" else None,
            }
            db.add(
                TMSAction(
                    conversation_id=conv.id,
                    awb=conv.awb,
                    action_type=norm_action,
                    idempotency_key=idem_key,
                    action_seq=next_seq,
                    status="DEMO_SIMULATED",
                    request_json=json_dumps(payload),
                    response_json=json_dumps(result),
                    http_status=None,
                    attempts=0,
                    reconciled=False,
                    tenant_key_hash="demo",
                )
            )
        else:
            result = json_loads(existing.response_json, {"awb": conv.awb, "demo_mode": True, "status": "DEMO_SIMULATED"})

    if needs_reconciliation:
        conv.status = "NEEDS_OPS"
        conv.outcome = f"{norm_action}_pending_reconciliation"
    elif norm_action == "reattempt":
        conv.status = "RESOLVED"
        conv.outcome = "reattempt"
        conv.resolved_at = now
    elif norm_action == "address":
        conv.status = "RESOLVED"
        conv.outcome = "address_update"
        conv.resolved_at = now
    elif norm_action == "payment_mode":
        conv.status = "RESOLVED"
        conv.outcome = "prepaid"
        conv.resolved_at = now
        link = result.get("payment_link")
        if link:
            conv.payment_link = str(link)
    elif norm_action == "rto":
        conv.status = "RTO_CONFIRMED"
        conv.outcome = "rto"
        conv.resolved_at = now
    elif norm_action == "opt_out":
        conv.status = "OPTED_OUT"
        conv.outcome = "opt_out"
        conv.opted_out = True
        conv.resolved_at = now

    conv.updated_at = now
    db.add(
        TimelineEvent(
            conversation_id=conv.id,
            awb=conv.awb,
            source="ops",
            event_type=f"MANUAL_{norm_action.upper()}" + ("_NEEDS_RECONCILIATION" if needs_reconciliation else ""),
            summary=(
                f"Manual ops action '{norm_action}' by {body.operator} requires TMS reconciliation"
                if needs_reconciliation
                else f"Manual ops action '{norm_action}' executed by {body.operator}"
            ),
            payload_json=json_dumps({"payload": payload, "result": result, "action_seq": next_seq}),
            occurred_at=now,
        )
    )
    db.commit()
    return {
        "conversation_id": conv.id,
        "action_type": norm_action,
        "action_seq": next_seq,
        "status": conv.status,
        "outcome": conv.outcome,
        "payment_link": conv.payment_link,
        "demo_mode": bool(result.get("demo_mode")),
        "needs_reconciliation": needs_reconciliation,
        "result": result,
    }


@router.post("/conversations/{conversation_id}/reminder")
def trigger_ops_reminder(
    conversation_id: str,
    authorization: str | None = Header(default=None),
    x_ops_admin_token: str | None = Header(default=None, alias="X-Ops-Admin-Token"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    conv = db.get(Conversation, conversation_id)
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    if conv.is_eval:
        _verify_ops_admin_token(authorization, x_ops_admin_token, reason="eval record reminder")
    result = handle_reminder(db, conversation_id)
    db.commit()
    return result


@router.post("/conversations/{conversation_id}/trigger-voice-call")
def trigger_outbound_voice_call(
    conversation_id: str,
    authorization: str | None = Header(default=None),
    x_ops_admin_token: str | None = Header(default=None, alias="X-Ops-Admin-Token"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Place an env-gated Twilio outbound call (or simulated call record when Twilio is unset)."""
    from .db import VoiceCall
    from .voice import get_next_valid_delivery_info, get_voice_greeting_script, get_voice_provider

    conv = db.get(Conversation, conversation_id)
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    if conv.is_eval:
        _verify_ops_admin_token(authorization, x_ops_admin_token, reason="eval record voice call")
    if conv.opted_out or conv.status == "OPTED_OUT":
        raise HTTPException(status_code=409, detail="Customer has opted out of outreach")

    ndr = _find_ndr_for_convo(db, conv)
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
    placed = provider.place_call(to_number, script, lang, callback_url=twiml_url)

    now = now_utc()
    call = VoiceCall(
        conversation_id=conv.id,
        awb=conv.awb,
        provider=str(placed.get("provider") or "simulator"),
        external_call_sid=placed.get("external_call_sid"),
        language=lang,
        status=str(placed.get("status") or "CONNECTED"),
        transcript_json=json_dumps([{"speaker": "agent", "text": script, "timestamp": _iso(now)}]),
        dtmf_digits="",
        outcome=None,
        duration_sec=0,
        estimated_cost_inr=0.0,
        created_at=now,
        updated_at=now,
    )
    db.add(call)
    conv.voice_queued = True
    conv.voice_queued_at = now
    db.add(
        TimelineEvent(
            conversation_id=conv.id,
            awb=conv.awb,
            source="voice",
            event_type="VOICE_CALL_TRIGGERED",
            summary=f"Outbound {call.provider} voice call triggered ({'simulated' if placed.get('simulated') else 'twilio live'})",
            payload_json=json_dumps(
                {
                    "provider": call.provider,
                    "call_sid": call.external_call_sid,
                    "simulated": bool(placed.get("simulated", True)),
                    "twiml_url": twiml_url,
                    "next_iso_date": next_iso,
                }
            ),
            occurred_at=now,
        )
    )
    db.commit()
    db.refresh(call)
    return {
        "call_id": call.id,
        "conversation_id": conv.id,
        "provider": call.provider,
        "external_call_sid": call.external_call_sid,
        "status": call.status,
        "simulated": bool(placed.get("simulated", True)),
        "language": lang,
        "script": script,
        "audio_url": f"/api/voice/audio/{conv.id}?language={lang}",
        "twiml_url": twiml_url,
    }


class SyncRequest(BaseModel):
    tms_api_key: str | None = None
    status: str = "open"
    limit: int = Field(default=50, ge=1, le=2000)


@router.post("/sync")
def sync_ndrs_from_tms(
    body: SyncRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    settings = load_settings()
    api_key = (body.tms_api_key or settings.tms_api_key or "").strip()
    if not api_key:
        raise HTTPException(
            status_code=400,
            detail="No TMS_API_KEY configured. Provide tms_api_key or spawn a demo NDR in /chat.",
        )

    client = TMSClient(
        api_key=api_key,
        session_factory=get_session_factory(),
    )
    max_pages = max(1, (body.limit + 49) // 50)
    try:
        ndrs = client.list_ndrs(status=body.status, per_page=50, max_pages=max_pages)
    except TMSError as exc:
        raise HTTPException(status_code=502, detail=f"TMS sync failed: {exc}") from exc

    key_hash = hash_api_key(api_key)
    enc_key = encrypt_secret(api_key)
    created = 0
    updated = 0
    for ndr_dict in ndrs[: body.limit]:
        awb = str(ndr_dict.get("awb") or "").strip()
        if not awb:
            continue
        existing_ndr = (
            db.query(NDREvent)
            .filter(NDREvent.tenant_key_hash == key_hash, NDREvent.awb == awb)
            .one_or_none()
        )
        ndr_row = upsert_ndr_event(
            db,
            ndr_dict,
            source="tms_sync",
            is_eval=False,
            tenant_key_hash=key_hash,
        )
        existing_conv = (
            db.query(Conversation)
            .filter(
                Conversation.awb == awb,
                Conversation.is_eval.is_(False),
                Conversation.tms_key_hash == key_hash,
            )
            .first()
        )
        if existing_conv is None:
            start_conversation(
                db,
                ndr_row,
                tms_api_key=api_key,
                is_eval=False,
                source="tms_sync",
            )
            created += 1
        else:
            if not existing_conv.tms_api_key_enc:
                existing_conv.tms_api_key_enc = enc_key
                existing_conv.tms_key_hash = key_hash
            if existing_ndr is not None:
                updated += 1

    db.commit()
    return {
        "synced": created + updated,
        "created": created,
        "updated": updated,
        "fetched": len(ndrs),
        "message": f"Synced {len(ndrs[: body.limit])} NDRs ({created} new, {updated} updated).",
    }


@router.get("/metrics")
def get_ops_metrics(
    include_eval: bool = Query(default=False),
    authorization: str | None = Header(default=None),
    x_ops_admin_token: str | None = Header(default=None, alias="X-Ops-Admin-Token"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    if include_eval:
        _verify_ops_admin_token(authorization, x_ops_admin_token, reason="eval metrics access")
    settings = load_settings()
    q = db.query(Conversation)
    if not include_eval:
        q = q.filter(Conversation.is_eval.is_(False))
    convs = q.all()
    conv_ids = [c.id for c in convs]
    total_contacted = len(convs)

    rescued_count = 0
    address_only_count = 0
    prepaid_pending_count = 0
    unverified_action_count = 0
    needs_reconciliation_count = 0
    in_flight_actions_count = 0
    demo_simulated_count = 0
    rto_count = 0
    opted_out_count = 0
    needs_ops_count = 0
    human_takeover_count = 0
    voice_queued_count = 0
    total_resolved = 0
    tier0_turns_total = 0
    tier0_fallback_total = 0
    resolve_minutes: list[float] = []

    by_reason: Counter[str] = Counter()
    by_language: Counter[str] = Counter()
    by_status: Counter[str] = Counter()

    actions_by_conv: dict[str, list[TMSAction]] = {}
    if conv_ids:
        all_actions = (
            db.query(TMSAction)
            .filter(TMSAction.conversation_id.in_(conv_ids))
            .all()
        )
        for act in all_actions:
            actions_by_conv.setdefault(act.conversation_id, []).append(act)
            st = (act.status or "").upper()
            if st in ("PENDING", "IN_FLIGHT"):
                in_flight_actions_count += 1
            elif st == "DEMO_SIMULATED":
                demo_simulated_count += 1

    for c in convs:
        by_reason[c.reason_code or "UNKNOWN"] += 1
        by_language[c.language or "en"] += 1
        by_status[c.status or "OPEN"] += 1
        tier0_turns_total += int(getattr(c, "tier0_turns_count", 0) or 0)
        tier0_fallback_total += int(getattr(c, "tier0_fallback_count", 0) or 0)
        if c.taken_over:
            human_takeover_count += 1
        if c.voice_queued:
            voice_queued_count += 1
        if c.opted_out or c.status == "OPTED_OUT":
            opted_out_count += 1
        if c.status in ("NEEDS_OPS", "ESCALATED"):
            needs_ops_count += 1
        conv_actions = actions_by_conv.get(c.id, [])
        has_unverified = any(
            (a.status or "").upper() in ("PENDING", "IN_FLIGHT", "FAILED", "NEEDS_RECONCILIATION")
            for a in conv_actions
        )
        has_needs_recon = any((a.status or "").upper() == "NEEDS_RECONCILIATION" for a in conv_actions)
        outcome = (c.outcome or "").lower()
        if has_needs_recon or outcome.endswith("_pending_reconciliation"):
            needs_reconciliation_count += 1
        if outcome in {"address_update", "address"}:
            address_only_count += 1
        elif outcome in {"prepaid", "payment_mode", "prepaid_pending"}:
            prepaid_pending_count += 1
        elif outcome in {"reattempt", "rescued"} or c.status == "RESCUED":
            if has_unverified:
                unverified_action_count += 1
            else:
                rescued_count += 1
        elif has_unverified and c.status in ("RESOLVED", "NEEDS_OPS"):
            unverified_action_count += 1
        if outcome in {x.lower() for x in _RTO_OUTCOMES} or c.status == "RTO_CONFIRMED":
            rto_count += 1
        if c.status in _RESOLVED_STATUSES or c.resolved_at is not None:
            total_resolved += 1
            if c.resolved_at is not None and c.created_at is not None:
                c_at = c.created_at if c.created_at.tzinfo else c.created_at.replace(tzinfo=timezone.utc)
                r_at = c.resolved_at if c.resolved_at.tzinfo else c.resolved_at.replace(tzinfo=timezone.utc)
                delta_min = (r_at - c_at).total_seconds() / 60.0
                if delta_min >= 0:
                    resolve_minutes.append(delta_min)

    actioned_pending_count = address_only_count + prepaid_pending_count + unverified_action_count
    delivered_rescued_count = 0

    median_resolve = round(statistics.median(resolve_minutes), 2) if resolve_minutes else None
    if conv_ids:
        outbound_msgs = int(
            db.query(func.count(Message.id))
            .filter(Message.conversation_id.in_(conv_ids), Message.direction == "outbound")
            .scalar()
            or 0
        )
        inbound_msgs = int(
            db.query(func.count(Message.id))
            .filter(Message.conversation_id.in_(conv_ids), Message.direction == "inbound")
            .scalar()
            or 0
        )
        voice_calls_count = int(
            db.query(func.count(VoiceCall.id))
            .filter(VoiceCall.conversation_id.in_(conv_ids))
            .scalar()
            or 0
        )
        voice_cost_sum = float(
            db.query(func.coalesce(func.sum(VoiceCall.estimated_cost_inr), 0.0))
            .filter(VoiceCall.conversation_id.in_(conv_ids))
            .scalar()
            or 0.0
        )
        llm_rows = db.query(LLMUsageLog).filter(LLMUsageLog.conversation_id.in_(conv_ids)).all()
    else:
        outbound_msgs = 0
        inbound_msgs = 0
        voice_calls_count = 0
        voice_cost_sum = 0.0
        llm_rows = []

    measured_llm_usd = round(sum(float(r.cost_usd or 0.0) for r in llm_rows), 8)
    measured_llm_inr = round(sum(float(r.cost_inr or 0.0) for r in llm_rows), 4)

    wa_unit_excl_gst = settings.whatsapp_cost_per_msg_inr
    wa_gst_rate = settings.whatsapp_gst_rate
    wa_unit_incl_gst = round(wa_unit_excl_gst * (1.0 + wa_gst_rate), 4)
    est_whatsapp_inr = round(outbound_msgs * wa_unit_incl_gst, 4)
    est_voice_inr = round(voice_cost_sum, 4)
    total_cost_inr = round(measured_llm_inr + est_whatsapp_inr + est_voice_inr, 4)
    cost_per_rescued = round(total_cost_inr / rescued_count, 4) if rescued_count > 0 else None

    llm_status = get_llm_status(db, settings)
    cap_usd = float(llm_status["max_spend_usd"])
    spent_usd = float(llm_status["spent_usd"])

    return {
        "total_contacted": total_contacted,
        "total_resolved": total_resolved,
        "rescued_count": rescued_count,
        "delivered_rescued_count": delivered_rescued_count,
        "address_only_count": address_only_count,
        "prepaid_pending_count": prepaid_pending_count,
        "actioned_pending_count": actioned_pending_count,
        "unverified_action_count": unverified_action_count,
        "needs_reconciliation_count": needs_reconciliation_count,
        "in_flight_actions_count": in_flight_actions_count,
        "demo_simulated_count": demo_simulated_count,
        "rto_count": rto_count,
        "opted_out_count": opted_out_count,
        "needs_ops_count": needs_ops_count,
        "active_count": max(0, total_contacted - total_resolved),
        "rescued_pct": round((rescued_count / total_contacted) * 100.0, 2) if total_contacted > 0 else 0.0,
        "rto_pct": round((rto_count / total_contacted) * 100.0, 2) if total_contacted > 0 else 0.0,
        "human_takeover_count": human_takeover_count,
        "human_takeover_pct": round((human_takeover_count / total_contacted) * 100.0, 2) if total_contacted > 0 else 0.0,
        "median_time_to_resolve_min": median_resolve,
        "voice_queued_count": voice_queued_count,
        "voice_calls_count": voice_calls_count,
        "messages_outbound_count": outbound_msgs,
        "messages_inbound_count": inbound_msgs,
        "tier0_fallback_count": tier0_fallback_total,
        "include_eval": include_eval,
        "rescued_definition": (
            "Verified reattempt outcomes only. Excludes unverified/in-flight/reconciliation-pending writes, "
            "PREPAID_PENDING, and address-only edits. Physical delivered_rescued_count awaits carrier POD."
        ),
        "cost": {
            "measured_llm_usd": measured_llm_usd,
            "measured_llm_inr": measured_llm_inr,
            "estimated_whatsapp_inr": est_whatsapp_inr,
            "estimated_voice_inr": est_voice_inr,
            "total_cost_inr": total_cost_inr,
            "cost_per_rescued_inr": cost_per_rescued,
            "ceiling_inr": 10.0,
            "rate_cards": {
                "whatsapp_utility_inr": wa_unit_excl_gst,
                "whatsapp_utility_gst_inr": wa_unit_incl_gst,
                "whatsapp_inbound_inr": 0.0,
                "voice_per_min_inr": settings.voice_cost_per_min_inr,
                "source_note": (
                    "Dec 2026 rate cards: Meta WhatsApp India utility INR 0.115/msg "
                    "(~INR 0.136 incl. 18% GST), inbound INR 0; Exotel outbound voice ~INR 0.80/min. "
                    "LLM cost is measured separately from live token ledger."
                ),
            },
        },
        "budget": {
            "primary_model": llm_status["primary_model"],
            "escalation_model": llm_status["escalation_model"],
            "fast_model": llm_status["fast_model"],
            "escalation_enabled": bool(llm_status["enable_astra_escalation"]),
            "cap_usd": cap_usd,
            "spent_usd": spent_usd,
            "spent_inr": float(llm_status["spent_inr"]),
            "remaining_usd": float(llm_status["remaining_usd"]),
            "pct_used": round(min(100.0, (spent_usd / cap_usd) * 100.0), 2) if cap_usd > 0 else 0.0,
            "tripped": bool(llm_status["breaker_open"]),
            "usd_to_inr": float(llm_status["usd_to_inr"]),
            "llm_calls": len(llm_rows),
            "tier0_calls": tier0_turns_total,
            "tier0_fallback_count": tier0_fallback_total,
        },
        "by_reason": dict(by_reason),
        "by_language": dict(by_language),
        "by_status": dict(by_status),
    }


def _serialize_brand(defaults: dict[str, Any], row: BrandConfig | None) -> dict[str, Any]:
    if row is None:
        return {
            **defaults,
            "allow_discounts": False,
            "updated_at": None,
        }
    return {
        "brand": row.brand,
        "tone": row.tone,
        "allowed_actions": json_loads(row.allowed_actions_json, defaults.get("allowed_actions", [])),
        "languages": json_loads(row.languages_json, defaults.get("languages", [])),
        "max_reminders": min(1, int(row.max_reminders)),
        "reminder_delay_min": int(row.reminder_delay_min),
        "voice_fallback_enabled": bool(row.voice_fallback_enabled),
        "voice_min_cod_inr": float(row.voice_min_cod_inr),
        "voice_attempt_threshold": int(row.voice_attempt_threshold),
        "allow_discounts": False,
        "support_email": row.escalation_contact or defaults.get("support_email", "ops@dellivery.in"),
        "support_hours": defaults.get("support_hours", "9 AM to 8 PM IST"),
        "updated_at": _iso(row.updated_at),
    }


@router.get("/brands")
def list_brands(db: Session = Depends(get_db)) -> dict[str, Any]:
    saved = {row.brand: row for row in db.query(BrandConfig).all()}
    items: list[dict[str, Any]] = []
    for brand_name, defaults in DEFAULT_BRAND_CONFIGS.items():
        items.append(_serialize_brand(defaults, saved.get(brand_name)))
    for brand_name, row in saved.items():
        if brand_name not in DEFAULT_BRAND_CONFIGS:
            items.append(_serialize_brand(get_default_brand_config(brand_name), row))
    return {"brands": items}


class BrandUpdateRequest(BaseModel):
    tone: str | None = None
    allowed_actions: list[str] | None = None
    languages: list[str] | None = None
    max_reminders: int | None = None
    reminder_delay_min: int | None = None
    voice_fallback_enabled: bool | None = None
    voice_min_cod_inr: float | None = None
    voice_attempt_threshold: int | None = None
    allow_discounts: bool | None = None
    support_email: str | None = None


@router.put("/brands/{brand}")
def update_brand(
    brand: str,
    body: BrandUpdateRequest,
    authorization: str | None = Header(default=None),
    x_ops_admin_token: str | None = Header(default=None, alias="X-Ops-Admin-Token"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _verify_ops_admin_token(authorization, x_ops_admin_token, reason="updating brand policy")
    defaults = get_default_brand_config(brand)
    row = db.get(BrandConfig, brand)
    if row is None:
        row = BrandConfig(
            brand=brand,
            tone=defaults["tone"],
            allowed_actions_json=json_dumps(defaults["allowed_actions"]),
            languages_json=json_dumps(defaults["languages"]),
            max_reminders=min(1, int(defaults.get("max_reminders", 1))),
            reminder_delay_min=int(defaults.get("reminder_delay_min", 180)),
            voice_fallback_enabled=bool(defaults.get("voice_fallback_enabled", True)),
            voice_min_cod_inr=float(defaults.get("voice_min_cod_inr", 700)),
            voice_attempt_threshold=int(defaults.get("voice_attempt_threshold", 2)),
            allow_discounts=False,
            escalation_contact=str(defaults.get("support_email", "ops@dellivery.in")),
        )
        db.add(row)

    if body.tone is not None:
        row.tone = body.tone.strip()
    if body.allowed_actions is not None:
        row.allowed_actions_json = json_dumps(body.allowed_actions)
    if body.languages is not None:
        row.languages_json = json_dumps(body.languages)
    if body.max_reminders is not None:
        row.max_reminders = max(0, min(1, int(body.max_reminders)))
    if body.reminder_delay_min is not None:
        row.reminder_delay_min = max(1, int(body.reminder_delay_min))
    if body.voice_fallback_enabled is not None:
        row.voice_fallback_enabled = bool(body.voice_fallback_enabled)
    if body.voice_min_cod_inr is not None:
        row.voice_min_cod_inr = max(0.0, float(body.voice_min_cod_inr))
    if body.voice_attempt_threshold is not None:
        row.voice_attempt_threshold = max(1, int(body.voice_attempt_threshold))
    row.allow_discounts = False
    if body.support_email is not None:
        row.escalation_contact = body.support_email.strip()
    row.updated_at = now_utc()
    db.commit()
    db.refresh(row)
    return _serialize_brand(defaults, row)


@router.get("/eval-report")
def get_eval_report(mode: str | None = Query(default=None)) -> dict[str, Any]:
    data_dir = Path(__file__).resolve().parent / "data"
    repo_reports = Path(ROOT_DIR) / "eval" / "reports"

    filename = "eval_summary_live.json" if mode == "live" else "eval_summary.json"
    bundled = data_dir / filename
    repo_report = repo_reports / filename
    report_path = bundled if bundled.exists() else repo_report
    if not report_path.exists() and mode == "live":
        bundled = data_dir / "eval_summary.json"
        repo_report = repo_reports / "eval_summary.json"
        report_path = bundled if bundled.exists() else repo_report
    if not report_path.exists():
        raise HTTPException(
            status_code=404,
            detail="Eval report not found. Run: python3 eval/run_eval.py --mode deterministic",
        )
    data = json_loads(report_path.read_text(encoding="utf-8"), None)
    if not isinstance(data, dict):
        raise HTTPException(status_code=500, detail="Eval report JSON is malformed")

    live_path = data_dir / "eval_summary_live.json"
    if not live_path.exists():
        live_path = repo_reports / "eval_summary_live.json"
    if live_path.exists():
        live_data = json_loads(live_path.read_text(encoding="utf-8"), None)
        if isinstance(live_data, dict):
            data["live_benchmark"] = {
                "mode": live_data.get("mode"),
                "generated_at": live_data.get("generated_at"),
                "total": live_data.get("total"),
                "passed": live_data.get("passed"),
                "accuracy_pct": live_data.get("accuracy_pct"),
                "tier0_turns": live_data.get("tier0_turns"),
                "tier1_turns": live_data.get("tier1_turns"),
                "total_llm_usd": (live_data.get("cost_summary") or {}).get("total_llm_usd", 0.0),
                "total_llm_inr": (live_data.get("cost_summary") or {}).get("total_llm_inr", 0.0),
            }

    holdout_path = data_dir / "blind_holdout_live.json"
    if not holdout_path.exists():
        holdout_path = repo_reports / "blind_holdout_live.json"
    if holdout_path.exists():
        ho_data = json_loads(holdout_path.read_text(encoding="utf-8"), None)
        if isinstance(ho_data, dict):
            data["blind_holdout"] = ho_data

    untouched_path = data_dir / "untouched_holdout_v1_results.json"
    if not untouched_path.exists():
        untouched_path = repo_reports / "untouched_holdout_v1_results.json"
    if untouched_path.exists():
        uh_data = json_loads(untouched_path.read_text(encoding="utf-8"), None)
        if isinstance(uh_data, dict):
            data["untouched_holdout"] = uh_data

    untouched_pf_path = data_dir / "untouched_holdout_v1_postfix_regression.json"
    if not untouched_pf_path.exists():
        untouched_pf_path = repo_reports / "untouched_holdout_v1_postfix_regression.json"
    if untouched_pf_path.exists():
        uh_pf_data = json_loads(untouched_pf_path.read_text(encoding="utf-8"), None)
        if isinstance(uh_pf_data, dict):
            data["untouched_holdout_v1_postfix"] = uh_pf_data

    untouched_v2_path = data_dir / "untouched_holdout_v2_results.json"
    if not untouched_v2_path.exists():
        untouched_v2_path = repo_reports / "untouched_holdout_v2_results.json"
    if untouched_v2_path.exists():
        uh_v2_data = json_loads(untouched_v2_path.read_text(encoding="utf-8"), None)
        if isinstance(uh_v2_data, dict):
            data["untouched_holdout_v2"] = uh_v2_data

    untouched_v3_path = data_dir / "untouched_holdout_v3_results.json"
    if not untouched_v3_path.exists():
        untouched_v3_path = repo_reports / "untouched_holdout_v3_results.json"
    if untouched_v3_path.exists():
        uh_v3_data = json_loads(untouched_v3_path.read_text(encoding="utf-8"), None)
        if isinstance(uh_v3_data, dict):
            data["untouched_holdout_v3"] = uh_v3_data

    return data
