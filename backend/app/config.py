"""Application configuration, model pricing, encryption key fallback, and IST clock helpers."""

from __future__ import annotations

import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Lock
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

try:
    from dotenv import load_dotenv

    load_dotenv()
except Exception:
    pass

logger = logging.getLogger(__name__)

IST = ZoneInfo("Asia/Kolkata")
ROOT_DIR = Path(__file__).resolve().parents[2]
DATA_DIR = ROOT_DIR / "data"

_DEV_FALLBACK_EVAL_KEY_SECRET = "dellivery-ndr-dev-fallback-secret-do-not-use-in-prod"
_WARNED_DEV_SECRET = False
_WARNED_EPHEMERAL_DB = False
_WARN_LOCK = Lock()

_CLOCK_LOCK = Lock()
_CLOCK_OVERRIDE_UTC: datetime | None = None


def _parse_bool(raw: str | None, default: bool) -> bool:
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _parse_float(raw: str | None, default: float) -> float:
    if raw is None or raw.strip() == "":
        return default
    return float(raw.strip())


def _parse_int(raw: str | None, default: int) -> int:
    if raw is None or raw.strip() == "":
        return default
    return int(raw.strip())


_PG_SCHEMES = {
    "postgres",
    "postgresql",
    "postgresql+psycopg2",
    "postgresql+asyncpg",
    "postgresql+psycopg",
}

_SUPPORTED_PG_QUERY_PARAMS = {
    "sslmode",
    "channel_binding",
    "connect_timeout",
    "application_name",
    "options",
    "target_session_attrs",
    "sslrootcert",
    "sslcert",
    "sslkey",
}


def normalize_database_url(raw: str | None) -> str:
    """Use Postgres (psycopg v3) when configured; fall back to local SQLite (or /tmp on Vercel)."""
    global _WARNED_EPHEMERAL_DB
    if raw and raw.strip():
        url = raw.strip()
        parts = urlsplit(url)
        scheme_lower = parts.scheme.lower()
        if scheme_lower in _PG_SCHEMES:
            query_items = parse_qsl(parts.query, keep_blank_values=False)
            filtered: list[tuple[str, str]] = []
            has_sslmode = False
            for k, v in query_items:
                kl = k.lower()
                if kl == "sslmode":
                    has_sslmode = True
                    filtered.append(("sslmode", v))
                elif kl == "ssl" and v.lower() in ("true", "1", "require", "yes"):
                    if not has_sslmode:
                        filtered.append(("sslmode", "require"))
                        has_sslmode = True
                elif kl in _SUPPORTED_PG_QUERY_PARAMS:
                    filtered.append((kl, v))
            return urlunsplit(
                ("postgresql+psycopg", parts.netloc, parts.path, urlencode(filtered), parts.fragment)
            )
        return url
    if os.getenv("VERCEL"):
        with _WARN_LOCK:
            if not _WARNED_EPHEMERAL_DB:
                logger.warning(
                    "DATABASE_URL is unset on Vercel; falling back to ephemeral "
                    "/tmp/dellivery_ndr.db. Configure Neon Postgres for persistence."
                )
                _WARNED_EPHEMERAL_DB = True
        return "sqlite:////tmp/dellivery_ndr.db"
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    return f"sqlite:///{DATA_DIR / 'ndr.db'}"


def resolve_eval_key_secret(raw: str | None = None) -> str:
    """Return secret for encrypting eval TMS keys, warning once if using dev fallback."""
    global _WARNED_DEV_SECRET
    candidate = (raw if raw is not None else os.getenv("EVAL_KEY_SECRET", "")).strip()
    if candidate:
        return candidate
    with _WARN_LOCK:
        if not _WARNED_DEV_SECRET:
            logger.warning(
                "EVAL_KEY_SECRET is unset; using deterministic development fallback secret. "
                "Set EVAL_KEY_SECRET in production."
            )
            _WARNED_DEV_SECRET = True
    return _DEV_FALLBACK_EVAL_KEY_SECRET


@dataclass(frozen=True)
class Settings:
    enable_eval_hooks: bool
    database_url: str
    is_ephemeral_db: bool
    eval_key_secret: str
    tms_base_url: str
    tms_api_key: str
    tms_rate_limit_per_min: int
    tms_max_retries: int
    openai_api_key: str
    openai_primary_model: str
    openai_escalation_model: str
    openai_fast_model: str
    enable_astra_escalation: bool
    max_llm_spend_usd: float
    llm_max_calls_per_convo: int
    llm_max_astra_calls_per_convo: int
    llm_max_output_tokens: int
    usd_to_inr: float
    cron_secret: str
    webhook_base_url: str
    allowed_origins: tuple[str, ...]
    voice_provider: str
    twilio_account_sid: str
    twilio_auth_token: str
    twilio_from_number: str
    whatsapp_cost_per_msg_inr: float
    whatsapp_gst_rate: float
    voice_cost_per_min_inr: float
    max_sync_retry_budget_sec: float = 20.0
    max_turn_budget_sec: float = 25.0
    seed_demo_data: bool = True
    public_ip_rate_limit_per_min: int = 30
    twilio_test_to_number: str = ""

    @property
    def llm_budget_cap_usd(self) -> float:
        return self.max_llm_spend_usd

    @property
    def llm_enable_escalation(self) -> bool:
        return self.enable_astra_escalation

    @property
    def whatsapp_cost_per_msg_incl_gst_inr(self) -> float:
        return round(self.whatsapp_cost_per_msg_inr * (1.0 + self.whatsapp_gst_rate), 6)

    @property
    def whatsapp_cost_per_convo_inr(self) -> float:
        # Compatibility estimate assuming 1 outbound utility message per conversation template.
        return self.whatsapp_cost_per_msg_incl_gst_inr

    @property
    def voice_cost_per_call_inr(self) -> float:
        # Compatibility estimate for 1 billed minute on Exotel India rate card.
        return self.voice_cost_per_min_inr


