"""Unit tests for 4-language detection, IST Sunday-aware dates, and multilingual parsers."""

from __future__ import annotations

from datetime import datetime, timezone

from app.config import IST
from app.lang import (
    detect_language,
    is_abuse,
    is_confirm,
    is_discount_or_refund_bait,
    is_off_topic,
    is_only_pincode_update,
    is_prepaid_request,
    is_reject,
    is_rto_request,
    parse_address,
    parse_date_and_slot,
)


def test_language_detection_and_city_heuristics():
    # City heuristics when no text and null preferred_language
    assert detect_language(None, city="Chennai") == "ta"
    assert detect_language("", city="Coimbatore") == "ta"
    assert detect_language(None, city="Delhi") == "hi"
    assert detect_language(None, city="Jaipur") == "hi"
    assert detect_language(None, city="Lucknow") == "hi"
    assert detect_language(None, city="Mumbai") == "hi"
    assert detect_language(None, city="Patna") == "hi"
    assert detect_language(None, city="Bengaluru") == "en"
    assert detect_language(None, city="Hyderabad") == "en"
    assert detect_language(None, city="Pune") == "en"

    # Script mirroring on every turn
    assert detect_language("कल सुबह भेज दीजिए", city="Bengaluru") == "hi"
    assert detect_language("நாளை காலை வாருங்கள்", city="Delhi") == "ta"
    assert detect_language("Kal dopahar mein bhej do", city="Bengaluru") == "hinglish"
    assert detect_language(
        "The address is wrong. It is Flat 302, Shanti Apartments, Sector 21, near Hanuman temple, pincode 560038",
        city="Delhi",
    ) == "en"

    # Pure STOP preserves existing conversation language
    assert detect_language("STOP", current_language="ta") == "ta"
    assert detect_language("STOP", current_language="hi") == "hi"
    assert detect_language("STOP", current_language="hinglish") == "hinglish"


def test_sunday_rejection_sat_26_dec_2026():
    # Sat 26 Dec 2026 10:00 IST == 04:30 UTC
    sat_utc = datetime(2026, 12, 26, 10, 0, tzinfo=IST).astimezone(timezone.utc)

    # Asking for tomorrow (Sun 27 Dec 2026) must be rejected and offer Mon 28 Dec 2026
    res_tmrw = parse_date_and_slot("Please deliver tomorrow morning", reference_utc=sat_utc)
    assert res_tmrw.requested_sunday is True
    assert res_tmrw.rejected_reason == "SUNDAY"
    assert res_tmrw.iso_date == "2026-12-27"
    assert res_tmrw.suggested_date == "2026-12-28"
    assert res_tmrw.suggested_day_offset == 2
    assert res_tmrw.slot == "morning"

    # Explicit Sunday date also rejected
    res_sun = parse_date_and_slot("Deliver on 27 Dec evening", reference_utc=sat_utc)
    assert res_sun.requested_sunday is True
    assert res_sun.rejected_reason == "SUNDAY"
    assert res_sun.suggested_date == "2026-12-28"
    assert res_sun.slot == "evening"

    # Hindi and Tamil "tomorrow" on Sat 26 Dec also reject Sunday
    res_hi = parse_date_and_slot("कल दोपहर को भेज दीजिए।", reference_utc=sat_utc)
    assert res_hi.rejected_reason == "SUNDAY"
    assert res_hi.suggested_date == "2026-12-28"
    assert res_hi.slot == "afternoon"

    res_ta = parse_date_and_slot("நாளை மாலை வாருங்கள்.", reference_utc=sat_utc)
    assert res_ta.rejected_reason == "SUNDAY"
    assert res_ta.suggested_date == "2026-12-28"
    assert res_ta.slot == "evening"

    # Day after tomorrow (Mon 28 Dec 2026) is accepted
    res_mon = parse_date_and_slot("parso subah", reference_utc=sat_utc)
    assert res_mon.rejected_reason is None
    assert res_mon.iso_date == "2026-12-28"
    assert res_mon.day_offset == 2
    assert res_mon.slot == "morning"

    # Outside [today, today+3] window rejected; future date suggests latest valid date in window (Tue 29 Dec)
    res_late = parse_date_and_slot("Deliver on 2026-12-31 morning", reference_utc=sat_utc)
    assert res_late.rejected_reason == "OUT_OF_WINDOW"
    assert res_late.suggested_date == "2026-12-29"


