"""Resilient, rate-limited, idempotent Dellivery TMS API client with outbox reconciliation."""

from __future__ import annotations

import hashlib
import json
import logging
import random
import re
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any

import httpx
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from .config import load_settings, now_utc
from .db import (
    PincodeCache,
    TMSAction,
    TMSRateHit,
    _is_serverless_db_mode,
    get_session_factory,
    hash_api_key,
    json_dumps,
    json_loads,
)

logger = logging.getLogger(__name__)

PINCODE_RE = re.compile(r"^\d{6}$")
PINCODE_CACHE_TTL = timedelta(hours=24)
MAX_ALLOWED_RPM = 24
RECONCILE_CLOCK_SKEW_SEC = 5.0


class TMSError(Exception):
    """Base error raised by TMSClient."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        error_code: str | None = None,
        body: Any = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code
        self.body = body


class TMSNonRetryableError(TMSError):
    """Raised on non-429 4xx responses (400, 401, 403, 404, 422)."""


class TMSRetryExhaustedError(TMSError):
    """Raised when retries are exhausted and reconciliation did not confirm the write."""


class TMSReconciliationNeededError(TMSError):
    """Raised when write outcome is ambiguous or already in flight and requires reconciliation."""


def canonical_json(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def compute_idempotency_key(
    key_hash: str,
    awb: str,
    action_type: str,
    payload: dict[str, Any],
    *,
    conversation_id: str | None = None,
    action_seq: int | None = None,
) -> str:
    conv_part = str(conversation_id or "").strip()
    seq_part = int(action_seq or 0)
    raw = f"{key_hash}:{awb}:{conv_part}:{seq_part}:{action_type}:{canonical_json(payload)}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _parse_retry_after(header_value: str | None) -> float:
    if not header_value:
        return 1.0
    text = header_value.strip()
    try:
        return max(0.0, min(60.0, float(text)))
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        delta = (dt - now_utc()).total_seconds()
        return max(0.0, min(60.0, delta))
    except Exception:
        return 1.0


def _ensure_utc(dt: Any) -> Any:
    if dt is None:
        return None
    if getattr(dt, "tzinfo", None) is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _parse_timestamp_utc(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return _ensure_utc(value)
    text = str(value).strip()
    if not text:
        return None
    try:
        return _ensure_utc(datetime.fromisoformat(text.replace("Z", "+00:00")))
    except ValueError:
        return None


def _norm_text(value: Any) -> str:
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value).strip().lower())


def _extract_error_code(body: Any) -> str | None:
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict):
            return err.get("code") or err.get("type")
        if isinstance(err, str):
            return err
        return body.get("code")
    return None


class TokenBucket:
    """Thread-safe per-key token bucket enforcing <= 24 requests/minute."""

    def __init__(
        self,
        rate_per_minute: int = MAX_ALLOWED_RPM,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        safe_rpm = max(1, min(MAX_ALLOWED_RPM, int(rate_per_minute)))
        self.rate_per_minute = safe_rpm
        self.capacity = float(safe_rpm)
        self.refill_per_sec = safe_rpm / 60.0
        self._clock = clock
        self._sleep = sleep_fn
        self._tokens = float(safe_rpm)
        self._last = self._clock()
        self._lock = threading.Lock()

    def acquire(self, max_wait_sec: float | None = None) -> float:
        """Consume 1 token, sleeping only if depleted. Returns seconds waited."""
        waited = 0.0
        while True:
            with self._lock:
                now = self._clock()
                elapsed = max(0.0, now - self._last)
                self._tokens = min(self.capacity, self._tokens + elapsed * self.refill_per_sec)
                self._last = now
                if self._tokens >= 1.0:
                    self._tokens -= 1.0
                    return waited
                deficit = 1.0 - self._tokens
                wait_for = deficit / self.refill_per_sec
            if max_wait_sec is not None and waited + wait_for > max_wait_sec:
                raise TMSRetryExhaustedError(
                    "Rate limiter wait exceeded synchronous retry budget",
                    status_code=429,
                    error_code="RETRY_BUDGET_EXCEEDED",
                )
            self._sleep(wait_for)
            waited += wait_for


class DBSlidingWindowRateLimiter:
    """DB-backed sliding-window rate limiter shared across serverless/multi-worker instances."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        key_hash: str,
        rate_per_minute: int = MAX_ALLOWED_RPM,
        *,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self._session_factory = session_factory
        self.key_hash = key_hash
        self.rate_per_minute = max(1, min(MAX_ALLOWED_RPM, int(rate_per_minute)))
        self._sleep = sleep_fn

    def _pg_lock_id(self) -> int:
        import hashlib

        digest = hashlib.sha256(f"tms_rate:{self.key_hash}".encode("utf-8")).digest()
        return int.from_bytes(digest[:8], "big", signed=True)

    def acquire(self, max_wait_sec: float | None = None, *, priority: str = "live") -> float:
        from sqlalchemy import text as sa_text

        waited = 0.0
        pg_lock_id = self._pg_lock_id()
        # Reserve at least 8 RPM out of 24 RPM for live/eval traffic by capping background callers at 16 RPM.
        lane_limit = (
            min(self.rate_per_minute, 16)
            if str(priority or "live").strip().lower() == "background"
            else self.rate_per_minute
        )
        while True:
            now = now_utc()
            cutoff = now - timedelta(seconds=60)
            wait_for = 0.0
            with self._session_factory() as session:
                bind = session.get_bind()
                if bind is not None and bind.dialect.name == "postgresql":
                    session.execute(
                        sa_text("SELECT pg_advisory_xact_lock(:lid)"),
                        {"lid": pg_lock_id},
                    )
                session.execute(
                    delete(TMSRateHit).where(
                        TMSRateHit.key_hash == self.key_hash,
                        TMSRateHit.hit_at < cutoff,
                    )
                )
                count = int(
                    session.execute(
                        select(func.count(TMSRateHit.id)).where(
                            TMSRateHit.key_hash == self.key_hash,
                            TMSRateHit.hit_at >= cutoff,
                        )
                    ).scalar()
                    or 0
                )
                if count < lane_limit:
                    session.add(TMSRateHit(key_hash=self.key_hash, hit_at=now))
                    session.commit()
                    return waited
                oldest = session.execute(
                    select(func.min(TMSRateHit.hit_at)).where(
                        TMSRateHit.key_hash == self.key_hash,
                        TMSRateHit.hit_at >= cutoff,
                    )
                ).scalar()
                session.commit()
                if oldest is not None:
                    oldest_utc = _ensure_utc(oldest)
                    wait_for = max(0.05, 60.0 - (now - oldest_utc).total_seconds())
                else:
                    wait_for = 0.25
            if max_wait_sec is not None and waited + wait_for > max_wait_sec:
                raise TMSRetryExhaustedError(
                    "DB rate limiter wait exceeded synchronous retry budget",
                    status_code=429,
                    error_code="RETRY_BUDGET_EXCEEDED",
                )
            self._sleep(wait_for)
            waited += wait_for


