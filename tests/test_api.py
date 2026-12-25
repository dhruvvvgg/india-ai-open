"""End-to-end FastAPI tests covering health, ops auth, policy enforcement, voice TwiML, webhooks, metrics, and SPA routing."""

from __future__ import annotations

import hashlib
import hmac
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))

from app.db import Conversation, TMSAction, configure_database, get_session_factory, reset_database
from app.main import create_app


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    db_file = tmp_path / "api_test.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")
    monkeypatch.setenv("OPENAI_API_KEY", "")
    monkeypatch.setenv("TMS_API_KEY", "")
    monkeypatch.setenv("ENABLE_EVAL_HOOKS", "true")
    monkeypatch.setenv("SEED_DEMO_DATA", "false")
    monkeypatch.setenv("CRON_SECRET", "top-secret-cron")
    monkeypatch.delenv("OPS_ADMIN_TOKEN", raising=False)
    monkeypatch.delenv("WEBHOOK_SECRET", raising=False)
    from app.rate_limit import IP_RATE_LIMITER

    IP_RATE_LIMITER.reset()
    configure_database(f"sqlite:///{db_file}", create_tables=True)
    app = create_app()
    with TestClient(app) as c:
        yield c
    reset_database()


def test_health_cors_and_api_404_guard(client: TestClient) -> None:
    r = client.get("/api/health")
    assert r.status_code == 200
    data = r.json()
    assert data["status"] == "ok"
    assert data["db_dialect"] == "sqlite"
    assert data["llm_mode"] == "deterministic"
    assert data["eval_hooks_enabled"] is True
    assert "budget" in data

    miss = client.get("/api/does-not-exist")
    assert miss.status_code == 404
    assert "application/json" in miss.headers["content-type"]

    # Path traversal guard must not serve arbitrary files outside web/out
    trav = client.get("/..%2F..%2Fetc%2Fpasswd")
    assert trav.status_code in (400, 404)


def test_static_export_routes_return_200(client: TestClient) -> None:
    web_out = ROOT / "web" / "out"
    assert web_out.is_dir(), "web/out must be built before running API suite"
    for route in ("/", "/chat", "/chat/", "/brands", "/brands/", "/analytics", "/analytics/"):
        resp = client.get(route)
        assert resp.status_code == 200, f"Route {route} returned {resp.status_code}"
        assert "text/html" in resp.headers["content-type"]


def test_chat_spawn_demo_policy_takeover_and_manual_action(client: TestClient) -> None:
    spawn = client.post(
        "/api/chat/spawn",
        json={
            "reason_code": "ADDRESS_ISSUE",
            "language": "en",
            "brand": "Bewakoof",
            "city": "Bengaluru",
            "attempt_no": 2,
            "cod_amount": 999,
            "customer_name": "Karan Mehta",
        },
    )
    assert spawn.status_code == 200
    sdata = spawn.json()
    assert sdata["is_demo"] is True
    cid = sdata["conversation_id"]

    # Search by customer name and pincode works
    s_name = client.get("/api/ops/conversations?search=Karan")
    assert s_name.status_code == 200
    assert s_name.json()["total"] == 1
    s_pin = client.get("/api/ops/conversations?search=560038")
    assert s_pin.status_code == 200
    assert s_pin.json()["total"] == 1

    # Operator reply and manual action blocked until takeover
    assert client.post(f"/api/ops/conversations/{cid}/reply", json={"text": "Hi"}).status_code == 409
    assert client.post(f"/api/ops/conversations/{cid}/action", json={"action_type": "prepaid", "payload": {}}).status_code == 409

    # Detail masked by default, unmasked on query param
    detail_masked = client.get(f"/api/ops/conversations/{cid}")
    assert detail_masked.status_code == 200
    assert detail_masked.json()["masked"] is True
    assert detail_masked.json()["pincode_status"] == "pending"

    # Fail closed: unmask=true returns 403 when OPS_ADMIN_TOKEN is unset
    detail_unmasked_denied = client.get(f"/api/ops/conversations/{cid}?unmask=true")
    assert detail_unmasked_denied.status_code == 403

    # Takeover pauses AI
    tk = client.post(f"/api/ops/conversations/{cid}/takeover", json={"taken_over": True, "operator": "Ritu Ops"})
    assert tk.status_code == 200
    assert client.post(f"/api/chat/conversations/{cid}/messages", json={"text": "Tomorrow morning"}).json()["messages"] == []

    # Reject masked address placeholder and malformed 5-digit pincode
    bad_addr = client.post(
        f"/api/ops/conversations/{cid}/action",
        json={"action_type": "address", "payload": {"line1": "**** (masked)", "pincode": "560038"}},
    )
    assert bad_addr.status_code == 400
    bad_pin = client.post(
        f"/api/ops/conversations/{cid}/action",
        json={"action_type": "address", "payload": {"line1": "Flat 4B, Lotus Residency", "pincode": "56003"}},
    )
    assert bad_pin.status_code == 422

    # Demo manual prepaid writes DEMO_SIMULATED (never fake CONFIRMED)
    act = client.post(f"/api/ops/conversations/{cid}/action", json={"action_type": "prepaid", "payload": {}})
    assert act.status_code == 200
    assert act.json()["demo_mode"] is True
    assert act.json()["result"]["status"] == "DEMO_SIMULATED"
    assert "https://pay.dellivery.example/" in act.json()["payment_link"]

    detail_after = client.get(f"/api/ops/conversations/{cid}")
    assert detail_after.json()["tms_actions"][0]["status"] == "DEMO_SIMULATED"


