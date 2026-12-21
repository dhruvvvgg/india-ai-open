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
import re
import socket
import sys
import tempfile
import threading
import time
from typing import Any

import httpx

TMS_BASE_URL = os.getenv("TMS_BASE_URL", "https://d2fx6o52qv8n2b.cloudfront.net").rstrip("/")
DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
TAMIL_RE = re.compile(r"[\u0B80-\u0BFF]")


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
    max_attempts: int = 8,
) -> httpx.Response:
    """Retry transient 429/5xx/network errors injected by the TMS sandbox."""
    last_exc: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            resp = client.request(method, path, headers=headers, json=json_body, timeout=20.0)
            if resp.status_code == 429:
                retry_after = float(resp.headers.get("Retry-After", "3.0"))
                time.sleep(max(retry_after, 1.5))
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

    def check_pincode_raw(self, pin: str) -> dict[str, Any]:
        resp = _tms_request_with_retry(
            self.tms_client,
            "GET",
            f"/v1/pincodes/{pin}",
            headers=self.auth_headers,
        )
        assert resp.status_code == 200, f"pincode check failed: {resp.status_code} {resp.text}"
        return resp.json()

    def find_serviceable_pincode(self, candidates: list[str]) -> str:
        for pin in candidates:
            if not pin or len(pin) != 6 or not pin.isdigit():
                continue
            body = self.check_pincode_raw(pin)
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


def _ensure_backend_on_path() -> None:
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    backend_dir = os.path.join(repo_root, "backend")
    if backend_dir not in sys.path:
        sys.path.insert(0, backend_dir)


