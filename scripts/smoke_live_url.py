#!/usr/bin/env python3
"""External HTTPS smoke verification against the deployed live URL (never prints secrets)."""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from typing import Any

TMS_BASE = os.getenv("TMS_BASE_URL", "https://d2fx6o52qv8n2b.cloudfront.net").rstrip("/")


def http_req(
    method: str,
    url: str,
    payload: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 30.0,
) -> tuple[int, str, float]:
    hdrs = dict(headers or {})
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            return resp.status, body, (time.monotonic() - t0) * 1000.0
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        return exc.code, body, (time.monotonic() - t0) * 1000.0


def mint_ephemeral_tenant() -> tuple[str, list[dict[str, Any]]]:
    st, body, _ = http_req(
        "POST",
        f"{TMS_BASE}/v1/sandbox/tenants",
        {"name": f"smoke-live-{int(time.time())}"},
        timeout=20.0,
    )
    if st not in (200, 201):
        raise RuntimeError(f"Failed to mint sandbox tenant: HTTP {st}")
    api_key = json.loads(body)["api_key"]
    ndrs: list[dict[str, Any]] = []
    page = 1
    while page and len(ndrs) < 50:
        gs, gb, _ = http_req(
            "GET",
            f"{TMS_BASE}/v1/ndr?status=open&per_page=50&page={page}",
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=20.0,
        )
        if gs != 200:
            raise RuntimeError(f"Failed to list NDRs: HTTP {gs}")
        parsed = json.loads(gb)
        ndrs.extend(parsed.get("data") or [])
        page = parsed.get("next_page")
    return api_key, ndrs


def get_tms_shipment(api_key: str, awb: str) -> dict[str, Any]:
    for attempt in range(5):
        st, body, _ = http_req(
            "GET",
            f"{TMS_BASE}/v1/shipments/{awb}",
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=20.0,
        )
        if st == 200:
            return json.loads(body)
        if st in (429, 500, 502, 503, 504):
            time.sleep(1.5 * (attempt + 1))
            continue
        raise RuntimeError(f"GET /v1/shipments/{awb} failed: HTTP {st}")
    raise RuntimeError(f"GET /v1/shipments/{awb} exhausted retries")


