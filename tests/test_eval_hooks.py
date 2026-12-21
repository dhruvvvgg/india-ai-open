"""Tests for gated evaluation hooks, encrypted key persistence, and stateless turn execution."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))

from app.db import Conversation, TMSAction, configure_database, get_session_factory, reset_database
from app.main import create_app
from app.tms_client import TMSClient


def _build_mock_tms_state() -> tuple[dict[str, dict], httpx.MockTransport]:
    state: dict[str, dict] = {
        "DLVTEST100": {
            "ndr_id": "NDR100",
            "awb": "DLVTEST100",
            "brand": "Bewakoof",
            "reason_code": "ADDRESS_ISSUE",
            "courier_remark": "Pincode mismatch",
            "attempt_no": 2,
            "attempted_at": "2026-12-21T10:00:00Z",
            "payment_mode": "COD",
            "cod_amount": 899,
            "status": "NDR",
            "opted_out": False,
            "next_attempt": None,
            "payment_link": None,
            "customer": {"name": "Riya Singh", "phone": "9876501234", "preferred_language": "en"},
            "address": {"line1": "12 MG Road", "landmark": "Metro", "city": "Pune", "pincode": "411001"},
            "timeline": [],
        },
        "DLVTEST200": {
            "ndr_id": "NDR200",
            "awb": "DLVTEST200",
            "brand": "Snitch",
            "reason_code": "COD_NOT_READY",
            "courier_remark": "Customer did not have cash",
            "attempt_no": 1,
            "attempted_at": "2026-12-21T10:00:00Z",
            "payment_mode": "COD",
            "cod_amount": 1200,
            "status": "NDR",
            "opted_out": False,
            "next_attempt": None,
            "payment_link": None,
            "customer": {"name": "Arjun Nair", "phone": "9123456780", "preferred_language": "en"},
            "address": {"line1": "44 Indiranagar", "landmark": "Park", "city": "Bengaluru", "pincode": "560038"},
            "timeline": [],
        },
        "DLVTEST300": {
            "ndr_id": "NDR300",
            "awb": "DLVTEST300",
            "brand": "Plum",
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "courier_remark": "Phone switched off, no answer at door",
            "attempt_no": 2,
            "attempted_at": "2026-12-21T10:00:00Z",
            "payment_mode": "COD",
            "cod_amount": 650,
            "status": "NDR",
            "opted_out": False,
            "next_attempt": None,
            "payment_link": None,
            "customer": {"name": "Neha Verma", "phone": "9988776655", "preferred_language": "en"},
            "address": {"line1": "9 Park Street", "landmark": "Mall", "city": "Mumbai", "pincode": "400021"},
            "timeline": [],
        },
    }

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" and path == "/v1/ndr":
            awb = request.url.params.get("awb")
            rows = [v for k, v in state.items() if awb is None or k == awb]
            return httpx.Response(200, json={"data": rows, "next_page": None})
        if request.method == "GET" and path.startswith("/v1/shipments/"):
            awb = path.split("/")[-1]
            if awb not in state:
                return httpx.Response(404, json={"error": "NOT_FOUND"})
            return httpx.Response(200, json=state[awb])
        if request.method == "GET" and path.startswith("/v1/pincodes/"):
            pin = path.split("/")[-1]
            serviceable = len(pin) == 6 and pin.isdigit() and pin != "999999"
            return httpx.Response(200, json={"pincode": pin, "serviceable": serviceable, "city": "Pune"})
        if request.method == "POST" and path.startswith("/v1/shipments/"):
            parts = path.split("/")
            awb = parts[3]
            action = parts[4]
            body = json.loads(request.content.decode("utf-8") or "{}")
            ship = state[awb]
            if action == "address":
                ship["address"] = body
                ship["timeline"].append({"event": "ADDRESS_UPDATED", "detail": body.get("pincode")})
                return httpx.Response(200, json=ship)
            if action == "payment-mode":
                ship["payment_mode"] = "PREPAID_PENDING"
                ship["payment_link"] = f"https://pay.dellivery.example/{awb}"
                ship["timeline"].append({"event": "PAYMENT_LINK_SENT", "detail": ship["payment_link"]})
                return httpx.Response(200, json=ship)
            if action == "reattempt":
                ship["next_attempt"] = {"date": body.get("date"), "slot": body.get("slot")}
                return httpx.Response(200, json=ship)
            if action == "rto":
                ship["status"] = "RTO_CONFIRMED"
                return httpx.Response(200, json=ship)
            if action == "opt-out":
                ship["opted_out"] = True
                return httpx.Response(200, json=ship)
        return httpx.Response(404, json={"error": "NOT_FOUND"})

    return state, httpx.MockTransport(handler)


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "eval_test.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")
    monkeypatch.setenv("ENABLE_EVAL_HOOKS", "true")
    monkeypatch.setenv("EVAL_KEY_SECRET", "test-fernet-secret-key-123456")
    monkeypatch.setenv("OPENAI_API_KEY", "")
    monkeypatch.setenv("TMS_API_KEY", "")
    configure_database(f"sqlite:///{db_file}", create_tables=True)
    yield db_file
    reset_database()


def test_eval_hooks_disabled_returns_404(isolated_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ENABLE_EVAL_HOOKS", "false")
    app = create_app()
    client = TestClient(app)
    r1 = client.post("/api/eval/conversations", json={"awb": "DLVTEST100", "tms_api_key": "secret-key"})
    assert r1.status_code == 404
    r2 = client.post("/api/eval/conversations/abc123/messages", json={"text": "Hello"})
    assert r2.status_code == 404


def test_eval_hook_contract_and_encrypted_key_persistence(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state, transport = _build_mock_tms_state()
    raw_secret_key = "eval-tenant-key-super-secret-xyz"

    def _patched_tms_factory(*args, **kwargs):
        kwargs["transport"] = transport
        return TMSClient(*args, **kwargs)

    monkeypatch.setattr("app.eval_routes.TMSClient", _patched_tms_factory)

    app = create_app()
    http = TestClient(app)

    start_resp = http.post(
        "/api/eval/conversations",
        json={"awb": "DLVTEST100", "tms_api_key": raw_secret_key},
    )
    assert start_resp.status_code == 200, start_resp.text
    start_data = start_resp.json()
    assert set(start_data.keys()) == {"conversation_id", "messages"}
    assert len(start_data["messages"]) >= 1
    assert raw_secret_key not in start_resp.text
    convo_id = start_data["conversation_id"]

    # Confirm key is encrypted at rest and never stored in plaintext
    with get_session_factory()() as db:
        conv = db.get(Conversation, convo_id)
        assert conv is not None
        assert conv.is_eval is True
        assert conv.tms_api_key_enc is not None
        assert conv.tms_api_key_enc.startswith("enc:v1:")
        assert raw_secret_key not in conv.tms_api_key_enc

    # Simulate fresh stateless app instance reading DB only
    fresh_http = TestClient(create_app())

    # 1) Malformed 5-digit pincode rejected politely
    t1 = fresh_http.post(
        f"/api/eval/conversations/{convo_id}/messages",
        json={"text": "The address is wrong. It is Flat 302, Shanti Apartments, near SBI ATM, pincode 41102"},
    )
    assert t1.status_code == 200
    assert set(t1.json().keys()) == {"messages"}
    assert "41102" in t1.json()["messages"][0]["text"] or "6" in t1.json()["messages"][0]["text"]
    assert state["DLVTEST100"]["address"]["pincode"] == "411001"

    # 2) Valid 6-digit pincode accepted for confirmation
    t2 = fresh_http.post(
        f"/api/eval/conversations/{convo_id}/messages",
        json={"text": "Sorry, it is 411021"},
    )
    assert t2.status_code == 200
    assert state["DLVTEST100"]["address"]["pincode"] == "411001"

    # 3) Confirm triggers synchronous TMS /address write-back
    t3 = fresh_http.post(
        f"/api/eval/conversations/{convo_id}/messages",
        json={"text": "Yes, correct"},
    )
    assert t3.status_code == 200
    assert state["DLVTEST100"]["address"]["pincode"] == "411021"

    with get_session_factory()() as db:
        actions = db.query(TMSAction).filter(TMSAction.conversation_id == convo_id).all()
        assert len(actions) >= 1
        assert actions[0].status in ("CONFIRMED", "RECONCILED")


def test_eval_prepaid_echoes_exact_payment_link_and_cron_skips_eval(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state, transport = _build_mock_tms_state()

    def _patched_tms_factory(*args, **kwargs):
        kwargs["transport"] = transport
        return TMSClient(*args, **kwargs)

    monkeypatch.setattr("app.eval_routes.TMSClient", _patched_tms_factory)
    http = TestClient(create_app())

    start_resp = http.post(
        "/api/eval/conversations",
        json={"awb": "DLVTEST200", "tms_api_key": "prepaid-tenant-key"},
    )
    assert start_resp.status_code == 200
    convo_id = start_resp.json()["conversation_id"]

    t1 = http.post(
        f"/api/eval/conversations/{convo_id}/messages",
        json={"text": "I do not have cash. Can I pay online instead?"},
    )
    assert t1.status_code == 200
    t2 = http.post(
        f"/api/eval/conversations/{convo_id}/messages",
        json={"text": "Yes, correct"},
    )
    assert t2.status_code == 200
    reply_text = " ".join(m["text"] for m in t2.json()["messages"])
    expected_link = "https://pay.dellivery.example/DLVTEST200"
    assert expected_link in reply_text
    assert state["DLVTEST200"]["payment_mode"] == "PREPAID_PENDING"

    # Background cron sweep must NEVER touch eval conversations
    sweep = http.post("/api/ops/cron/sweep?force=true")
    assert sweep.status_code == 200
    assert sweep.json()["scanned"] == 0


def test_eval_opt_out_calls_tms_and_blocks_followup(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state, transport = _build_mock_tms_state()

    def _patched_tms_factory(*args, **kwargs):
        kwargs["transport"] = transport
        return TMSClient(*args, **kwargs)

    monkeypatch.setattr("app.eval_routes.TMSClient", _patched_tms_factory)
    http = TestClient(create_app())

    start_resp = http.post(
        "/api/eval/conversations",
        json={"awb": "DLVTEST300", "tms_api_key": "optout-tenant-key"},
    )
    assert start_resp.status_code == 200
    convo_id = start_resp.json()["conversation_id"]

    t1 = http.post(f"/api/eval/conversations/{convo_id}/messages", json={"text": "STOP"})
    assert t1.status_code == 200
    assert len(t1.json()["messages"]) == 1
    assert state["DLVTEST300"]["opted_out"] is True

    t2 = http.post(f"/api/eval/conversations/{convo_id}/messages", json={"text": "Hello?"})
    assert t2.status_code == 200
    assert t2.json()["messages"] == []