class KeyedRateLimiterRegistry:
    """Global registry mapping sha256(api_key) -> isolated TokenBucket."""

    def __init__(self) -> None:
        self._buckets: dict[str, TokenBucket] = {}
        self._lock = threading.Lock()

    def get_bucket(
        self,
        key_hash: str,
        rate_per_minute: int = MAX_ALLOWED_RPM,
    ) -> TokenBucket:
        safe_rpm = max(1, min(MAX_ALLOWED_RPM, int(rate_per_minute)))
        with self._lock:
            existing = self._buckets.get(key_hash)
            if existing is None or existing.rate_per_minute != safe_rpm:
                existing = TokenBucket(rate_per_minute=safe_rpm)
                self._buckets[key_hash] = existing
            return existing

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()


RATE_LIMITER_REGISTRY = KeyedRateLimiterRegistry()


def _entry_timestamp_is_fresh(entry: dict[str, Any], action_created_at: datetime | None) -> bool | None:
    """Return True if fresh, False if strictly older than action_created_at, None if no timestamp."""
    if action_created_at is None:
        return True
    raw_ts = entry.get("at") or entry.get("timestamp") or entry.get("occurred_at") or entry.get("created_at")
    parsed = _parse_timestamp_utc(raw_ts)
    if parsed is None:
        return None
    threshold = _ensure_utc(action_created_at) - timedelta(seconds=RECONCILE_CLOCK_SKEW_SEC)
    return parsed >= threshold


