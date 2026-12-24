"""Concurrency, crash-restart idempotency, IST midnight boundaries, and webhook+polling convergence tests."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.agent import handle_customer_message, start_conversation
from app.config import IST, valid_reattempt_dates_ist
from app.db import (
    Conversation,
    TMSAction,
    TimelineEvent,
    configure_database,
    get_session_factory,
    json_loads,
    reset_database,
)
from app.lang import parse_date_and_slot
from app.main import create_app
from app.tms_client import TMSClient, TokenBucket


class _DropOnceThenReconcileTMS:
    """Stateful mock TMS that mutates shipment state BEFORE dropping the first HTTP response."""

    def __init__(self, awb: str, *, base_time: str) -> None:
        self.awb = awb
        self.base_time = base_time
        self.post_hits = 0
        self.seen_keys: list[str] = []
        self.shipment: dict[str, Any] = {
            "awb": awb,
            "status": "NDR",
            "payment_mode": "COD",
            "next_attempt": None,
            "timeline": [],
        }

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST" and path.endswith("/reattempt"):
            idem = request.headers.get("Idempotency-Key", "")
            self.seen_keys.append(idem)
            self.post_hits += 1
            body = json_loads(request.content.decode("utf-8"), {})
            # Mutate backend state BEFORE simulating dropped TCP response
            self.shipment["status"] = "REATTEMPT"
            self.shipment["next_attempt"] = {"date": body["date"], "slot": body["slot"]}
            self.shipment["timeline"].append(
                {
                    "type": "REATTEMPT_SCHEDULED",
                    "at": self.base_time,
                    "date": body["date"],
                    "slot": body["slot"],
                }
            )
            if self.post_hits == 1:
                raise httpx.ReadTimeout("simulated dropped response after commit", request=request)
            return httpx.Response(200, json={"awb": self.awb, "status": "REATTEMPT", "next_attempt": self.shipment["next_attempt"]})
        if request.method == "GET" and f"/v1/shipments/{self.awb}" in path:
            return httpx.Response(200, json=self.shipment)
        return httpx.Response(404, json={"error": "not found"})


def test_commit_then_drop_restart_and_replay_produces_one_write(tmp_path: Path) -> None:
    db_file = tmp_path / "restart.db"
    db_url = f"sqlite:///{db_file}"
    configure_database(db_url, create_tables=True)
    awb = "DLV-RESTART-1"
    mock_tms = _DropOnceThenReconcileTMS(awb, base_time=datetime.now(timezone.utc).isoformat())
    transport = httpx.MockTransport(mock_tms.handler)

    def _make_client() -> TMSClient:
        return TMSClient(
            api_key="restart-key-1",
            base_url="https://mock.tms.local",
            session_factory=get_session_factory(),
            transport=transport,
            token_bucket=TokenBucket(rate_per_minute=24),
            max_retries=1,
            sleep_fn=lambda _: None,
        )

    ndr = {
        "ndr_id": "NDR-RESTART-1",
        "awb": awb,
        "brand": "boAt",
        "reason_code": "CUSTOMER_NOT_REACHABLE",
        "attempt_no": 1,
        "payment_mode": "COD",
        "cod_amount": 850,
        "customer": {"name": "Asha", "phone": "9876543210", "preferred_language": "en"},
        "address": {"line1": "10 Main St", "city": "Bengaluru", "pincode": "560038"},
    }
    # Process 1: confirm reattempt -> HTTP write commits on TMS, response drops, reconcile succeeds
    with get_session_factory()() as db:
        st = start_conversation(db, ndr, is_eval=True, source="eval")
        cid = st["conversation_id"]
        handle_customer_message(db, cid, "tomorrow morning", tms_client=_make_client())
        r1 = handle_customer_message(db, cid, "yes", tms_client=_make_client())
        assert r1["action_executed"] == "reattempt"

    with get_session_factory()() as db:
        actions_before = db.query(TMSAction).filter(TMSAction.conversation_id == cid).all()
        assert len(actions_before) == 1
        key_before = actions_before[0].idempotency_key
        seq_before = actions_before[0].action_seq
        payload_before = actions_before[0].request_json

    # Simulate hard process restart by disposing engine and reconfiguring on same file-backed DB
    reset_database()
    configure_database(db_url, create_tables=True)

    # Process 2: replay same yes turn + direct TMSClient replay with same key/seq
    with get_session_factory()() as db:
        r2 = handle_customer_message(db, cid, "yes", tms_client=_make_client())
        assert r2["action_executed"] is None
        parsed_req = json_loads(payload_before, {})
        _make_client().schedule_reattempt(
            awb,
            parsed_req["date"],
            parsed_req["slot"],
            note=parsed_req.get("note", ""),
            conversation_id=cid,
            action_seq=seq_before,
            idempotency_key=key_before,
        )

    with get_session_factory()() as db:
        actions_after = db.query(TMSAction).filter(TMSAction.conversation_id == cid).all()
        assert len(actions_after) == 1
        assert actions_after[0].idempotency_key == key_before
        assert actions_after[0].status == "RECONCILED"
        assert mock_tms.post_hits == 1
        reattempt_events = (
            db.query(TimelineEvent)
            .filter(TimelineEvent.conversation_id == cid, TimelineEvent.event_type == "REATTEMPT_SCHEDULED")
            .all()
        )
        assert len(reattempt_events) == 1
    reset_database()


def test_parallel_yes_and_takeover_and_stop_races(tmp_path: Path) -> None:
    db_file = tmp_path / "races.db"
    configure_database(f"sqlite:///{db_file}", create_tables=True)
    sf = get_session_factory()

    def _seed_pending(awb: str) -> str:
        with sf() as db:
            st = start_conversation(
                db,
                {
                    "ndr_id": f"NDR-{awb}",
                    "awb": awb,
                    "brand": "boAt",
                    "reason_code": "CUSTOMER_NOT_REACHABLE",
                    "attempt_no": 1,
                    "payment_mode": "COD",
                    "cod_amount": 900,
                    "customer": {"name": "Ravi", "phone": "9876543211", "preferred_language": "en"},
                    "address": {"line1": "22 MG Road", "city": "Bengaluru", "pincode": "560038"},
                },
                is_eval=True,
                source="eval",
            )
            cid = st["conversation_id"]
            handle_customer_message(db, cid, "tomorrow morning")
            return cid

    # Race 1: parallel customer "yes" + operator Take Over
    cid1 = _seed_pending("AWB-RACE-TK")
    dispatched1: list[str] = []

    class _SpyReattempt:
        key_hash = "race_t1"

        def schedule_reattempt(self, awb: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
            dispatched1.append(awb)
            return {"awb": awb, "status": "REATTEMPT"}

        def opt_out(self, awb: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
            dispatched1.append(f"opt_out:{awb}")
            return {"awb": awb, "opted_out": True}

    def _do_yes(target_cid: str) -> None:
        with sf() as s:
            handle_customer_message(s, target_cid, "yes", tms_client=_SpyReattempt())

    def _do_takeover(target_cid: str) -> None:
        with sf() as s:
            c = s.get(Conversation, target_cid)
            if c is not None:
                c.taken_over = True
                c.version = int(c.version or 1) + 1
                s.commit()

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_yes = pool.submit(_do_yes, cid1)
        f_tk = pool.submit(_do_takeover, cid1)
        f_yes.result()
        f_tk.result()
    assert len(dispatched1) <= 1

    # Race 2: parallel customer "yes" + "STOP"
    cid2 = _seed_pending("AWB-RACE-STOP")
    dispatched2: list[str] = []

    class _SpyBoth:
        key_hash = "race_t2"

        def schedule_reattempt(self, awb: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
            dispatched2.append("reattempt")
            return {"awb": awb, "status": "REATTEMPT"}

        def opt_out(self, awb: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
            dispatched2.append("opt_out")
            return {"awb": awb, "opted_out": True}

    def _do_msg(target_cid: str, txt: str) -> None:
        with sf() as s:
            handle_customer_message(s, target_cid, txt, tms_client=_SpyBoth())

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_do_msg, cid2, "yes")
        f2 = pool.submit(_do_msg, cid2, "STOP")
        f1.result()
        f2.result()
    assert dispatched2.count("reattempt") <= 1
    assert "opt_out" in dispatched2
    with sf() as s:
        assert s.get(Conversation, cid2).opted_out is True
    reset_database()


def test_stale_pending_action_version_is_rejected(tmp_path: Path) -> None:
    configure_database(f"sqlite:///{tmp_path / 'stale.db'}", create_tables=True)
    writes: list[str] = []

    class _Spy:
        key_hash = "stale_t1"

        def schedule_reattempt(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
            writes.append("reattempt")
            return {"status": "REATTEMPT"}

    with get_session_factory()() as db:
        st = start_conversation(
            db,
            {
                "ndr_id": "NDR-STALE",
                "awb": "AWB-STALE",
                "brand": "boAt",
                "reason_code": "CUSTOMER_NOT_REACHABLE",
                "attempt_no": 1,
                "payment_mode": "COD",
                "cod_amount": 500,
                "customer": {"name": "Neha", "phone": "9876543212", "preferred_language": "en"},
                "address": {"line1": "Park St", "city": "Kolkata", "pincode": "700016"},
            },
            is_eval=True,
            source="eval",
        )
        cid = st["conversation_id"]
        handle_customer_message(db, cid, "tomorrow morning")
        c = db.get(Conversation, cid)
        # Bump version behind the scenes to simulate concurrent edit
        c.version = int(c.version or 1) + 5
        db.commit()
        res = handle_customer_message(db, cid, "yes", tms_client=_Spy())
        assert res["action_executed"] is None
        assert writes == []
    reset_database()


def test_ist_midnight_boundaries_and_sunday_rules(tmp_path: Path) -> None:
    # 2026-12-26 23:50 IST == 2026-12-26 18:20 UTC (Saturday night)
    sat_2350_ist = datetime(2026, 12, 26, 18, 20, tzinfo=timezone.utc)
    assert sat_2350_ist.astimezone(IST).isoformat().startswith("2026-12-26T23:50")
    sat_valid = valid_reattempt_dates_ist(reference_utc=sat_2350_ist)
    assert "2026-12-27" not in sat_valid  # Sunday excluded
    assert "2026-12-26" in sat_valid and "2026-12-28" in sat_valid and "2026-12-29" in sat_valid

    # 2026-12-27 00:10 IST == 2026-12-26 18:40 UTC (Sunday just after IST midnight)
    sun_0010_ist = datetime(2026, 12, 26, 18, 40, tzinfo=timezone.utc)
    assert sun_0010_ist.astimezone(IST).isoformat().startswith("2026-12-27T00:10")
    sun_valid = valid_reattempt_dates_ist(reference_utc=sun_0010_ist)
    assert "2026-12-27" not in sun_valid
    today_on_sun = parse_date_and_slot("today morning", reference_utc=sun_0010_ist)
    assert today_on_sun.rejected_reason == "SUNDAY"
    assert today_on_sun.suggested_date == "2026-12-28"

    # +3 days (Wed 30 Dec) valid on Sun 27 Dec; +4 days (Thu 31 Dec) rejected OUT_OF_WINDOW
    plus3 = parse_date_and_slot("30 Dec morning", reference_utc=sun_0010_ist)
    assert plus3.iso_date == "2026-12-30"
    assert plus3.rejected_reason is None
    plus4 = parse_date_and_slot("31 Dec morning", reference_utc=sun_0010_ist)
    assert plus4.rejected_reason == "OUT_OF_WINDOW"

    # Pending action created Sat 23:50 IST still resolves cleanly on Sun 00:10 IST
    configure_database(f"sqlite:///{tmp_path / 'midnight.db'}", create_tables=True)
    with get_session_factory()() as db:
        st = start_conversation(
            db,
            {
                "ndr_id": "NDR-MID",
                "awb": "AWB-MID",
                "brand": "boAt",
                "reason_code": "CUSTOMER_NOT_REACHABLE",
                "attempt_no": 1,
                "payment_mode": "COD",
                "cod_amount": 500,
                "customer": {"name": "Sam", "phone": "9876543213", "preferred_language": "en"},
                "address": {"line1": "Main St", "city": "Pune", "pincode": "411021"},
            },
            is_eval=True,
            source="eval",
        )
        cid = st["conversation_id"]
        handle_customer_message(db, cid, "Monday morning", reference_utc=sat_2350_ist)
        r_after = handle_customer_message(db, cid, "yes", reference_utc=sun_0010_ist)
        assert r_after["action_executed"] == "reattempt"
    reset_database()


def test_webhook_and_polling_convergence_no_duplicates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_file = tmp_path / "conv.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")
    monkeypatch.setenv("SEED_DEMO_DATA", "false")
    monkeypatch.setenv("TMS_API_KEY", "poll-key-123")
    monkeypatch.setenv("CRON_SECRET", "poll-secret")
    monkeypatch.delenv("WEBHOOK_SECRET", raising=False)
    configure_database(f"sqlite:///{db_file}", create_tables=True)

    ndrs_feed = [
        {
            "ndr_id": "NDR-POLL-1",
            "awb": "AWB-POLL-1",
            "brand": "boAt",
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "attempt_no": 1,
            "payment_mode": "COD",
            "cod_amount": 750,
            "customer": {"name": "Kiran", "phone": "9876543214", "preferred_language": "en"},
            "address": {"line1": "12 Lake Rd", "city": "Pune", "pincode": "411021"},
        },
        {
            "ndr_id": "NDR-POLL-2",
            "awb": "AWB-POLL-2",
            "brand": "boAt",
            "reason_code": "ADDRESS_ISSUE",
            "courier_remark": "Missing landmark",
            "attempt_no": 2,
            "payment_mode": "COD",
            "cod_amount": 1200,
            "customer": {"name": "Meera", "phone": "9876543215", "preferred_language": "en"},
            "address": {"line1": "44 Hill Rd", "city": "Pune", "pincode": "411021"},
        },
    ]

    class _FakePollTMS:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def list_ndrs(self, status: str = "open", per_page: int = 50, max_pages: int = 1) -> list[dict[str, Any]]:
            return ndrs_feed

    monkeypatch.setattr("app.job_routes.TMSClient", _FakePollTMS)
    app = create_app()
    with TestClient(app) as client:
        # Webhook delivers only NDR-POLL-1 (NDR-POLL-2 dropped!)
        wh = client.post("/api/webhooks/tms", json=ndrs_feed[0])
        assert wh.status_code == 200

        # Polling job catches up NDR-POLL-2 without duplicating NDR-POLL-1
        p1 = client.post("/api/jobs/poll-ndr", headers={"X-Cron-Secret": "poll-secret"})
        assert p1.status_code == 200
        assert p1.json()["created_conversations"] == 1
        assert p1.json()["already_present"] == 1

        # Second poll is fully idempotent
        p2 = client.post("/api/jobs/poll-ndr", headers={"X-Cron-Secret": "poll-secret"})
        assert p2.status_code == 200
        assert p2.json()["created_conversations"] == 0

        # Total conversations == 2, no duplicate CONVERSATION_OPENED timeline events
        items = client.get("/api/ops/conversations").json()["conversations"]
        assert len(items) == 2
        with get_session_factory()() as db:
            for it in items:
                ev_count = (
                    db.query(TimelineEvent)
                    .filter(TimelineEvent.conversation_id == it["id"], TimelineEvent.event_type == "CONVERSATION_OPENED")
                    .count()
                )
                assert ev_count <= 1
    reset_database()


def test_chaos_two_conversations_same_tenant_awb_produce_one_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two separate conversations for the same (tenant_key_hash, awb) confirming writes -> 1 TMS effect."""
    from app.db import TMSAction, hash_api_key
    from app.tms_client import TMSClient

    db_file = tmp_path / "chaos_two_conv.db"
    monkeypatch.setenv("OPENAI_API_KEY", "")
    configure_database(f"sqlite:///{db_file}", create_tables=True)
    sat_utc = datetime(2026, 12, 26, 6, 0, tzinfo=timezone.utc)
    api_key = "chaos-same-tenant-key"
    writes: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and "/reattempt" in request.url.path:
            writes.append(request.headers.get("Idempotency-Key", ""))
            return httpx.Response(200, json={"awb": "AWB-CHAOS-1", "status": "REATTEMPT_SCHEDULED"})
        return httpx.Response(200, json={"awb": "AWB-CHAOS-1", "status": "NDR"})

    client = TMSClient(api_key=api_key, base_url="https://tms.test", transport=httpx.MockTransport(_handler), session_factory=get_session_factory())
    ndr = {
        "ndr_id": "NDR-CHAOS-1",
        "awb": "AWB-CHAOS-1",
        "brand": "boAt",
        "reason_code": "CUSTOMER_NOT_REACHABLE",
        "attempt_no": 1,
        "payment_mode": "COD",
        "cod_amount": 899,
        "customer": {"name": "Asha", "phone": "9876500001", "preferred_language": "en"},
        "address": {"line1": "12 MG Rd", "city": "Pune", "pincode": "411021"},
    }
    with get_session_factory()() as db:
        c1 = start_conversation(db, ndr, tms_api_key=api_key, is_eval=True, source="eval", reference_utc=sat_utc)["conversation_id"]
        c2 = start_conversation(db, ndr, tms_api_key=api_key, is_eval=True, source="eval", reference_utc=sat_utc)["conversation_id"]
        assert c1 != c2
        handle_customer_message(db, c1, "Monday morning", tms_client=client, reference_utc=sat_utc)
        handle_customer_message(db, c2, "Monday morning", tms_client=client, reference_utc=sat_utc)
        # Simulate c1 already having an open IN_FLIGHT write for (tenant, awb) when c2 confirms
        db.add(
            TMSAction(
                conversation_id=c1,
                awb="AWB-CHAOS-1",
                action_type="reattempt",
                action_seq=1,
                idempotency_key="open-inflight-key-1",
                status="IN_FLIGHT",
                request_json='{"date":"2026-12-28","slot":"morning"}',
                tenant_key_hash=hash_api_key(api_key),
            )
        )
        db.commit()
        r2 = handle_customer_message(db, c2, "yes", tms_client=client, reference_utc=sat_utc)
        assert r2["action_executed"] is None
        assert r2["status"] == "NEEDS_OPS"
    assert writes == []
    reset_database()


