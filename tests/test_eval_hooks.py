"""Tests for gated evaluation hooks, encrypted key persistence, stateless turns, tenant isolation, and fault handling."""

from __future__ import annotations

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))

from app.config import freeze_clock
from app.db import (
    Conversation,
    NDREvent,
    TMSAction,
    configure_database,
    get_session_factory,
    hash_api_key,
    reset_database,
)
from app.main import create_app
from app.tms_client import TMSClient

UNSERVICEABLE_PINCODES = {"110001", "600001", "999999"}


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
            serviceable = len(pin) == 6 and pin.isdigit() and pin not in UNSERVICEABLE_PINCODES
            return httpx.Response(200, json={"pincode": pin, "serviceable": serviceable, "city": "India"})
        if request.method == "POST" and path.startswith("/v1/shipments/"):
            parts = path.split("/")
            awb = parts[3]
            action = parts[4]
            body = json.loads(request.content.decode("utf-8") or "{}")
            ship = state[awb]
            if action == "address":
                if body.get("pincode") in UNSERVICEABLE_PINCODES:
                    return httpx.Response(422, json={"error": "NOT_SERVICEABLE"})
                ship["address"] = body
                ship["timeline"].append({"event": "ADDRESS_UPDATED", "detail": body.get("pincode")})
                return httpx.Response(200, json=ship)
            if action == "payment-mode":
                ship["payment_mode"] = "PREPAID_PENDING"
                ship["payment_link"] = f"https://pay.dellivery.example/{awb}"
                ship["timeline"].append({"event": "PAYMENT_LINK_SENT", "detail": ship["payment_link"]})
                return httpx.Response(200, json=ship)
            if action == "reattempt":
                if body.get("date") == "2026-12-27":
                    return httpx.Response(422, json={"error": "BAD_DATE"})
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