def test_ops_admin_token_and_webhook_hmac(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    spawn = client.post("/api/chat/spawn", json={"reason_code": "COD_NOT_READY", "language": "en"})
    cid = spawn.json()["conversation_id"]

    monkeypatch.setenv("OPS_ADMIN_TOKEN", "admin-secret-42")
    assert client.get(f"/api/ops/conversations/{cid}?unmask=true").status_code == 401
    ok = client.get(f"/api/ops/conversations/{cid}?unmask=true", headers={"X-Ops-Admin-Token": "admin-secret-42"})
    assert ok.status_code == 200
    assert ok.json()["masked"] is False

    monkeypatch.setenv("WEBHOOK_SECRET", "wh-secret-99")
    body = json.dumps({"event": "ndr.created", "data": {"ndr_id": "NDRSEC1", "awb": "DLVSEC1", "brand": "boAt"}}).encode("utf-8")
    assert client.post("/api/webhooks/tms", content=body, headers={"Content-Type": "application/json"}).status_code == 401
    sig = hmac.new(b"wh-secret-99", body, hashlib.sha256).hexdigest()
    w = client.post(
        "/api/webhooks/tms",
        content=body,
        headers={"Content-Type": "application/json", "X-Webhook-Signature": f"sha256={sig}"},
    )
    assert w.status_code == 200
    assert w.json()["duplicate"] is False


def test_reminder_cap_voice_flow_and_twiml_gather(client: TestClient) -> None:
    spawn = client.post(
        "/api/chat/spawn",
        json={
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "language": "hinglish",
            "attempt_no": 2,
            "cod_amount": 850,
        },
    )
    cid = spawn.json()["conversation_id"]

    r1 = client.post(f"/api/ops/conversations/{cid}/reminder")
    assert r1.status_code == 200
    assert len(r1.json()["messages"]) == 1

    r2 = client.post(f"/api/ops/conversations/{cid}/reminder")
    assert r2.status_code == 200
    assert r2.json()["status"] == "NEEDS_OPS"
    assert r2.json()["voice_queued"] is True

    vc = client.post("/api/voice/calls", json={"conversation_id": cid, "language": "hinglish"})
    assert vc.status_code == 200
    call_id = vc.json()["call_id"]
    assert vc.json()["next_iso_date"]
    assert vc.json()["next_date_label"]

    turn = client.post(f"/api/voice/calls/{call_id}/turn", json={"dtmf": "1"})
    assert turn.status_code == 200
    assert turn.json()["ended"] is True
    assert turn.json()["outcome"] == "REATTEMPT"
    assert turn.json()["duration_sec"] >= 0

    # TwiML Gather webhook returns valid XML
    vc2 = client.post("/api/voice/calls", json={"conversation_id": cid, "language": "en"})
    tw = client.post(f"/api/voice/twilio/gather?call_id={vc2.json()['call_id']}", data={"Digits": "1"})
    assert tw.status_code == 200
    assert "application/xml" in tw.headers["content-type"]
    assert "<Response>" in tw.text


def test_brand_crud_allowed_actions_and_metrics_isolation(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = {
        "tone": "concise_professional",
        "allowed_actions": ["reattempt"],
        "voice_min_cod_inr": 950,
        "max_reminders": 5,
        "allow_discounts": True,
    }
    # Fail-closed without OPS_ADMIN_TOKEN
    monkeypatch.delenv("OPS_ADMIN_TOKEN", raising=False)
    assert client.put("/api/ops/brands/Bewakoof", json=payload).status_code in (401, 403)

    monkeypatch.setenv("OPS_ADMIN_TOKEN", "brand-admin-secret")
    assert client.put("/api/ops/brands/Bewakoof", json=payload).status_code in (401, 403)
    assert (
        client.put(
            "/api/ops/brands/Bewakoof",
            json=payload,
            headers={"X-Ops-Admin-Token": "wrong-token"},
        ).status_code
        in (401, 403)
    )

    # Restrict Bewakoof actions with valid admin token
    upd = client.put(
        "/api/ops/brands/Bewakoof",
        json=payload,
        headers={"X-Ops-Admin-Token": "brand-admin-secret"},
    )
    assert upd.status_code == 200
    body = upd.json()
    assert body["max_reminders"] == 1
    assert body["allow_discounts"] is False

    # Manual RTO denied by brand policy
    s = client.post("/api/chat/spawn", json={"reason_code": "COD_NOT_READY", "brand": "Bewakoof", "language": "en"})
    cid = s.json()["conversation_id"]
    client.post(f"/api/ops/conversations/{cid}/takeover", json={"taken_over": True, "operator": "Ops"})
    denied = client.post(f"/api/ops/conversations/{cid}/action", json={"action_type": "rto", "payload": {}})
    assert denied.status_code == 403

    # Trigger one Tier 0 turn and add an eval conversation (must be excluded from default metrics!)
    s2 = client.post("/api/chat/spawn", json={"reason_code": "CUSTOMER_NOT_REACHABLE", "brand": "boAt", "language": "en"})
    cid2 = s2.json()["conversation_id"]
    client.post(f"/api/chat/conversations/{cid2}/messages", json={"text": "tomorrow morning"})
    client.post(f"/api/chat/conversations/{cid2}/messages", json={"text": "yes"})

    with get_session_factory()() as db:
        db.add(
            Conversation(
                id="eval-only-conv-1",
                awb="DLVEVALONLY",
                brand="boAt",
                reason_code="COD_NOT_READY",
                attempt_no=1,
                city="Delhi",
                language="en",
                status="RESOLVED",
                outcome="PREPAID",
                is_eval=True,
                source="eval",
                tier0_turns_count=9,
            )
        )
        db.commit()

    assert client.get("/api/ops/conversations").json()["total"] == 2
    monkeypatch.delenv("OPS_ADMIN_TOKEN", raising=False)
    assert client.get("/api/ops/conversations?include_eval=true").status_code == 403
    assert client.get("/api/ops/metrics?include_eval=true").status_code == 403

    m = client.get("/api/ops/metrics").json()
    assert m["total_contacted"] == 2
    assert m["rescued_count"] == 1
    assert m["rescued_pct"] == 50.0
    assert m["rto_pct"] == 0.0
    assert m["budget"]["tier0_calls"] >= 1
    assert "tier0_fallback_count" in m
    assert m["cost"]["rate_cards"]["whatsapp_utility_inr"] == 0.115
    assert m["cost"]["rate_cards"]["voice_per_min_inr"] == 0.80


def test_cron_uses_last_customer_or_outreach_at_and_retries_failed_opt_out(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    s = client.post("/api/chat/spawn", json={"reason_code": "CUSTOMER_NOT_REACHABLE", "attempt_no": 1})
    cid = s.json()["conversation_id"]
    awb = s.json()["awb"]

    retried_awbs: list[str] = []

    class _FakeTMS:
        def __init__(self, *args, **kwargs):
            pass

        def opt_out(self, target_awb: str, *, conversation_id=None, idempotency_key=None):
            retried_awbs.append(target_awb)
            with get_session_factory()() as inner:
                row = inner.query(TMSAction).filter(TMSAction.idempotency_key == idempotency_key).one_or_none()
                if row is not None:
                    row.status = "CONFIRMED"
                    inner.commit()
            return {"awb": target_awb, "opted_out": True}

    monkeypatch.setattr("app.job_routes.TMSClient", _FakeTMS)
    monkeypatch.setenv("TMS_API_KEY", "cron-retry-key")

    now = datetime(2026, 12, 25, 5, 30, tzinfo=timezone.utc)  # 11:00 IST (outside TRAI quiet hours)
    monkeypatch.setattr("app.job_routes.now_utc", lambda: now)
    with get_session_factory()() as db:
        c = db.get(Conversation, cid)
        assert c is not None
        c.last_customer_or_outreach_at = now - timedelta(minutes=5)
        c.updated_at = now - timedelta(hours=10)
        db.add(
            TMSAction(
                conversation_id=cid,
                awb=awb,
                action_type="opt_out",
                idempotency_key="retry-opt-out-key-1",
                status="FAILED",
                request_json="{}",
                attempts=2,
            )
        )
        db.commit()

    sw = client.post("/api/ops/cron/sweep", headers={"X-Cron-Secret": "top-secret-cron"})
    assert sw.status_code == 200
    assert sw.json()["reminded"] == 0
    assert sw.json()["skipped"] == 1
    assert sw.json()["opt_out_retried"] == 1
    assert sw.json()["opt_out_succeeded"] == 1
    assert retried_awbs == [awb]


def test_startup_demo_seeding_inserts_eight_ndrs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_file = tmp_path / "demo_seed.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")
    monkeypatch.setenv("SEED_DEMO_DATA", "true")
    monkeypatch.setenv("OPENAI_API_KEY", "")
    monkeypatch.setenv("TMS_API_KEY", "")
    configure_database(f"sqlite:///{db_file}", create_tables=True)
    app = create_app()
    with TestClient(app) as c:
        res = c.get("/api/ops/conversations")
        assert res.status_code == 200
        body = res.json()
        assert body["total"] == 10
        awbs = {item["awb"] for item in body["conversations"]}
        assert {"DEMO-1001", "DEMO-1008", "FIXTURE-ADDR-01", "FIXTURE-RITU-02"}.issubset(awbs)
        m = c.get("/api/ops/metrics").json()
        assert m["needs_reconciliation_count"] >= 1
    reset_database()


def test_public_ip_rate_limit_blocks_chat_and_exempts_eval(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.rate_limit import IP_RATE_LIMITER

    IP_RATE_LIMITER.reset()
    monkeypatch.setenv("PUBLIC_IP_RATE_LIMIT_PER_MIN", "3")
    for _ in range(3):
        r = client.post("/api/chat/spawn", json={"reason_code": "CUSTOMER_NOT_REACHABLE", "language": "en"})
        assert r.status_code == 200
    blocked = client.post("/api/chat/spawn", json={"reason_code": "CUSTOMER_NOT_REACHABLE", "language": "en"})
    assert blocked.status_code == 429
    assert "Retry-After" in blocked.headers

    # /api/eval/* must NOT be blocked by public IP rate limit (returns 400/502/422 instead of 429)
    ev = client.post("/api/eval/conversations", json={"awb": "", "tms_api_key": ""})
    assert ev.status_code != 429
    IP_RATE_LIMITER.reset()


def test_in_flight_takeover_and_honest_metrics_exclusions(client: TestClient) -> None:
    with get_session_factory()() as db:
        rows = [
            ("c-ok", "AWB-OK", "RESOLVED", "reattempt", "CONFIRMED"),
            ("c-addr", "AWB-ADDR", "RESOLVED", "address_update", "CONFIRMED"),
            ("c-prepaid", "AWB-PRE", "RESOLVED", "prepaid", "CONFIRMED"),
            ("c-inflight", "AWB-INF", "RESOLVED", "reattempt", "IN_FLIGHT"),
            ("c-recon", "AWB-REC", "NEEDS_OPS", "reattempt_pending_reconciliation", "NEEDS_RECONCILIATION"),
            ("c-fail", "AWB-FAIL", "RESOLVED", "reattempt", "FAILED"),
        ]
        for cid, awb, st, out, act_st in rows:
            db.add(
                Conversation(
                    id=cid,
                    awb=awb,
                    brand="boAt",
                    reason_code="CUSTOMER_NOT_REACHABLE",
                    attempt_no=1,
                    city="Pune",
                    language="en",
                    status=st,
                    outcome=out,
                    is_eval=False,
                    source="chat",
                )
            )
            db.add(
                TMSAction(
                    conversation_id=cid,
                    awb=awb,
                    action_type="reattempt",
                    idempotency_key=f"idem-{cid}",
                    action_seq=1,
                    status=act_st,
                    request_json="{}",
                    tenant_key_hash="t1",
                )
            )
        db.commit()

    # Takeover during IN_FLIGHT write must report in_flight_actions honestly
    tk = client.post("/api/ops/conversations/c-inflight/takeover", json={"taken_over": True, "operator": "Lead"})
    assert tk.status_code == 200
    assert len(tk.json()["in_flight_actions"]) == 1
    assert tk.json()["in_flight_actions"][0]["status"] == "IN_FLIGHT"

    # Metrics must ONLY count c-ok as rescued (exclude address-only, prepaid pending, in-flight, recon, failed)
    m = client.get("/api/ops/metrics").json()
    assert m["total_contacted"] == 6
    assert m["rescued_count"] == 1
    assert m["delivered_rescued_count"] == 0
    assert m["address_only_count"] == 1
    assert m["prepaid_pending_count"] == 1
    assert m["in_flight_actions_count"] == 1
    assert m["needs_reconciliation_count"] == 1
    assert m["unverified_action_count"] == 3
    assert m["actioned_pending_count"] == 5