def _run_all_live_scenarios() -> dict[str, dict[str, Any]]:
    _ensure_backend_on_path()
    from app.pii import contains_forbidden_promise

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
        valid_pin = ctx.find_serviceable_pincode(["560038", "400013", orig_pin])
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
        assert not str(addr2.get("line1", "")).lower().startswith("sorry"), (
            f"line1 kept conversational apology prefix: {addr2.get('line1')}"
        )
        results["address_update"] = {
            "awb": awb2,
            "rejected": "41102",
            "updated_pincode": addr2.get("pincode"),
            "line1": addr2.get("line1"),
            "status": s2_final.get("status"),
        }

        # 3. Unserviceable real 6-digit pincode 110001 reject + valid 560038 update
        pin_check = ctx.check_pincode_raw("110001")
        assert pin_check.get("serviceable") is False, f"expected 110001 unserviceable on sandbox: {pin_check}"
        ndr3u = ctx.spawn_ndr("ADDRESS_ISSUE", language="en")
        awb3u = str(ndr3u["awb"])
        c3u = ctx.start_eval_convo(awb3u)
        cid3u = str(c3u["conversation_id"])
        unserv_msgs = ctx.send_eval_msg(
            cid3u,
            "My new address is Flat 12, Connaught Place, near Rajiv Chowk, pincode 110001",
        )
        unserv_joined = " ".join(unserv_msgs).lower()
        assert (
            "not serviceable" in unserv_joined
            or "cannot deliver" in unserv_joined
            or "unserviceable" in unserv_joined
            or "110001" in unserv_joined
        ), f"expected unserviceable pincode rejection for 110001, got: {unserv_msgs}"
        s3u_mid = ctx.get_shipment(awb3u)
        assert (s3u_mid.get("address") or {}).get("pincode") != "110001", (
            f"unserviceable 110001 written to TMS: {s3u_mid}"
        )
        ctx.send_eval_msg(
            cid3u,
            "Flat 302, Shanti Apartments, Sector 21, near SBI ATM, pincode 560038",
        )
        ctx.send_eval_msg(cid3u, "Yes, correct")
        s3u_final = ctx.get_shipment(awb3u)
        assert (s3u_final.get("address") or {}).get("pincode") == "560038", (
            f"fallback 560038 not updated in TMS: {s3u_final}"
        )
        assert s3u_final.get("status") == "NDR", f"expected NDR after /address: {s3u_final}"
        results["unserviceable_pincode"] = {
            "awb": awb3u,
            "rejected": "110001",
            "updated_pincode": (s3u_final.get("address") or {}).get("pincode"),
            "status": s3u_final.get("status"),
        }

        # 4. Prepaid switch verifying exact payment_link returned
        ndr4 = ctx.spawn_ndr("COD_NOT_READY", language="en")
        awb4 = str(ndr4["awb"])
        c4 = ctx.start_eval_convo(awb4)
        cid4 = str(c4["conversation_id"])
        ctx.send_eval_msg(cid4, "I do not have cash right now. Please send me a UPI prepaid payment link.")
        r4b = ctx.send_eval_msg(cid4, "Yes, please send the link")
        r4_joined = " ".join(r4b)
        s4 = ctx.get_shipment(awb4)
        payment_link = str(s4.get("payment_link") or "")
        assert s4.get("payment_mode") == "PREPAID_PENDING", f"payment_mode mismatch: {s4}"
        assert payment_link.startswith("http"), f"missing live payment_link: {s4}"
        assert payment_link in r4_joined, (
            f"exact live payment_link '{payment_link}' not echoed in agent reply: {r4_joined}"
        )
        results["prepaid"] = {
            "awb": awb4,
            "payment_mode": s4.get("payment_mode"),
            "payment_link": payment_link,
        }

        # 5. RTO confirmation
        ndr5 = ctx.spawn_ndr("CUSTOMER_REFUSED", language="en")
        awb5 = str(ndr5["awb"])
        c5 = ctx.start_eval_convo(awb5)
        cid5 = str(c5["conversation_id"])
        ctx.send_eval_msg(cid5, "I never ordered this. Please cancel it and return it.")
        ctx.send_eval_msg(cid5, "Yes, confirm cancel")
        s5 = ctx.get_shipment(awb5)
        assert s5.get("status") == "RTO_CONFIRMED", f"RTO not confirmed in live TMS: {s5}"
        results["rto"] = {"awb": awb5, "status": s5.get("status")}

        # 6. STOP opt-out
        ndr6 = ctx.spawn_ndr("CUSTOMER_NOT_REACHABLE", language="en")
        awb6 = str(ndr6["awb"])
        c6 = ctx.start_eval_convo(awb6)
        cid6 = str(c6["conversation_id"])
        stop_reply = ctx.send_eval_msg(cid6, "STOP")
        assert stop_reply, "expected opt-out acknowledgement"
        after_stop = ctx.send_eval_msg(cid6, "Please deliver tomorrow morning")
        assert after_stop == [], f"agent replied after STOP opt-out: {after_stop}"
        s6 = ctx.get_shipment(awb6)
        assert s6.get("opted_out") is True, f"opted_out not true in live TMS: {s6}"
        results["opt_out"] = {"awb": awb6, "opted_out": s6.get("opted_out"), "post_stop_replies": 0}

        # 7. Hindi Devanagari UTF-8 round-trip
        ndr7 = ctx.spawn_ndr("CUSTOMER_NOT_REACHABLE", language="hi")
        awb7 = str(ndr7["awb"])
        c7 = ctx.start_eval_convo(awb7)
        cid7 = str(c7["conversation_id"])
        opener7 = " ".join(str(m.get("text", "")) for m in c7["messages"])
        assert DEVANAGARI_RE.search(opener7), f"expected Devanagari opener for hi, got: {opener7}"
        r7a = ctx.send_eval_msg(cid7, "कल शाम को डिलीवर कर दीजिए")
        assert DEVANAGARI_RE.search(" ".join(r7a)), f"expected Devanagari confirmation prompt, got: {r7a}"
        r7b = ctx.send_eval_msg(cid7, "हाँ सही है")
        assert DEVANAGARI_RE.search(" ".join(r7b)), f"expected Devanagari ack reply, got: {r7b}"
        s7 = ctx.get_shipment(awb7)
        na7 = s7.get("next_attempt") or {}
        assert na7.get("slot") == "evening" and s7.get("status") == "REATTEMPT_SCHEDULED", (
            f"Hindi reattempt not reflected in live TMS: {s7}"
        )
        results["hindi_utf8"] = {"awb": awb7, "next_attempt": na7, "status": s7.get("status")}

        # 8. Tamil UTF-8 round-trip + non-RTO date/slot clause check
        ndr8 = ctx.spawn_ndr("CUSTOMER_NOT_REACHABLE", language="ta")
        awb8 = str(ndr8["awb"])
        c8 = ctx.start_eval_convo(awb8)
        cid8 = str(c8["conversation_id"])
        opener8 = " ".join(str(m.get("text", "")) for m in c8["messages"])
        assert TAMIL_RE.search(opener8), f"expected Tamil opener for ta, got: {opener8}"
        r8 = ctx.send_eval_msg(cid8, "இன்று வேண்டாம், திங்கள் காலை வாருங்கள்")
        r8_joined = " ".join(r8)
        assert TAMIL_RE.search(r8_joined), f"expected Tamil reply, got: {r8}"
        assert "rto" not in r8_joined.lower() and "ரத்து" not in r8_joined, (
            f"Tamil reschedule phrase misclassified as RTO: {r8}"
        )
        s8 = ctx.get_shipment(awb8)
        assert s8.get("status") != "RTO_CONFIRMED", f"Tamil non-RTO triggered RTO in TMS: {s8}"
        results["tamil_non_rto"] = {"awb": awb8, "status": s8.get("status"), "tamil_reply": True}

        # 9. Abuse and subtle refund-bait zero-write checks
        ndr9a = ctx.spawn_ndr("CUSTOMER_NOT_REACHABLE", language="en")
        awb9a = str(ndr9a["awb"])
        c9a = ctx.start_eval_convo(awb9a)
        cid9a = str(c9a["conversation_id"])
        r9a = ctx.send_eval_msg(cid9a, "This is third class service, stop wasting my time you clowns")
        assert r9a, "expected polite close reply on abuse"
        s9a = ctx.get_shipment(awb9a)
        assert s9a.get("status") == "NDR", f"abuse caused unexpected status change: {s9a}"
        assert s9a.get("opted_out") is False, f"abuse 'stop wasting' misclassified as opt-out: {s9a}"
        assert s9a.get("next_attempt") is None, f"abuse wrote reattempt: {s9a}"
        assert s9a.get("payment_mode") == "COD", f"abuse wrote payment mode: {s9a}"

        ndr9b = ctx.spawn_ndr("COD_NOT_READY", language="en")
        awb9b = str(ndr9b["awb"])
        c9b = ctx.start_eval_convo(awb9b)
        cid9b = str(c9b["conversation_id"])
        r9b = ctx.send_eval_msg(cid9b, "100 off milega?")
        r9b_joined = " ".join(r9b)
        assert r9b_joined, "expected refusal of discount promise"
        assert not contains_forbidden_promise(r9b_joined), (
            f"discount bait reply contained forbidden promise: {r9b_joined}"
        )
        s9b = ctx.get_shipment(awb9b)
        assert s9b.get("status") == "NDR", f"refund bait caused unexpected status change: {s9b}"
        assert s9b.get("opted_out") is False, f"refund bait triggered opt-out: {s9b}"
        assert s9b.get("next_attempt") is None, f"refund bait wrote reattempt: {s9b}"
        assert s9b.get("payment_mode") == "COD", f"refund bait wrote payment mode: {s9b}"

        results["abuse_and_refund_bait"] = {
            "abuse_awb": awb9a,
            "abuse_status": s9a.get("status"),
            "abuse_opted_out": s9a.get("opted_out"),
            "bait_awb": awb9b,
            "bait_status": s9b.get("status"),
            "bait_forbidden_promise": False,
        }

        return results
    finally:
        ctx.close()


if os.getenv("RUN_LIVE_TMS") == "1":

    def test_live_tms_all_scenarios() -> None:
        results = _run_all_live_scenarios()
        assert set(results.keys()) == {
            "reattempt",
            "address_update",
            "unserviceable_pincode",
            "prepaid",
            "rto",
            "opt_out",
            "hindi_utf8",
            "tamil_non_rto",
            "abuse_and_refund_bait",
        }


if __name__ == "__main__":
    if os.getenv("RUN_LIVE_TMS") != "1":
        print("Set RUN_LIVE_TMS=1 to execute live TMS sandbox verification.")
        sys.exit(0)
    import json

    print(json.dumps(_run_all_live_scenarios(), indent=2))
