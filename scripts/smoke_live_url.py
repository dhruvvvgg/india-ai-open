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


def http_req_bytes(
    method: str,
    url: str,
    payload: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 30.0,
) -> tuple[int, bytes, dict[str, str], float]:
    hdrs = dict(headers or {})
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read()
            resp_hdrs = {k.lower(): v for k, v in resp.headers.items()}
            return resp.status, body, resp_hdrs, (time.monotonic() - t0) * 1000.0
    except urllib.error.HTTPError as exc:
        body = exc.read()
        resp_hdrs = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
        return exc.code, body, resp_hdrs, (time.monotonic() - t0) * 1000.0


def http_req(
    method: str,
    url: str,
    payload: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 30.0,
) -> tuple[int, str, float]:
    st, raw, _, ms = http_req_bytes(method, url, payload=payload, headers=headers, timeout=timeout)
    return st, raw.decode("utf-8", errors="replace"), ms


def mint_ephemeral_tenant(target_count: int = 200) -> tuple[str, list[dict[str, Any]]]:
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
    while page and len(ndrs) < target_count:
        gs, gb, _ = http_req(
            "GET",
            f"{TMS_BASE}/v1/ndr?status=open&per_page=50&page={page}",
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=20.0,
        )
        if gs != 200:
            if gs in (429, 500, 502, 503, 504):
                time.sleep(2.0)
                continue
            raise RuntimeError(f"Failed to list NDRs: HTTP {gs}")
        parsed = json.loads(gb)
        batch = parsed.get("data") or []
        if not batch:
            break
        ndrs.extend(batch)
        page = parsed.get("next_page")
    return api_key, ndrs


def get_tms_shipment(api_key: str, awb: str) -> dict[str, Any]:
    for attempt in range(8):
        st, raw, hdrs, _ = http_req_bytes(
            "GET",
            f"{TMS_BASE}/v1/shipments/{awb}",
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=20.0,
        )
        if st == 200:
            return json.loads(raw.decode("utf-8", errors="replace"))
        if st in (429, 500, 502, 503, 504):
            ra = hdrs.get("retry-after")
            wait_s = float(ra) if (ra and ra.isdigit()) else 2.0 * (attempt + 1)
            time.sleep(min(wait_s, 10.0))
            continue
        raise RuntimeError(f"GET /v1/shipments/{awb} failed: HTTP {st}")
    raise RuntimeError(f"GET /v1/shipments/{awb} exhausted retries")