def load_settings() -> Settings:
    raw_db = os.getenv("DATABASE_URL") or os.getenv("POSTGRES_URL") or ""
    db_url = normalize_database_url(raw_db)
    is_ephemeral = bool(os.getenv("VERCEL")) and db_url.startswith("sqlite:")

    raw_max_spend = os.getenv("MAX_LLM_SPEND_USD")
    if raw_max_spend is None or raw_max_spend.strip() == "":
        raw_max_spend = os.getenv("LLM_BUDGET_CAP_USD")

    raw_astra_flag = os.getenv("ENABLE_ASTRA_ESCALATION")
    if raw_astra_flag is None or raw_astra_flag.strip() == "":
        raw_astra_flag = os.getenv("LLM_ENABLE_ESCALATION")

    raw_origins = os.getenv(
        "ALLOWED_ORIGINS",
        "http://localhost:3000,http://127.0.0.1:3000",
    )
    origins = tuple(o.strip() for o in raw_origins.split(",") if o.strip())

    return Settings(
        enable_eval_hooks=_parse_bool(os.getenv("ENABLE_EVAL_HOOKS"), True),
        database_url=db_url,
        is_ephemeral_db=is_ephemeral,
        eval_key_secret=resolve_eval_key_secret(),
        tms_base_url=os.getenv(
            "TMS_BASE_URL", "https://d2fx6o52qv8n2b.cloudfront.net"
        ).rstrip("/"),
        tms_api_key=os.getenv("TMS_API_KEY", "").strip(),
        tms_rate_limit_per_min=max(1, min(24, _parse_int(os.getenv("TMS_RATE_LIMIT_PER_MIN"), 24))),
        tms_max_retries=max(1, _parse_int(os.getenv("TMS_MAX_RETRIES"), 5)),
        openai_api_key=os.getenv("OPENAI_API_KEY", "").strip(),
        openai_primary_model=os.getenv("OPENAI_PRIMARY_MODEL", "gpt-6.2-sol").strip(),
        openai_escalation_model=os.getenv("OPENAI_ESCALATION_MODEL", "gpt-6.3-astra").strip(),
        openai_fast_model=os.getenv("OPENAI_FAST_MODEL", "gpt-6-luna").strip(),
        enable_astra_escalation=_parse_bool(raw_astra_flag, False),
        max_llm_spend_usd=max(0.0, _parse_float(raw_max_spend, 5.00)),
        llm_max_calls_per_convo=max(0, _parse_int(os.getenv("LLM_MAX_CALLS_PER_CONVO"), 3)),
        llm_max_astra_calls_per_convo=max(
            0, _parse_int(os.getenv("LLM_MAX_ASTRA_CALLS_PER_CONVO"), 1)
        ),
        llm_max_output_tokens=max(64, _parse_int(os.getenv("LLM_MAX_OUTPUT_TOKENS"), 600)),
        usd_to_inr=_parse_float(os.getenv("USD_TO_INR"), 92.59),
        cron_secret=os.getenv("CRON_SECRET", "").strip(),
        webhook_base_url=os.getenv("WEBHOOK_BASE_URL", "").strip().rstrip("/"),
        allowed_origins=origins,
        voice_provider=os.getenv("VOICE_PROVIDER", "simulator").strip() or "simulator",
        twilio_account_sid=os.getenv("TWILIO_ACCOUNT_SID", "").strip(),
        twilio_auth_token=os.getenv("TWILIO_AUTH_TOKEN", "").strip(),
        twilio_from_number=os.getenv("TWILIO_FROM_NUMBER", "").strip(),
        twilio_test_to_number=os.getenv("TWILIO_TEST_TO_NUMBER", "").strip(),
        # External Dec 2026 India channel rate cards (separate from measured LLM cost)
        whatsapp_cost_per_msg_inr=_parse_float(os.getenv("WHATSAPP_COST_PER_MSG_INR"), 0.115),
        whatsapp_gst_rate=_parse_float(os.getenv("WHATSAPP_GST_RATE"), 0.18),
        voice_cost_per_min_inr=_parse_float(os.getenv("VOICE_COST_PER_MIN_INR"), 0.80),
        max_sync_retry_budget_sec=max(1.0, _parse_float(os.getenv("MAX_SYNC_RETRY_BUDGET_SEC"), 20.0)),
        max_turn_budget_sec=max(2.0, _parse_float(os.getenv("MAX_TURN_BUDGET_SEC"), 25.0)),
        seed_demo_data=_parse_bool(os.getenv("SEED_DEMO_DATA"), True),
        public_ip_rate_limit_per_min=max(1, _parse_int(os.getenv("PUBLIC_IP_RATE_LIMIT_PER_MIN"), 30)),
    )