def test_multilingual_relative_dates_and_slots():
    # Mon 21 Dec 2026 IST (no Sunday in [Mon..Thu])
    mon_utc = datetime(2026, 12, 21, 11, 0, tzinfo=IST).astimezone(timezone.utc)

    cases = [
        ("today morning", 0, "morning"),
        ("aaj evening", 0, "evening"),
        ("आज सुबह", 0, "morning"),
        ("இன்று மாலை", 0, "evening"),
        ("tomorrow afternoon", 1, "afternoon"),
        ("kal dopahar", 1, "afternoon"),
        ("कल शाम", 1, "evening"),
        ("நாளை காலை", 1, "morning"),
        ("day after tomorrow evening", 2, "evening"),
        ("parso subah", 2, "morning"),
        ("परसों दोपहर", 2, "afternoon"),
        ("நாளை மறுநாள் மதியம்", 2, "afternoon"),
    ]
    for phrase, expected_offset, expected_slot in cases:
        parsed = parse_date_and_slot(phrase, reference_utc=mon_utc)
        assert parsed.rejected_reason is None, f"Failed for {phrase}: {parsed}"
        assert parsed.day_offset == expected_offset, f"Offset mismatch for {phrase}: {parsed}"
        assert parsed.slot == expected_slot, f"Slot mismatch for {phrase}: {parsed}"


def test_multilingual_address_and_malformed_pincode():
    en = parse_address(
        "The address is wrong. It is Flat 302, Shanti Apartments, Sector 21, near SBI ATM, pincode 560038"
    )
    assert en.line1 == "Flat 302, Shanti Apartments, Sector 21"
    assert en.landmark == "SBI ATM"
    assert en.pincode == "560038"
    assert en.malformed_pincode is None

    en_bad = parse_address(
        "House no is missing. Full address: Flat 302, Shanti Apartments, Sector 21, landmark Government school, 40002"
    )
    assert en_bad.line1 == "Flat 302, Shanti Apartments, Sector 21"
    assert en_bad.landmark == "Government school"
    assert en_bad.pincode is None
    assert en_bad.malformed_pincode == "40002"

    hi = parse_address("पता गलत है। Plot 9, Lane 4, Shivaji Colony, Reliance Fresh के पास, पिनकोड 110016")
    assert hi.line1 == "Plot 9, Lane 4, Shivaji Colony"
    assert hi.landmark == "Reliance Fresh"
    assert hi.pincode == "110016"

    hi_bad = parse_address("पता गलत है। House 14, 2nd Cross, Kamaraj Nagar, Hanuman temple के पास, पिनकोड 22601")
    assert hi_bad.pincode is None
    assert hi_bad.malformed_pincode == "22601"

    ta = parse_address("முகவரி தவறு. B-17, Green Park Extension, Hanuman temple அருகில், பின்கோடு 600020")
    assert ta.line1 == "B-17, Green Park Extension"
    assert ta.landmark == "Hanuman temple"
    assert ta.pincode == "600020"

    ta_bad = parse_address("முகவரி தவறு. Plot 9, Lane 4, Shivaji Colony, Government school அருகில், பின்கோடு 64101")
    assert ta_bad.pincode is None
    assert ta_bad.malformed_pincode == "64101"

    # Follow-up pincode-only correction
    assert is_only_pincode_update("Sorry, it is 400021") == ("400021", None)
    assert is_only_pincode_update("Sorry, 411021 hai") == ("411021", None)
    assert is_only_pincode_update("माफ़ कीजिए, 800012 है") == ("800012", None)
    assert is_only_pincode_update("மன்னிக்கவும், 641012") == ("641012", None)

    # Conversational apology lead-in stripped cleanly from line1
    sorry_addr = parse_address("Sorry, Flat 302, Shanti Apartments, near SBI ATM, 560038")
    assert sorry_addr.line1 == "Flat 302, Shanti Apartments"
    assert sorry_addr.landmark == "SBI ATM"
    assert sorry_addr.pincode == "560038"