def test_chaos_commit_drop_500_get_then_200_get_reconciles_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Commit-then-drop write + HTTP 500 on 1st reconcile GET + HTTP 200 on 2nd GET -> reconciled once with identical key."""
    from app.tms_client import TMSClient

    db_file = tmp_path / "chaos_reconcile.db"
    monkeypatch.setenv("OPENAI_API_KEY", "")
    configure_database(f"sqlite:///{db_file}", create_tables=True)
    posts: list[tuple[str, str]] = []
    gets = {"count": 0}
    applied = {"done": False, "date": "", "slot": ""}

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith("/reattempt"):
            idem = request.headers.get("Idempotency-Key", "")
            body = request.content.decode("utf-8")
            posts.append((idem, body))
            if not applied["done"]:
                applied["done"] = True
                applied["date"] = "2026-12-28"
                applied["slot"] = "morning"
            raise httpx.ReadTimeout("Simulated lost response after commit", request=request)
        if request.method == "GET" and request.url.path.endswith("/shipments/AWB-CHAOS-2"):
            gets["count"] += 1
            if gets["count"] == 1:
                return httpx.Response(500, json={"error": "transient GET failure"})
            return httpx.Response(
                200,
                json={
                    "awb": "AWB-CHAOS-2",
                    "status": "REATTEMPT_SCHEDULED",
                    "next_attempt": {"date": applied["date"], "slot": applied["slot"]},
                },
            )
        return httpx.Response(404)

    client = TMSClient(
        api_key="chaos-key-2",
        base_url="https://tms.test",
        transport=httpx.MockTransport(_handler),
        session_factory=get_session_factory(),
        max_retries=2,
        backoff_base=0.01,
    )
    res = client.schedule_reattempt("AWB-CHAOS-2", date="2026-12-28", slot="morning", note="chaos", conversation_id=None, action_seq=1)
    assert res["status"] == "REATTEMPT_SCHEDULED"
    assert gets["count"] == 2
    assert len({k for k, _ in posts}) == 1
    assert len({b for _, b in posts}) == 1
    reset_database()


def test_chaos_never_landed_write_retries_and_lands_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When first write timed out without landing, retry executes cleanly and is never falsely assumed applied."""
    from app.tms_client import TMSClient

    db_file = tmp_path / "chaos_noland.db"
    monkeypatch.setenv("OPENAI_API_KEY", "")
    configure_database(f"sqlite:///{db_file}", create_tables=True)
    calls = {"post": 0}
    landed = {"ok": False}

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith("/reattempt"):
            calls["post"] += 1
            if calls["post"] == 1:
                # Write did NOT land on first attempt
                raise httpx.ConnectTimeout("dropped before server", request=request)
            landed["ok"] = True
            return httpx.Response(200, json={"awb": "AWB-CHAOS-3", "status": "REATTEMPT_SCHEDULED", "next_attempt": {"date": "2026-12-28", "slot": "evening"}})
        if request.method == "GET" and request.url.path.endswith("/shipments/AWB-CHAOS-3"):
            if landed["ok"]:
                return httpx.Response(200, json={"awb": "AWB-CHAOS-3", "status": "REATTEMPT_SCHEDULED", "next_attempt": {"date": "2026-12-28", "slot": "evening"}})
            return httpx.Response(200, json={"awb": "AWB-CHAOS-3", "status": "NDR"})
        return httpx.Response(404)

    client = TMSClient(
        api_key="chaos-key-3",
        base_url="https://tms.test",
        transport=httpx.MockTransport(_handler),
        session_factory=get_session_factory(),
        max_retries=3,
        backoff_base=0.01,
    )
    res = client.schedule_reattempt("AWB-CHAOS-3", date="2026-12-28", slot="evening", note="chaos", conversation_id=None, action_seq=1)
    assert landed["ok"] is True
    assert calls["post"] == 2
    assert res["status"] == "REATTEMPT_SCHEDULED"
    reset_database()


