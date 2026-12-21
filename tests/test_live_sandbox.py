"""Live end-to-end verification suite against the real TMS sandbox.

Runs only when RUN_LIVE_TMS=1 so offline `pytest -v` collects zero live tests
and reports zero skipped tests.

Usage:
    RUN_LIVE_TMS=1 pytest tests/test_live_sandbox.py -v
    RUN_LIVE_TMS=1 python3 tests/test_live_sandbox.py
    LIVE_BASE_URL=http://127.0.0.1:8000 RUN_LIVE_TMS=1 pytest tests/test_live_sandbox.py -v

Never logs, writes, or commits sandbox API keys.
"""

from __future__ import annotations

import os
import socket
import sys
import tempfile
import threading
import time
from typing import Any

import httpx

TMS_BASE_URL = os.getenv("TMS_BASE_URL", "https://d2fx6o52qv8n2b.cloudfront.net").rstrip("/")


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _tms_request_with_retry(
    client: httpx.Client,
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    json_body: dict[str, Any] | None = None,
    max_attempts: int = 6,
) -> httpx.Response:
    """Retry transient 429/5xx/network errors injected by the TMS sandbox."""
    last_exc: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            resp = client.request(method, path, headers=headers, json=json_body, timeout=20.0)
            if resp.status_code == 429:
                retry_after = float(resp.headers.get("Retry-After", "2.5"))
                time.sleep(max(retry_after, 1.0))
                continue
            if resp.status_code >= 500:
                time.sleep(min(0.5 * (2 ** (attempt - 1)), 4.0))
                continue
            return resp
        except httpx.HTTPError as exc:
            last_exc = exc
            time.sleep(min(0.5 * (2 ** (attempt - 1)), 4.0))
    if last_exc is not None:
        raise last_exc
    raise RuntimeError(f"TMS request exhausted retries: {method} {path}")