def main() -> int:
    live_url = os.getenv("LIVE_URL", "").strip().rstrip("/")
    if not live_url:
        print("ERROR: set LIVE_URL env var (e.g., https://your-app.vercel.app)")
        return 1

    print(f"Checking LIVE_URL={live_url}")
    # 1. Static routes
    for route in ("/", "/chat/", "/brands/", "/analytics/"):
        st, body, ms = http_req("GET", f"{live_url}{route}", timeout=30.0)
        assert st == 200 and "<html" in body.lower(), f"Route {route} failed: HTTP {st}"
        print(f"  route {route}: HTTP {st} ({ms:.0f} ms)")

    # 2. Cold and warm API latency
    st_cold, body_cold, ms_cold = http_req("GET", f"{live_url}/api/health", timeout=45.0)
    assert st_cold == 200, f"/api/health cold failed: HTTP {st_cold}"
    health = json.loads(body_cold)
    st_warm, _, ms_warm = http_req("GET", f"{live_url}/api/health", timeout=20.0)
    assert st_warm == 200, f"/api/health warm failed: HTTP {st_warm}"
    print(f"  /api/health: cold={ms_cold:.0f}ms warm={ms_warm:.0f}ms db={health.get('db_dialect')} llm={health.get('llm_mode')}")

    st_er, body_er, ms_er = http_req("GET", f"{live_url}/api/ops/eval-report", timeout=20.0)
    assert st_er == 200, f"/api/ops/eval-report failed: HTTP {st_er}"
    er = json.loads(body_er)
    print(f"  /api/ops/eval-report: HTTP {st_er} ({ms_er:.0f} ms) total={er.get('total')}")

    # 3. Demo workspace populated + fail-closed privileged checks
    st_list, body_list, _ = http_req("GET", f"{live_url}/api/ops/conversations", timeout=20.0)
    assert st_list == 200, f"/api/ops/conversations failed: HTTP {st_list}"
    convs = json.loads(body_list).get("conversations") or []
    assert len(convs) >= 8, f"Expected >= 8 demo conversations, got {len(convs)}"
    demo_cid = convs[0]["id"]
    awbs_present = {c["awb"] for c in convs}
    print(f"  demo workspace: {len(convs)} conversations (fixtures present: { {'FIXTURE-ADDR-01', 'FIXTURE-RITU-02'}.issubset(awbs_present) })")

    for path in (
        f"/api/ops/conversations/{demo_cid}?unmask=true",
        "/api/ops/conversations?include_eval=true",
        "/api/ops/metrics?include_eval=true",
        "/api/jobs/run-reminders",
    ):
        st_deny, _, _ = http_req("GET" if "jobs" not in path else "POST", f"{live_url}{path}", timeout=20.0)
        assert st_deny in (401, 403), f"Expected fail-closed 401/403 on {path}, got HTTP {st_deny}"
    print("  fail-closed auth checks: ALL 401/403 OK")

    # Baseline non-eval metrics before eval flows
    st_m0, body_m0, _ = http_req("GET", f"{live_url}/api/ops/metrics", timeout=20.0)
    assert st_m0 == 200
    m0_total = json.loads(body_m0)["total_contacted"]

    # 4. Five real ephemeral-tenant eval flows verified against live TMS
    api_key, ndrs = mint_ephemeral_tenant()
    assert len(ndrs) >= 5, f"Expected >= 5 open NDRs in sandbox tenant, got {len(ndrs)}"
    picked = [n["awb"] for n in ndrs[:5]]

    def eval_start(awb: str) -> tuple[str, list[str]]:
        st, b, _ = http_req(
            "POST",
            f"{live_url}/api/eval/conversations",
            {"awb": awb, "tms_api_key": api_key},
            timeout=45.0,
        )
        assert st == 200, f"eval start failed for {awb}: HTTP {st} {b[:200]}"
        parsed = json.loads(b)
        return parsed["conversation_id"], [m["text"] for m in parsed.get("messages") or []]

    def eval_send(cid: str, text: str) -> list[str]:
        st, b, _ = http_req(
            "POST",
            f"{live_url}/api/eval/conversations/{cid}/messages",
            {"text": text},
            timeout=45.0,
        )
        assert st == 200, f"eval message failed for {cid}: HTTP {st} {b[:200]}"
        return [m["text"] for m in json.loads(b).get("messages") or []]

    # Flow 1: Reattempt
    cid1, _ = eval_start(picked[0])
    eval_send(cid1, "Please deliver Monday morning")
    eval_send(cid1, "Yes")
    sh1 = get_tms_shipment(api_key, picked[0])
    assert sh1.get("next_attempt") is not None or sh1.get("status") == "REATTEMPT_SCHEDULED", f"Flow 1 TMS mismatch: {sh1.get('status')}"
    print(f"  eval flow 1 (reattempt {picked[0]}): OK status={sh1.get('status')}")

    # Flow 2: Unserviceable 110001 -> valid 560038 address update
    cid2, _ = eval_start(picked[1])
    eval_send(cid2, "New address: Flat 9B, Lotus Apartments, near Metro, 110001")
    eval_send(cid2, "560038")
    eval_send(cid2, "Yes")
    sh2 = get_tms_shipment(api_key, picked[1])
    assert (sh2.get("address") or {}).get("pincode") == "560038", f"Flow 2 pin mismatch: {sh2.get('address')}"
    print(f"  eval flow 2 (address 110001->560038 {picked[1]}): OK status={sh2.get('status')} pin=560038")

    # Flow 3: Prepaid with payment_link echo
    cid3, _ = eval_start(picked[2])
    eval_send(cid3, "No cash, please switch to online UPI prepaid link")
    r3 = " ".join(eval_send(cid3, "Yes"))
    sh3 = get_tms_shipment(api_key, picked[2])
    link = sh3.get("payment_link") or ""
    assert sh3.get("payment_mode") == "PREPAID_PENDING", f"Flow 3 mode mismatch: {sh3.get('payment_mode')}"
    if link:
        assert link in r3, "Flow 3 payment_link not echoed in reply"
    print(f"  eval flow 3 (prepaid {picked[2]}): OK mode={sh3.get('payment_mode')} link_echo={bool(link and link in r3)}")

    # Flow 4: Hindi script reply fidelity
    cid4, _ = eval_start(picked[3])
    r4 = " ".join(eval_send(cid4, "कृपया सोमवार सुबह डिलीवरी कर दीजिए।"))
    assert any("\u0900" <= ch <= "\u097f" for ch in r4), f"Flow 4 missing Devanagari reply: {r4[:120]}"
    print(f"  eval flow 4 (Hindi script {picked[3]}): OK")

    # Flow 5: STOP opt-out
    cid5, _ = eval_start(picked[4])
    eval_send(cid5, "STOP")
    sh5 = get_tms_shipment(api_key, picked[4])
    assert sh5.get("opted_out") is True, f"Flow 5 opted_out mismatch: {sh5.get('opted_out')}"
    print(f"  eval flow 5 (STOP opt-out {picked[4]}): OK")

    # 5. Confirm default /api/ops/metrics excludes eval rows
    st_m1, body_m1, _ = http_req("GET", f"{live_url}/api/ops/metrics", timeout=20.0)
    assert st_m1 == 200
    m1_total = json.loads(body_m1)["total_contacted"]
    assert m1_total == m0_total, f"Eval rows leaked into default /api/ops/metrics: before={m0_total} after={m1_total}"
    print(f"  metrics eval isolation: OK (total_contacted={m1_total} unchanged)")

    print("SMOKE_LIVE_URL: ALL CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
