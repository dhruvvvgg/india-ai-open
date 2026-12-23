"""Tests for Neon Postgres URL normalization, psycopg v3 driver selection, NullPool, and cost math."""

from __future__ import annotations

import pytest
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

from app.config import compute_llm_cost_usd, load_settings, normalize_database_url
from app.db import NDREvent, _build_engine, _build_engine_kwargs, configure_database, get_session_factory, reset_database


@pytest.mark.parametrize(
    ("raw_url", "expected_prefix", "expected_params", "forbidden_params"),
    [
        (
            "postgresql://user:pass@ep-xyz.neon.tech/neondb?sslmode=require&channel_binding=require",
            "postgresql+psycopg://",
            {"sslmode": "require", "channel_binding": "require"},
            set(),
        ),
        (
            "postgres://user:pass@ep-abc.neon.tech/neondb?sslmode=require",
            "postgresql+psycopg://",
            {"sslmode": "require"},
            set(),
        ),
        (
            "postgresql+asyncpg://user:pass@ep-async.neon.tech/neondb?ssl=require&statement_cache_size=0",
            "postgresql+psycopg://",
            {"sslmode": "require"},
            {"ssl", "statement_cache_size"},
        ),
        (
            "postgresql+psycopg2://user:pass@ep-old.neon.tech/neondb?sslmode=require&pgbouncer=true",
            "postgresql+psycopg://",
            {"sslmode": "require"},
            {"pgbouncer"},
        ),
    ],
)
def test_normalize_database_url_neon_variants(
    raw_url: str,
    expected_prefix: str,
    expected_params: dict[str, str],
    forbidden_params: set[str],
) -> None:
    normalized = normalize_database_url(raw_url)
    assert normalized.startswith(expected_prefix)
    parsed = make_url(normalized)
    assert parsed.drivername == "postgresql+psycopg"
    for k, v in expected_params.items():
        assert parsed.query.get(k) == v
    for bad_key in forbidden_params:
        assert bad_key not in parsed.query


def test_serverless_postgres_uses_nullpool(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SERVERLESS_DB", "1")
    url = normalize_database_url(
        "postgresql://user:pass@ep-xyz-pooler.neon.tech/neondb?sslmode=require&channel_binding=require"
    )
    kwargs = _build_engine_kwargs(url)
    assert kwargs["connect_args"] == {"prepare_threshold": None}
    assert kwargs["pool_pre_ping"] is True
    assert kwargs["poolclass"] is NullPool

    engine = _build_engine(url)
    try:
        assert engine.dialect.name == "postgresql"
        assert engine.dialect.driver == "psycopg"
        assert isinstance(engine.pool, NullPool)
    finally:
        engine.dispose()


def test_pooled_postgres_non_serverless_keeps_prepare_threshold_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SERVERLESS_DB", raising=False)
    monkeypatch.delenv("VERCEL", raising=False)
    url = normalize_database_url(
        "postgresql://user:pass@ep-xyz-pooler.neon.tech/neondb?sslmode=require"
    )
    kwargs = _build_engine_kwargs(url)
    assert kwargs["connect_args"] == {"prepare_threshold": None}
    assert kwargs["pool_pre_ping"] is True
    assert "poolclass" not in kwargs
    assert kwargs["pool_recycle"] == 300


def test_compute_llm_cost_usd_does_not_double_bill_reasoning() -> None:
    # gpt-6.2-sol: input=$2.00/1M, cached=$0.10/1M, output=$10.00/1M
    # 400 uncached ($0.0008) + 600 cached ($0.00006) + 100 completion incl. 40 reasoning ($0.001)
    cost = compute_llm_cost_usd(
        "gpt-6.2-sol",
        prompt_tokens=1000,
        completion_tokens=100,
        cached_tokens=600,
        reasoning_tokens=40,
    )
    assert cost == pytest.approx(0.00186, abs=1e-10)
    assert load_settings().llm_max_output_tokens >= 600


def test_ndr_event_tenant_scoped_uniqueness(tmp_path) -> None:
    reset_database()
    configure_database(f"sqlite:///{tmp_path / 'tenant_scope.db'}")
    factory = get_session_factory()
    with factory() as session:
        session.add(
            NDREvent(
                ndr_id="NDR_SHARED",
                awb="AWB_SHARED",
                tenant_key_hash="hash_a",
                customer_name="TenantA Alice",
                customer_phone="9999900001",
            )
        )
        session.add(
            NDREvent(
                ndr_id="NDR_SHARED",
                awb="AWB_SHARED",
                tenant_key_hash="hash_b",
                customer_name="TenantB Bob",
                customer_phone="9999900002",
            )
        )
        session.commit()

    with factory() as session:
        row_a = (
            session.query(NDREvent)
            .filter_by(tenant_key_hash="hash_a", awb="AWB_SHARED")
            .one()
        )
        row_b = (
            session.query(NDREvent)
            .filter_by(tenant_key_hash="hash_b", awb="AWB_SHARED")
            .one()
        )
        assert row_a.customer_name == "TenantA Alice"
        assert row_b.customer_name == "TenantB Bob"
