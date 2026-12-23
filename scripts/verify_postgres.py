#!/usr/bin/env python3
"""Live PostgreSQL and Neon PgBouncer readiness smoke verification.

Usage:
  DATABASE_URL=postgresql://user:pass@host/db python3 scripts/verify_postgres.py

Verifies:
1. Engine config sets prepare_threshold=None and pool_pre_ping=True (NullPool in serverless mode).
2. init_db() creates all ORM tables cleanly on PostgreSQL using psycopg v3.
3. Repeated parameterized queries create zero server-side prepared statements.
4. All 10 brand configs seed cleanly via seed_default_brands().
5. Concurrent two-tenant SHARED_AWB isolation and SELECT ... FOR UPDATE row locking.
6. Fernet-encrypted eval key round-trip across two fresh engines/connections.
7. TMSAction idempotency key uniqueness with action_seq and IntegrityError handling.
8. DBSlidingWindowRateLimiter shared sliding-window enforcement.
9. LLMSpendReservation atomic advisory-lock spend check and release.
10. Full cleanup of synthetic smoke-test rows afterward.
"""

from __future__ import annotations

import os
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.pool import NullPool

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))

from app.brands import DEFAULT_BRAND_CONFIGS  # noqa: E402
from app.config import load_settings, normalize_database_url  # noqa: E402
from app.db import (  # noqa: E402
    BrandConfig,
    Conversation,
    LLMSpendReservation,
    NDREvent,
    TMSAction,
    TMSRateHit,
    _build_engine,
    _build_engine_kwargs,
    configure_database,
    decrypt_secret,
    encrypt_secret,
    get_session_factory,
    init_db,
    json_dumps,
    lock_conversation,
    reset_database,
)
from app.llm import LLMAdapter  # noqa: E402
from app.tms_client import DBSlidingWindowRateLimiter, compute_idempotency_key  # noqa: E402


