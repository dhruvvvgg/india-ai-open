"""Tests for TMSClient rate limiting, retries, pagination, pincode cache, and outbox reconciliation."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest

from app.db import (
    PincodeCache,
    TMSAction,
    configure_database,
    get_session_factory,
    hash_api_key,
)
from app.tms_client import (
    RATE_LIMITER_REGISTRY,
    TMSClient,
    TMSNonRetryableError,
    TMSRetryExhaustedError,
    TokenBucket,
    compute_idempotency_key,
)


@pytest.fixture()
def db_factory(tmp_path: Path):
    db_path = tmp_path / "tms_test.db"
    configure_database(f"sqlite:///{db_path}")
    RATE_LIMITER_REGISTRY.reset()
    yield get_session_factory()


def _make_client(
    db_factory: Any,
    handler: Any,
    *,
    api_key: str = "tms_key_alpha",
    sleeps: list[float] | None = None,
    max_retries: int = 5,
    token_bucket: TokenBucket | None = None,
) -> TMSClient:
    transport = httpx.MockTransport(handler)
    sleep_fn = (sleeps.append if sleeps is not None else (lambda _s: None))
    return TMSClient(
        api_key,
        base_url="https://tms.test",
        session_factory=db_factory,
        max_retries=max_retries,
        backoff_base=0.1,
        backoff_max=1.0,
        sleep_fn=sleep_fn,
        transport=transport,
        token_bucket=token_bucket,
    )


def test_429_honors_retry_after(db_factory: Any) -> None:
    calls = 0
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(429, headers={"Retry-After": "3"}, json={"error": "rate"})
        return httpx.Response(200, json={"awb": "DLV1", "status": "NDR"})

    with _make_client(db_factory, handler, sleeps=sleeps) as client:
        data = client.get_shipment("DLV1")

    assert data["awb"] == "DLV1"
    assert calls == 2
    assert sleeps == [3.0]


def test_500_exponential_backoff_recovers(db_factory: Any) -> None:
    calls = 0
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls < 3:
            return httpx.Response(503, json={"error": {"code": "TEMP_FAIL"}})
        return httpx.Response(200, json={"awb": "DLV2", "status": "NDR"})

    with _make_client(db_factory, handler, sleeps=sleeps) as client:
        data = client.get_shipment("DLV2")

    assert data["awb"] == "DLV2"
    assert calls == 3
    assert len(sleeps) == 2
    assert sleeps[1] > sleeps[0] > 0


@pytest.mark.parametrize(
    ("status_code", "code"),
    [
        (422, "BAD_DATE"),
        (422, "NOT_SERVICEABLE"),
        (404, "NOT_FOUND"),
    ],
)
def test_non_retryable_4xx_does_not_retry(db_factory: Any, status_code: int, code: str) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(status_code, json={"error": {"code": code, "message": "bad"}})

    with _make_client(db_factory, handler) as client:
        with pytest.raises(TMSNonRetryableError) as exc_info:
            client.schedule_reattempt("DLV3", "2026-12-27", "morning", "sunday")

    assert calls == 1
    assert exc_info.value.status_code == status_code
    assert exc_info.value.error_code == code
    with db_factory() as session:
        row = session.query(TMSAction).filter_by(awb="DLV3").one()
        assert row.status == "FAILED"
        assert row.http_status == status_code


def test_list_ndrs_follows_next_page_pagination(db_factory: Any) -> None:
    seen_pages: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        page = request.url.params.get("page", "1")
        seen_pages.append(page)
        if page == "1":
            return httpx.Response(
                200,
                json={"items": [{"awb": "A1"}, {"awb": "A2"}], "next_page": 2},
            )
        if page == "2":
            return httpx.Response(
                200,
                json={"items": [{"awb": "A3"}], "next_page": None},
            )
        return httpx.Response(500)

    with _make_client(db_factory, handler) as client:
        items = client.list_ndrs(status="open", per_page=2)

    assert seen_pages == ["1", "2"]
    assert [i["awb"] for i in items] == ["A1", "A2", "A3"]


def test_per_key_rate_limiter_isolation(db_factory: Any) -> None:
    bucket_a = RATE_LIMITER_REGISTRY.get_bucket(hash_api_key("key_a"), rate_per_minute=24)
    bucket_b = RATE_LIMITER_REGISTRY.get_bucket(hash_api_key("key_b"), rate_per_minute=24)
    assert bucket_a is not bucket_b

    # Test deterministic exhaustion and refill isolation using fake clocks
    now_a = [0.0]
    waits_a: list[float] = []
    tb_a = TokenBucket(
        rate_per_minute=24,
        clock=lambda: now_a[0],
        sleep_fn=lambda s: (waits_a.append(s), now_a.__setitem__(0, now_a[0] + s)),
    )
    now_b = [0.0]
    waits_b: list[float] = []
    tb_b = TokenBucket(
        rate_per_minute=24,
        clock=lambda: now_b[0],
        sleep_fn=lambda s: (waits_b.append(s), now_b.__setitem__(0, now_b[0] + s)),
    )

    for _ in range(24):
        assert tb_a.acquire() == 0.0
    assert tb_a.acquire() == pytest.approx(2.5, abs=0.01)
    assert len(waits_a) == 1
    # Key B remains completely unaffected
    assert tb_b.acquire() == 0.0
    assert waits_b == []


def test_pincode_regex_rejects_malformed_without_http_call(db_factory: Any) -> None:
    http_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal http_calls
        http_calls += 1
        return httpx.Response(200, json={"serviceable": True})

    with _make_client(db_factory, handler) as client:
        res = client.check_pincode("41102")

    assert http_calls == 0
    assert res["valid_format"] is False
    assert res["serviceable"] is False
    assert res["error_code"] == "INVALID_PINCODE_FORMAT"


def test_pincode_cache_hit_and_never_caches_5xx(db_factory: Any) -> None:
    calls: dict[str, int] = {"560001": 0, "110001": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        pin = request.url.path.rsplit("/", 1)[-1]
        calls[pin] += 1
        if pin == "560001":
            return httpx.Response(200, json={"serviceable": True, "city": "Bengaluru", "state": "KA"})
        return httpx.Response(502, json={"error": "bad gateway"})

    with _make_client(db_factory, handler, max_retries=2) as client:
        first = client.check_pincode("560001")
        second = client.check_pincode("560001")
        with pytest.raises(TMSRetryExhaustedError):
            client.check_pincode("110001")

    assert first["serviceable"] is True and first["cached"] is False
    assert second["serviceable"] is True and second["cached"] is True
    assert calls["560001"] == 1
    assert calls["110001"] == 2
    with db_factory() as session:
        assert session.get(PincodeCache, "560001") is not None
        assert session.get(PincodeCache, "110001") is None


def test_idempotent_replay_returns_cached_response_without_second_post(db_factory: Any) -> None:
    post_keys: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            post_keys.append(request.headers["Idempotency-Key"])
            return httpx.Response(
                200,
                json={
                    "awb": "DLV_IDEM",
                    "status": "NDR",
                    "payment_mode": "PREPAID_PENDING",
                    "payment_link": "https://pay.dellivery.example/DLV_IDEM",
                },
            )
        return httpx.Response(404)

    with _make_client(db_factory, handler) as client:
        r1 = client.switch_to_prepaid("DLV_IDEM")
        r2 = client.switch_to_prepaid("DLV_IDEM")

    assert len(post_keys) == 1
    assert r1["payment_link"] == r2["payment_link"] == "https://pay.dellivery.example/DLV_IDEM"
    expected_key = compute_idempotency_key(
        hash_api_key("tms_key_alpha"), "DLV_IDEM", "payment_mode", {"mode": "prepaid"}
    )
    assert post_keys[0] == expected_key


@pytest.mark.parametrize(
    ("action_type", "invoke", "shipment_state", "check"),
    [
        (
            "reattempt",
            lambda c: c.schedule_reattempt("AWB_R", "2026-12-28", "morning", "Call before"),
            {
                "awb": "AWB_R",
                "status": "REATTEMPT_SCHEDULED",
                "next_attempt": {"date": "2026-12-28", "slot": "morning"},
                "timeline": [
                    {"event": "REATTEMPT_SCHEDULED", "detail": "2026-12-28 morning"}
                ],
            },
            lambda r: r["reconciled"] is True and r["next_attempt"]["date"] == "2026-12-28",
        ),
        (
            "address",
            lambda c: c.update_address(
                "AWB_A", "42 MG Road", "Near Metro", "Bengaluru", "560001"
            ),
            {
                "awb": "AWB_A",
                "status": "NDR",
                "address": {
                    "line1": "42 MG Road",
                    "landmark": "Near Metro",
                    "city": "Bengaluru",
                    "pincode": "560001",
                },
                "timeline": [],
            },
            lambda r: r["reconciled"] is True
            and r["status"] == "NDR"
            and r["address"]["pincode"] == "560001",
        ),
        (
            "payment_mode",
            lambda c: c.switch_to_prepaid("AWB_P"),
            {
                "awb": "AWB_P",
                "status": "NDR",
                "payment_mode": "PREPAID_PENDING",
                "payment_link": "https://pay.dellivery.example/AWB_P",
                "timeline": [
                    {
                        "event": "PAYMENT_LINK_SENT",
                        "detail": "https://pay.dellivery.example/AWB_P",
                    }
                ],
            },
            lambda r: r["reconciled"] is True
            and r["payment_mode"] == "PREPAID_PENDING"
            and r["payment_link"] == "https://pay.dellivery.example/AWB_P",
        ),
        (
            "rto",
            lambda c: c.confirm_rto("AWB_T", "Customer refused"),
            {
                "awb": "AWB_T",
                "status": "RTO_CONFIRMED",
                "timeline": [{"event": "RTO_CONFIRMED", "detail": "Customer refused"}],
            },
            lambda r: r["reconciled"] is True and r["status"] == "RTO_CONFIRMED",
        ),
        (
            "opt_out",
            lambda c: c.opt_out("AWB_O"),
            {
                "awb": "AWB_O",
                "status": "NDR",
                "opted_out": True,
                "timeline": [{"event": "OPTED_OUT", "detail": "STOP"}],
            },
            lambda r: r["reconciled"] is True and r["opted_out"] is True,
        ),
    ],
)
def test_lost_response_reconciliation_all_5_actions(
    db_factory: Any,
    action_type: str,
    invoke: Any,
    shipment_state: dict[str, Any],
    check: Any,
) -> None:
    seen_post_keys: set[str] = set()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            seen_post_keys.add(request.headers["Idempotency-Key"])
            # Simulate dropped response after server already committed the write.
            raise httpx.ReadTimeout("connection dropped after write")
        if request.method == "GET" and request.url.path.startswith("/v1/shipments/"):
            return httpx.Response(200, json=shipment_state)
        return httpx.Response(404)

    with _make_client(db_factory, handler, max_retries=2) as client:
        result = invoke(client)

    # Exact same Idempotency-Key must be reused across all retry attempts.
    assert len(seen_post_keys) == 1
    assert check(result)
    with db_factory() as session:
        row = session.query(TMSAction).filter_by(action_type=action_type).one()
        assert row.status == "RECONCILED"
        assert row.reconciled is True
        assert row.attempts == 2


def test_misc_endpoints_create_ndr_and_webhook(db_factory: Any) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/sandbox/ndr":
            return httpx.Response(201, json={"awb": "DLV_NEW", "reason_code": "COD_NOT_READY"})
        if request.url.path == "/v1/webhooks":
            return httpx.Response(201, json={"id": "wh_1", "url": "https://example.com/hook"})
        if request.url.path == "/v1/ndr" and request.url.params.get("awb") == "DLV_NEW":
            return httpx.Response(200, json={"items": [{"awb": "DLV_NEW"}], "next_page": None})
        return httpx.Response(404)

    with _make_client(db_factory, handler) as client:
        created = client.create_sandbox_ndr("COD_NOT_READY", language="hi", customer_name="Asha")
        hook = client.register_webhook("https://example.com/hook")
        found = client.get_ndr_by_awb("DLV_NEW")

    assert created["awb"] == "DLV_NEW"
    assert hook["id"] == "wh_1"
    assert found is not None and found["awb"] == "DLV_NEW"