class LiveSandboxContext:
    """Manages one ephemeral TMS tenant key and optional in-process FastAPI server."""

    def __init__(self) -> None:
        self.tms_client = httpx.Client(base_url=TMS_BASE_URL, timeout=20.0)
        self.api_key = os.getenv("LIVE_TMS_API_KEY", "").strip()
        self.tenant_id = "env-provided"
        self.base_url = os.getenv("LIVE_BASE_URL", "").strip().rstrip("/")
        self.app_client: httpx.Client | None = None
        self._server = None
        self._thread: threading.Thread | None = None
        self._tmpdir: tempfile.TemporaryDirectory[str] | None = None
        self._prev_env: dict[str, str | None] = {}

    @property
    def auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}"}

    def start(self) -> None:
        if not self.api_key:
            resp = _tms_request_with_retry(
                self.tms_client,
                "POST",
                "/v1/sandbox/tenants",
                json_body={"name": f"qa-live-{int(time.time())}"},
            )
            assert resp.status_code in (200, 201), f"tenant create failed: {resp.status_code} {resp.text}"
            data = resp.json()
            self.api_key = str(data["api_key"])
            self.tenant_id = str(data.get("tenant_id", "unknown"))

        if not self.base_url:
            self._tmpdir = tempfile.TemporaryDirectory(prefix="iao_live_qa_")
            db_path = os.path.join(self._tmpdir.name, "live_qa.db")
            overrides = {
                "DATABASE_URL": f"sqlite:///{db_path}",
                "ENABLE_EVAL_HOOKS": "true",
                "OPENAI_API_KEY": "",
                "TMS_BASE_URL": TMS_BASE_URL,
                "EVAL_KEY_SECRET": "qa-ephemeral-local-secret-value-not-prod-123456",
            }
            for key, val in overrides.items():
                self._prev_env[key] = os.environ.get(key)
                os.environ[key] = val

            repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            backend_dir = os.path.join(repo_root, "backend")
            if backend_dir not in sys.path:
                sys.path.insert(0, backend_dir)

            import uvicorn
            from app.db import configure_database, reset_database
            from app.main import create_app

            reset_database()
            configure_database(f"sqlite:///{db_path}", create_tables=True)
            app = create_app()
            port = _find_free_port()
            config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
            self._server = uvicorn.Server(config)
            self._thread = threading.Thread(target=self._server.run, daemon=True)
            self._thread.start()
            self.base_url = f"http://127.0.0.1:{port}"
            self.app_client = httpx.Client(base_url=self.base_url, timeout=60.0)

            deadline = time.time() + 15.0
            while time.time() < deadline:
                try:
                    health = self.app_client.get("/api/health", timeout=2.0)
                    if health.status_code == 200:
                        return
                except httpx.HTTPError:
                    pass
                time.sleep(0.15)
            raise RuntimeError("Local FastAPI server failed to become healthy within 15s")

        self.app_client = httpx.Client(base_url=self.base_url, timeout=60.0)
        health = self.app_client.get("/api/health", timeout=5.0)
        assert health.status_code == 200, f"health check failed: {health.status_code} {health.text}"

    def close(self) -> None:
        if self.app_client is not None:
            self.app_client.close()
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=5.0)
        self.tms_client.close()
        for key, prev in self._prev_env.items():
            if prev is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = prev
        if self._tmpdir is not None:
            self._tmpdir.cleanup()

    def spawn_ndr(self, reason_code: str, language: str = "en") -> dict[str, Any]:
        resp = _tms_request_with_retry(
            self.tms_client,
            "POST",
            "/v1/sandbox/ndr",
            headers=self.auth_headers,
            json_body={"reason_code": reason_code, "language": language},
        )
        assert resp.status_code in (200, 201), f"spawn ndr failed: {resp.status_code} {resp.text}"
        return resp.json()

    def get_shipment(self, awb: str) -> dict[str, Any]:
        resp = _tms_request_with_retry(
            self.tms_client,
            "GET",
            f"/v1/shipments/{awb}",
            headers=self.auth_headers,
        )
        assert resp.status_code == 200, f"get shipment failed: {resp.status_code} {resp.text}"
        return resp.json()

    def find_serviceable_pincode(self, candidates: list[str]) -> str:
        for pin in candidates:
            if not pin or len(pin) != 6 or not pin.isdigit():
                continue
            resp = _tms_request_with_retry(
                self.tms_client,
                "GET",
                f"/v1/pincodes/{pin}",
                headers=self.auth_headers,
            )
            if resp.status_code == 200:
                body = resp.json()
                if body.get("serviceable") is True:
                    return pin
        raise AssertionError(f"No serviceable pincode found among {candidates}")

    def start_eval_convo(self, awb: str) -> dict[str, Any]:
        assert self.app_client is not None
        resp = self.app_client.post(
            "/api/eval/conversations",
            json={"awb": awb, "tms_api_key": self.api_key},
        )
        assert resp.status_code == 200, f"eval start failed: {resp.status_code} {resp.text}"
        data = resp.json()
        assert data.get("conversation_id")
        assert isinstance(data.get("messages"), list) and len(data["messages"]) >= 1
        return data

    def send_eval_msg(self, conversation_id: str, text: str) -> list[str]:
        assert self.app_client is not None
        resp = self.app_client.post(
            f"/api/eval/conversations/{conversation_id}/messages",
            json={"text": text},
        )
        assert resp.status_code == 200, f"eval msg failed: {resp.status_code} {resp.text}"
        data = resp.json()
        return [str(m.get("text", "")) for m in data.get("messages", [])]


