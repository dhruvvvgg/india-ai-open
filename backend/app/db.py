"""SQLAlchemy 2.0 ORM schema, session management, and Fernet secret encryption helpers."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from threading import Lock
from typing import Any
from uuid import uuid4

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import (
    Boolean,
    DateTime,
    Engine,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    event,
    func,
    select,
)
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    Session,
    mapped_column,
    sessionmaker,
)
from sqlalchemy.pool import NullPool

from .config import load_settings, normalize_database_url, now_utc, resolve_eval_key_secret

_ENC_PREFIX = "enc:v1:"

_DB_LOCK = Lock()
_ENGINE: Engine | None = None
_ENGINE_URL: str | None = None
_EXPLICIT_CONFIG: bool = False
_SESSION_FACTORY: sessionmaker[Session] | None = None


def json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def json_loads(raw: str | None, default: Any = None) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except Exception:
        return default


def utc_now_iso() -> str:
    return now_utc().astimezone(timezone.utc).isoformat()


def hash_api_key(api_key: str) -> str:
    """Return SHA-256 hex digest of a TMS API key for safe indexing and rate-limit buckets."""
    return hashlib.sha256((api_key or "").strip().encode("utf-8")).hexdigest()


def _derive_fernet_key(secret: str) -> bytes:
    digest = hmac.new(
        b"dellivery-ndr-fernet-v1",
        secret.encode("utf-8"),
        hashlib.sha256,
    ).digest()
    return base64.urlsafe_b64encode(digest)


def encrypt_secret(plaintext: str, secret: str | None = None) -> str:
    """Encrypt a sensitive token (such as a per-request TMS API key) using Fernet."""
    if plaintext is None or plaintext == "":
        return ""
    if plaintext.startswith(_ENC_PREFIX):
        return plaintext
    key_material = resolve_eval_key_secret(secret)
    fernet = Fernet(_derive_fernet_key(key_material))
    token = fernet.encrypt(plaintext.encode("utf-8")).decode("ascii")
    return f"{_ENC_PREFIX}{token}"


def decrypt_secret(ciphertext: str, secret: str | None = None) -> str:
    """Decrypt a Fernet-encrypted token created by encrypt_secret."""
    if not ciphertext:
        return ""
    if not ciphertext.startswith(_ENC_PREFIX):
        raise ValueError("Refusing to decrypt non-encrypted secret value")
    raw_token = ciphertext[len(_ENC_PREFIX) :].encode("ascii")
    key_material = resolve_eval_key_secret(secret)
    fernet = Fernet(_derive_fernet_key(key_material))
    try:
        return fernet.decrypt(raw_token).decode("utf-8")
    except InvalidToken as exc:
        raise ValueError("Failed to decrypt secret: invalid token or wrong EVAL_KEY_SECRET") from exc


class Base(DeclarativeBase):
    pass


class NDREvent(Base):
    __tablename__ = "ndr_events"
    __table_args__ = (
        UniqueConstraint("tenant_key_hash", "awb", name="uq_ndr_tenant_awb"),
        UniqueConstraint("tenant_key_hash", "ndr_id", name="uq_ndr_tenant_ndr_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ndr_id: Mapped[str] = mapped_column(String(64), index=True)
    awb: Mapped[str] = mapped_column(String(64), index=True)
    brand: Mapped[str] = mapped_column(String(128), default="default", index=True)
    reason_code: Mapped[str] = mapped_column(String(64), default="", index=True)
    courier_remark: Mapped[str] = mapped_column(Text, default="")
    attempt_no: Mapped[int] = mapped_column(Integer, default=1, index=True)
    attempted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    payment_mode: Mapped[str] = mapped_column(String(32), default="COD")
    cod_amount: Mapped[float] = mapped_column(Float, default=0.0)
    customer_name: Mapped[str] = mapped_column(String(256), default="")
    customer_phone: Mapped[str] = mapped_column(String(64), default="")
    preferred_language: Mapped[str | None] = mapped_column(String(32), nullable=True)
    address_line1: Mapped[str] = mapped_column(Text, default="")
    address_landmark: Mapped[str | None] = mapped_column(Text, nullable=True)
    address_city: Mapped[str] = mapped_column(String(128), default="", index=True)
    address_pincode: Mapped[str] = mapped_column(String(16), default="")
    items_json: Mapped[str] = mapped_column(Text, default="[]")
    raw_json: Mapped[str] = mapped_column(Text, default="{}")
    tms_status: Mapped[str] = mapped_column(String(32), default="NDR")
    source: Mapped[str] = mapped_column(String(32), default="tms_sync")
    is_eval: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    tenant_key_hash: Mapped[str] = mapped_column(String(64), default="", nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=now_utc, onupdate=now_utc
    )


class Conversation(Base):
    __tablename__ = "conversations"

    id: Mapped[str] = mapped_column(
        String(64), primary_key=True, default=lambda: uuid4().hex
    )
    awb: Mapped[str] = mapped_column(String(64), index=True)
    ndr_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    brand: Mapped[str] = mapped_column(String(128), default="default", index=True)
    reason_code: Mapped[str] = mapped_column(String(64), default="", index=True)
    attempt_no: Mapped[int] = mapped_column(Integer, default=1, index=True)
    city: Mapped[str] = mapped_column(String(128), default="", index=True)
    language: Mapped[str] = mapped_column(String(32), default="en", index=True)
    status: Mapped[str] = mapped_column(String(32), default="OPEN", index=True)
    outcome: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    state: Mapped[str] = mapped_column(String(64), default="OPENING")
    sla_due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    tms_api_key_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    tms_key_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    is_eval: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    taken_over: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    taken_over_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    taken_over_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    pending_action_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    pii_vault_json: Mapped[str] = mapped_column(Text, default="{}")
    reminder_count: Mapped[int] = mapped_column(Integer, default=0)
    last_reminder_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_customer_or_outreach_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    voice_queued: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    voice_queued_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    opted_out: Mapped[bool] = mapped_column(Boolean, default=False)
    payment_link: Mapped[str | None] = mapped_column(Text, nullable=True)
    tier0_turns_count: Mapped[int] = mapped_column(Integer, default=0)
    tier0_fallback_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    llm_calls_count: Mapped[int] = mapped_column(Integer, default=0)
    astra_calls_count: Mapped[int] = mapped_column(Integer, default=0)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    action_seq: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    source: Mapped[str] = mapped_column(String(32), default="ops")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=now_utc, onupdate=now_utc
    )


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    conversation_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    direction: Mapped[str] = mapped_column(String(16), default="outbound")
    role: Mapped[str] = mapped_column(String(16), default="agent")
    channel: Mapped[str] = mapped_column(String(32), default="whatsapp")
    text: Mapped[str] = mapped_column(Text, default="")
    masked_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    language: Mapped[str | None] = mapped_column(String(32), nullable=True)
    safety_flags_json: Mapped[str] = mapped_column(Text, default="[]")
    metadata_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class TimelineEvent(Base):
    __tablename__ = "timeline_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    conversation_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("conversations.id", ondelete="CASCADE"), nullable=True, index=True
    )
    awb: Mapped[str] = mapped_column(String(64), index=True)
    source: Mapped[str] = mapped_column(String(32), default="local")
    event_type: Mapped[str] = mapped_column(String(64), index=True)
    summary: Mapped[str] = mapped_column(Text, default="")
    payload_json: Mapped[str] = mapped_column(Text, default="{}")
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class TMSAction(Base):
    __tablename__ = "tms_actions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    conversation_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True, index=True
    )
    awb: Mapped[str] = mapped_column(String(64), index=True)
    action_type: Mapped[str] = mapped_column(String(32), index=True)
    action_seq: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    status: Mapped[str] = mapped_column(String(32), default="PENDING", index=True)
    request_json: Mapped[str] = mapped_column(Text, default="{}")
    response_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    reconciled: Mapped[bool] = mapped_column(Boolean, default=False)
    tenant_key_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=now_utc, onupdate=now_utc
    )


class TMSRateHit(Base):
    __tablename__ = "tms_rate_hits"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    key_hash: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    hit_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc, index=True, nullable=False)


class LLMSpendReservation(Base):
    __tablename__ = "llm_spend_reservations"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: uuid4().hex)
    conversation_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    model: Mapped[str] = mapped_column(String(64), nullable=False)
    reserved_usd: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    settled_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    status: Mapped[str] = mapped_column(String(24), default="RESERVED", index=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc, index=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=now_utc, onupdate=now_utc
    )


class PincodeCache(Base):
    __tablename__ = "pincode_cache"

    pincode: Mapped[str] = mapped_column(String(6), primary_key=True)
    serviceable: Mapped[bool] = mapped_column(Boolean, default=False)
    city: Mapped[str | None] = mapped_column(String(128), nullable=True)
    state: Mapped[str | None] = mapped_column(String(128), nullable=True)
    raw_json: Mapped[str] = mapped_column(Text, default="{}")
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class BrandConfig(Base):
    __tablename__ = "brand_configs"

    brand: Mapped[str] = mapped_column(String(128), primary_key=True)
    tone: Mapped[str] = mapped_column(String(64), default="friendly_professional")
    allowed_actions_json: Mapped[str] = mapped_column(
        Text, default='["reattempt","address","payment_mode","rto","opt_out"]'
    )
    languages_json: Mapped[str] = mapped_column(Text, default='["en","hinglish","hi","ta"]')
    max_reminders: Mapped[int] = mapped_column(Integer, default=1)
    reminder_delay_min: Mapped[int] = mapped_column(Integer, default=180)
    voice_fallback_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    voice_min_cod_inr: Mapped[float] = mapped_column(Float, default=500.0)
    voice_attempt_threshold: Mapped[int] = mapped_column(Integer, default=2)
    allow_discounts: Mapped[bool] = mapped_column(Boolean, default=False)
    escalation_contact: Mapped[str] = mapped_column(String(128), default="ops@dellivery.in")
    greeting_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=now_utc, onupdate=now_utc
    )


class LLMUsageLog(Base):
    __tablename__ = "llm_usage_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    conversation_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True, index=True
    )
    model: Mapped[str] = mapped_column(String(64), index=True)
    tier: Mapped[int] = mapped_column(Integer, default=1)
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cached_tokens: Mapped[int] = mapped_column(Integer, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0)
    reasoning_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    cost_inr: Mapped[float] = mapped_column(Float, default=0.0)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    success: Mapped[bool] = mapped_column(Boolean, default=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class VoiceCall(Base):
    __tablename__ = "voice_calls"

    id: Mapped[str] = mapped_column(
        String(64), primary_key=True, default=lambda: uuid4().hex
    )
    conversation_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    awb: Mapped[str] = mapped_column(String(64), index=True)
    provider: Mapped[str] = mapped_column(String(32), default="simulator")
    external_call_sid: Mapped[str | None] = mapped_column(String(128), nullable=True)
    language: Mapped[str] = mapped_column(String(32), default="en")
    status: Mapped[str] = mapped_column(String(32), default="RINGING", index=True)
    transcript_json: Mapped[str] = mapped_column(Text, default="[]")
    dtmf_digits: Mapped[str] = mapped_column(String(64), default="")
    outcome: Mapped[str | None] = mapped_column(String(64), nullable=True)
    duration_sec: Mapped[int] = mapped_column(Integer, default=0)
    estimated_cost_inr: Mapped[float] = mapped_column(Float, default=0.0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=now_utc, onupdate=now_utc
    )


class AppMeta(Base):
    __tablename__ = "app_meta"

    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    value_json: Mapped[str] = mapped_column(Text, default="{}")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=now_utc, onupdate=now_utc
    )


def _is_serverless_db_mode() -> bool:
    import os

    for key in ("VERCEL", "SERVERLESS_DB"):
        if os.getenv(key, "").strip().lower() in ("1", "true", "yes", "on"):
            return True
    return False


def _build_engine_kwargs(database_url: str) -> dict[str, Any]:
    """Build SQLAlchemy engine kwargs including Neon PgBouncer prepare_threshold=None."""
    is_sqlite = database_url.startswith("sqlite:")
    is_postgres_psycopg = database_url.startswith("postgresql+psycopg:")
    engine_kwargs: dict[str, Any] = {"future": True}
    if is_sqlite:
        engine_kwargs["connect_args"] = {"check_same_thread": False, "timeout": 15.0}
    else:
        if is_postgres_psycopg:
            # Disable psycopg v3 server-side prepared statements for Neon PgBouncer transaction pooling.
            engine_kwargs["connect_args"] = {"prepare_threshold": None}
        engine_kwargs["pool_pre_ping"] = True
        if _is_serverless_db_mode():
            engine_kwargs["poolclass"] = NullPool
        else:
            engine_kwargs["pool_recycle"] = 300
    return engine_kwargs


def _build_engine(database_url: str) -> Engine:
    is_sqlite = database_url.startswith("sqlite:")
    engine_kwargs = _build_engine_kwargs(database_url)
    engine = create_engine(database_url, **engine_kwargs)

    if is_sqlite:
        @event.listens_for(engine, "connect")
        def _set_sqlite_pragmas(dbapi_conn: Any, _connection_record: Any) -> None:
            cursor = dbapi_conn.cursor()
            try:
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.execute("PRAGMA busy_timeout=15000")
                if ":memory:" not in database_url:
                    cursor.execute("PRAGMA journal_mode=WAL")
            finally:
                cursor.close()

    return engine


def configure_database(database_url: str, create_tables: bool = True) -> Engine:
    """Point the global SQLAlchemy engine at a specific URL (useful for tests or startup)."""
    global _ENGINE, _ENGINE_URL, _EXPLICIT_CONFIG, _SESSION_FACTORY
    url = normalize_database_url(database_url)
    with _DB_LOCK:
        if _ENGINE is not None:
            _ENGINE.dispose()
        _ENGINE = _build_engine(url)
        _ENGINE_URL = url
        _EXPLICIT_CONFIG = True
        _SESSION_FACTORY = sessionmaker(
            bind=_ENGINE,
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
            class_=Session,
        )
        if create_tables:
            Base.metadata.create_all(bind=_ENGINE)
        return _ENGINE


def reset_database() -> None:
    """Clear any explicitly configured engine so get_engine() reloads from env settings."""
    global _ENGINE, _ENGINE_URL, _EXPLICIT_CONFIG, _SESSION_FACTORY
    with _DB_LOCK:
        if _ENGINE is not None:
            _ENGINE.dispose()
        _ENGINE = None
        _ENGINE_URL = None
        _EXPLICIT_CONFIG = False
        _SESSION_FACTORY = None


def get_engine() -> Engine:
    global _ENGINE, _ENGINE_URL, _SESSION_FACTORY
    with _DB_LOCK:
        if _ENGINE is not None and _EXPLICIT_CONFIG:
            return _ENGINE
    target_url = load_settings().database_url
    with _DB_LOCK:
        if _ENGINE is not None and _EXPLICIT_CONFIG:
            return _ENGINE
        if _ENGINE is None or _ENGINE_URL != target_url:
            if _ENGINE is not None:
                _ENGINE.dispose()
            _ENGINE = _build_engine(target_url)
            _ENGINE_URL = target_url
            _SESSION_FACTORY = sessionmaker(
                bind=_ENGINE,
                autoflush=False,
                autocommit=False,
                expire_on_commit=False,
                class_=Session,
            )
        return _ENGINE


def get_session_factory() -> sessionmaker[Session]:
    get_engine()
    assert _SESSION_FACTORY is not None
    return _SESSION_FACTORY


def _ensure_schema_columns(engine: Engine) -> None:
    """Apply lightweight idempotent ALTER TABLE additions for pre-Phase-7 databases."""
    from sqlalchemy import inspect, text

    additions = {
        "conversations": [
            ("version", "INTEGER NOT NULL DEFAULT 1"),
            ("action_seq", "INTEGER NOT NULL DEFAULT 0"),
            ("tier0_fallback_count", "INTEGER NOT NULL DEFAULT 0"),
        ],
        "tms_actions": [
            ("action_seq", "INTEGER NOT NULL DEFAULT 0"),
        ],
    }
    inspector = inspect(engine)
    existing_tables = set(inspector.get_table_names())
    with engine.begin() as conn:
        for table, cols in additions.items():
            if table not in existing_tables:
                continue
            present = {c["name"] for c in inspector.get_columns(table)}
            for col_name, col_ddl in cols:
                if col_name not in present:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_ddl}"))


def init_db() -> None:
    engine = get_engine()
    Base.metadata.create_all(bind=engine)
    _ensure_schema_columns(engine)


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency yielding a database session."""
    factory = get_session_factory()
    session = factory()
    try:
        yield session
    finally:
        session.close()