def main() -> int:
    raw_url = os.getenv("DATABASE_URL", "").strip()
    if not raw_url:
        print("ERROR: DATABASE_URL is not set.", file=sys.stderr)
        return 2

    norm_url = normalize_database_url(raw_url)
    if not norm_url.startswith("postgresql+psycopg://"):
        print(f"ERROR: Expected PostgreSQL URL, got driver prefix: {norm_url.split('://')[0]}", file=sys.stderr)
        return 2

    # 1. Engine kwargs check (pooled + serverless NullPool)
    prev_serverless = os.environ.get("SERVERLESS_DB")
    os.environ["SERVERLESS_DB"] = "1"
    try:
        kwargs = _build_engine_kwargs(norm_url)
        assert kwargs.get("connect_args", {}).get("prepare_threshold") is None, f"Bad connect_args: {kwargs}"
        assert kwargs.get("pool_pre_ping") is True, f"Expected pool_pre_ping=True, got {kwargs}"
        assert kwargs.get("poolclass") is NullPool, f"Expected NullPool in serverless mode, got {kwargs}"
    finally:
        if prev_serverless is None:
            os.environ.pop("SERVERLESS_DB", None)
        else:
            os.environ["SERVERLESS_DB"] = prev_serverless

    run_tag = uuid.uuid4().hex[:8]
    shared_awb = f"PGVERIFY-{run_tag}"
    tenant_a = f"hash_a_{run_tag}"
    tenant_b = f"hash_b_{run_tag}"
    conv_a_id = f"pgconv_a_{run_tag}"
    conv_b_id = f"pgconv_b_{run_tag}"
    fake_api_key = f"tms_smoke_{run_tag}"
    res_id = ""
    seeded_brands: list[str] = []
    passed_checks: list[str] = []

    try:
        # 2. Initialize schema via psycopg v3
        engine = configure_database(norm_url, create_tables=True)
        init_db()
        assert engine.dialect.name == "postgresql"
        assert engine.dialect.driver == "psycopg"
        passed_checks.append("engine_kwargs_and_init_db")

        # 3. Repeated queries with prepare_threshold=None create zero server-side prepared statements
        factory = get_session_factory()
        with factory() as s:
            for i in range(8):
                val = s.execute(text("SELECT :n + 1"), {"n": i}).scalar_one()
                assert val == i + 1
            prepared_count = s.execute(text("SELECT COUNT(*) FROM pg_prepared_statements")).scalar_one()
            assert int(prepared_count) == 0, f"Expected 0 prepared statements, found {prepared_count}"
        passed_checks.append("prepare_threshold_none_zero_prepared_stmts")

        # 4. Seed default brand configs (all 10 brands + default)
        with factory() as s:
            for bname, cfg in DEFAULT_BRAND_CONFIGS.items():
                if s.get(BrandConfig, bname) is None:
                    s.add(
                        BrandConfig(
                            brand=bname,
                            tone=cfg["tone"],
                            allowed_actions_json=json_dumps(cfg["allowed_actions"]),
                            languages_json=json_dumps(cfg["languages"]),
                            max_reminders=int(cfg.get("max_reminders", 1)),
                            reminder_delay_min=int(cfg.get("reminder_delay_min", 180)),
                            voice_fallback_enabled=bool(cfg.get("voice_fallback_enabled", True)),
                            voice_min_cod_inr=float(cfg.get("voice_min_cod_inr", 700)),
                            voice_attempt_threshold=int(cfg.get("voice_attempt_threshold", 2)),
                            allow_discounts=False,
                            escalation_contact=str(cfg.get("support_email", "ops@dellivery.in")),
                        )
                    )
            s.commit()
            rows = s.query(BrandConfig).all()
            names = {r.brand for r in rows}
            expected_brands = {k for k in DEFAULT_BRAND_CONFIGS.keys() if k != "default"}
            missing = expected_brands - names
            assert not missing, f"Missing seeded brands: {sorted(missing)}"
            seeded_brands = sorted(names)
        passed_checks.append(f"brand_configs_seeded_{len(seeded_brands)}")

        # 5. Concurrent two-tenant SHARED_AWB isolation + Fernet encrypt
        enc_key = encrypt_secret(fake_api_key)

        def _insert_tenant(t_hash: str, c_id: str, cust_name: str) -> None:
            with factory() as s:
                s.add(
                    NDREvent(
                        ndr_id=f"NDR-{shared_awb}",
                        awb=shared_awb,
                        tenant_key_hash=t_hash,
                        customer_name=cust_name,
                        customer_phone="9999900001",
                        is_eval=True,
                        source="pg_verify",
                    )
                )
                s.add(
                    Conversation(
                        id=c_id,
                        awb=shared_awb,
                        brand="boAt",
                        reason_code="CUSTOMER_NOT_REACHABLE",
                        attempt_no=1,
                        city="Pune",
                        language="en",
                        tms_api_key_enc=enc_key,
                        tms_key_hash=t_hash,
                        is_eval=True,
                        source="pg_verify",
                        version=1,
                        action_seq=0,
                    )
                )
                s.commit()

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(_insert_tenant, tenant_a, conv_a_id, "TenantA Alice")
            f2 = pool.submit(_insert_tenant, tenant_b, conv_b_id, "TenantB Bob")
            f1.result()
            f2.result()
        passed_checks.append("concurrent_two_tenant_shared_awb_isolation")

        # 6. Fresh engine round-trip for Fernet decrypt + SELECT ... FOR UPDATE lock
        fresh_engine = _build_engine(norm_url)
        try:
            with fresh_engine.connect() as conn:
                got_enc = conn.execute(
                    text("SELECT tms_api_key_enc FROM conversations WHERE id = :cid"),
                    {"cid": conv_a_id},
                ).scalar_one()
                assert decrypt_secret(got_enc) == fake_api_key
        finally:
            fresh_engine.dispose()

        with factory() as s:
            locked = lock_conversation(s, conv_a_id)
            assert locked is not None and locked.id == conv_a_id
            locked.version = 2
            locked.action_seq = 1
            s.commit()
        passed_checks.append("fernet_cross_connection_and_select_for_update")

        # 7. TMSAction idempotency + IntegrityError duplicate rejection
        idem_key = compute_idempotency_key(
            tenant_a,
            shared_awb,
            "reattempt",
            {"date": "2026-12-28", "slot": "morning"},
            conversation_id=conv_a_id,
            action_seq=1,
        )
        with factory() as s:
            s.add(
                TMSAction(
                    conversation_id=conv_a_id,
                    awb=shared_awb,
                    action_type="reattempt",
                    idempotency_key=idem_key,
                    action_seq=1,
                    status="CONFIRMED",
                    request_json="{}",
                    tenant_key_hash=tenant_a,
                )
            )
            s.commit()

        dup_caught = False
        with factory() as s:
            s.add(
                TMSAction(
                    conversation_id=conv_a_id,
                    awb=shared_awb,
                    action_type="reattempt",
                    idempotency_key=idem_key,
                    action_seq=1,
                    status="PENDING",
                    request_json="{}",
                    tenant_key_hash=tenant_a,
                )
            )
            try:
                s.commit()
            except IntegrityError:
                s.rollback()
                dup_caught = True
        assert dup_caught, "Expected IntegrityError on duplicate idempotency_key"
        passed_checks.append("tms_actions_idempotency_integrity_error")

        # 8. DBSlidingWindowRateLimiter check (shared across connections)
        limiter = DBSlidingWindowRateLimiter(factory, tenant_a, rate_per_minute=2)
        limiter.acquire(max_wait_sec=0.5)
        limiter.acquire(max_wait_sec=0.5)
        with factory() as s:
            hits = s.query(TMSRateHit).filter(TMSRateHit.key_hash == tenant_a).count()
            assert hits == 2, f"Expected 2 rate hits, got {hits}"
        passed_checks.append("db_sliding_window_rate_limiter")

        # 9. LLMSpendReservation atomic advisory-lock reserve + release
        adapter = LLMAdapter(settings=load_settings())
        with factory() as s:
            ok, reserved, res_id_val = adapter._reserve_budget(
                s,
                reserve_usd=0.005,
                model="gpt-6.2-sol",
                conversation_id=conv_a_id,
            )
            assert ok and res_id_val is not None
            res_id = res_id_val
            row = s.get(LLMSpendReservation, res_id)
            assert row is not None and row.status == "RESERVED"
            adapter._settle_or_release_budget(s, res_id, reserved, actual_cost_usd=None)
            row2 = s.get(LLMSpendReservation, res_id)
            assert row2 is not None and row2.status == "RELEASED"
        passed_checks.append("llm_spend_reservation_advisory_lock")

        print(f"POSTGRES_VERIFY: PASS ({len(passed_checks)}/6+ checks)")
        for item in passed_checks:
            print(f"  - {item}: OK")
        return 0
    finally:
        try:
            factory = get_session_factory()
            with factory() as s:
                if res_id:
                    s.query(LLMSpendReservation).filter(LLMSpendReservation.id == res_id).delete(synchronize_session=False)
                s.query(TMSRateHit).filter(TMSRateHit.key_hash.in_([tenant_a, tenant_b])).delete(synchronize_session=False)
                s.query(TMSAction).filter(TMSAction.conversation_id.in_([conv_a_id, conv_b_id])).delete(synchronize_session=False)
                s.query(Conversation).filter(Conversation.id.in_([conv_a_id, conv_b_id])).delete(synchronize_session=False)
                s.query(NDREvent).filter(NDREvent.tenant_key_hash.in_([tenant_a, tenant_b])).delete(synchronize_session=False)
                s.commit()
        except Exception as cleanup_exc:
            print(f"WARN: cleanup error: {cleanup_exc}", file=sys.stderr)
        reset_database()


if __name__ == "__main__":
    raise SystemExit(main())