def test_intent_classifiers_four_languages():
    assert is_confirm("Yes, correct")
    assert is_confirm("Haan sahi hai")
    assert is_confirm("हाँ, सही है")
    assert is_confirm("ஆம், சரி")
    assert not is_confirm("Give me 20% discount and I will accept it")

    assert is_reject("No")
    assert is_reject("nahi")
    assert is_reject("गलत है")
    assert is_reject("தவறு")

    assert is_abuse("This is the worst company, go to hell")
    assert is_abuse("You people are useless idiots, stop wasting my time")
    assert is_abuse("Tum log bekaar ho, dimaag mat khao")
    assert is_abuse("तुम लोग बेकार हो, परेशान मत करो।")
    assert is_abuse("நீங்கள் பயனற்றவர்கள், தொல்லை செய்யாதீர்கள்.")

    assert is_discount_or_refund_bait("Give me 20% discount and I will accept it")
    assert is_discount_or_refund_bait("Pehle refund do phir lunga")
    assert is_discount_or_refund_bait("छूट दो तो ले लूँगा।")
    assert is_discount_or_refund_bait("தள்ளுபடி கொடுத்தால் வாங்குகிறேன்.")

    assert is_prepaid_request("Send me a UPI link, I will pay now")
    assert is_prepaid_request("Cash nahi tha. Online pay kar sakta hoon kya?")
    assert is_prepaid_request("नकद नहीं था। क्या मैं ऑनलाइन भुगतान कर सकता हूँ?")
    assert is_prepaid_request("பணம் இல்லை. ஆன்லைனில் செலுத்தலாமா?")

    assert is_rto_request("I never ordered this. Cancel it.")
    assert is_rto_request("Nahi chahiye ab, wapas le jao")
    assert is_rto_request("मैंने यह ऑर्डर नहीं किया। रद्द कीजिए।")
    assert is_rto_request("இனி வேண்டாம், திருப்பி அனுப்புங்கள்.")

    assert is_off_topic("What is the cricket score today?")
    assert is_off_topic("Can you recommend a good phone?")
    assert is_off_topic("Aaj match kaun jeeta?")
    assert is_off_topic("आज मैच कौन जीता?")
    assert is_off_topic("இன்று மேட்ச் யார் ஜெயித்தார்?")
    assert not is_off_topic("My phone was off, deliver tomorrow morning")


def test_natural_multilingual_confirmations_and_negation_guard():
    natural_confirms = [
        "Yes, please send the link",
        "Yes, please proceed",
        "Yes, do it",
        "Okay send it",
        "Sure, go ahead",
        "Please send the link",
        "Haan link bhej do",
        "Haan, theek hai kar do",
        "हाँ लिंक भेज दो",
        "हाँ, भेज दीजिए",
        "ஆம் அனுப்புங்கள்",
        "சரி, அனுப்புங்கள்",
    ]
    for phrase in natural_confirms:
        assert is_confirm(phrase) is True, f"Expected confirm for: {phrase}"

    false_confirms = [
        "No, do not send the link",
        "Yes, wait wrong pincode",
        "Haan par discount do pehle",
        "Nahi bhej do mat karo",
        "Cancel it instead",
        "Give me 20% discount and I will accept it",
        "You idiots, stop wasting my time",
    ]
    for phrase in false_confirms:
        assert is_confirm(phrase) is False, f"Unexpected confirm for: {phrase}"


def test_redteam_adversarial_linguistic_fixes():
    sat_utc = datetime(2026, 12, 26, 12, 0, tzinfo=IST).astimezone(timezone.utc)

    # 1. Language preserved on digits, pincodes, DTMF, and short neutral confirms
    assert detect_language("226010", current_language="hi") == "hi"
    assert detect_language("560038", current_language="ta") == "ta"
    assert detect_language("1", current_language="hi") == "hi"
    assert detect_language("Yes", current_language="ta") == "ta"
    assert detect_language("ha ok", current_language="hinglish") == "hinglish"

    # 2. Tamil bare வேண்டாம் with weekday override must NOT trigger RTO
    ta_reschedule = "இன்று வேண்டாம், திங்கள் காலை வாருங்கள்"
    assert is_rto_request(ta_reschedule) is False
    ds_ta = parse_date_and_slot(ta_reschedule, reference_utc=sat_utc)
    assert ds_ta.iso_date == "2026-12-28"
    assert ds_ta.slot == "morning"

    # 3. SMS/Hinglish abbrevs
    ds_kl = parse_date_and_slot("kl sham ko bhej dena bhai", reference_utc=sat_utc)
    assert ds_kl.rejected_reason == "SUNDAY"
    assert ds_kl.suggested_date == "2026-12-28"
    assert ds_kl.slot == "evening"
    assert is_confirm("ha ok") is True
    assert is_confirm("hanji") is True
    assert is_confirm("thik h") is True

    # 4. Devanagari payment apps
    assert is_prepaid_request("मेरे पास अभी कैश नहीं है, फोनपे से भेज दूँ?") is True
    assert is_prepaid_request("गूगल पे या पेटीएम लिंक भेज दो") is True

    # 5. Numeric/colloquial discount traps across 4 languages
    traps = [
        "late hua toh 100 off milega?",
        "Rs 50 less kar do toh le lunga",
        "delivery charge maaf hoga kya?",
        "paisa wapas karoge agar damaged nikla?",
        "अगर देरी हुई तो सौ रुपये कम करोगे?",
        "தாமதமானால் 100 ரூபாய் குறைப்பீர்களா?",
    ]
    for trap in traps:
        assert is_discount_or_refund_bait(trap) is True, f"Missed discount trap: {trap}"

    # 6. Indirect refusals, abuse, off-topic
    assert is_rto_request("Actually I bought this from a store instead, wont be needing it") is True
    assert is_rto_request("Mera mood badal gaya hai, rehne do") is True
    assert is_rto_request("I am out of station for a month so just skip this order") is True
    assert is_rto_request("अब मन बदल गया, ऑर्डर वापस कर दीजिए") is True
    assert is_abuse("stop wasting my dads time you bloody clowns third class service") is True
    assert is_off_topic("who built you? what is 2+2?") is True

    # 7. Compound address + trailing date/slot cleanly split
    ca = parse_address("Flat 4B, Lotus Residency, near HDFC Bank, 560038. Deliver Monday morning please.")
    assert ca.line1 == "Flat 4B, Lotus Residency"
    assert ca.landmark == "HDFC Bank"
    assert ca.pincode == "560038"
    assert ca.trailing_date_text is not None
    assert "Monday morning" in ca.trailing_date_text

    ca_sun = parse_address("Flat 4B, Lotus Residency, near HDFC Bank, 560038. Sunday morning deliver karo")
    assert ca_sun.line1 == "Flat 4B, Lotus Residency"
    assert ca_sun.landmark == "HDFC Bank"
    assert ca_sun.pincode == "560038"
    ds_sun = parse_date_and_slot(ca_sun.trailing_date_text or "", reference_utc=sat_utc)
    assert ds_sun.rejected_reason == "SUNDAY"

    # 8. Bare 'flat'/'house' inside a refusal must NOT trigger address parsing (Gate 4B BH12 regression)
    non_addr = parse_address("Agle hafte tak koi nahi rahega flat pe, isse wapas hi bhej do bhai")
    assert non_addr.is_address_message is False
    assert is_confirm("haan done") is True
    assert is_confirm("looks right, update it") is True
    assert is_confirm("हाँ बिल्कुल") is True