@contextmanager
def session_scope() -> Iterator[Session]:
    """Transactional session context manager."""
    factory = get_session_factory()
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def get_app_meta(session: Session, key: str, default: Any = None) -> Any:
    row = session.get(AppMeta, key)
    if row is None:
        return default
    return json_loads(row.value_json, default)


def set_app_meta(session: Session, key: str, value: Any) -> AppMeta:
    row = session.get(AppMeta, key)
    encoded = json_dumps(value)
    if row is None:
        row = AppMeta(key=key, value_json=encoded, updated_at=now_utc())
        session.add(row)
    else:
        row.value_json = encoded
        row.updated_at = now_utc()
    session.flush()
    return row


def lock_conversation(session: Session, conversation_id: str) -> Conversation | None:
    """Fetch a Conversation row using SELECT ... FOR UPDATE on PostgreSQL."""
    bind = session.get_bind()
    dialect = bind.dialect.name if bind is not None else ""
    if dialect == "postgresql":
        return (
            session.execute(
                select(Conversation)
                .where(Conversation.id == conversation_id)
                .with_for_update()
            )
            .scalars()
            .one_or_none()
        )
    return session.get(Conversation, conversation_id)


def lock_shipment(session: Session, tenant_key_hash: str, awb: str) -> NDREvent | None:
    """Lock the shipment NDREvent row for (tenant_key_hash, awb) inside a short transaction."""
    bind = session.get_bind()
    dialect = bind.dialect.name if bind is not None else ""
    if dialect == "postgresql":
        return (
            session.execute(
                select(NDREvent)
                .where(NDREvent.tenant_key_hash == tenant_key_hash, NDREvent.awb == awb)
                .with_for_update()
            )
            .scalars()
            .first()
        )
    return (
        session.execute(
            select(NDREvent).where(
                NDREvent.tenant_key_hash == tenant_key_hash,
                NDREvent.awb == awb,
            )
        )
        .scalars()
        .first()
    )


