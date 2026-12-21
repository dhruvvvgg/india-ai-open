"""End-to-end FastAPI tests covering health, ops, chat, voice, brands, webhooks, metrics, and SPA routing."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))

from app.db import configure_database, reset_database
from app.main import create_app


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    db_file = tmp_path / "api_test.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")
    monkeypatch.setenv("OPENAI_API_KEY", "")
    monkeypatch.setenv("TMS_API_KEY", "")
    monkeypatch.setenv("ENABLE_EVAL_HOOKS", "true")
    monkeypatch.setenv("CRON_SECRET", "top-secret-cron")
    configure_database(f"sqlite:///{db_file}", create_tables=True)
    app = create_app()
    with TestClient(app) as c:
        yield c
    reset_database()


def test_health_and_api_404_guard(client: TestClient) -> None:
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


def test_static_export_routes_return_200(client: TestClient) -> None:
    web_out = ROOT / "web" / "out"
    if not web_out.is_dir():
        pytest.skip("web/out not built yet")
    for route in ("/", "/chat", "/chat/", "/brands", "/brands/", "/analytics", "/analytics/"):
        resp = client.get(route)
        assert resp.status_code == 200, f"Route {route} returned {resp.status_code}"
        assert "text/html" in resp.headers["content-type"]


def test_chat_spawn_demo_takeover_and_manual_action(client: TestClient) -> None:
    spawn = client.post(
        "/api/chat/spawn",
        json={
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "language": "en",
            "brand": "Bewakoof",
            "city": "Bengaluru",
            "attempt_no": 2,
            "cod_amount": 999,
        },
    )
    assert spawn.status_code == 200
    sdata = spawn.json()
    assert sdata["is_demo"] is True
    cid = sdata["conversation_id"]
    assert len(sdata["messages"]) >= 1

    # Operator reply blocked until takeover
    blocked = client.post(f"/api/ops/conversations/{cid}/reply", json={"text": "Hi from desk"})
    assert blocked.status_code == 409

    # Detail masked by default, unmasked on query param
    detail_masked = client.get(f"/api/ops/conversations/{cid}")
    assert detail_masked.status_code == 200
    assert detail_masked.json()["masked"] is True
    assert "9876543210" not in detail_masked.json()["customer_phone"]

    detail_unmasked = client.get(f"/api/ops/conversations/{cid}?unmask=true")
    assert detail_unmasked.status_code == 200
    assert detail_unmasked.json()["masked"] is False
    assert detail_unmasked.json()["customer_phone"] == "9876543210"

    # Enable takeover -> AI sends zero replies
    tk = client.post(
        f"/api/ops/conversations/{cid}/takeover",
        json={"taken_over": True, "operator": "Ritu Ops"},
    )
    assert tk.status_code == 200
    assert tk.json()["taken_over"] is True

    ai_paused = client.post(f"/api/chat/conversations/{cid}/messages", json={"text": "Tomorrow morning"})
    assert ai_paused.status_code == 200
    assert ai_paused.json()["messages"] == []

    # Operator reply succeeds
    op_msg = client.post(
        f"/api/ops/conversations/{cid}/reply",
        json={"text": "We have noted your request.", "operator": "Ritu Ops"},
    )
    assert op_msg.status_code == 200
    assert op_msg.json()["role"] == "operator"

    # Manual ops prepaid action records outbox row and payment link
    act = client.post(
        f"/api/ops/conversations/{cid}/action",
        json={"action_type": "prepaid", "payload": {}},
    )
    assert act.status_code == 200
    assert act.json()["outcome"] == "prepaid"
    assert "https://pay.dellivery.example/" in act.json()["payment_link"]

    detail_after = client.get(f"/api/ops/conversations/{cid}")
    assert len(detail_after.json()["tms_actions"]) >= 1


def test_reminder_cap_and_voice_call_flow(client: TestClient) -> None:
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

    # First reminder sends 1 message
    r1 = client.post(f"/api/ops/conversations/{cid}/reminder")
    assert r1.status_code == 200
    assert len(r1.json()["messages"]) == 1

    # Second reminder escalates to ops and queues voice for attempt_no=2
    r2 = client.post(f"/api/ops/conversations/{cid}/reminder")
    assert r2.status_code == 200
    assert r2.json()["status"] == "NEEDS_OPS"
    assert r2.json()["voice_queued"] is True

    # Start voice call & submit DTMF 1
    vc = client.post("/api/voice/calls", json={"conversation_id": cid, "language": "hinglish"})
    assert vc.status_code == 200
    call_id = vc.json()["call_id"]
    assert vc.json()["spoken_script"]

    turn = client.post(f"/api/voice/calls/{call_id}/turn", json={"dtmf": "1"})
    assert turn.status_code == 200
    assert turn.json()["ended"] is True
    assert turn.json()["agent_text"]

    fetched = client.get(f"/api/voice/calls/{call_id}")
    assert fetched.status_code == 200
    assert fetched.json()["status"] == "COMPLETED"
    assert len(fetched.json()["transcript"]) >= 3


def test_brand_crud_and_policy_clamps(client: TestClient) -> None:
    res = client.get("/api/ops/brands")
    assert res.status_code == 200
    brands = res.json()["brands"]
    assert len(brands) >= 11
    names = {b["brand"] for b in brands}
    assert "default" in names
    assert "Bewakoof" in names
    assert "The Souled Store" in names

    upd = client.put(
        "/api/ops/brands/Bewakoof",
        json={
            "tone": "concise_professional",
            "voice_min_cod_inr": 950,
            "max_reminders": 5,
            "allow_discounts": True,
        },
    )
    assert upd.status_code == 200
    body = upd.json()
    assert body["tone"] == "concise_professional"
    assert body["voice_min_cod_inr"] == 950
    assert body["max_reminders"] == 1
    assert body["allow_discounts"] is False

    again = client.get("/api/ops/brands")
    bew = [b for b in again.json()["brands"] if b["brand"] == "Bewakoof"][0]
    assert bew["tone"] == "concise_professional"
    assert bew["voice_min_cod_inr"] == 950


def test_webhook_dedupe_metrics_and_cron_auth(client: TestClient) -> None:
    payload = {
        "event": "ndr.created",
        "data": {
            "ndr_id": "NDRWH001",
            "awb": "DLVWH001",
            "brand": "boAt",
            "reason_code": "COD_NOT_READY",
            "attempt_no": 2,
            "cod_amount": 1199,
            "customer": {"name": "Sam", "phone": "9876543219", "preferred_language": "en"},
            "address": {"line1": "10 Main Rd", "city": "Delhi", "pincode": "110016"},
        },
    }
    w1 = client.post("/api/webhooks/tms", json=payload)
    assert w1.status_code == 200
    assert w1.json()["duplicate"] is False

    w2 = client.post("/api/webhooks/tms", json=payload)
    assert w2.status_code == 200
    assert w2.json()["duplicate"] is True

    # Cron secret guard
    unauth = client.post("/api/ops/cron/sweep")
    assert unauth.status_code == 401
    authed = client.post("/api/ops/cron/sweep", headers={"X-Cron-Secret": "top-secret-cron"})
    assert authed.status_code == 200

    # Filter & urgency sort
    listing = client.get("/api/ops/conversations?brand=boAt&attempt_no=2")
    assert listing.status_code == 200
    assert listing.json()["total"] == 1
    assert listing.json()["conversations"][0]["awb"] == "DLVWH001"

    # Metrics structure separates measured LLM cost from rate cards
    m = client.get("/api/ops/metrics")
    assert m.status_code == 200
    md = m.json()
    assert md["total_contacted"] >= 1
    assert "measured_llm_usd" in md["cost"]
    assert md["cost"]["rate_cards"]["whatsapp_utility_inr"] == 0.115
    assert md["cost"]["rate_cards"]["voice_per_min_inr"] == 0.80