def set_clock_override(dt: datetime | None) -> None:
    """Inject a fixed timestamp for deterministic IST date tests."""
    global _CLOCK_OVERRIDE_UTC
    with _CLOCK_LOCK:
        if dt is None:
            _CLOCK_OVERRIDE_UTC = None
        elif dt.tzinfo is None:
            _CLOCK_OVERRIDE_UTC = dt.replace(tzinfo=timezone.utc)
        else:
            _CLOCK_OVERRIDE_UTC = dt.astimezone(timezone.utc)


def reset_clock_override() -> None:
    set_clock_override(None)


@contextmanager
def freeze_clock(dt: datetime) -> Iterator[datetime]:
    """Context manager to temporarily freeze now_utc() and now_ist()."""
    with _CLOCK_LOCK:
        previous = _CLOCK_OVERRIDE_UTC
    set_clock_override(dt)
    try:
        yield now_ist()
    finally:
        set_clock_override(previous)


def now_utc() -> datetime:
    with _CLOCK_LOCK:
        override = _CLOCK_OVERRIDE_UTC
    if override is not None:
        return override
    return datetime.now(timezone.utc)


def now_ist() -> datetime:
    return now_utc().astimezone(IST)


def valid_reattempt_dates_ist(reference_utc: datetime | None = None) -> list[str]:
    """Return deliverable YYYY-MM-DD dates from today to +3 days in IST, excluding Sundays."""
    base_dt = reference_utc if reference_utc is not None else now_utc()
    if base_dt.tzinfo is None:
        base_dt = base_dt.replace(tzinfo=timezone.utc)
    base = base_dt.astimezone(IST).date()
    dates: list[str] = []
    for offset in range(0, 4):
        candidate = base + timedelta(days=offset)
        if candidate.weekday() != 6:  # Sunday == 6
            dates.append(candidate.isoformat())
    return dates


def resolve_day_offset_ist(
    day_offset: int, reference_utc: datetime | None = None
) -> tuple[str, bool]:
    """Resolve today+offset in IST. Returns (iso_date, was_shifted_from_sunday)."""
    base_dt = reference_utc if reference_utc is not None else now_utc()
    if base_dt.tzinfo is None:
        base_dt = base_dt.replace(tzinfo=timezone.utc)
    base = base_dt.astimezone(IST).date()
    clamped = max(0, min(3, day_offset))
    target = base + timedelta(days=clamped)
    if target.weekday() == 6:
        next_day = target + timedelta(days=1)
        if (next_day - base).days <= 3:
            return next_day.isoformat(), True
        prev_day = target - timedelta(days=1)
        return prev_day.isoformat(), True
    return target.isoformat(), False


# OpenAI API token rates (USD per 1M tokens)
MODEL_PRICING_USD_PER_1M: dict[str, dict[str, float]] = {
    "gpt-6.2-sol": {"input": 2.00, "cached_input": 0.10, "output": 10.00},
    "gpt-6.3-astra": {"input": 8.00, "cached_input": 0.40, "output": 40.00},
    "gpt-6-luna": {"input": 0.10, "cached_input": 0.01, "output": 0.50},
}


def compute_llm_cost_usd(
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
    cached_tokens: int = 0,
    reasoning_tokens: int = 0,
) -> float:
    """Compute exact USD cost for a model call.

    OpenAI usage.completion_tokens already includes reasoning_tokens, so
    reasoning_tokens is accepted solely as optional metadata and is not added
    a second time.
    """
    _ = reasoning_tokens
    rates = MODEL_PRICING_USD_PER_1M.get(model, MODEL_PRICING_USD_PER_1M["gpt-6.2-sol"])
    safe_prompt = max(0, int(prompt_tokens))
    safe_cached = max(0, min(safe_prompt, int(cached_tokens)))
    safe_completion = max(0, int(completion_tokens))
    billable_uncached = safe_prompt - safe_cached
    cost = (
        billable_uncached * rates["input"]
        + safe_cached * rates["cached_input"]
        + safe_completion * rates["output"]
    ) / 1_000_000.0
    return round(cost, 8)


def compute_llm_cost_inr(cost_usd: float, usd_to_inr: float | None = None) -> float:
    rate = usd_to_inr if usd_to_inr is not None else load_settings().usd_to_inr
    return round(float(cost_usd) * float(rate), 6)