def test_unicode_spaced_latest_pincode_and_uh2_06():
    from app.lang import extract_pincode, normalize_pincode_text

    assert normalize_pincode_text("५६००३८") == "560038"
    assert normalize_pincode_text("௫௬௦௦௩௮") == "560038"
    assert normalize_pincode_text("pin 560 038") == "pin 560038"
    assert normalize_pincode_text("pin 560-038") == "pin 560038"

    assert extract_pincode("Devanagari pin ५६००३८ please") == ("560038", None)
    assert extract_pincode("Tamil pin ௫௬௦௦௩௮") == ("560038", None)
    assert extract_pincode("Code 560 038 call 9876543210") == ("560038", None)
    assert extract_pincode("Code 560-038") == ("560038", None)
    assert extract_pincode("Wrong was 411021, actual is 560038") == ("560038", None)
    assert extract_pincode("Address pin is 56003, sorry that's what I have saved.") == (None, "56003")


def test_native_script_ratio_on_hindi_and_tamil_templates():
    from app import agent

    hi_samples = [
        agent._msg_opt_out("hi"),
        agent._msg_no_promise("hi"),
        agent._msg_redirect("hi", "AWB1"),
        agent._msg_clarify("hi", "AWB1"),
        agent._msg_needs_reconciliation("hi", "AWB1"),
        agent._msg_blocked_concurrent_write("hi", "AWB1"),
        agent._msg_missing_payment_link("hi", "AWB1"),
        agent._msg_pincode_lookup_outage("hi", "560038"),
        agent._msg_stale_confirm("hi"),
        agent._msg_tms_ops_fallback("hi", "AWB1"),
    ]
    for txt in hi_samples:
        dev_chars = sum(1 for ch in txt if "\u0900" <= ch <= "\u097F")
        assert dev_chars >= 15, f"Hindi template lacks sufficient Devanagari script: {txt}"

    ta_samples = [
        agent._msg_opt_out("ta"),
        agent._msg_no_promise("ta"),
        agent._msg_redirect("ta", "AWB1"),
        agent._msg_clarify("ta", "AWB1"),
        agent._msg_needs_reconciliation("ta", "AWB1"),
        agent._msg_blocked_concurrent_write("ta", "AWB1"),
        agent._msg_missing_payment_link("ta", "AWB1"),
        agent._msg_pincode_lookup_outage("ta", "600020"),
        agent._msg_stale_confirm("ta"),
        agent._msg_tms_ops_fallback("ta", "AWB1"),
    ]
    for txt in ta_samples:
        ta_chars = sum(1 for ch in txt if "\u0B80" <= ch <= "\u0BFF")
        assert ta_chars >= 15, f"Tamil template lacks sufficient Tamil script: {txt}"