def has_blocking_tms_action(session: Session, tenant_key_hash: str, awb: str) -> TMSAction | None:
    """Return any IN_FLIGHT or NEEDS_RECONCILIATION action across ALL conversations for (tenant, awb)."""
    q = (
        select(TMSAction)
        .where(
            TMSAction.awb == awb,
            TMSAction.status.in_(("IN_FLIGHT", "NEEDS_RECONCILIATION")),
        )
        .order_by(TMSAction.created_at.desc())
    )
    if tenant_key_hash:
        q = q.where(TMSAction.tenant_key_hash == tenant_key_hash)
    return session.execute(q).scalars().first()


def sweep_expired_llm_reservations(session: Session, *, ttl_seconds: int = 120) -> int:
    """Mark stale PENDING/RESERVED spend reservations older than ttl_seconds as EXPIRED_UNKNOWN."""
    from datetime import timedelta
    from sqlalchemy import update

    cutoff = now_utc() - timedelta(seconds=max(1, int(ttl_seconds)))
    res = session.execute(
        update(LLMSpendReservation)
        .where(
            LLMSpendReservation.status.in_(("RESERVED", "PENDING")),
            LLMSpendReservation.created_at < cutoff,
        )
        .values(status="EXPIRED_UNKNOWN", updated_at=now_utc())
    )
    session.flush()
    return int(res.rowcount or 0)