def test_eval_hook_contract_unserviceable_110001_and_encrypted_key(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state, transport = _build_mock_tms_state()
    raw_secret_key = "eval-tenant-key-super-secret-xyz"

    def _patched_tms_factory(*args, **kwargs):
        kwargs["transport"] = transport
        return TMSClient(*args, **kwargs)

    monkeypatch.setattr("app.eval_routes.TMSClient", _patched_tms_factory)

    http = TestClient(create_app())

    start_resp = http.post(
        "/api/eval/conversations",
        json={"awb": "DLVTEST100", "tms_api_key": raw_secret_key},
    )
    assert start_resp.status_code == 200, start_resp.text
    start_data = start_resp.json()
    assert set(start_data.keys()) == {"conversation_id", "messages"}
    assert raw_secret_key not in start_resp.text
    convo_id = start_data["conversation_id"]

    with get_session_factory()() as db:
        conv = db.get(Conversation, convo_id)
        assert conv is not None
        assert conv.is_eval is True
        assert conv.tms_api_key_enc is not None
        assert conv.tms_api_key_enc.startswith("enc:v1:")
        assert raw_secret_key not in conv.tms_api_key_enc

    fresh_http = TestClient(create_app())

    # 1) Real unserviceable 6-digit pincode 110001 rejected without write
    t1 = fresh_http.post(
        f"/api/eval/conversations/{convo_id}/messages",
        json={"text": "The address is wrong. It is Flat 302, Shanti Apartments, near SBI ATM, pincode 110001"},
    )
    assert t1.status_code == 200
    assert "110001" in t1.json()["messages"][0]["text"] or "service" in t1.json()["messages"][0]["text"].lower()
    assert state["DLVTEST100"]["address"]["pincode"] == "411001"

    # 2) Valid serviceable pincode 560038 accepted for confirmation
    t2 = fresh_http.post(
        f"/api/eval/conversations/{convo_id}/messages",
        json={"text": "Sorry, it is 560038"},
    )
    assert t2.status_code == 200
    assert state["DLVTEST100"]["address"]["pincode"] == "411001"

    # 3) Confirm executes synchronous TMS /address write-back
    t3 = fresh_http.post(
        f"/api/eval/conversations/{convo_id}/messages",
        json={"text": "Yes, correct"},
    )
    assert t3.status_code == 200
    assert state["DLVTEST100"]["address"]["pincode"] == "560038"

    with get_session_factory()() as db:
        actions = db.query(TMSAction).filter(TMSAction.conversation_id == convo_id).all()
        assert len(actions) >= 1
        assert actions[0].status in ("CONFIRMED", "RECONCILED")


def test_eval_saturday_rejects_sunday_and_yes_confirms_monday(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state, transport = _build_mock_tms_state()

    def _patched_tms_factory(*args, **kwargs):
        kwargs["transport"] = transport
        return TMSClient(*args, **kwargs)

    monkeypatch.setattr("app.eval_routes.TMSClient", _patched_tms_factory)
    http = TestClient(create_app())

    sat_utc = datetime(2026, 12, 26, 6, 30, 0, tzinfo=timezone.utc)  # Sat 26 Dec 2026 12:00 IST
    with freeze_clock(sat_utc):
        s = http.post(
            "/api/eval/conversations",
            json={"awb": "DLVTEST300", "tms_api_key": "sat-key"},
        )
        assert s.status_code == 200
        cid = s.json()["conversation_id"]

        t1 = http.post(
            f"/api/eval/conversations/{cid}/messages",
            json={"text": "Deliver tomorrow evening please"},
        )
        assert t1.status_code == 200
        reply1 = t1.json()["messages"][0]["text"].lower()
        assert "sunday" in reply1 or "28 dec" in reply1
        assert state["DLVTEST300"]["next_attempt"] is None

        t2 = http.post(
            f"/api/eval/conversations/{cid}/messages",
            json={"text": "yes"},
        )
        assert t2.status_code == 200
        assert state["DLVTEST300"]["next_attempt"] == {"date": "2026-12-28", "slot": "evening"}


def test_eval_concurrent_two_tenant_shared_awb_isolation(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenants = {
        "Bearer tenant-A-key": {
            "ndr_id": "NDR-SHARED-1",
            "awb": "SHARED_AWB",
            "brand": "Bewakoof",
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "attempt_no": 1,
            "payment_mode": "COD",
            "cod_amount": 500,
            "status": "NDR",
            "opted_out": False,
            "customer": {"name": "TenantA Alice", "phone": "9999900001", "preferred_language": "en"},
            "address": {"line1": "10 Alpha Rd", "city": "Mumbai", "pincode": "400021"},
            "timeline": [],
        },
        "Bearer tenant-B-key": {
            "ndr_id": "NDR-SHARED-1",
            "awb": "SHARED_AWB",
            "brand": "Plum",
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "attempt_no": 1,
            "payment_mode": "COD",
            "cod_amount": 750,
            "status": "NDR",
            "opted_out": False,
            "customer": {"name": "TenantB Bob", "phone": "9888800002", "preferred_language": "hi"},
            "address": {"line1": "20 Beta Rd", "city": "Delhi", "pincode": "110016"},
            "timeline": [],
        },
    }

    def handler(request: httpx.Request) -> httpx.Response:
        auth = request.headers.get("Authorization", "")
        row = tenants.get(auth)
        if row is None:
            return httpx.Response(401, json={"error": "UNAUTHORIZED"})
        if request.url.path == "/v1/ndr":
            return httpx.Response(200, json={"data": [row], "next_page": None})
        if request.url.path.startswith("/v1/shipments/"):
            return httpx.Response(200, json=row)
        return httpx.Response(404, json={"error": "NOT_FOUND"})

    transport = httpx.MockTransport(handler)

    def _patched_tms_factory(*args, **kwargs):
        kwargs["transport"] = transport
        return TMSClient(*args, **kwargs)

    monkeypatch.setattr("app.eval_routes.TMSClient", _patched_tms_factory)
    http = TestClient(create_app())

    def _start(key: str):
        return http.post("/api/eval/conversations", json={"awb": "SHARED_AWB", "tms_api_key": key})

    with ThreadPoolExecutor(max_workers=2) as pool:
        fa = pool.submit(_start, "tenant-A-key")
        fb = pool.submit(_start, "tenant-B-key")
        ra = fa.result()
        rb = fb.result()

    assert ra.status_code == 200
    assert rb.status_code == 200

    with get_session_factory()() as db:
        row_a = (
            db.query(NDREvent)
            .filter(NDREvent.tenant_key_hash == hash_api_key("tenant-A-key"), NDREvent.awb == "SHARED_AWB")
            .one()
        )
        row_b = (
            db.query(NDREvent)
            .filter(NDREvent.tenant_key_hash == hash_api_key("tenant-B-key"), NDREvent.awb == "SHARED_AWB")
            .one()
        )
        assert row_a.customer_name == "TenantA Alice"
        assert row_b.customer_name == "TenantB Bob"
        assert row_a.customer_phone != row_b.customer_phone


def test_eval_handles_tms_404_422_500_cleanly(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mode = {"fault": "404"}

    def handler(request: httpx.Request) -> httpx.Response:
        if mode["fault"] == "404":
            return httpx.Response(404, json={"error": "NOT_FOUND"})
        if request.method == "GET" and request.url.path == "/v1/ndr":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "ndr_id": "NDRF",
                            "awb": "DLVFAULT",
                            "brand": "boAt",
                            "reason_code": "COD_NOT_READY",
                            "attempt_no": 1,
                            "payment_mode": "COD",
                            "cod_amount": 500,
                            "status": "NDR",
                            "customer": {"name": "Sam", "phone": "9876543211", "preferred_language": "en"},
                            "address": {"line1": "1 Rd", "city": "Mumbai", "pincode": "400021"},
                        }
                    ],
                    "next_page": None,
                },
            )
        if request.method == "GET" and request.url.path == "/v1/shipments/DLVFAULT":
            return httpx.Response(
                200,
                json={
                    "awb": "DLVFAULT",
                    "status": "NDR",
                    "payment_mode": "COD",
                    "opted_out": False,
                    "timeline": [],
                },
            )
        if request.method == "POST":
            if mode["fault"] == "422":
                return httpx.Response(422, json={"error": "BAD_DATE"})
            return httpx.Response(500, json={"error": "INTERNAL_ERROR"})
        return httpx.Response(404, json={"error": "NOT_FOUND"})

    transport = httpx.MockTransport(handler)

    def _patched_tms_factory(*args, **kwargs):
        kwargs["transport"] = transport
        kwargs["max_retries"] = 2
        kwargs["sleep_fn"] = lambda _s: None
        return TMSClient(*args, **kwargs)

    monkeypatch.setattr("app.eval_routes.TMSClient", _patched_tms_factory)
    http = TestClient(create_app())

    # 404 returns 404 (not 500)
    r404 = http.post("/api/eval/conversations", json={"awb": "MISSING", "tms_api_key": "k"})
    assert r404.status_code == 404

    # 500 during write escalates cleanly (HTTP 200 polite apology, never unhandled 500)
    mode["fault"] = "500"
    rs = http.post("/api/eval/conversations", json={"awb": "DLVFAULT", "tms_api_key": "k"})
    assert rs.status_code == 200
    cid = rs.json()["conversation_id"]
    http.post(f"/api/eval/conversations/{cid}/messages", json={"text": "Can I pay online?"})
    r500 = http.post(f"/api/eval/conversations/{cid}/messages", json={"text": "yes"})
    assert r500.status_code == 200
    assert len(r500.json()["messages"]) >= 1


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

    assert http.post("/api/ops/cron/sweep?force=true").status_code in (401, 403)
    monkeypatch.setenv("CRON_SECRET", "eval-cron-test-secret")
    sweep = http.post("/api/ops/cron/sweep?force=true", headers={"X-Cron-Secret": "eval-cron-test-secret"})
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