def _reconcile_shipment(
    action_type: str,
    payload: dict[str, Any],
    shipment: dict[str, Any],
    *,
    action_created_at: datetime | None = None,
) -> dict[str, Any] | None:
    """Check GET /v1/shipments/{awb} to confirm whether a lost write landed.

    When action_created_at is provided and timeline entries carry timestamps,
    entries strictly older than action_created_at (minus skew tolerance) are
    treated as stale prior state. Ambiguous matches return None so callers mark
    NEEDS_RECONCILIATION instead of falsely confirming success.
    """
    if not isinstance(shipment, dict):
        return None
    timeline = shipment.get("timeline") or []
    if not isinstance(timeline, list):
        timeline = []

    if action_type == "reattempt":
        want_date = str(payload.get("date", "")).strip()
        want_slot = str(payload.get("slot", "")).strip().lower()
        matching_entries: list[dict[str, Any]] = []
        for entry in timeline:
            if not isinstance(entry, dict):
                continue
            ev = str(entry.get("event", "")).upper()
            detail = str(entry.get("detail", "")).lower()
            if "REATTEMPT" in ev and want_date and want_date in detail:
                if not want_slot or want_slot in detail:
                    matching_entries.append(entry)
        if matching_entries:
            fresh_hits = [e for e in matching_entries if _entry_timestamp_is_fresh(e, action_created_at) is True]
            if fresh_hits:
                return _recovered_response(shipment, action_type)
            # Only stale prior entries match this date/slot
            if action_created_at is not None and all(
                _entry_timestamp_is_fresh(e, action_created_at) is False for e in matching_entries
            ):
                return {"__ambiguous__": True, "reason": "STALE_TIMELINE_MATCH"}
        next_attempt = shipment.get("next_attempt")
        if isinstance(next_attempt, dict):
            got_date = str(next_attempt.get("date", "")).strip()
            got_slot = str(next_attempt.get("slot", "")).strip().lower()
            if want_date and got_date == want_date and (not want_slot or not got_slot or got_slot == want_slot):
                return _recovered_response(shipment, action_type)
        elif isinstance(next_attempt, str) and want_date and want_date in next_attempt:
            return _recovered_response(shipment, action_type)
        return None

    if action_type == "address":
        addr = shipment.get("address") or {}
        if not isinstance(addr, dict):
            return None
        want_pin = str(payload.get("pincode", "")).strip()
        got_pin = str(addr.get("pincode", "")).strip()
        if not want_pin or got_pin != want_pin:
            return None
        want_line1 = _norm_text(payload.get("line1"))
        got_line1 = _norm_text(addr.get("line1"))
        want_landmark = _norm_text(payload.get("landmark"))
        got_landmark = _norm_text(addr.get("landmark"))
        if not want_line1 or want_line1 != got_line1:
            return None
        if want_landmark and want_landmark != got_landmark:
            return None
        addr_entries = [
            e for e in timeline if isinstance(e, dict) and "ADDRESS" in str(e.get("event", "")).upper()
        ]
        if action_created_at is not None and addr_entries:
            fresh_addr = [e for e in addr_entries if _entry_timestamp_is_fresh(e, action_created_at) is True]
            if not fresh_addr and all(_entry_timestamp_is_fresh(e, action_created_at) is False for e in addr_entries):
                return {"__ambiguous__": True, "reason": "STALE_ADDRESS_TIMELINE"}
        return _recovered_response(shipment, action_type)

    if action_type == "payment_mode":
        if str(shipment.get("payment_mode", "")).upper() == "PREPAID_PENDING":
            payment_link = shipment.get("payment_link")
            pay_entries = [
                e for e in timeline if isinstance(e, dict) and "PAYMENT_LINK" in str(e.get("event", "")).upper()
            ]
            if action_created_at is not None and pay_entries:
                fresh_pay = [e for e in pay_entries if _entry_timestamp_is_fresh(e, action_created_at) is True]
                if not fresh_pay and all(_entry_timestamp_is_fresh(e, action_created_at) is False for e in pay_entries):
                    return {"__ambiguous__": True, "reason": "STALE_PAYMENT_TIMELINE"}
            if not payment_link:
                for entry in reversed(pay_entries):
                    if _entry_timestamp_is_fresh(entry, action_created_at) is not False:
                        detail = entry.get("detail")
                        if detail:
                            payment_link = detail
                            break
            if not payment_link:
                # Never fabricate a missing payment link
                return {"__ambiguous__": True, "reason": "MISSING_PAYMENT_LINK"}
            recovered = _recovered_response(shipment, action_type)
            recovered["payment_link"] = payment_link
            return recovered
        return None

    if action_type == "rto":
        if str(shipment.get("status", "")).upper() == "RTO_CONFIRMED":
            rto_entries = [
                e for e in timeline if isinstance(e, dict) and "RTO" in str(e.get("event", "")).upper()
            ]
            if action_created_at is not None and rto_entries:
                fresh_rto = [e for e in rto_entries if _entry_timestamp_is_fresh(e, action_created_at) is True]
                if not fresh_rto and all(_entry_timestamp_is_fresh(e, action_created_at) is False for e in rto_entries):
                    return {"__ambiguous__": True, "reason": "STALE_RTO_TIMELINE"}
            return _recovered_response(shipment, action_type)
        return None

    if action_type == "opt_out":
        if shipment.get("opted_out") is True:
            opt_entries = [
                e for e in timeline if isinstance(e, dict) and "OPT" in str(e.get("event", "")).upper()
            ]
            if action_created_at is not None and opt_entries:
                fresh_opt = [e for e in opt_entries if _entry_timestamp_is_fresh(e, action_created_at) is True]
                if not fresh_opt and all(_entry_timestamp_is_fresh(e, action_created_at) is False for e in opt_entries):
                    return {"__ambiguous__": True, "reason": "STALE_OPT_OUT_TIMELINE"}
            return _recovered_response(shipment, action_type)
        return None

    return None


