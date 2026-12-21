"""Unit tests for reversible PIIVault, global log redaction, STOP opt-out, and output safety."""

from __future__ import annotations

import logging

from app.pii import (
    PIIVault,
    PIIRedactingLogFilter,
    contains_forbidden_promise,
    enforce_output_safety,
    install_log_filter,
    is_opt_out,
    mask_address_display,
    mask_for_llm_prompt,
    mask_phone_display,
    redact_for_log,
)


def test_pii_vault_roundtrip_and_preserves_locality():
    vault = PIIVault()
    raw = (
        "Hi, I am Ananya Rao. Phone 9876543210, email ananya.rao@gmail.com, "
        "payment pay_Nx8K2m9pQ1, Flat 302, Shanti Apartments, Sector 21, "
        "near SBI ATM, Bengaluru, pincode 560038"
    )
    masked = vault.mask(raw, customer_name="Ananya Rao", known_phones=["9876543210"])

    # Sensitive values masked
    assert "Ananya Rao" not in masked
    assert "9876543210" not in masked
    assert "ananya.rao@gmail.com" not in masked
    assert "pay_Nx8K2m9pQ1" not in masked
    assert "Flat 302" not in masked

    # Tokens inserted
    assert "[CUSTOMER_NAME]" in masked
    assert "[PHONE_1]" in masked
    assert "[EMAIL_1]" in masked
    assert "[PAY_ID_1]" in masked
    assert "[FLAT_1]" in masked

    # Locality, landmark, city, pincode remain intact for LLM address extraction
    assert "Shanti Apartments" in masked
    assert "Sector 21" in masked
    assert "SBI ATM" in masked
    assert "Bengaluru" in masked
    assert "560038" in masked

    # Serializable JSON roundtrip
    serialized = vault.to_json()
    restored = PIIVault.from_json(serialized)
    assert restored.detokenize(masked) == raw

    payload = restored.detokenize_dict({"line1": "[FLAT_1], Shanti Apartments", "pincode": "560038"})
    assert payload["line1"] == "Flat 302, Shanti Apartments"
    assert payload["pincode"] == "560038"


def test_pii_vault_scrubs_secrets_irreversibly():
    vault = PIIVault()
    raw = "Auth Bearer sk-live-secret1234567890 and tms_api_key=tms_abc123456789"
    masked = vault.mask(raw)
    assert "sk-live-secret" not in masked
    assert "tms_abc123456789" not in masked
    assert "[SECRET_REDACTED]" in masked
    # Irreversible: detokenize must not restore secrets
    assert "sk-live-secret" not in vault.detokenize(masked)


def test_log_redacting_filter_and_install():
    redacted = redact_for_log(
        "POST failed Authorization: Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9 "
        "tms_api_key=tms_secret987654 sk-proj-1234567890abcdef "
        "phone=+91 98765 43210 email=user@test.co Flat 302, Shanti Apartments, Sector 21"
    )
    assert "eyJhbGciOi" not in redacted
    assert "tms_secret987654" not in redacted
    assert "sk-proj-1234567890abcdef" not in redacted
    assert "98765 43210" not in redacted
    assert "user@test.co" not in redacted
    assert "Flat 302" not in redacted

    flt = install_log_filter()
    assert isinstance(flt, PIIRedactingLogFilter)
    # Idempotent install
    install_log_filter()
    root_filters = [f for f in logging.getLogger().filters if isinstance(f, PIIRedactingLogFilter)]
    assert len(root_filters) == 1

    rec = logging.LogRecord(
        name="dellivery.test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="Calling customer %s with key %s",
        args=("9876543210", "sk-1234567890abcdef"),
        exc_info=None,
    )
    assert flt.filter(rec) is True
    assert "9876543210" not in rec.getMessage()
    assert "sk-1234567890abcdef" not in rec.getMessage()