def get_total_llm_spend_usd(session: Session) -> float:
    total = session.execute(select(func.coalesce(func.sum(LLMUsageLog.cost_usd), 0.0))).scalar()
    return round(float(total or 0.0), 8)


def get_committed_llm_spend_usd(session: Session, *, ttl_seconds: int = 120, sweep: bool = False) -> float:
    """Return settled LLM spend plus active reservations and conservative EXPIRED_UNKNOWN rows."""
    from datetime import timedelta

    if sweep:
        sweep_expired_llm_reservations(session, ttl_seconds=ttl_seconds)

    settled = float(
        session.execute(select(func.coalesce(func.sum(LLMUsageLog.cost_usd), 0.0))).scalar() or 0.0
    )
    cutoff = now_utc() - timedelta(seconds=max(1, int(ttl_seconds)))
    active_reserved = float(
        session.execute(
            select(func.coalesce(func.sum(LLMSpendReservation.reserved_usd), 0.0)).where(
                LLMSpendReservation.status.in_(("RESERVED", "PENDING")),
                LLMSpendReservation.created_at >= cutoff,
            )
        ).scalar()
        or 0.0
    )
    expired_unknown = float(
        session.execute(
            select(func.coalesce(func.sum(LLMSpendReservation.reserved_usd), 0.0)).where(
                LLMSpendReservation.status == "EXPIRED_UNKNOWN",
            )
        ).scalar()
        or 0.0
    )
    return round(settled + active_reserved + expired_unknown, 8)


__all__ = [
    "AppMeta",
    "Base",
    "BrandConfig",
    "Conversation",
    "LLMSpendReservation",
    "LLMUsageLog",
    "Message",
    "NDREvent",
    "PincodeCache",
    "TMSAction",
    "TMSRateHit",
    "TimelineEvent",
    "VoiceCall",
    "_build_engine_kwargs",
    "configure_database",
    "decrypt_secret",
    "encrypt_secret",
    "get_app_meta",
    "get_committed_llm_spend_usd",
    "get_db",
    "get_engine",
    "get_session_factory",
    "get_total_llm_spend_usd",
    "has_blocking_tms_action",
    "hash_api_key",
    "init_db",
    "json_dumps",
    "json_loads",
    "lock_conversation",
    "lock_shipment",
    "session_scope",
    "set_app_meta",
    "sweep_expired_llm_reservations",
    "utc_now_iso",
]