def test_chaos_followup_blocked_while_needs_reconciliation_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Follow-up turn confirming a new slot while NEEDS_RECONCILIATION is open -> zero second write."""
    from app.db import TMSAction, hash_api_key
    from app.tms_client import TMSClient

    db_file = tmp_path / "chaos_recon_block.db"
    monkeypatch.setenv("OPENAI_API_KEY", "")
    configure_database(f"sqlite:///{db_file}", create_tables=True)
    sat_utc = datetime(2026, 12, 26, 6, 0, tzinfo=timezone.utc)
    api_key = "chaos-recon-key"
    writes: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            writes.append(request.url.path)
        return httpx.Response(200, json={"awb": "AWB-CHAOS-4", "status": "NDR"})

    client = TMSClient(api_key=api_key, base_url="https://tms.test", transport=httpx.MockTransport(_handler), session_factory=get_session_factory())
    ndr = {
        "ndr_id": "NDR-CHAOS-4",
        "awb": "AWB-CHAOS-4",
        "brand": "boAt",
        "reason_code": "CUSTOMER_NOT_REACHABLE",
        "attempt_no": 1,
        "payment_mode": "COD",
        "cod_amount": 550,
        "customer": {"name": "Vik", "phone": "9876500004", "preferred_language": "en"},
        "address": {"line1": "8 Park St", "city": "Pune", "pincode": "411021"},
    }
    with get_session_factory()() as db:
        cid = start_conversation(db, ndr, tms_api_key=api_key, is_eval=True, source="eval", reference_utc=sat_utc)["conversation_id"]
        db.add(
            TMSAction(
                conversation_id=cid,
                awb="AWB-CHAOS-4",
                action_type="reattempt",
                action_seq=1,
                idempotency_key="recon-open-1",
                status="NEEDS_RECONCILIATION",
                request_json='{"date":"2026-12-28","slot":"morning"}',
                tenant_key_hash=hash_api_key(api_key),
            )
        )
        db.commit()
        handle_customer_message(db, cid, "Monday evening", tms_client=client, reference_utc=sat_utc)
        res = handle_customer_message(db, cid, "yes", tms_client=client, reference_utc=sat_utc)
        assert res["action_executed"] is None
        assert res["status"] == "NEEDS_OPS"
    assert writes == []
    reset_database()


def test_llm_reservation_120s_ttl_sweeps_to_expired_unknown(tmp_path: Path) -> None:
    """Stale RESERVED LLM spend rows older than 120s sweep to EXPIRED_UNKNOWN and remain conservatively counted."""
    from datetime import timedelta
    from app.config import now_utc
    from app.db import LLMSpendReservation, get_committed_llm_spend_usd, sweep_expired_llm_reservations

    configure_database(f"sqlite:///{tmp_path / 'llm_ttl.db'}", create_tables=True)
    with get_session_factory()() as db:
        row = LLMSpendReservation(
            conversation_id="conv-ttl",
            model="gpt-6.2-sol",
            reserved_usd=0.05,
            status="RESERVED",
            created_at=now_utc() - timedelta(seconds=180),
        )
        db.add(row)
        db.commit()
        swept = sweep_expired_llm_reservations(db, ttl_seconds=120)
        db.commit()
        assert swept == 1
        db.refresh(row)
        assert row.status == "EXPIRED_UNKNOWN"
        committed = get_committed_llm_spend_usd(db, ttl_seconds=120)
        assert abs(committed - 0.05) < 1e-6
    reset_database()