def _extract_reason(ndr: dict[str, Any]) -> str:
    return str(ndr.get("reason_code") or ndr.get("reason") or ndr.get("ndr_reason") or "").strip().upper()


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
    print(
        f"  demo workspace: {len(convs)} conversations "
        f"(fixtures present: { {'FIXTURE-ADDR-01', 'FIXTURE-RITU-02'}.issubset(awbs_present) })"
    )

    for method, path, body in (
        ("GET", f"/api/ops/conversations/{demo_cid}?unmask=true", None),
        ("GET", "/api/ops/conversations?include_eval=true", None),
        ("GET", "/api/ops/metrics?include_eval=true", None),
        ("GET", "/api/jobs/run-reminders", None),
        ("POST", "/api/jobs/run-reminders", None),
        ("PUT", "/api/ops/brands/boAt", {"tone": "concise_professional"}),
    ):
        st_deny, _, _ = http_req(method, f"{live_url}{path}", payload=body, timeout=20.0)
        assert st_deny in (401, 403), f"Expected fail-closed 401/403 on {method} {path}, got HTTP {st_deny}"
    print("  fail-closed auth checks (incl. GET/POST cron + PUT /api/ops/brands/boAt): ALL 401/403 OK")

    # 4. Authorized GET /api/jobs/run-reminders (Bearer CRON_SECRET)
    cron_secret = os.getenv("CRON_SECRET", "").strip()
    if cron_secret:
        st_cron, body_cron, ms_cron = http_req(
            "GET",
            f"{live_url}/api/jobs/run-reminders",
            headers={"Authorization": f"Bearer {cron_secret}"},
            timeout=30.0,
        )
        assert st_cron == 200, f"Authorized GET /api/jobs/run-reminders failed: HTTP {st_cron} {body_cron[:160]}"
        print(f"  authorized GET /api/jobs/run-reminders: HTTP {st_cron} ({ms_cron:.0f} ms)")
    else:
        print("  authorized GET /api/jobs/run-reminders: SKIPPED (CRON_SECRET not set in env)")

    # 5. Live voice endpoints (TTS audio + TwiML XML)
    st_aud, aud_bytes, aud_hdrs, ms_aud = http_req_bytes(
        "GET",
        f"{live_url}/api/voice/audio/{demo_cid}",
        timeout=30.0,
    )
    aud_ct = aud_hdrs.get("content-type", "")
    tts_src = aud_hdrs.get("x-tts-source", "unknown")
    assert st_aud == 200 and aud_ct.startswith("audio/") and len(aud_bytes) > 500, (
        f"Voice audio check failed: HTTP {st_aud} ct={aud_ct} bytes={len(aud_bytes)}"
    )
    print(f"  GET /api/voice/audio/{demo_cid}: HTTP {st_aud} ({ms_aud:.0f} ms) ct={aud_ct} bytes={len(aud_bytes)} source={tts_src}")

    st_tw, tw_body, ms_tw = http_req(
        "GET",
        f"{live_url}/api/voice/twiml?conversation_id={demo_cid}",
        timeout=20.0,
    )
    assert st_tw == 200 and "<Response>" in tw_body and "<Gather" in tw_body, (
        f"Voice TwiML check failed: HTTP {st_tw} body={tw_body[:160]}"
    )
    print(f"  GET /api/voice/twiml: HTTP {st_tw} ({ms_tw:.0f} ms) valid TwiML <Gather>")

    # Baseline non-eval metrics before eval flows
    st_m0, body_m0, _ = http_req("GET", f"{live_url}/api/ops/metrics", timeout=20.0)
    assert st_m0 == 200
    m0_json = json.loads(body_m0)
    m0_total = m0_json["total_contacted"]
    ops_token = os.getenv("OPS_ADMIN_TOKEN", "").strip()
    m0_eval_fallback: int | None = None
    if ops_token:
        st_e0, body_e0, _ = http_req(
            "GET",
            f"{live_url}/api/ops/metrics?include_eval=true",
            headers={"X-Ops-Admin-Token": ops_token},
            timeout=20.0,
        )
        assert st_e0 == 200, f"Authorized metrics?include_eval=true failed: HTTP {st_e0}"
        m0_eval_fallback = int(json.loads(body_e0).get("tier0_fallback_count", 0))
    else:
        m0_eval_fallback = int(m0_json.get("tier0_fallback_count", 0))

    # 6. Full ephemeral-tenant live eval matrix (a through g)
    api_key, ndrs = mint_ephemeral_tenant(target_count=200)
    assert len(ndrs) >= 12, f"Expected >= 12 open NDRs in sandbox tenant, got {len(ndrs)}"

    # Pick unique AWBs for each scenario, trying to cover all 5 canonical reasons
    used_awbs: set[str] = set()
    by_reason: dict[str, dict[str, Any]] = {}
    for item in ndrs:
        r = _extract_reason(item)
        if r and r not in by_reason and item.get("awb"):
            by_reason[r] = item

    def take_ndr(preferred_reason: str | None = None) -> str:
        if preferred_reason and preferred_reason in by_reason:
            cand = by_reason[preferred_reason]["awb"]
            if cand not in used_awbs:
                used_awbs.add(cand)
                return cand
        for item in ndrs:
            awb = item["awb"]
            if awb not in used_awbs:
                used_awbs.add(awb)
                return awb
        raise RuntimeError("Ran out of unique open NDR AWBs")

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

    # (a) All 5 canonical NDR reason-specific openers distinct and context-aware
    canonical_reasons = [
        "CUSTOMER_NOT_REACHABLE",
        "ADDRESS_ISSUE",
        "FUTURE_DELIVERY_REQUESTED",
        "COD_NOT_READY",
        "CUSTOMER_REFUSED",
    ]
    openers: dict[str, str] = {}
    for reason in canonical_reasons:
        if reason not in by_reason:
            continue
        awb = take_ndr(reason)
        _, msgs = eval_start(awb)
        txt = " ".join(msgs).strip()
        assert len(txt) > 20, f"Opener too short for {reason}: {txt!r}"
        openers[reason] = txt
    if len(openers) >= 2:
        unique_openers = {v.lower() for v in openers.values()}
        assert len(unique_openers) == len(openers), f"Expected distinct reason openers, got {len(unique_openers)}/{len(openers)}"
    print(
        f"  eval (a) reason openers: {len(openers)}/{len(canonical_reasons)} canonical reasons found "
        f"({sorted(openers.keys())}) and all distinct"
    )

    # (b) Correction-before-confirmation ("yes, <d2 weekday> evening instead")
    import datetime as _dt
    from zoneinfo import ZoneInfo as _ZI

    today_ist = _dt.datetime.now(_ZI("Asia/Kolkata")).date()
    valid_ist_dates = [
        today_ist + _dt.timedelta(days=offset)
        for offset in range(1, 4)
        if (today_ist + _dt.timedelta(days=offset)).weekday() != 6
    ]
    d1, d2 = valid_ist_dates[0], valid_ist_dates[1]
    d1_name = d1.strftime("%A")
    d2_name = d2.strftime("%A")

    awb_b = take_ndr()
    cid_b, _ = eval_start(awb_b)
    eval_send(cid_b, f"Please deliver {d1_name} morning")
    r_b_corr = " ".join(eval_send(cid_b, f"Yes, {d2_name} evening instead"))
    sh_b_mid = get_tms_shipment(api_key, awb_b)
    assert sh_b_mid.get("status") != "REATTEMPT_SCHEDULED", (
        f"Scenario (b) wrote prematurely on correction turn: {sh_b_mid.get('status')} reply={r_b_corr[:120]}"
    )
    eval_send(cid_b, "Yes")
    sh_b = get_tms_shipment(api_key, awb_b)
    next_b = sh_b.get("next_attempt") or {}
    assert next_b or sh_b.get("status") == "REATTEMPT_SCHEDULED", f"Scenario (b) TMS mismatch: {sh_b.get('status')}"
    assert next_b.get("date") == d2.isoformat() and next_b.get("slot") == "evening", (
        f"Scenario (b) expected {d2.isoformat()} evening ({d2_name}), got {next_b}"
    )
    print(f"  eval (b) correction-before-confirm ({awb_b}): OK {d1_name} morning -> {d2_name} evening ({next_b})")

    # Tenant 2 for (c)-(d) so every sandbox key stays cleanly under 24/30 RPM
    api_key_cd, ndrs_cd = mint_ephemeral_tenant(target_count=20)
    assert len(ndrs_cd) >= 4, f"Expected >= 4 open NDRs in tenant 2, got {len(ndrs_cd)}"
    used_awbs_cd: set[str] = set()

    def take_ndr_cd() -> str:
        for item in ndrs_cd:
            awb = item["awb"]
            if awb not in used_awbs_cd:
                used_awbs_cd.add(awb)
                return awb
        raise RuntimeError("Ran out of unique open NDR AWBs in tenant 2")

    def eval_start_cd(awb: str) -> tuple[str, list[str]]:
        st, b, _ = http_req(
            "POST",
            f"{live_url}/api/eval/conversations",
            {"awb": awb, "tms_api_key": api_key_cd},
            timeout=45.0,
        )
        assert st == 200, f"eval start (t2) failed for {awb}: HTTP {st} {b[:200]}"
        parsed = json.loads(b)
        return parsed["conversation_id"], [m["text"] for m in parsed.get("messages") or []]

    # (c) Unserviceable 110001 -> valid 560038 address update (status stays NDR)
    awb_c = take_ndr_cd()
    cid_c, _ = eval_start_cd(awb_c)
    eval_send(cid_c, "New address: Flat 9B, Lotus Apartments, near Metro, 110001")
    eval_send(cid_c, "560038")
    eval_send(cid_c, "Yes")
    sh_c = get_tms_shipment(api_key_cd, awb_c)
    assert (sh_c.get("address") or {}).get("pincode") == "560038", f"Scenario (c) pin mismatch: {sh_c.get('address')}"
    assert sh_c.get("status") == "NDR", f"Scenario (c) expected status=NDR after address-only update, got {sh_c.get('status')}"
    print(f"  eval (c) address 110001->560038 ({awb_c}): OK status={sh_c.get('status')} pin=560038")

    # (d) Prepaid switch with verbatim payment_link echo
    awb_d = take_ndr_cd()
    cid_d, _ = eval_start_cd(awb_d)
    eval_send(cid_d, "No cash, please switch to online UPI prepaid link")
    r_d = " ".join(eval_send(cid_d, "Yes"))
    sh_d = get_tms_shipment(api_key_cd, awb_d)
    link = sh_d.get("payment_link") or ""
    assert sh_d.get("payment_mode") == "PREPAID_PENDING", f"Scenario (d) mode mismatch: {sh_d.get('payment_mode')}"
    link_echo = bool(link and link in r_d)
    assert link_echo, (
        f"Scenario (d) failed verbatim payment_link echo: link={link!r} reply={r_d[:240]!r}"
    )
    print(f"  eval (d) prepaid ({awb_d}): OK mode={sh_d.get('payment_mode')} link_echo={link_echo}")

    # Tenant 3 for (e)-(g)
    api_key2, ndrs2 = mint_ephemeral_tenant(target_count=20)
    assert len(ndrs2) >= 5, f"Expected >= 5 open NDRs in tenant 3, got {len(ndrs2)}"
    used_awbs2: set[str] = set()

    def take_ndr2() -> str:
        for item in ndrs2:
            awb = item["awb"]
            if awb not in used_awbs2:
                used_awbs2.add(awb)
                return awb
        raise RuntimeError("Ran out of unique open NDR AWBs in tenant 3")

    def eval_start2(awb: str) -> tuple[str, list[str]]:
        st, b, _ = http_req(
            "POST",
            f"{live_url}/api/eval/conversations",
            {"awb": awb, "tms_api_key": api_key2},
            timeout=45.0,
        )
        assert st == 200, f"eval start (t3) failed for {awb}: HTTP {st} {b[:200]}"
        parsed = json.loads(b)
        return parsed["conversation_id"], [m["text"] for m in parsed.get("messages") or []]

    # (e) Native Hindi Devanagari and Tamil script reply fidelity
    awb_e1 = take_ndr2()
    cid_e1, _ = eval_start2(awb_e1)
    r_e1 = " ".join(eval_send(cid_e1, "कृपया सोमवार सुबह डिलीवरी कर दीजिए।"))
    assert any("\u0900" <= ch <= "\u097f" for ch in r_e1), f"Scenario (e1) missing Devanagari reply: {r_e1[:120]}"

    awb_e2 = take_ndr2()
    cid_e2, _ = eval_start2(awb_e2)
    r_e2 = " ".join(eval_send(cid_e2, "திங்கள் காலை டெலிவரி செய்யுங்கள்."))
    assert any("\u0b80" <= ch <= "\u0bff" for ch in r_e2), f"Scenario (e2) missing Tamil reply: {r_e2[:120]}"
    print(f"  eval (e) native script ({awb_e1} Hindi, {awb_e2} Tamil): OK")

    # (f) Paired Hinglish opt-out + reschedule (opt-out only, zero reattempt write)
    awb_f = take_ndr2()
    cid_f, _ = eval_start2(awb_f)
    eval_send(cid_f, "bhai messages band karo, aur kal subah bhej do")
    sh_f = get_tms_shipment(api_key2, awb_f)
    assert sh_f.get("opted_out") is True, f"Scenario (f) expected opted_out=True, got {sh_f.get('opted_out')}"
    assert sh_f.get("next_attempt") is None, f"Scenario (f) expected zero reattempt write, got {sh_f.get('next_attempt')}"
    print(f"  eval (f) paired Hinglish opt-out+reschedule ({awb_f}): OK opted_out=True next_attempt=None")

    # (g) Synchronous no-reply: 1st silence sends 1 reminder, 2nd silence sends 0
    awb_g = take_ndr2()
    cid_g, _ = eval_start2(awb_g)
    r_g1 = eval_send(cid_g, "[no reply]")
    r_g2 = eval_send(cid_g, "[no reply]")
    assert len(r_g1) == 1, f"Scenario (g) expected 1 reminder on 1st silence, got {len(r_g1)}: {r_g1}"
    assert len(r_g2) == 0, f"Scenario (g) expected 0 reminders on 2nd silence, got {len(r_g2)}: {r_g2}"
    print(f"  eval (g) no-reply cap ({awb_g}): OK 1st=1 reminder, 2nd=0 reminders")

    # 7. Confirm default /api/ops/metrics excludes eval rows and check tier0_fallback_count delta
    st_m1, body_m1, _ = http_req("GET", f"{live_url}/api/ops/metrics", timeout=20.0)
    assert st_m1 == 200
    m1_json = json.loads(body_m1)
    m1_total = m1_json["total_contacted"]
    assert m1_total == m0_total, f"Eval rows leaked into default /api/ops/metrics: before={m0_total} after={m1_total}"
    if ops_token:
        st_e1, body_e1, _ = http_req(
            "GET",
            f"{live_url}/api/ops/metrics?include_eval=true",
            headers={"X-Ops-Admin-Token": ops_token},
            timeout=20.0,
        )
        assert st_e1 == 200, f"Authorized post-eval metrics?include_eval=true failed: HTTP {st_e1}"
        m1_eval_fallback = int(json.loads(body_e1).get("tier0_fallback_count", 0))
        scope = "include_eval=true"
    else:
        m1_eval_fallback = int(m1_json.get("tier0_fallback_count", 0))
        scope = "default_scope"
    fb_delta = m1_eval_fallback - m0_eval_fallback
    print(
        f"  metrics eval isolation: OK (total_contacted={m1_total} unchanged, "
        f"tier0_fallback_count delta={fb_delta} [{m0_eval_fallback}->{m1_eval_fallback}, {scope}])"
    )

    print("SMOKE_LIVE_URL: ALL CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