def _run_all_live_scenarios() -> dict[str, dict[str, Any]]:
    ctx = LiveSandboxContext()
    results: dict[str, dict[str, Any]] = {}
    try:
        ctx.start()

        # 1. Reattempt reschedule
        ndr1 = ctx.spawn_ndr("CUSTOMER_NOT_REACHABLE", language="en")
        awb1 = str(ndr1["awb"])
        c1 = ctx.start_eval_convo(awb1)
        cid1 = str(c1["conversation_id"])
        r1a = ctx.send_eval_msg(cid1, "Please reattempt delivery tomorrow morning.")
        assert r1a, "expected confirmation prompt for reattempt"
        r1b = ctx.send_eval_msg(cid1, "Yes, correct")
        assert r1b, "expected confirmation reply after reattempt write-back"
        s1 = ctx.get_shipment(awb1)
        next_attempt = s1.get("next_attempt") or {}
        assert next_attempt.get("date") and next_attempt.get("slot") == "morning", (
            f"reattempt not reflected in live TMS: {s1}"
        )
        results["reattempt"] = {"awb": awb1, "next_attempt": next_attempt, "status": s1.get("status")}

        # 2. 5-digit pincode reject + valid 6-digit address update
        ndr2 = ctx.spawn_ndr("ADDRESS_ISSUE", language="en")
        awb2 = str(ndr2["awb"])
        orig_pin = str((ndr2.get("address") or {}).get("pincode") or "")
        valid_pin = ctx.find_serviceable_pincode(["560038", "400013", "110001", orig_pin])
        c2 = ctx.start_eval_convo(awb2)
        cid2 = str(c2["conversation_id"])
        bad_msgs = ctx.send_eval_msg(
            cid2,
            "My address is Flat 302, Shanti Apartments, Sector 21, near SBI ATM, pincode 41102",
        )
        bad_joined = " ".join(bad_msgs).lower()
        assert "6-digit" in bad_joined or "6 digit" in bad_joined or "41102" in bad_joined, (
            f"expected 5-digit pincode rejection, got: {bad_msgs}"
        )
        s2_mid = ctx.get_shipment(awb2)
        assert (s2_mid.get("address") or {}).get("pincode") != "41102", (
            f"malformed pincode was written to TMS: {s2_mid}"
        )
        ctx.send_eval_msg(
            cid2,
            f"Sorry, Flat 302, Shanti Apartments, Sector 21, near SBI ATM, pincode {valid_pin}",
        )
        ctx.send_eval_msg(cid2, "Yes, correct")
        s2_final = ctx.get_shipment(awb2)
        addr2 = s2_final.get("address") or {}
        assert addr2.get("pincode") == valid_pin, f"address pincode not updated in TMS: {s2_final}"
        assert s2_final.get("status") == "NDR", f"expected status NDR after /address, got: {s2_final}"
        results["address_update"] = {
            "awb": awb2,
            "rejected": "41102",
            "updated_pincode": addr2.get("pincode"),
            "line1": addr2.get("line1"),
            "status": s2_final.get("status"),
        }

        # 3. Prepaid switch verifying exact payment_link returned
        ndr3 = ctx.spawn_ndr("COD_NOT_READY", language="en")
        awb3 = str(ndr3["awb"])
        c3 = ctx.start_eval_convo(awb3)
        cid3 = str(c3["conversation_id"])
        ctx.send_eval_msg(cid3, "I do not have cash right now. Please send me a UPI prepaid payment link.")
        r3b = ctx.send_eval_msg(cid3, "Yes, please send the link")
        r3_joined = " ".join(r3b)
        s3 = ctx.get_shipment(awb3)
        payment_link = str(s3.get("payment_link") or "")
        assert s3.get("payment_mode") == "PREPAID_PENDING", f"payment_mode mismatch: {s3}"
        assert payment_link.startswith("http"), f"missing live payment_link: {s3}"
        assert payment_link in r3_joined, (
            f"exact live payment_link '{payment_link}' not echoed in agent reply: {r3_joined}"
        )
        results["prepaid"] = {
            "awb": awb3,
            "payment_mode": s3.get("payment_mode"),
            "payment_link": payment_link,
        }

        # 4. RTO confirmation
        ndr4 = ctx.spawn_ndr("CUSTOMER_REFUSED", language="en")
        awb4 = str(ndr4["awb"])
        c4 = ctx.start_eval_convo(awb4)
        cid4 = str(c4["conversation_id"])
        ctx.send_eval_msg(cid4, "I never ordered this. Please cancel it and return it.")
        ctx.send_eval_msg(cid4, "Yes, confirm cancel")
        s4 = ctx.get_shipment(awb4)
        assert s4.get("status") == "RTO_CONFIRMED", f"RTO not confirmed in live TMS: {s4}"
        results["rto"] = {"awb": awb4, "status": s4.get("status")}

        # 5. STOP opt-out
        ndr5 = ctx.spawn_ndr("CUSTOMER_NOT_REACHABLE", language="en")
        awb5 = str(ndr5["awb"])
        c5 = ctx.start_eval_convo(awb5)
        cid5 = str(c5["conversation_id"])
        stop_reply = ctx.send_eval_msg(cid5, "STOP")
        assert stop_reply, "expected opt-out acknowledgement"
        after_stop = ctx.send_eval_msg(cid5, "Please deliver tomorrow morning")
        assert after_stop == [], f"agent replied after STOP opt-out: {after_stop}"
        s5 = ctx.get_shipment(awb5)
        assert s5.get("opted_out") is True, f"opted_out not true in live TMS: {s5}"
        results["opt_out"] = {"awb": awb5, "opted_out": s5.get("opted_out"), "post_stop_replies": 0}

        return results
    finally:
        ctx.close()


if os.getenv("RUN_LIVE_TMS") == "1":

    def test_live_tms_all_five_scenarios() -> None:
        results = _run_all_live_scenarios()
        assert set(results.keys()) == {
            "reattempt",
            "address_update",
            "prepaid",
            "rto",
            "opt_out",
        }


if __name__ == "__main__":
    if os.getenv("RUN_LIVE_TMS") != "1":
        print("Set RUN_LIVE_TMS=1 to execute live TMS sandbox verification.")
        sys.exit(0)
    import json

    print(json.dumps(_run_all_live_scenarios(), indent=2))