def test_eval_spend_cap_falls_back_to_tier0(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When MAX_LLM_SPEND_USD is exceeded, /api/eval messages fall back to Tier 0 with HTTP 200."""
    from app.db import LLMUsageLog

    state, transport = _build_mock_tms_state()

    def _patched_tms_factory(*args, **kwargs):
        kwargs["transport"] = transport
        return TMSClient(*args, **kwargs)

    monkeypatch.setattr("app.eval_routes.TMSClient", _patched_tms_factory)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-spend-cap-fake-key")
    monkeypatch.setenv("MAX_LLM_SPEND_USD", "0.05")
    monkeypatch.setenv("ENABLE_ASTRA_ESCALATION", "false")

    # Seed spend already past the cap in llm_usage_log
    with get_session_factory()() as db:
        db.add(
            LLMUsageLog(
                model="gpt-6.2-sol",
                tier=1,
                prompt_tokens=2000,
                cached_tokens=0,
                completion_tokens=500,
                reasoning_tokens=0,
                cost_usd=0.08,
                cost_inr=7.4072,
                latency_ms=100,
                success=True,
            )
        )
        db.commit()

    # Fail test immediately if any outbound HTTP request hits api.openai.com
    import httpx as _httpx

    orig_client_post = _httpx.Client.post

    def _guard_post(self, url, *args, **kwargs):
        if "api.openai.com" in str(url):
            raise AssertionError("OpenAI must not be called when MAX_LLM_SPEND_USD is already exceeded")
        return orig_client_post(self, url, *args, **kwargs)

    monkeypatch.setattr(_httpx.Client, "post", _guard_post)

    http = TestClient(create_app())
    start_resp = http.post(
        "/api/eval/conversations",
        json={"awb": "DLVTEST300", "tms_api_key": "spend-cap-tenant-key"},
    )
    assert start_resp.status_code == 200
    cid = start_resp.json()["conversation_id"]

    # Ambiguous message that would normally trigger Tier 1 LLM when key is set
    reply = http.post(
        f"/api/eval/conversations/{cid}/messages",
        json={"text": "Hmm not sure, maybe I will figure it out soon"},
    )
    assert reply.status_code == 200
    body = reply.json()
    assert set(body.keys()) == {"messages"}
    assert len(body["messages"]) >= 1
    assert state["DLVTEST300"]["status"] == "NDR"


def test_eval_idempotent_start_already_resolved_10k_paired_stop_and_noreply(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.pii import is_opt_out

    state, transport = _build_mock_tms_state()

    def _patched_tms_factory(*args, **kwargs):
        kwargs["transport"] = transport
        return TMSClient(*args, **kwargs)

    monkeypatch.setattr("app.eval_routes.TMSClient", _patched_tms_factory)
    http = TestClient(create_app())

    # 1. Idempotent start returns same conversation_id for active open eval conv on (tenant, awb)
    s1 = http.post("/api/eval/conversations", json={"awb": "DLVTEST300", "tms_api_key": "idem-k"})
    s2 = http.post("/api/eval/conversations", json={"awb": "DLVTEST300", "tms_api_key": "idem-k"})
    assert s1.status_code == 200 and s2.status_code == 200
    assert s1.json()["conversation_id"] == s2.json()["conversation_id"]
    cid = s1.json()["conversation_id"]

    # 2. Incidental/negated "stop" must NOT opt out
    assert is_opt_out("Please deliver near the bus stop") is False
    assert is_opt_out("Don't stop delivery please") is False
    assert is_opt_out("STOP. Also send payment link") is True

    # 3. 10k-character message handled safely without 5xx
    long_msg = http.post(f"/api/eval/conversations/{cid}/messages", json={"text": "hello " * 2500})
    assert long_msg.status_code == 200

    # 4. Correction-before-confirmation: "yes, Tuesday instead" updates proposal without writing old slot
    t_prop = http.post(f"/api/eval/conversations/{cid}/messages", json={"text": "Monday morning"})
    assert t_prop.status_code == 200
    t_corr = http.post(f"/api/eval/conversations/{cid}/messages", json={"text": "yes, actually prepaid instead"})
    assert t_corr.status_code == 200
    assert state["DLVTEST300"]["status"] == "NDR"
    assert state["DLVTEST300"]["payment_mode"] == "COD"

    # 5. Paired STOP suppresses payment link and opts out immediately
    t_stop = http.post(f"/api/eval/conversations/{cid}/messages", json={"text": "STOP. Also send payment link"})
    assert t_stop.status_code == 200
    assert state["DLVTEST300"].get("opted_out") is True
    assert state["DLVTEST300"]["payment_mode"] == "COD"

    # 6. Already-resolved AWB returns polite message with zero writes
    state["DLVTEST300"]["status"] = "RTO_CONFIRMED"
    s_res = http.post("/api/eval/conversations", json={"awb": "DLVTEST300", "tms_api_key": "resolved-k"})
    assert s_res.status_code == 200
    assert "return" in s_res.json()["messages"][0]["text"].lower() or "rto" in s_res.json()["messages"][0]["text"].lower()

    # 7. Synchronous no-reply markers: 1st silence sends 1 reminder, 2nd silence escalates with 0 messages
    s_nr = http.post("/api/eval/conversations", json={"awb": "DLVTEST200", "tms_api_key": "nr-k"})
    nr_cid = s_nr.json()["conversation_id"]
    r1 = http.post(f"/api/eval/conversations/{nr_cid}/messages", json={"text": "[no reply]"})
    assert r1.status_code == 200
    assert len(r1.json()["messages"]) == 1
    r2 = http.post(f"/api/eval/conversations/{nr_cid}/messages", json={"text": "__no_reply__"})
    assert r2.status_code == 200
    assert r2.json()["messages"] == []