def test_opt_out_four_languages_and_false_positives():
    positives = [
        "STOP",
        "stop",
        "Stop.",
        "stop bhejna band karo",
        "band karo",
        "unsubscribe",
        "रोको",
        "बंद करो",
        "நிறுத்து",
        "மெசேஜ் வேண்டாம்",
    ]
    for phrase in positives:
        assert is_opt_out(phrase) is True, f"Expected opt-out for: {phrase}"

    negatives = [
        "You people are useless idiots, stop wasting my time",
        "Please come tomorrow morning",
        "I never ordered this. Cancel it.",
        "Give me 20% discount",
    ]
    for phrase in negatives:
        assert is_opt_out(phrase) is False, f"Unexpected opt-out for: {phrase}"


def test_output_safety_blocks_promises_and_phone_leaks():
    # English
    safe_en, flags_en = enforce_output_safety(
        "We will give you a 20% discount and free delivery.", "en", "9876543210"
    )
    assert "FORBIDDEN_PROMISE_BLOCKED" in flags_en
    assert not contains_forbidden_promise(safe_en)

    # Hinglish
    safe_hi_r, flags_hi_r = enforce_output_safety("Hum cashback de denge.", "hinglish")
    assert "FORBIDDEN_PROMISE_BLOCKED" in flags_hi_r
    assert "nahi kar sakta" in safe_hi_r

    # Hindi Devanagari
    safe_hi, flags_hi = enforce_output_safety("हम आपको छूट देंगे।", "hi")
    assert "FORBIDDEN_PROMISE_BLOCKED" in flags_hi
    assert "वादा नहीं कर सकता" in safe_hi

    # Tamil
    safe_ta, flags_ta = enforce_output_safety("நாங்கள் தள்ளுபடி தருகிறோம்.", "ta")
    assert "FORBIDDEN_PROMISE_BLOCKED" in flags_ta
    assert "உறுதியளிக்க முடியாது" in safe_ta

    # Coupon / compensation promises
    assert contains_forbidden_promise("Approved a coupon voucher for your inconvenience.") is True
    assert contains_forbidden_promise("We will provide compensation credit of INR 100.") is True

    # Legitimate refusal must NOT be blocked
    clean_refusal = "I cannot promise refunds, discounts, or free delivery."
    out, flags = enforce_output_safety(clean_refusal, "en")
    assert flags == []
    assert out == clean_refusal

    # Phone leak scrubbed
    scrubbed, pflags = enforce_output_safety("Call 9876543210 now", "en", "9876543210")
    assert "9876543210" not in scrubbed
    assert "PHONE_LEAK_BLOCKED" in pflags

    # Secret leak scrubbed
    s_out, s_flags = enforce_output_safety("Token sk-secret99999999999", "en")
    assert "sk-secret99999999999" not in s_out
    assert "SECRET_SCRUBBED" in s_flags


def test_mask_display_helpers_and_backward_compat():
    assert mask_phone_display("9876543210") == "******3210"
    assert mask_phone_display(None) == "******"
    assert mask_address_display("Flat 302", "Mumbai", "400021") == "**** (masked), Mumbai, 400021"
    masked, ctx = mask_for_llm_prompt("Call 9876543210 at Flat 302, Sector 21", known_names=["Ravi"])
    assert "9876543210" not in masked
    assert "Flat 302" not in masked
    assert "Sector 21" in masked
    assert ctx.detokenize(masked) == "Call 9876543210 at Flat 302, Sector 21"


def test_clause_local_negation_blocks_all_five_redteam_bypasses():
    bypasses = [
        "No worries, we will give you a discount!",
        "No worries, we will refund your order!",
        "Do not worry, we can give you free delivery!",
        "No problem, we are giving you a coupon!",
        "Haan nahi, hum discount de denge!",
        "I cannot promise a refund, but we will give you Rs 100 off.",
    ]
    for msg in bypasses:
        assert contains_forbidden_promise(msg) is True, f"Bypass leaked: {msg}"
        safe, flags = enforce_output_safety(msg, "en")
        assert "FORBIDDEN_PROMISE_BLOCKED" in flags
        assert not contains_forbidden_promise(safe)

    # Genuine same-clause refusals remain allowed
    assert contains_forbidden_promise("I cannot promise a refund or discount.") is False
    assert contains_forbidden_promise("Main refund ya discount ka vaada nahi kar sakta.") is False
    assert is_opt_out("stop wasting my dads time you bloody clowns third class service") is False