def _recovered_response(shipment: dict[str, Any], action_type: str) -> dict[str, Any]:
    out = dict(shipment)
    out.pop("timeline", None)
    out["reconciled"] = True
    out["reconciled_action"] = action_type
    return out


class TMSClient:
    """Scoped Dellivery TMS API client bound to a single tenant API key."""

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str | None = None,
        session_factory: sessionmaker[Session] | None = None,
        rate_limit_per_min: int | None = None,
        max_retries: int | None = None,
        max_retry_budget_sec: float | None = None,
        timeout: float = 15.0,
        backoff_base: float = 0.25,
        backoff_max: float = 4.0,
        sleep_fn: Callable[[float], None] = time.sleep,
        rng: random.Random | None = None,
        transport: httpx.BaseTransport | None = None,
        token_bucket: TokenBucket | DBSlidingWindowRateLimiter | None = None,
        http_client: httpx.Client | None = None,
    ) -> None:
        settings = load_settings()
        self.api_key = (api_key or "").strip()
        if not self.api_key:
            raise ValueError("TMSClient requires a non-empty api_key")
        self.key_hash = hash_api_key(self.api_key)
        self.base_url = (base_url or settings.tms_base_url).rstrip("/")
        self._session_factory = session_factory
        self.rate_limit_per_min = max(
            1, min(MAX_ALLOWED_RPM, int(rate_limit_per_min or settings.tms_rate_limit_per_min))
        )
        self.max_retries = max(1, int(max_retries or settings.tms_max_retries))
        self.max_retry_budget_sec = (
            float(max_retry_budget_sec)
            if max_retry_budget_sec is not None
            else float(settings.max_sync_retry_budget_sec)
        )
        self.backoff_base = backoff_base
        self.backoff_max = backoff_max
        self._sleep = sleep_fn
        self._rng = rng or random.Random()

        use_db_limiter = False
        if token_bucket is None and self._session_factory is not None:
            bind = getattr(self._session_factory, "kw", {}).get("bind")
            dialect = bind.dialect.name if bind is not None else ""
            if _is_serverless_db_mode() or dialect == "postgresql":
                use_db_limiter = True

        if token_bucket is not None:
            self._bucket: TokenBucket | DBSlidingWindowRateLimiter = token_bucket
        elif use_db_limiter and self._session_factory is not None:
            self._bucket = DBSlidingWindowRateLimiter(
                self._session_factory,
                self.key_hash,
                rate_per_minute=self.rate_limit_per_min,
                sleep_fn=self._sleep,
            )
        else:
            self._bucket = RATE_LIMITER_REGISTRY.get_bucket(
                self.key_hash, self.rate_limit_per_min
            )
        self._owns_client = http_client is None
        self._client = http_client or httpx.Client(
            base_url=self.base_url,
            timeout=timeout,
            transport=transport,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Accept": "application/json",
            },
        )

    def _sessions(self) -> sessionmaker[Session]:
        return self._session_factory or get_session_factory()

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> TMSClient:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def _headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Accept": "application/json",
        }
        if extra:
            headers.update(extra)
        return headers

    def _safe_json(self, response: httpx.Response) -> Any:
        text = response.text
        if not text:
            return {}
        return response.json()

    def _sleep_within_budget(self, delay: float, deadline: float | None, method: str, path: str) -> None:
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0.0 or delay > remaining:
                raise TMSRetryExhaustedError(
                    f"TMS request {method} {path} exceeded retry budget ({self.max_retry_budget_sec:.1f}s)",
                    error_code="RETRY_BUDGET_EXCEEDED",
                )
        self._sleep(delay)

    def _request_with_retry(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        on_attempt: Callable[[int], None] | None = None,
        budget_sec: float | None = None,
    ) -> tuple[int, Any]:
        last_error: Exception | None = None
        last_status: int | None = None
        req_headers = self._headers(headers)
        effective_budget = self.max_retry_budget_sec if budget_sec is None else budget_sec
        deadline = (time.monotonic() + effective_budget) if effective_budget and effective_budget > 0 else None

        for attempt in range(1, self.max_retries + 1):
            if on_attempt is not None:
                on_attempt(attempt)
            remaining = (deadline - time.monotonic()) if deadline is not None else None
            if remaining is not None and remaining <= 0.0:
                raise TMSRetryExhaustedError(
                    f"TMS request {method} {path} exceeded retry budget ({effective_budget:.1f}s)",
                    status_code=last_status,
                    error_code="RETRY_BUDGET_EXCEEDED",
                )
            self._bucket.acquire(max_wait_sec=remaining)
            try:
                response = self._client.request(
                    method,
                    path,
                    params=params,
                    json=json_body,
                    headers=req_headers,
                )
            except (
                httpx.TimeoutException,
                httpx.ConnectError,
                httpx.ReadError,
                httpx.WriteError,
                httpx.RemoteProtocolError,
                httpx.NetworkError,
            ) as exc:
                last_error = exc
                if attempt < self.max_retries:
                    delay = min(self.backoff_max, self.backoff_base * (2 ** (attempt - 1)))
                    jitter = self._rng.uniform(0.0, 0.25 * delay)
                    self._sleep_within_budget(delay + jitter, deadline, method, path)
                    continue
                raise TMSRetryExhaustedError(
                    f"TMS request {method} {path} failed after {attempt} attempts: {exc}"
                ) from exc

            status = response.status_code
            last_status = status

            if status == 429:
                retry_after = _parse_retry_after(response.headers.get("Retry-After"))
                last_error = TMSError(
                    f"Rate limited (429) on {method} {path}",
                    status_code=429,
                    error_code="RATE_LIMITED",
                )
                if attempt < self.max_retries:
                    self._sleep_within_budget(retry_after, deadline, method, path)
                    continue
                raise TMSRetryExhaustedError(
                    f"TMS rate limit persisted after {attempt} attempts on {method} {path}",
                    status_code=429,
                    error_code="RATE_LIMITED",
                )

            if 500 <= status <= 599:
                try:
                    err_body = self._safe_json(response)
                except Exception:
                    err_body = {"raw": response.text[:300]}
                last_error = TMSError(
                    f"TMS server error ({status}) on {method} {path}",
                    status_code=status,
                    error_code=_extract_error_code(err_body),
                    body=err_body,
                )
                if attempt < self.max_retries:
                    delay = min(self.backoff_max, self.backoff_base * (2 ** (attempt - 1)))
                    jitter = self._rng.uniform(0.0, 0.25 * delay)
                    self._sleep_within_budget(delay + jitter, deadline, method, path)
                    continue
                raise TMSRetryExhaustedError(
                    f"TMS server error ({status}) persisted after {attempt} attempts on {method} {path}",
                    status_code=status,
                    error_code=_extract_error_code(err_body),
                    body=err_body,
                )

            if 400 <= status <= 499:
                try:
                    err_body = self._safe_json(response)
                except Exception:
                    err_body = {"raw": response.text[:300]}
                raise TMSNonRetryableError(
                    f"TMS client error ({status}) on {method} {path}",
                    status_code=status,
                    error_code=_extract_error_code(err_body),
                    body=err_body,
                )

            try:
                parsed = self._safe_json(response)
            except Exception as exc:
                last_error = exc
                if attempt < self.max_retries:
                    delay = min(self.backoff_max, self.backoff_base * (2 ** (attempt - 1)))
                    self._sleep_within_budget(delay, deadline, method, path)
                    continue
                raise TMSRetryExhaustedError(
                    f"TMS response body unreadable on {method} {path}: {exc}",
                    status_code=status,
                ) from exc

            return status, parsed

        raise TMSRetryExhaustedError(
            f"TMS request {method} {path} exhausted retries: {last_error}",
            status_code=last_status,
        )

    def _extract_ndr_items(self, data: Any) -> list[dict[str, Any]]:
        if isinstance(data, list):
            return [row for row in data if isinstance(row, dict)]
        if isinstance(data, dict):
            for key in ("items", "ndrs", "events", "data", "results"):
                val = data.get(key)
                if isinstance(val, list):
                    return [row for row in val if isinstance(row, dict)]
        return []

    def list_ndrs(
        self,
        status: str = "open",
        *,
        per_page: int = 50,
        max_pages: int = 100,
        awb: str | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch all NDR pages following next_page until null."""
        results: list[dict[str, Any]] = []
        page: int | None = 1
        visited: set[int] = set()

        while page is not None and len(visited) < max_pages:
            if page in visited:
                break
            visited.add(page)
            params: dict[str, Any] = {"page": page, "per_page": per_page}
            if awb:
                params["awb"] = awb
            elif status:
                params["status"] = status
            _status_code, data = self._request_with_retry("GET", "/v1/ndr", params=params)
            batch = self._extract_ndr_items(data)
            results.extend(batch)
            if awb:
                break
            if isinstance(data, dict):
                next_page = data.get("next_page")
                if next_page is None:
                    break
                try:
                    page = int(next_page)
                except (TypeError, ValueError):
                    break
            else:
                break

        return results

    def get_ndr_by_awb(self, awb: str) -> dict[str, Any] | None:
        items = self.list_ndrs(status="", per_page=50, max_pages=1, awb=awb)
        for item in items:
            if str(item.get("awb", "")).strip() == awb.strip():
                return item
        return items[0] if items else None

    def get_shipment(self, awb: str) -> dict[str, Any]:
        _status, data = self._request_with_retry("GET", f"/v1/shipments/{awb}")
        if not isinstance(data, dict):
            return {}
        return data

    def check_pincode(self, pincode: str) -> dict[str, Any]:
        """Validate pincode format locally, check 24h DB cache, then query TMS.

        Never caches 5xx or transient network failures.
        """
        cleaned = str(pincode or "").strip()
        if not PINCODE_RE.match(cleaned):
            return {
                "pincode": cleaned,
                "valid_format": False,
                "serviceable": False,
                "lookup_failed": False,
                "error_code": "INVALID_PINCODE_FORMAT",
                "city": None,
                "state": None,
                "cached": False,
                "raw": {},
            }

        now = now_utc()
        factory = self._sessions()
        with factory() as session:
            cached = session.get(PincodeCache, cleaned)
            if cached is not None:
                expires = _ensure_utc(cached.expires_at)
                if expires is not None and expires > now:
                    return {
                        "pincode": cleaned,
                        "valid_format": True,
                        "serviceable": bool(cached.serviceable),
                        "lookup_failed": False,
                        "error_code": None if cached.serviceable else "NOT_SERVICEABLE",
                        "city": cached.city,
                        "state": cached.state,
                        "cached": True,
                        "raw": json_loads(cached.raw_json, {}),
                    }

        try:
            _status, data = self._request_with_retry("GET", f"/v1/pincodes/{cleaned}")
        except TMSNonRetryableError as exc:
            if exc.status_code in (404, 422):
                self._store_pincode_cache(
                    cleaned,
                    serviceable=False,
                    city=None,
                    state=None,
                    raw=exc.body if isinstance(exc.body, dict) else {},
                )
                return {
                    "pincode": cleaned,
                    "valid_format": True,
                    "serviceable": False,
                    "lookup_failed": False,
                    "error_code": exc.error_code or "NOT_SERVICEABLE",
                    "city": None,
                    "state": None,
                    "cached": False,
                    "raw": exc.body if isinstance(exc.body, dict) else {},
                }
            raise

        payload = data if isinstance(data, dict) else {}
        serviceable = bool(payload.get("serviceable", False))
        city = payload.get("city")
        state = payload.get("state")
        self._store_pincode_cache(
            cleaned,
            serviceable=serviceable,
            city=city,
            state=state,
            raw=payload,
        )
        return {
            "pincode": cleaned,
            "valid_format": True,
            "serviceable": serviceable,
            "lookup_failed": False,
            "error_code": None if serviceable else "NOT_SERVICEABLE",
            "city": city,
            "state": state,
            "cached": False,
            "raw": payload,
        }

    def _store_pincode_cache(
        self,
        pincode: str,
        *,
        serviceable: bool,
        city: str | None,
        state: str | None,
        raw: dict[str, Any],
    ) -> None:
        checked_at = now_utc()
        expires_at = checked_at + PINCODE_CACHE_TTL
        factory = self._sessions()
        with factory() as session:
            existing = session.get(PincodeCache, pincode)
            if existing is None:
                session.add(
                    PincodeCache(
                        pincode=pincode,
                        serviceable=serviceable,
                        city=city,
                        state=state,
                        raw_json=json_dumps(raw),
                        checked_at=checked_at,
                        expires_at=expires_at,
                    )
                )
            else:
                existing.serviceable = serviceable
                existing.city = city
                existing.state = state
                existing.raw_json = json_dumps(raw)
                existing.checked_at = checked_at
                existing.expires_at = expires_at
            session.commit()

    def _execute_idempotent_write(
        self,
        awb: str,
        action_type: str,
        path: str,
        payload: dict[str, Any],
        *,
        conversation_id: str | None = None,
        action_seq: int | None = None,
        idempotency_key: str | None = None,
        claimed_action_id: int | None = None,
    ) -> dict[str, Any]:
        idem_key = idempotency_key or compute_idempotency_key(
            self.key_hash,
            awb,
            action_type,
            payload,
            conversation_id=conversation_id,
            action_seq=action_seq,
        )
        canonical = canonical_json(payload)
        factory = self._sessions()
        action_created_at: datetime | None = None

        # Step 1: persist or reuse claimed outbox record marked IN_FLIGHT before HTTP POST.
        with factory() as session:
            if claimed_action_id is not None:
                row = session.get(TMSAction, claimed_action_id)
                if row is not None:
                    action_id = row.id
                    action_created_at = _ensure_utc(row.created_at) or now_utc()
                    if row.status in ("CONFIRMED", "RECONCILED") and row.response_json:
                        cached = json_loads(row.response_json, {})
                        if isinstance(cached, dict):
                            return cached
                    row.status = "IN_FLIGHT"
                    row.error_message = None
                    row.updated_at = now_utc()
                    session.commit()
                else:
                    claimed_action_id = None

            if claimed_action_id is None:
                existing = (
                    session.query(TMSAction)
                    .filter(TMSAction.idempotency_key == idem_key)
                    .one_or_none()
                )
                if existing is not None:
                    if existing.status in ("CONFIRMED", "RECONCILED") and existing.response_json:
                        cached = json_loads(existing.response_json, {})
                        if isinstance(cached, dict):
                            return cached
                    action_id = existing.id
                    action_created_at = _ensure_utc(existing.created_at) or now_utc()
                    existing.status = "IN_FLIGHT"
                    existing.error_message = None
                    existing.updated_at = now_utc()
                    session.commit()
                else:
                    created = now_utc()
                    row = TMSAction(
                        conversation_id=conversation_id,
                        awb=awb,
                        action_type=action_type,
                        action_seq=int(action_seq or 0),
                        idempotency_key=idem_key,
                        status="IN_FLIGHT",
                        request_json=canonical,
                        response_json=None,
                        attempts=0,
                        reconciled=False,
                        tenant_key_hash=self.key_hash,
                        created_at=created,
                        updated_at=created,
                    )
                    session.add(row)
                    try:
                        session.commit()
                        action_id = row.id
                        action_created_at = created
                    except IntegrityError:
                        session.rollback()
                        raced = (
                            session.query(TMSAction)
                            .filter(TMSAction.idempotency_key == idem_key)
                            .one_or_none()
                        )
                        if raced is None:
                            raise
                        if raced.status in ("CONFIRMED", "RECONCILED") and raced.response_json:
                            cached = json_loads(raced.response_json, {})
                            if isinstance(cached, dict):
                                return cached
                        action_id = raced.id
                        action_created_at = _ensure_utc(raced.created_at) or now_utc()
                        raced.status = "IN_FLIGHT"
                        raced.error_message = None
                        raced.updated_at = now_utc()
                        session.commit()

        attempt_counter = {"count": 0}

        def _record_attempt(attempt: int) -> None:
            attempt_counter["count"] = attempt

        # Step 2: execute POST reusing the exact Idempotency-Key across retries.
        try:
            status_code, data = self._request_with_retry(
                "POST",
                path,
                json_body=payload,
                headers={"Idempotency-Key": idem_key},
                on_attempt=_record_attempt,
            )
            resp_dict = data if isinstance(data, dict) else {"data": data}
            with factory() as session:
                row = session.get(TMSAction, action_id)
                if row is not None:
                    row.status = "CONFIRMED"
                    row.http_status = status_code
                    row.attempts = attempt_counter["count"]
                    row.response_json = json_dumps(resp_dict)
                    row.reconciled = False
                    row.error_message = None
                    row.updated_at = now_utc()
                    session.commit()
            return resp_dict

        except TMSNonRetryableError as exc:
            with factory() as session:
                row = session.get(TMSAction, action_id)
                if row is not None:
                    row.status = "FAILED"
                    row.http_status = exc.status_code
                    row.attempts = attempt_counter["count"]
                    row.error_message = str(exc)
                    row.response_json = json_dumps(
                        exc.body if isinstance(exc.body, (dict, list)) else {"error": str(exc)}
                    )
                    row.updated_at = now_utc()
                    session.commit()
            raise

        except (TMSRetryExhaustedError, TMSError) as exc:
            # Step 3: lost response or exhausted retries -> timestamp-aware reconcile via GET /v1/shipments/{awb}.
            reconciled_resp: dict[str, Any] | None = None
            ambiguous_reason: str | None = None
            try:
                shipment = self.get_shipment(awb)
                candidate = _reconcile_shipment(
                    action_type,
                    payload,
                    shipment,
                    action_created_at=action_created_at,
                )
                if isinstance(candidate, dict) and candidate.get("__ambiguous__"):
                    ambiguous_reason = str(candidate.get("reason") or "AMBIGUOUS_STATE")
                    reconciled_resp = None
                else:
                    reconciled_resp = candidate
            except Exception as rec_exc:
                ambiguous_reason = f"RECONCILE_LOOKUP_FAILED:{type(rec_exc).__name__}"
                logger.warning(
                    "TMS reconciliation lookup failed for awb=%s action=%s: %s",
                    awb,
                    action_type,
                    rec_exc,
                )

            with factory() as session:
                row = session.get(TMSAction, action_id)
                if row is not None:
                    row.attempts = attempt_counter["count"]
                    row.http_status = exc.status_code
                    row.updated_at = now_utc()
                    if reconciled_resp is not None:
                        row.status = "RECONCILED"
                        row.reconciled = True
                        row.response_json = json_dumps(reconciled_resp)
                        row.error_message = None
                    elif ambiguous_reason is not None:
                        row.status = "NEEDS_RECONCILIATION"
                        row.reconciled = False
                        row.error_message = f"{ambiguous_reason}: {exc}"
                    else:
                        row.status = "FAILED"
                        row.error_message = str(exc)
                    session.commit()

            if reconciled_resp is not None:
                return reconciled_resp
            if ambiguous_reason is not None:
                raise TMSReconciliationNeededError(
                    f"TMS write outcome ambiguous for {action_type} on {awb}: {ambiguous_reason}",
                    status_code=exc.status_code,
                    error_code=ambiguous_reason,
                ) from exc
            raise

    def schedule_reattempt(
        self,
        awb: str,
        date: str,
        slot: str,
        note: str = "",
        *,
        conversation_id: str | None = None,
        action_seq: int | None = None,
        idempotency_key: str | None = None,
        claimed_action_id: int | None = None,
    ) -> dict[str, Any]:
        payload = {"date": date, "slot": slot, "note": note}
        return self._execute_idempotent_write(
            awb,
            "reattempt",
            f"/v1/shipments/{awb}/reattempt",
            payload,
            conversation_id=conversation_id,
            action_seq=action_seq,
            idempotency_key=idempotency_key,
            claimed_action_id=claimed_action_id,
        )

    def update_address(
        self,
        awb: str,
        line1: str,
        landmark: str,
        city: str,
        pincode: str,
        *,
        conversation_id: str | None = None,
        action_seq: int | None = None,
        idempotency_key: str | None = None,
        claimed_action_id: int | None = None,
    ) -> dict[str, Any]:
        payload = {
            "line1": line1,
            "landmark": landmark,
            "city": city,
            "pincode": str(pincode).strip(),
        }
        return self._execute_idempotent_write(
            awb,
            "address",
            f"/v1/shipments/{awb}/address",
            payload,
            conversation_id=conversation_id,
            action_seq=action_seq,
            idempotency_key=idempotency_key,
            claimed_action_id=claimed_action_id,
        )

    def switch_to_prepaid(
        self,
        awb: str,
        *,
        conversation_id: str | None = None,
        action_seq: int | None = None,
        idempotency_key: str | None = None,
        claimed_action_id: int | None = None,
    ) -> dict[str, Any]:
        payload = {"mode": "prepaid"}
        return self._execute_idempotent_write(
            awb,
            "payment_mode",
            f"/v1/shipments/{awb}/payment-mode",
            payload,
            conversation_id=conversation_id,
            action_seq=action_seq,
            idempotency_key=idempotency_key,
            claimed_action_id=claimed_action_id,
        )

    def confirm_rto(
        self,
        awb: str,
        reason: str,
        *,
        conversation_id: str | None = None,
        action_seq: int | None = None,
        idempotency_key: str | None = None,
        claimed_action_id: int | None = None,
    ) -> dict[str, Any]:
        payload = {"reason": reason}
        return self._execute_idempotent_write(
            awb,
            "rto",
            f"/v1/shipments/{awb}/rto",
            payload,
            conversation_id=conversation_id,
            action_seq=action_seq,
            idempotency_key=idempotency_key,
            claimed_action_id=claimed_action_id,
        )

    def opt_out(
        self,
        awb: str,
        *,
        conversation_id: str | None = None,
        action_seq: int | None = None,
        idempotency_key: str | None = None,
        claimed_action_id: int | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        return self._execute_idempotent_write(
            awb,
            "opt_out",
            f"/v1/shipments/{awb}/opt-out",
            payload,
            conversation_id=conversation_id,
            action_seq=action_seq,
            idempotency_key=idempotency_key,
            claimed_action_id=claimed_action_id,
        )

    def register_webhook(self, url: str) -> dict[str, Any]:
        _status, data = self._request_with_retry("POST", "/v1/webhooks", json_body={"url": url})
        return data if isinstance(data, dict) else {"data": data}

    def create_sandbox_ndr(
        self,
        reason_code: str,
        language: str | None = None,
        customer_name: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"reason_code": reason_code}
        if language is not None:
            body["language"] = language
        if customer_name is not None:
            body["customer_name"] = customer_name
        _status, data = self._request_with_retry("POST", "/v1/sandbox/ndr", json_body=body)
        return data if isinstance(data, dict) else {"data": data}


__all__ = [
    "DBSlidingWindowRateLimiter",
    "KeyedRateLimiterRegistry",
    "MAX_ALLOWED_RPM",
    "PINCODE_CACHE_TTL",
    "PINCODE_RE",
    "RATE_LIMITER_REGISTRY",
    "TMSClient",
    "TMSError",
    "TMSNonRetryableError",
    "TMSReconciliationNeededError",
    "TMSRetryExhaustedError",
    "TokenBucket",
    "canonical_json",
    "compute_idempotency_key",
]
