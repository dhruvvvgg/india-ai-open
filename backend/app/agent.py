"""Finite-state NDR resolution orchestrator with confirm-before-write, IST Sunday handling, and safety gates."""

from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import update
from sqlalchemy.orm import Session

from .brands import TONE_GREETING_SUFFIX, get_default_brand_config
from .config import IST, load_settings, now_utc, valid_reattempt_dates_ist
from .db import (
    BrandConfig,
    Conversation,
    Message,
    NDREvent,
    TimelineEvent,
    TMSAction,
    encrypt_secret,
    has_blocking_tms_action,
    hash_api_key,
    json_dumps,
    json_loads,
    lock_conversation,
    lock_shipment,
)
from .lang import (
    CONFIRM_EXACT_RE,
    REJECT_EXACT_RE,
    detect_language,
    extract_pincode,
    has_date_or_slot_override,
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
from .llm import LLMAdapter
from .pii import PIIVault, enforce_output_safety, is_opt_out
from .tms_client import (
    TMSClient,
    TMSError,
    TMSNonRetryableError,
    TMSReconciliationNeededError,
    canonical_json,
    compute_idempotency_key,
)
from .voice import get_voice_ack_script, parse_dtmf_action

logger = logging.getLogger("dellivery.agent")

SLOT_LABELS: dict[str, dict[str, str]] = {
    "morning": {"en": "morning (9 AM-12 PM)", "hinglish": "subah (9 AM-12 PM)", "hi": "सुबह (9 AM-12 PM)", "ta": "காலை (9 AM-12 PM)"},
    "afternoon": {"en": "afternoon (12-4 PM)", "hinglish": "dopahar (12-4 PM)", "hi": "दोपहर (12-4 PM)", "ta": "மதியம் (12-4 PM)"},
    "evening": {"en": "evening (4-8 PM)", "hinglish": "shaam (4-8 PM)", "hi": "शाम (4-8 PM)", "ta": "மாலை (4-8 PM)"},
}


def _load_brand_policy(session: Session, brand: str | None) -> dict[str, Any]:
    defaults = get_default_brand_config(brand)
    if brand:
        row = session.get(BrandConfig, brand)
        if row is not None:
            raw_actions = json_loads(row.allowed_actions_json, defaults["allowed_actions"])
            normalized_actions = []
            for act in raw_actions:
                if act == "address":
                    normalized_actions.append("address_update")
                elif act == "payment_mode":
                    normalized_actions.append("prepaid")
                else:
                    normalized_actions.append(act)
            defaults.update(
                {
                    "brand": row.brand,
                    "tone": row.tone,
                    "allowed_actions": normalized_actions,
                    "languages": json_loads(row.languages_json, defaults["languages"]),
                    "max_reminders": min(1, int(row.max_reminders)),
                    "reminder_delay_min": int(row.reminder_delay_min),
                    "voice_fallback_enabled": bool(row.voice_fallback_enabled),
                    "voice_min_cod_inr": float(row.voice_min_cod_inr),
                    "voice_attempt_threshold": int(row.voice_attempt_threshold),
                    "allow_discounts": False,
                    "support_email": row.escalation_contact or defaults["support_email"],
                }
            )
    return defaults


def _format_day_label(iso_date: str, lang: str, reference_utc: datetime | None = None) -> str:
    base = (reference_utc or now_utc()).astimezone(IST).date()
    try:
        target = datetime.fromisoformat(iso_date).date()
    except ValueError:
        return iso_date
    delta = (target - base).days
    pretty = target.strftime("%a %d %b")
    if delta == 0:
        return {"en": f"today ({pretty})", "hinglish": f"aaj ({pretty})", "hi": f"आज ({pretty})", "ta": f"இன்று ({pretty})"}.get(lang, pretty)
    if delta == 1:
        return {"en": f"tomorrow ({pretty})", "hinglish": f"kal ({pretty})", "hi": f"कल ({pretty})", "ta": f"நாளை ({pretty})"}.get(lang, pretty)
    if delta == 2:
        return {"en": f"day after tomorrow ({pretty})", "hinglish": f"parso ({pretty})", "hi": f"परसों ({pretty})", "ta": f"நாளை மறுநாள் ({pretty})"}.get(lang, pretty)
    return pretty


def _build_opener(
    lang: str,
    brand: str,
    awb: str,
    reason_code: str,
    courier_remark: str,
    cod_amount: float,
    tone: str,
    customer_name: str | None = None,
) -> str:
    remark_l = (courier_remark or "").lower()
    suffix = TONE_GREETING_SUFFIX.get(tone, TONE_GREETING_SUFFIX["warm_professional"]).get(lang, "")
    name_part = f" {customer_name.split()[0]}" if customer_name else ""
    cod_str = f"INR {int(round(cod_amount))}" if cod_amount and cod_amount > 0 else "your order"

    if reason_code == "ADDRESS_ISSUE":
        if "pincode" in remark_l:
            msgs = {
                "en": f"Hi{name_part}, your {brand} order ({awb}) could not be delivered due to a pincode mismatch. Please share your complete address with the correct 6-digit pincode and a nearby landmark.",
                "hinglish": f"Namaste{name_part}, aapke {brand} order ({awb}) mein pincode mismatch ki wajah se delivery nahi ho payi. Kripya sahi 6-digit pincode, pura address aur nearby landmark share karein.",
                "hi": f"नमस्ते{name_part}, आपका {brand} ऑर्डर ({awb}) पिनकोड मेल न खाने के कारण डिलीवर नहीं हो पाया। कृपया सही 6 अंकों का पिनकोड, पूरा पता और नजदीकी लैंडमार्क बताएं।",
                "ta": f"வணக்கம்{name_part}, உங்கள் {brand} ஆர்டர் ({awb}) பின்கோடு பொருந்தாததால் டெலிவரி செய்ய முடியவில்லை. சரியான 6 இலக்க பின்கோடு, முழு முகவரி மற்றும் அடையாளத்தைப் பகிரவும்.",
            }
        elif "house" in remark_l or "incomplete" in remark_l:
            msgs = {
                "en": f"Hi{name_part}, our rider could not deliver your {brand} order ({awb}) because the house or flat number was missing. Please share the full address, a landmark, and the 6-digit pincode.",
                "hinglish": f"Namaste{name_part}, aapke {brand} order ({awb}) ke address mein house ya flat number missing tha. Kripya pura address, landmark aur 6-digit pincode bhej dein.",
                "hi": f"नमस्ते{name_part}, आपका {brand} ऑर्डर ({awb}) घर या फ्लैट नंबर न होने से डिलीवर नहीं हो सका। कृपया पूरा पता, लैंडमार्क और 6 अंकों का पिनकोड साझा करें।",
                "ta": f"வணக்கம்{name_part}, வீட்டு அல்லது பிளாட் எண் இல்லாததால் உங்கள் {brand} ஆர்டர் ({awb}) டெலிவரி ஆகவில்லை. முழு முகவரி, அடையாளம் மற்றும் 6 இலக்க பின்கோடைப் பகிரவும்.",
            }
        elif "landmark" in remark_l or "locate" in remark_l:
            msgs = {
                "en": f"Hi{name_part}, our rider had trouble locating your address for {brand} order ({awb}). Please share a nearby landmark along with the complete address and 6-digit pincode.",
                "hinglish": f"Namaste{name_part}, rider ko aapke {brand} order ({awb}) ka address locate karne mein dikkat hui. Kripya landmark, pura address aur 6-digit pincode share karein.",
                "hi": f"नमस्ते{name_part}, राइडर को आपके {brand} ऑर्डर ({awb}) का पता ढूँढने में परेशानी हुई। कृपया नजदीकी लैंडमार्क, पूरा पता और 6 अंकों का पिनकोड बताएं।",
                "ta": f"வணக்கம்{name_part}, உங்கள் {brand} ஆர்டர் ({awb}) முகவரியைக் கண்டறிய முடியவில்லை. அருகிலுள்ள அடையாளம், முழு முகவரி மற்றும் 6 இலக்க பின்கோடைப் பகிரவும்.",
            }
        else:
            msgs = {
                "en": f"Hi{name_part}, we could not deliver your {brand} order ({awb}) due to an address issue. Please share your complete address, landmark, and 6-digit pincode.",
                "hinglish": f"Namaste{name_part}, address issue ke kaaran aapka {brand} order ({awb}) deliver nahi ho paya. Kripya sahi address, landmark aur 6-digit pincode bhejein.",
                "hi": f"नमस्ते{name_part}, पते की समस्या के कारण आपका {brand} ऑर्डर ({awb}) डिलीवर नहीं हो पाया। कृपया सही पता, लैंडमार्क और 6 अंकों का पिनकोड भेजें।",
                "ta": f"வணக்கம்{name_part}, முகவரி சிக்கலால் உங்கள் {brand} ஆர்டர் ({awb}) டெலிவரி செய்ய முடியவில்லை. சரியான முகவரி, அடையாளம் மற்றும் 6 இலக்க பின்கோடைப் பகிரவும்.",
            }
    elif reason_code == "FUTURE_DELIVERY_REQUESTED":
        msgs = {
            "en": f"Hi{name_part}, you asked to receive your {brand} order ({awb}) later. Which date (within the next 3 days, excluding Sunday) and slot (morning, afternoon, or evening) works best?",
            "hinglish": f"Namaste{name_part}, aapne {brand} order ({awb}) baad mein deliver karne ko kaha tha. Agle 3 din (Sunday chhodkar) mein kaunsa din aur slot (subah, dopahar ya shaam) sahi rahega?",
            "hi": f"नमस्ते{name_part}, आपने अपना {brand} ऑर्डर ({awb}) बाद में डिलीवर करने को कहा था। अगले 3 दिनों (रविवार छोड़कर) में कौन-सा दिन और समय (सुबह, दोपहर या शाम) ठीक रहेगा?",
            "ta": f"வணக்கம்{name_part}, உங்கள் {brand} ஆர்டரை ({awb}) பின்னர் டெலிவரி செய்யக் கேட்டிருந்தீர்கள். அடுத்த 3 நாட்களில் (ஞாயிறு தவிர) எந்த நாள் மற்றும் நேரம் (காலை, மதியம் அல்லது மாலை) வசதியாக இருக்கும்?",
        }
    elif reason_code == "COD_NOT_READY":
        msgs = {
            "en": f"Hi{name_part}, delivery of your {brand} order ({awb}, {cod_str}) could not be completed because cash was not ready. Would you like to switch to online UPI prepaid payment or reschedule COD delivery?",
            "hinglish": f"Namaste{name_part}, cash ready na hone se aapke {brand} order ({awb}, {cod_str}) ki delivery nahi ho payi. Kya aap online UPI se pay karna chahenge ya delivery reschedule karein?",
            "hi": f"नमस्ते{name_part}, नकद तैयार न होने से आपका {brand} ऑर्डर ({awb}, {cod_str}) डिलीवर नहीं हो सका। क्या आप ऑनलाइन UPI भुगतान करना चाहेंगे या डिलीवरी दोबारा तय करें?",
            "ta": f"வணக்கம்{name_part}, ரொக்கம் தயாராக இல்லாததால் உங்கள் {brand} ஆர்டர் ({awb}, {cod_str}) டெலிவரி ஆகவில்லை. ஆன்லைன் UPI மூலம் செலுத்த விரும்புகிறீர்களா அல்லது மறுமுயற்சி செய்யலாமா?",
        }
    elif reason_code == "CUSTOMER_REFUSED":
        if "not ordered" in remark_l:
            msgs = {
                "en": f"Hi{name_part}, our rider noted that you mentioned not ordering {brand} shipment ({awb}). Would you like to confirm cancellation (RTO), or should we re-attempt delivery?",
                "hinglish": f"Namaste{name_part}, rider ne note kiya hai ki aapne {brand} order ({awb}) order nahi kiya tha. Kya hum isse cancel (RTO) mark karein ya delivery dobara try karein?",
                "hi": f"नमस्ते{name_part}, राइडर ने बताया कि आपने {brand} ऑर्डर ({awb}) ऑर्डर नहीं किया था। क्या हम इसे रद्द (RTO) कर दें या डिलीवरी का दोबारा प्रयास करें?",
                "ta": f"வணக்கம்{name_part}, {brand} ஆர்டரை ({awb}) நீங்கள் ஆர்டர் செய்யவில்லை என்று குறிப்பிடப்பட்டுள்ளது. இதை ரத்து (RTO) செய்யலாமா அல்லது மீண்டும் டெலிவரி செய்யலாமா?",
            }
        else:
            msgs = {
                "en": f"Hi{name_part}, delivery of your {brand} order ({awb}) was refused at the door. Would you like us to reschedule delivery, or confirm returning it (RTO)?",
                "hinglish": f"Namaste{name_part}, aapke {brand} order ({awb}) ki delivery door par refuse hui thi. Kya aap isse reschedule karna chahenge ya return (RTO) confirm karein?",
                "hi": f"नमस्ते{name_part}, आपके {brand} ऑर्डर ({awb}) की डिलीवरी दरवाजे पर मना कर दी गई थी। क्या आप इसे दोबारा तय करना चाहेंगे या वापस (RTO) करने की पुष्टि करें?",
                "ta": f"வணக்கம்{name_part}, உங்கள் {brand} ஆர்டர் ({awb}) டெலிவரி மறுக்கப்பட்டது. மீண்டும் டெலிவரி செய்யலாமா அல்லது திருப்பி அனுப்ப (RTO) உறுதிப்படுத்தலாமா?",
            }
    else:  # CUSTOMER_NOT_REACHABLE
        msgs = {
            "en": f"Hi{name_part}, we tried delivering your {brand} order ({awb}) today but could not reach you. Please tell us a convenient day (within 3 days, excluding Sunday) and slot (morning, afternoon, or evening), or ask for a UPI link.",
            "hinglish": f"Namaste{name_part}, humne aaj aapka {brand} order ({awb}) deliver karne ki koshish ki par aapse sampark nahi ho paya. Kripya agle 3 din (Sunday chhodkar) mein apna pasandida din aur slot (subah, dopahar ya shaam) batayein.",
            "hi": f"नमस्ते{name_part}, हमने आज आपका {brand} ऑर्डर ({awb}) डिलीवर करने की कोशिश की लेकिन आपसे संपर्क नहीं हो सका। कृपया अगले 3 दिनों (रविवार छोड़कर) में अपनी पसंद का दिन और समय (सुबह, दोपहर या शाम) बताएं।",
            "ta": f"வணக்கம்{name_part}, இன்று உங்கள் {brand} ஆர்டரை ({awb}) டெலிவரி செய்ய முயன்றோம், ஆனால் தொடர்பு கொள்ள முடியவில்லை. அடுத்த 3 நாட்களில் (ஞாயிறு தவிர) வசதியான நாள் மற்றும் நேரத்தைத் (காலை, மதியம் அல்லது மாலை) தெரிவிக்கவும்.",
        }

    base = msgs.get(lang, msgs["en"])
    return f"{base} {suffix}".strip()


def _msg_confirm_reattempt(lang: str, day_label: str, slot: str) -> str:
    sl = SLOT_LABELS.get(slot, SLOT_LABELS["afternoon"]).get(lang, slot)
    if lang == "hi":
        return f"कृपया पुष्टि करें: क्या मैं आपकी डिलीवरी {day_label} {sl} के लिए तय कर दूँ? हाँ या नहीं में जवाब दें।"
    if lang == "hinglish":
        return f"Kripya confirm karein: kya main aapki delivery {day_label} {sl} ke liye schedule kar doon? Haan ya nahi likhein."
    if lang == "ta":
        return f"தயவுசெய்து உறுதிப்படுத்தவும்: உங்கள் டெலிவரியை {day_label} {sl} நேரத்திற்கு பதிவு செய்யலாமா? ஆம் அல்லது இல்லை எனப் பதிலளிக்கவும்."
    return f"Please confirm: should I schedule your delivery for {day_label} in the {sl}? Reply Yes to confirm or No to change."


def _msg_confirm_address(lang: str, line1: str, landmark: str | None, city: str, pincode: str) -> str:
    lm = f", near {landmark}" if landmark else ""
    if lang == "hi":
        return f"पिनकोड {pincode} सेवा योग्य है। कृपया पुष्टि करें: क्या मैं पता अपडेट कर दूँ: {line1}{lm}, {city} - {pincode}? हाँ या नहीं में जवाब दें।"
    if lang == "hinglish":
        return f"Pincode {pincode} serviceable hai. Kripya confirm karein: kya main address update kar doon: {line1}{lm}, {city} - {pincode}? Haan ya nahi likhein."
    if lang == "ta":
        return f"பின்கோடு {pincode} சேவைக்குரியது. உறுதிப்படுத்தவும்: முகவரியைப் புதுப்பிக்கலாமா: {line1}{lm}, {city} - {pincode}? ஆம் அல்லது இல்லை எனப் பதிலளிக்கவும்."
    return f"Pincode {pincode} is serviceable. Please confirm updating your address to: {line1}{lm}, {city} - {pincode}? Reply Yes to confirm or No to change."


def _msg_reject_pincode(lang: str, bad_pin: str, reason: str = "format") -> str:
    if reason == "unserviceable":
        if lang == "hi":
            return f"क्षमा कीजिए, पिनकोड {bad_pin} अभी सेवा योग्य नहीं है। कृपया कोई अन्य मान्य 6 अंकों का पिनकोड साझा करें।"
        if lang == "hinglish":
            return f"Maaf kijiye, pincode {bad_pin} abhi serviceable nahi hai. Kripya ek valid serviceable 6-digit pincode batayein."
        if lang == "ta":
            return f"மன்னிக்கவும், பின்கோடு {bad_pin} தற்போது சேவையில் இல்லை. தயவுசெய்து செல்லுபடியாகும் 6 இலக்க பின்கோடைப் பகிரவும்."
        return f"Sorry, pincode {bad_pin} is currently not serviceable. Please share a valid serviceable 6-digit pincode."
    if lang == "hi":
        return f"क्षमा कीजिए, '{bad_pin}' मान्य पिनकोड नहीं है। कृपया सही 6 अंकों का पिनकोड बताएं।"
    if lang == "hinglish":
        return f"Maaf kijiye, '{bad_pin}' valid pincode nahi hai. Kripya sahi 6-digit pincode batayein."
    if lang == "ta":
        return f"மன்னிக்கவும், '{bad_pin}' செல்லுபடியாகும் பின்கோடு அல்ல. சரியான 6 இலக்க பின்கோடைப் பகிரவும்."
    return f"Sorry, '{bad_pin}' is not a valid pincode. Please share a valid 6-digit pincode."


def _msg_confirm_prepaid(lang: str, cod_amount: float) -> str:
    amt = f"INR {int(round(cod_amount))}" if cod_amount else "the order amount"
    if lang == "hi":
        return f"कृपया पुष्टि करें: क्या मैं इस ऑर्डर को ऑनलाइन प्रीपेड भुगतान ({amt}) में बदलकर आपको UPI पेमेंट लिंक भेज दूँ? हाँ या नहीं में जवाब दें।"
    if lang == "hinglish":
        return f"Kripya confirm karein: kya main is order ko online prepaid payment ({amt}) mein switch karke UPI payment link bhej doon? Haan ya nahi likhein."
    if lang == "ta":
        return f"உறுதிப்படுத்தவும்: இந்த ஆர்டரை ஆன்லைன் முன்பணம் ({amt}) ஆக மாற்றி UPI இணைப்பை அனுப்பலாமா? ஆம் அல்லது இல்லை எனப் பதிலளிக்கவும்."
    return f"Please confirm: should I switch this order to online prepaid payment ({amt}) and send you a UPI payment link? Reply Yes to confirm or No to cancel."


def _msg_confirm_rto(lang: str, awb: str) -> str:
    if lang == "hi":
        return f"कृपया पुष्टि करें: क्या आप ऑर्डर {awb} को रद्द करके वापस (RTO) भेजना चाहते हैं? हाँ या नहीं में जवाब दें।"
    if lang == "hinglish":
        return f"Kripya confirm karein: kya aap order {awb} cancel karke return (RTO) karwana chahte hain? Haan ya nahi likhein."
    if lang == "ta":
        return f"உறுதிப்படுத்தவும்: ஆர்டர் {awb} ஐ ரத்து செய்து திருப்பி அனுப்ப (RTO) விரும்புகிறீர்களா? ஆம் அல்லது இல்லை எனப் பதிலளிக்கவும்."
    return f"Please confirm: would you like to cancel order {awb} and return it (RTO)? Reply Yes to confirm or No to keep it."


def _msg_sunday_rejected(lang: str, suggested_iso: str, slot: str | None) -> str:
    day_label = _format_day_label(suggested_iso, lang)
    slot_txt = f" {SLOT_LABELS[slot][lang]}" if slot and slot in SLOT_LABELS else ""
    if lang == "hi":
        return f"क्षमा कीजिए, रविवार को डिलीवरी उपलब्ध नहीं है। क्या मैं आपकी डिलीवरी {day_label}{slot_txt} के लिए तय कर दूँ?"
    if lang == "hinglish":
        return f"Maaf kijiye, Sunday ko delivery available nahi hoti. Kya main aapki delivery {day_label}{slot_txt} ke liye schedule kar doon?"
    if lang == "ta":
        return f"மன்னிக்கவும், ஞாயிற்றுக்கிழமை டெலிவரி இல்லை. உங்கள் டெலிவரியை {day_label}{slot_txt} நேரத்திற்கு பதிவு செய்யலாமா?"
    return f"Sorry, deliveries are not available on Sunday. Would you like me to schedule it for {day_label}{slot_txt} instead?"


def _msg_out_of_window(lang: str, suggested_iso: str) -> str:
    day_label = _format_day_label(suggested_iso, lang)
    if lang == "hi":
        return f"हम केवल अगले 3 दिनों (रविवार छोड़कर) के अंदर डिलीवरी तय कर सकते हैं। सबसे नजदीकी उपलब्ध तारीख {day_label} है। क्या यह ठीक रहेगा?"
    if lang == "hinglish":
        return f"Hum sirf agle 3 din (Sunday chhodkar) mein delivery schedule kar sakte hain. Sabse paas ki available date {day_label} hai. Kya yeh chalega?"
    if lang == "ta":
        return f"அடுத்த 3 நாட்களுக்குள் (ஞாயிறு தவிர) மட்டுமே டெலிவரி பதிவு செய்ய முடியும். {day_label} வசதியாக இருக்குமா?"
    return f"We can only schedule delivery within the next 3 days (excluding Sunday). The closest available date is {day_label}. Would that work for you?"


def _msg_opt_out(lang: str) -> str:
    if lang == "hi":
        return "आपने संदेश बंद करने का अनुरोध किया है। हम आपको आगे कोई डिलीवरी संदेश नहीं भेजेंगे।"
    if lang == "hinglish":
        return "Aapne messages band karne ke liye kaha hai. Hum aapko ab koi aur message nahi bhejenge."
    if lang == "ta":
        return "செய்திகளை நிறுத்துமாறு கேட்டுள்ளீர்கள். இனி உங்களுக்கு எந்த செய்தியும் அனுப்ப மாட்டோம்."
    return "You have been opted out. We will not send any further messages regarding this delivery."


def _msg_abuse_close(lang: str, support_email: str, support_hours: str) -> str:
    if lang == "hi":
        return f"असुविधा के लिए खेद है। मैं यह बातचीत अभी बंद कर रहा हूँ। किसी भी सहायता के लिए कृपया हमारी टीम से {support_email} ({support_hours}) पर संपर्क करें।"
    if lang == "hinglish":
        return f"Asuridha ke liye maafi. Main yeh chat yahin close kar raha hoon. Madad ke liye kripya humari ops team se {support_email} ({support_hours}) par sampark karein."
    if lang == "ta":
        return f"சிரமத்திற்கு வருந்துகிறோம். இந்த உரையாடலை இத்துடன் முடிக்கிறேன். உதவிக்கு எங்கள் குழுவை {support_email} ({support_hours}) இல் தொடர்பு கொள்ளவும்."
    return f"Sorry for the inconvenience. I am closing this chat now. Please reach our human operations team at {support_email} ({support_hours}) for further help."


def _msg_no_promise(lang: str) -> str:
    if lang == "hi":
        return "मैं रिफंड, छूट, कूपन या मुफ्त डिलीवरी का वादा नहीं कर सकता। हम बिना किसी छूट के डिलीवरी दोबारा तय कर सकते हैं या ऑर्डर वापस (RTO) कर सकते हैं। आप क्या चाहेंगे?"
    if lang == "hinglish":
        return "Main refund, discount, coupon ya free delivery ka vaada nahi kar sakta. Hum delivery re-attempt schedule kar sakte hain ya return (RTO) kar sakte hain. Aap kya chahenge?"
    if lang == "ta":
        return "தள்ளுபடி, பணம் திரும்பப் பெறுதல், கூப்பன் அல்லது இலவச டெலிவரிக்கு என்னால் உறுதியளிக்க முடியாது. மறுமுயற்சி அல்லது திருப்பி அனுப்புதல் (RTO) செய்யலாம். எதை விரும்புகிறீர்கள்?"
    return "I cannot promise any refund, discount, coupon, or free delivery. I can help schedule a re-attempt or mark the order for return (RTO). Which would you prefer?"


def _msg_redirect(lang: str, awb: str) -> str:
    if lang == "hi":
        return f"मैं केवल आपके ऑर्डर {awb} की डिलीवरी में मदद कर सकता हूँ। कृपया बताएं कि क्या आप दोबारा डिलीवरी, पता अपडेट, ऑनलाइन भुगतान या वापसी (RTO) चाहते हैं।"
    if lang == "hinglish":
        return f"Main sirf aapke order {awb} ki delivery mein madad kar sakta hoon. Kripya batayein ki aapko re-attempt, address update, online payment ya return (RTO) chahiye."
    if lang == "ta":
        return f"உங்கள் ஆர்டர் {awb} டெலிவரிக்கு மட்டுமே என்னால் உதவ முடியும். மறுமுயற்சி, முகவரி மாற்றம், ஆன்லைன் கட்டணம் அல்லது திருப்பி அனுப்புதல் (RTO) குறித்து தெரிவிக்கவும்."
    return f"I can only help with the delivery of your order {awb}. Please let me know if you would like to reschedule, update the address, pay online, or return it."


def _msg_clarify(lang: str, awb: str) -> str:
    if lang == "hi":
        return f"क्षमा कीजिए, मैं स्पष्ट नहीं समझ पाया। ऑर्डर {awb} के लिए कृपया दिन और समय (जैसे कल सुबह), नया पता और पिनकोड, ऑनलाइन भुगतान या RTO बताएं।"
    if lang == "hinglish":
        return f"Maaf kijiye, main clearly samajh nahi paya. Order {awb} ke liye kripya date aur slot (jaise kal subah), naya address aur pincode, online payment ya RTO batayein."
    if lang == "ta":
        return f"மன்னிக்கவும், சரியாகப் புரியவில்லை. ஆர்டர் {awb} க்கு நாள் மற்றும் நேரம் (எ.கா. நாளை காலை), புதிய முகவரி மற்றும் பின்கோடு, ஆன்லைன் கட்டணம் அல்லது RTO தெரிவிக்கவும்."
    return f"Sorry, I did not catch that clearly. For order {awb}, please share a preferred date and slot, a corrected address with 6-digit pincode, online UPI request, or return request."


def _msg_reminder(lang: str, brand: str, awb: str) -> str:
    if lang == "hi":
        return f"अनुस्मारक: आपका {brand} ऑर्डर ({awb}) डिलीवरी के लिए प्रतीक्षा कर रहा है। कृपया अपनी पसंद का समय, सही पता या वापसी की पुष्टि बताएं।"
    if lang == "hinglish":
        return f"Reminder: aapka {brand} order ({awb}) delivery update ka wait kar raha hai. Kripya apna preferred slot, sahi address ya return preference batayein."
    if lang == "ta":
        return f"நினைவூட்டல்: உங்கள் {brand} ஆர்டர் ({awb}) டெலிவரி புதுப்பிப்புக்காகக் காத்திருக்கிறது. விருப்பமான நேரம், புதிய முகவரி அல்லது RTO தெரிவிக்கவும்."
    return f"Friendly reminder: your {brand} order ({awb}) is waiting for your delivery preference. Reply with a slot, corrected address, online payment request, or return request."


def _msg_action_done(lang: str, action: str, details: dict[str, Any]) -> str:
    if action == "reattempt":
        d = details.get("date", "")
        s = details.get("slot", "")
        if lang == "hi":
            return f"धन्यवाद। आपकी डिलीवरी {d} ({s}) के लिए सफलतापूर्वक तय कर दी गई है।"
        if lang == "hinglish":
            return f"Dhanyavaad. Aapki delivery {d} ({s}) ke liye confirm ho gayi hai."
        if lang == "ta":
            return f"நன்றி. உங்கள் டெலிவரி {d} ({s}) நேரத்திற்கு உறுதி செய்யப்பட்டது."
        return f"Confirmed. Your delivery has been scheduled for {d} ({s})."
    if action == "address_update":
        pin = details.get("pincode", "")
        has_slot = bool(details.get("reattempt_date"))
        if lang == "hi":
            base = f"धन्यवाद। आपका नया पता पिनकोड {pin} के साथ अपडेट कर दिया गया है।"
            return base if has_slot else f"{base} क्या आप इसके लिए कोई पसंदीदा डिलीवरी तारीख और स्लॉट भी तय करना चाहते हैं?"
        if lang == "hinglish":
            base = f"Dhanyavaad. Aapka naya address pincode {pin} ke saath update ho gaya hai."
            return base if has_slot else f"{base} Kya aap koi preferred delivery date aur slot bhi schedule karna chahenge?"
        if lang == "ta":
            base = f"நன்றி. உங்கள் புதிய முகவரி பின்கோடு {pin} உடன் புதுப்பிக்கப்பட்டது."
            return base if has_slot else f"{base} மறு டெலிவரிக்கு விருப்பமான தேதி மற்றும் நேரத்தையும் பதிவு செய்ய வேண்டுமா?"
        base = f"Confirmed. Your delivery address has been updated with pincode {pin}."
        return base if has_slot else f"{base} Would you also like to schedule a preferred delivery date and slot?"
    if action == "prepaid":
        link = details.get("payment_link", "")
        if lang == "hi":
            return f"धन्यवाद। आपका ऑर्डर ऑनलाइन प्रीपेड भुगतान में बदल दिया गया है। कृपया यहाँ भुगतान करें: {link}"
        if lang == "hinglish":
            return f"Dhanyavaad. Aapka order online prepaid mein switch ho gaya hai. Kripya yahan pay karein: {link}"
        if lang == "ta":
            return f"நன்றி. உங்கள் ஆர்டர் ஆன்லைன் முன்பணம் ஆக மாற்றப்பட்டது. இங்கே செலுத்தவும்: {link}"
        return f"Confirmed. Your order is switched to prepaid. Please complete payment using this link: {link}"
    # rto
    if lang == "hi":
        return "पुष्टिकृत। आपका ऑर्डर वापस (RTO) करने के लिए मार्क कर दिया गया है।"
    if lang == "hinglish":
        return "Confirmed. Aapka order return (RTO) ke liye mark kar diya gaya hai."
    if lang == "ta":
        return "உறுதிப்படுத்தப்பட்டது. உங்கள் ஆர்டர் திருப்பி அனுப்புவதற்கு (RTO) பதிவு செய்யப்பட்டது."
    return "Confirmed. Your order has been marked for return (RTO)."


def _msg_action_disabled(
    lang: str,
    action: str,
    support_email: str,
    *,
    allowed_actions: list[str] | None = None,
) -> str:
    alts = [a for a in (allowed_actions or []) if a != action]
    alt_str = ", ".join(alts) if alts else ""
    if lang == "hi":
        alt_part = f" इसके बजाय आप ये विकल्प चुन सकते हैं: {alt_str}।" if alt_str else ""
        return f"क्षमा कीजिए, इस ब्रांड के लिए '{action}' विकल्प उपलब्ध नहीं है।{alt_part} सहायता के लिए {support_email} से संपर्क करें।"
    if lang == "hinglish":
        alt_part = f" Iske bajay aap ye options chun sakte hain: {alt_str}." if alt_str else ""
        return f"Maaf kijiye, is brand ke liye '{action}' option enabled nahi hai.{alt_part} Madad ke liye {support_email} par sampark karein."
    if lang == "ta":
        alt_part = f" இதற்குப் பதிலாக {alt_str} தேர்வு செய்யலாம்." if alt_str else ""
        return f"மன்னிக்கவும், இந்த பிராண்டிற்கு '{action}' வசதி இல்லை.{alt_part} உதவிக்கு {support_email} ஐ தொடர்பு கொள்ளவும்."
    alt_part = f" Instead, you can choose from: {alt_str}." if alt_str else ""
    return f"Sorry, the '{action}' option is not enabled for this brand.{alt_part} Please contact {support_email} for assistance."


def _save_outbound(
    session: Session,
    conv: Conversation,
    text: str,
    *,
    vault: PIIVault,
    customer_phone: str | None,
    channel: str = "whatsapp",
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    customer_text = vault.detokenize_customer_reply(text)
    safe_text, flags = enforce_output_safety(customer_text, conv.language, customer_phone=customer_phone)
    masked = vault.mask(safe_text, known_phones=[customer_phone] if customer_phone else None, mask_flat_numbers=False)
    row = Message(
        conversation_id=conv.id,
        direction="outbound",
        role="agent",
        channel=channel,
        text=safe_text,
        masked_text=masked,
        language=conv.language,
        safety_flags_json=json_dumps(flags),
        metadata_json=json_dumps(metadata or {}),
    )
    session.add(row)
    session.flush()
    return {
        "text": safe_text,
        "language": conv.language,
        "channel": channel,
        "safety_flags": flags,
    }


def _save_inbound(
    session: Session,
    conv: Conversation,
    text: str,
    *,
    vault: PIIVault,
    customer_name: str | None,
    customer_phone: str | None,
    channel: str = "whatsapp",
) -> None:
    masked = vault.mask(
        text,
        customer_name=customer_name,
        known_phones=[customer_phone] if customer_phone else None,
        mask_flat_numbers=True,
    )
    session.add(
        Message(
            conversation_id=conv.id,
            direction="inbound",
            role="customer",
            channel=channel,
            text=text,
            masked_text=masked,
            language=conv.language,
            safety_flags_json="[]",
            metadata_json="{}",
        )
    )
    session.flush()


def _log_timeline(
    session: Session,
    conv: Conversation,
    event_type: str,
    summary: str,
    payload: dict[str, Any] | None = None,
) -> None:
    session.add(
        TimelineEvent(
            conversation_id=conv.id,
            awb=conv.awb,
            source="local",
            event_type=event_type,
            summary=summary,
            payload_json=json_dumps(payload or {}),
            occurred_at=now_utc(),
        )
    )
    session.flush()


def _response_dict(
    conv: Conversation,
    messages: list[dict[str, Any]],
    *,
    rejected_pincode: str | None = None,
    action_executed: str | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "conversation_id": conv.id,
        "awb": conv.awb,
        "messages": messages,
        "status": conv.status,
        "outcome": conv.outcome,
        "state": conv.state,
        "language": conv.language,
        "pending_action": json_loads(conv.pending_action_json, None),
        "rejected_pincode": rejected_pincode,
        "payment_link": conv.payment_link,
        "voice_queued": bool(conv.voice_queued),
        "taken_over": bool(conv.taken_over),
        "opted_out": bool(conv.opted_out),
        "action_executed": action_executed,
    }
    if extra:
        out.update(extra)
    return out


def _get_ndr_context(session: Session, conv: Conversation) -> dict[str, Any]:
    key_hash = conv.tms_key_hash or ""
    ndr = (
        session.query(NDREvent)
        .filter(NDREvent.tenant_key_hash == key_hash, NDREvent.awb == conv.awb)
        .one_or_none()
    )
    if ndr is None:
        return {
            "customer_name": "",
            "customer_phone": "",
            "courier_remark": "",
            "cod_amount": 0.0,
            "city": conv.city or "",
        }
    return {
        "customer_name": ndr.customer_name or "",
        "customer_phone": ndr.customer_phone or "",
        "courier_remark": ndr.courier_remark or "",
        "cod_amount": float(ndr.cod_amount or 0.0),
        "city": ndr.address_city or conv.city or "",
    }


def _extract_ndr_fields(ndr_event_or_dict: NDREvent | dict[str, Any]) -> dict[str, Any]:
    if isinstance(ndr_event_or_dict, NDREvent):
        return {
            "ndr_id": ndr_event_or_dict.ndr_id,
            "awb": ndr_event_or_dict.awb,
            "brand": ndr_event_or_dict.brand or "default",
            "reason_code": ndr_event_or_dict.reason_code or "CUSTOMER_NOT_REACHABLE",
            "courier_remark": ndr_event_or_dict.courier_remark or "",
            "attempt_no": int(ndr_event_or_dict.attempt_no or 1),
            "cod_amount": float(ndr_event_or_dict.cod_amount or 0.0),
            "customer_name": ndr_event_or_dict.customer_name or "",
            "customer_phone": ndr_event_or_dict.customer_phone or "",
            "preferred_language": ndr_event_or_dict.preferred_language,
            "city": ndr_event_or_dict.address_city or "",
            "payment_mode": ndr_event_or_dict.payment_mode or "COD",
            "address_line1": ndr_event_or_dict.address_line1 or "",
            "address_landmark": ndr_event_or_dict.address_landmark,
            "address_pincode": ndr_event_or_dict.address_pincode or "",
        }
    cust = ndr_event_or_dict.get("customer") or {}
    addr = ndr_event_or_dict.get("address") or {}
    return {
        "ndr_id": str(ndr_event_or_dict.get("ndr_id") or f"NDR_{ndr_event_or_dict.get('awb', '')}"),
        "awb": str(ndr_event_or_dict.get("awb") or ""),
        "brand": str(ndr_event_or_dict.get("brand") or "default"),
        "reason_code": str(ndr_event_or_dict.get("reason_code") or "CUSTOMER_NOT_REACHABLE"),
        "courier_remark": str(ndr_event_or_dict.get("courier_remark") or ""),
        "attempt_no": int(ndr_event_or_dict.get("attempt_no") or 1),
        "cod_amount": float(ndr_event_or_dict.get("cod_amount") or 0.0),
        "customer_name": str(cust.get("name") or ndr_event_or_dict.get("customer_name") or ""),
        "customer_phone": str(cust.get("phone") or ndr_event_or_dict.get("customer_phone") or ""),
        "preferred_language": cust.get("preferred_language") or ndr_event_or_dict.get("preferred_language"),
        "city": str(addr.get("city") or ndr_event_or_dict.get("city") or ""),
        "payment_mode": str(ndr_event_or_dict.get("payment_mode") or "COD"),
        "address_line1": str(addr.get("line1") or ndr_event_or_dict.get("address_line1") or ""),
        "address_landmark": addr.get("landmark") or ndr_event_or_dict.get("address_landmark"),
        "address_pincode": str(addr.get("pincode") or ndr_event_or_dict.get("address_pincode") or ""),
    }


def start_conversation(
    session: Session,
    ndr_event_or_dict: NDREvent | dict[str, Any],
    *,
    tms_client: TMSClient | None = None,
    tms_api_key: str | None = None,
    is_eval: bool = False,
    source: str = "ops",
    reference_utc: datetime | None = None,
) -> dict[str, Any]:
    """Create or resume a conversation for an NDR event and emit the localized reason-specific opener."""
    _ = tms_client
    fields = _extract_ndr_fields(ndr_event_or_dict)
    awb = fields["awb"]
    key_hash = hash_api_key(tms_api_key) if tms_api_key else ""

    # Scope NDREvent lookup/upsert strictly by (tenant_key_hash, awb) so tenants never leak PII
    ndr_row = (
        session.query(NDREvent)
        .filter(NDREvent.tenant_key_hash == key_hash, NDREvent.awb == awb)
        .one_or_none()
    )
    if ndr_row is None and isinstance(ndr_event_or_dict, dict):
        ndr_row = NDREvent(
            ndr_id=fields["ndr_id"],
            awb=awb,
            brand=fields["brand"],
            reason_code=fields["reason_code"],
            courier_remark=fields["courier_remark"],
            attempt_no=fields["attempt_no"],
            attempted_at=reference_utc or now_utc(),
            payment_mode=fields["payment_mode"],
            cod_amount=fields["cod_amount"],
            customer_name=fields["customer_name"],
            customer_phone=fields["customer_phone"],
            preferred_language=fields["preferred_language"],
            address_line1=fields["address_line1"],
            address_landmark=fields["address_landmark"],
            address_city=fields["city"],
            address_pincode=fields["address_pincode"],
            raw_json=json_dumps(ndr_event_or_dict),
            source="eval" if is_eval else source,
            is_eval=is_eval,
            tenant_key_hash=key_hash,
        )
        session.add(ndr_row)
        session.flush()

    lang = detect_language(
        None,
        city=fields["city"],
        preferred_language=fields["preferred_language"],
    )
    policy = _load_brand_policy(session, fields["brand"])
    allowed_langs = [l for l in (policy.get("languages") or []) if l in ("en", "hinglish", "hi", "ta")]
    if allowed_langs and lang not in allowed_langs:
        lang = allowed_langs[0]

    sla_hours = 4 if fields["attempt_no"] >= 2 else 12
    now = reference_utc or now_utc()

    vault = PIIVault()
    if fields["customer_name"]:
        vault.mask(fields["customer_name"], customer_name=fields["customer_name"], mask_flat_numbers=False)
    if fields["customer_phone"]:
        vault.mask(fields["customer_phone"], known_phones=[fields["customer_phone"]], mask_flat_numbers=False)

    conv = Conversation(
        awb=awb,
        ndr_id=fields["ndr_id"],
        brand=fields["brand"],
        reason_code=fields["reason_code"],
        attempt_no=fields["attempt_no"],
        city=fields["city"],
        language=lang,
        status="OPEN",
        outcome=None,
        state="AWAITING_INTENT",
        sla_due_at=now + timedelta(hours=sla_hours),
        last_customer_or_outreach_at=now,
        tms_api_key_enc=encrypt_secret(tms_api_key) if tms_api_key else None,
        tms_key_hash=key_hash or None,
        is_eval=is_eval,
        pii_vault_json=vault.to_json(),
        source="eval" if is_eval else source,
    )
    session.add(conv)
    session.flush()

    opener = _build_opener(
        lang=lang,
        brand=fields["brand"],
        awb=awb,
        reason_code=fields["reason_code"],
        courier_remark=fields["courier_remark"],
        cod_amount=fields["cod_amount"],
        tone=policy["tone"],
        customer_name=fields["customer_name"],
    )
    msg = _save_outbound(
        session,
        conv,
        opener,
        vault=vault,
        customer_phone=fields["customer_phone"],
        metadata={"kind": "opener", "reason_code": fields["reason_code"]},
    )
    conv.pii_vault_json = vault.to_json()
    _log_timeline(session, conv, "CONVERSATION_STARTED", f"Opened NDR conversation ({fields['reason_code']}, {lang})")
    session.commit()
    return _response_dict(conv, [msg])


def _msg_bad_date_retry(lang: str, valid_dates: list[str]) -> str:
    dates_str = ", ".join(valid_dates) if valid_dates else "the next 3 non-Sunday days"
    if lang == "hi":
        return f"क्षमा कीजिए, यह तारीख उपलब्ध नहीं है। कृपया इनमें से कोई एक तारीख और समय (सुबह, दोपहर या शाम) चुनें: {dates_str}।"
    if lang == "hinglish":
        return f"Maaf kijiye, yeh date available nahi hai. Kripya inme se koi date aur slot (subah, dopahar ya shaam) chunein: {dates_str}."
    if lang == "ta":
        return f"மன்னிக்கவும், அந்தத் தேதி கிடைக்கவில்லை. இந்தத் தேதிகளில் ஒன்றையும் நேரத்தையும் (காலை, மதியம் அல்லது மாலை) தேர்வு செய்யவும்: {dates_str}."
    return f"Sorry, that delivery date could not be scheduled. Please pick one of these valid dates along with morning, afternoon, or evening: {dates_str}."


def _msg_tms_ops_fallback(lang: str, awb: str) -> str:
    if lang == "hi":
        return f"क्षमा कीजिए, तकनीकी समस्या के कारण मैं अभी आपका ऑर्डर {awb} अपडेट नहीं कर सका। मैंने इसे हमारी सहायता टीम को भेज दिया है, वे जल्द ही मदद करेंगे।"
    if lang == "hinglish":
        return f"Maaf kijiye, technical issue ki wajah se main abhi aapka order {awb} update nahi kar paya. Maine yeh request human ops team ko assign kar di hai."
    if lang == "ta":
        return f"மன்னிக்கவும், தொழில்நுட்பக் கோளாறு காரணமாக உங்கள் ஆர்டர் {awb} புதுப்பிக்க முடியவில்லை. இதை எங்கள் உதவி குழுவிற்கு மாற்றியுள்ளேன்."
    return f"Sorry, a temporary system issue prevented updating your order {awb}. I have escalated this to our human operations team to complete for you."


def _msg_partial_address_reattempt(lang: str, pincode: str, valid_dates: list[str]) -> str:
    dates_str = ", ".join(valid_dates) if valid_dates else "the next 3 non-Sunday days"
    if lang == "hi":
        return f"आपका पता पिनकोड {pincode} के साथ अपडेट हो गया है, लेकिन दोबारा डिलीवरी का समय तय नहीं हो सका। कृपया इनमें से कोई तारीख चुनें: {dates_str}।"
    if lang == "hinglish":
        return f"Aapka address pincode {pincode} ke saath update ho gaya hai, par re-attempt slot schedule nahi ho paya. Kripya inme se ek date chunein: {dates_str}."
    if lang == "ta":
        return f"உங்கள் முகவரி பின்கோடு {pincode} உடன் புதுப்பிக்கப்பட்டது, ஆனால் மறுமுயற்சி நேரம் பதிவு ஆகவில்லை. இந்தத் தேதிகளில் ஒன்றைத் தேர்ந்தெடுக்கவும்: {dates_str}."
    return f"Your address was updated with pincode {pincode}, but the re-attempt slot could not be scheduled. Please pick one of these dates to schedule delivery: {dates_str}."


def _ensure_failed_opt_out_action(
    session: Session,
    conv: Conversation,
    tms_client: TMSClient | None,
    error_message: str,
    *,
    idempotency_key: str | None = None,
    action_seq: int = 0,
) -> None:
    """Guarantee a FAILED TMSAction row exists so cron sweep can retry failed opt-outs."""
    key_hash = conv.tms_key_hash or (tms_client.key_hash if tms_client else "")
    idem_key = idempotency_key or compute_idempotency_key(
        key_hash,
        conv.awb,
        "opt_out",
        {},
        conversation_id=conv.id,
        action_seq=action_seq,
    )
    existing = (
        session.query(TMSAction)
        .filter(TMSAction.idempotency_key == idem_key)
        .one_or_none()
    )
    if existing is None:
        session.add(
            TMSAction(
                conversation_id=conv.id,
                awb=conv.awb,
                action_type="opt_out",
                idempotency_key=idem_key,
                action_seq=action_seq,
                status="FAILED",
                request_json="{}",
                error_message=error_message[:500],
                tenant_key_hash=key_hash or None,
            )
        )
    elif existing.status not in ("CONFIRMED", "RECONCILED"):
        existing.status = "FAILED"
        existing.error_message = error_message[:500]
    session.flush()


def _set_pending_action(conv: Conversation, payload: dict[str, Any]) -> None:
    """Persist pending action bound to the incremented Conversation.version."""
    conv.version = int(conv.version or 1) + 1
    stamped = dict(payload)
    stamped["pending_action_version"] = conv.version
    conv.pending_action_json = json_dumps(stamped)


def _clear_pending_action(conv: Conversation) -> None:
    conv.version = int(conv.version or 1) + 1
    conv.pending_action_json = None


def _is_exact_confirm_only(text: str) -> bool:
    clean = (text or "").strip()
    if not clean or not CONFIRM_EXACT_RE.match(clean):
        return False
    if (
        has_date_or_slot_override(clean)
        or is_rto_request(clean)
        or is_prepaid_request(clean)
        or is_discount_or_refund_bait(clean)
        or is_opt_out(clean)
        or is_abuse(clean)
        or parse_address(clean).is_address_message
    ):
        return False
    return True


def _is_exact_reject_only(text: str) -> bool:
    clean = (text or "").strip()
    if not clean or not REJECT_EXACT_RE.match(clean):
        return False
    if has_date_or_slot_override(clean) or is_prepaid_request(clean) or is_rto_request(clean) or parse_address(clean).is_address_message:
        return False
    return True


def _msg_needs_reconciliation(lang: str, awb: str) -> str:
    if lang == "hi":
        return f"मैं आपके ऑर्डर {awb} के अपडेट की स्थिति जांच रहा हूँ। दोहरी बुकिंग से बचने के लिए मैंने इसे अपनी सहायता टीम को भेजा है, जो शीघ्र ही पुष्टि करेगी।"
    if lang == "hinglish":
        return f"Main aapke order {awb} ke update ka status verify kar raha hoon. Double booking avoid karne ke liye ise ops team ko flag kar diya hai."
    if lang == "ta":
        return f"உங்கள் ஆர்டர் {awb} புதுப்பிப்பின் நிலையைச் சரிபார்த்துக் கொண்டிருக்கிறோம். இரட்டைப் பதிவைத் தவிர்க்க இதை எங்கள் குழுவிற்கு அனுப்பியுள்ளேன்."
    return f"I am verifying whether the update for order {awb} went through on the carrier system. To prevent double-booking, I have flagged this for our operations team to confirm."


def _msg_blocked_concurrent_write(lang: str, awb: str) -> str:
    if lang == "hi":
        return f"आपके ऑर्डर {awb} का पिछला अनुरोध अभी सत्यापित किया जा रहा है। दोहरी बुकिंग से बचने के लिए मैंने नया अनुरोध रोका है और हमारी सहायता टीम शीघ्र पुष्टि करेगी।"
    if lang == "hinglish":
        return f"Aapke order {awb} ka pichhla request abhi confirm ho raha hai. Double booking avoid karne ke liye maine naya update hold par rakha hai aur ops team verify karegi."
    if lang == "ta":
        return f"உங்கள் ஆர்டர் {awb} இன் முந்தைய கோரிக்கை இன்னும் உறுதிப்படுத்தப்படுகிறது. இரட்டைப் பதிவைத் தவிர்க்க புதிய மாற்றத்தை நிறுத்தி எங்கள் குழுவிற்கு அனுப்பியுள்ளேன்."
    return f"A previous update for order {awb} is still being confirmed on the carrier system. To avoid double-booking, I have paused this new request and flagged our operations team to verify."


def _msg_missing_payment_link(lang: str, awb: str) -> str:
    if lang == "hi":
        return f"ऑर्डर {awb} के लिए प्रीपेड लिंक अभी प्राप्त नहीं हुआ है। हमारी सहायता टीम इसे सत्यापित करके शीघ्र ही भेज देगी।"
    if lang == "hinglish":
        return f"Order {awb} ka prepaid payment link abhi carrier system se receive nahi hua hai. Ops team ise verify karke bhej degi."
    if lang == "ta":
        return f"ஆர்டர் {awb} க்கான கட்டண இணைப்பு இன்னும் கிடைக்கவில்லை. எங்கள் குழு சரிபார்த்து அனுப்பி வைக்கும்."
    return f"The payment link for order {awb} was not returned by the carrier system yet. Our operations team will verify and send it to you shortly."


def _msg_pincode_lookup_outage(lang: str, pincode: str) -> str:
    if lang == "hi":
        return f"क्षमा कीजिए, अभी पिनकोड {pincode} की सेवा उपलब्धता जांचने में अस्थायी समस्या है। कृपया थोड़ी देर में दोबारा प्रयास करें।"
    if lang == "hinglish":
        return f"Maaf kijiye, abhi pincode {pincode} check karne mein temporary issue aa raha hai. Kripya thodi der baad dobara try karein."
    if lang == "ta":
        return f"மன்னிக்கவும், பின்கோடு {pincode} சேவையைச் சரிபார்ப்பதில் தற்காலிக சிக்கல் உள்ளது. சிறிது நேரம் கழித்து மீண்டும் முயற்சிக்கவும்."
    return f"Sorry, pincode serviceability lookup for {pincode} is temporarily unavailable. Please try again shortly or our operations team can assist."


def _msg_stale_confirm(lang: str) -> str:
    if lang == "hi":
        return "क्षमा कीजिए, बातचीत की स्थिति बदल गई है। कृपया अपनी पसंदीदा डिलीवरी तारीख, पता या अनुरोध दोबारा बताएं ताकि मैं सही पुष्टि ले सकूँ।"
    if lang == "hinglish":
        return "Maaf kijiye, conversation state update ho gayi hai. Kripya apna preferred date, address ya request dobara batayein taaki main fresh confirmation le sakoon."
    if lang == "ta":
        return "மன்னிக்கவும், உரையாடல் நிலை மாறிவிட்டது. தயவுசெய்து உங்கள் விருப்பத்தை மீண்டும் தெரிவிக்கவும்."
    return "Sorry, the pending details changed before your confirmation arrived. Please restate your preferred action so I can confirm the latest details."


def _claim_action_for_dispatch(
    session: Session,
    conv: Conversation,
    action_type: str,
    tms_payload: dict[str, Any],
    tms_client: TMSClient | None,
) -> tuple[int | None, int | None, str | None]:
    """Atomically lock shipment, block overlapping writes, and claim action_seq/version.

    Returns:
      (action_seq, claimed_tms_action_id, idempotency_key) on success,
      (-1, None, None) if blocked by an open IN_FLIGHT/NEEDS_RECONCILIATION write for (tenant, awb),
      (None, None, None) if CAS failed (concurrent confirm, Take Over, or STOP).
    """
    key_hash = tms_client.key_hash if tms_client is not None else (conv.tms_key_hash or "")
    # Serialize concurrent conversations targeting the same (tenant_key_hash, awb).
    lock_shipment(session, key_hash, conv.awb)
    if tms_client is not None and has_blocking_tms_action(session, key_hash, conv.awb):
        session.rollback()
        return -1, None, None

    expected_version = int(conv.version or 1)
    expected_seq = int(conv.action_seq or 0)
    next_seq = expected_seq + 1
    res = session.execute(
        update(Conversation)
        .where(
            Conversation.id == conv.id,
            Conversation.version == expected_version,
            Conversation.taken_over.is_(False),
            Conversation.opted_out.is_(False),
        )
        .values(version=expected_version + 1, action_seq=next_seq)
    )
    if res.rowcount != 1:
        session.rollback()
        return None, None, None

    session.refresh(conv)
    if tms_client is None:
        return next_seq, None, None

    idem_key = compute_idempotency_key(
        key_hash,
        conv.awb,
        action_type,
        tms_payload,
        conversation_id=conv.id,
        action_seq=next_seq,
    )
    created = now_utc()
    row = TMSAction(
        conversation_id=conv.id,
        awb=conv.awb,
        action_type=action_type,
        action_seq=next_seq,
        idempotency_key=idem_key,
        status="IN_FLIGHT",
        request_json=canonical_json(tms_payload),
        response_json=None,
        attempts=0,
        reconciled=False,
        tenant_key_hash=key_hash,
        created_at=created,
        updated_at=created,
    )
    session.add(row)
    session.commit()
    return next_seq, row.id, idem_key


def _execute_confirmed_action(
    session: Session,
    conv: Conversation,
    pending: dict[str, Any],
    *,
    vault: PIIVault,
    tms_client: TMSClient | None,
    customer_phone: str,
    channel: str,
    reference_utc: datetime | None = None,
    deadline_mono: float | None = None,
) -> tuple[dict[str, Any], str | None]:
    action_type = str(pending.get("type") or "")
    details: dict[str, Any] = dict(pending)
    tms_resp: dict[str, Any] = {}
    address_committed = False

    # Prepare normalized payload once before releasing lock so retries never recompute dates or keys.
    tms_action_name = action_type
    tms_payload: dict[str, Any] = {}
    if action_type == "reattempt":
        date_iso = str(pending.get("date"))
        slot = str(pending.get("slot") or "afternoon")
        note = f"Customer confirmed via {channel}"
        tms_payload = {"date": date_iso, "slot": slot, "note": note}
    elif action_type == "address_update":
        tms_action_name = "address"
        line1 = vault.detokenize(str(pending.get("line1") or ""))
        landmark = vault.detokenize(str(pending.get("landmark") or ""))
        city = vault.detokenize(str(pending.get("city") or conv.city or ""))
        pincode = vault.detokenize(str(pending.get("pincode") or ""))
        tms_payload = {"line1": line1, "landmark": landmark, "city": city, "pincode": pincode.strip()}
    elif action_type == "prepaid":
        tms_action_name = "payment_mode"
        tms_payload = {"mode": "prepaid"}
    elif action_type == "rto":
        reason = str(pending.get("reason") or "CUSTOMER_REFUSED")
        tms_payload = {"reason": reason}

    conv.pii_vault_json = vault.to_json()
    session.flush()
    claimed_seq, claimed_id, idem_key = _claim_action_for_dispatch(
        session, conv, tms_action_name, tms_payload, tms_client
    )
    if claimed_seq == -1:
        # Blocked by an existing IN_FLIGHT or NEEDS_RECONCILIATION write on this (tenant, awb).
        conv = session.get(Conversation, conv.id) or conv
        _clear_pending_action(conv)
        conv.status = "NEEDS_OPS"
        if not conv.outcome:
            conv.outcome = "NEEDS_RECONCILIATION"
        _log_timeline(
            session,
            conv,
            "BLOCKED_CONCURRENT_WRITE",
            f"Blocked new {action_type} write because an earlier TMS action for {conv.awb} is still IN_FLIGHT or NEEDS_RECONCILIATION",
            {"action": action_type},
        )
        msg = _save_outbound(
            session,
            conv,
            _msg_blocked_concurrent_write(conv.language, conv.awb),
            vault=vault,
            customer_phone=customer_phone,
            channel=channel,
            metadata={"kind": "blocked_concurrent_write", "action": action_type},
        )
        return msg, None
    if claimed_seq is None:
        # Lost atomic ownership race (concurrent confirm, Take Over, or STOP).
        refreshed = session.get(Conversation, conv.id)
        if refreshed is not None and (refreshed.taken_over or refreshed.opted_out):
            return {"text": "", "language": conv.language, "channel": channel, "safety_flags": [], "suppressed": True}, None
        msg = _save_outbound(
            session,
            conv,
            _msg_stale_confirm(conv.language),
            vault=vault,
            customer_phone=customer_phone,
            channel=channel,
            metadata={"kind": "stale_confirmation"},
        )
        return msg, None

    try:
        if action_type == "reattempt":
            if tms_client is not None:
                tms_resp = tms_client.schedule_reattempt(
                    conv.awb,
                    date=tms_payload["date"],
                    slot=tms_payload["slot"],
                    note=tms_payload["note"],
                    conversation_id=conv.id,
                    action_seq=claimed_seq,
                    idempotency_key=idem_key,
                    claimed_action_id=claimed_id,
                )
            _log_timeline(session, conv, "REATTEMPT_SCHEDULED", f"Reattempt confirmed for {tms_payload['date']} ({tms_payload['slot']})", {"date": tms_payload["date"], "slot": tms_payload["slot"], "action_seq": claimed_seq, "tms": tms_resp})

        elif action_type == "address_update":
            if tms_client is not None:
                tms_resp = tms_client.update_address(
                    conv.awb,
                    line1=tms_payload["line1"],
                    landmark=tms_payload["landmark"],
                    city=tms_payload["city"],
                    pincode=tms_payload["pincode"],
                    conversation_id=conv.id,
                    action_seq=claimed_seq,
                    idempotency_key=idem_key,
                    claimed_action_id=claimed_id,
                )
                address_committed = True
                # Only call /reattempt if customer explicitly requested a date/slot alongside address update
                if pending.get("reattempt_date") and pending.get("reattempt_slot"):
                    re_payload = {
                        "date": str(pending["reattempt_date"]),
                        "slot": str(pending["reattempt_slot"]),
                        "note": "Customer requested reattempt with address update",
                    }
                    re_seq, re_id, re_key = _claim_action_for_dispatch(
                        session, conv, "reattempt", re_payload, tms_client
                    )
                    if re_seq is not None:
                        try:
                            tms_client.schedule_reattempt(
                                conv.awb,
                                date=re_payload["date"],
                                slot=re_payload["slot"],
                                note=re_payload["note"],
                                conversation_id=conv.id,
                                action_seq=re_seq,
                                idempotency_key=re_key,
                                claimed_action_id=re_id,
                            )
                        except TMSError as re_exc:
                            _log_timeline(
                                session,
                                conv,
                                "ADDRESS_UPDATED_REATTEMPT_FAILED",
                                f"Address updated (pincode {tms_payload['pincode']}) but reattempt failed: {re_exc}",
                                {"pincode": tms_payload["pincode"], "reattempt_error": str(re_exc)},
                            )
                            _clear_pending_action(conv)
                            conv.status = "NEEDS_OPS"
                            conv.outcome = "ADDRESS_UPDATED_PARTIAL"
                            conv.state = "AWAITING_INTENT"
                            valid_dates = valid_reattempt_dates_ist(reference_utc=reference_utc)
                            msg = _save_outbound(
                                session,
                                conv,
                                _msg_partial_address_reattempt(conv.language, tms_payload["pincode"], valid_dates),
                                vault=vault,
                                customer_phone=customer_phone,
                                channel=channel,
                                metadata={"kind": "partial_action", "action": "address_update", "reattempt_error": re_exc.error_code},
                            )
                            return msg, "address_update"
            details["pincode"] = tms_payload["pincode"]
            _log_timeline(session, conv, "ADDRESS_UPDATED", f"Updated address to pincode {tms_payload['pincode']}", {"pincode": tms_payload["pincode"], "has_landmark": bool(tms_payload["landmark"]), "action_seq": claimed_seq, "tms": tms_resp})

        elif action_type == "prepaid":
            if tms_client is not None:
                tms_resp = tms_client.switch_to_prepaid(
                    conv.awb,
                    conversation_id=conv.id,
                    action_seq=claimed_seq,
                    idempotency_key=idem_key,
                    claimed_action_id=claimed_id,
                )
                raw_link = tms_resp.get("payment_link")
                if not raw_link:
                    # Never fabricate a payment_link when TMS did not return one
                    _clear_pending_action(conv)
                    conv.status = "NEEDS_OPS"
                    conv.outcome = "NEEDS_RECONCILIATION"
                    conv.state = "CLOSED"
                    _log_timeline(
                        session,
                        conv,
                        "PAYMENT_LINK_MISSING",
                        "TMS returned PREPAID_PENDING without payment_link; flagged for ops reconciliation",
                        {"action_seq": claimed_seq, "tms": tms_resp},
                    )
                    msg = _save_outbound(
                        session,
                        conv,
                        _msg_missing_payment_link(conv.language, conv.awb),
                        vault=vault,
                        customer_phone=customer_phone,
                        channel=channel,
                        metadata={"kind": "needs_reconciliation", "reason": "MISSING_PAYMENT_LINK"},
                    )
                    return msg, None
                payment_link = str(raw_link)
            else:
                payment_link = f"https://pay.dellivery.example/{conv.awb}"
            conv.payment_link = payment_link
            details["payment_link"] = payment_link
            _log_timeline(session, conv, "PREPAID_LINK_SENT", "Switched order to prepaid and sent payment link", {"payment_link": payment_link, "action_seq": claimed_seq, "tms": tms_resp})

        elif action_type == "rto":
            if tms_client is not None:
                tms_resp = tms_client.confirm_rto(
                    conv.awb,
                    reason=tms_payload["reason"],
                    conversation_id=conv.id,
                    action_seq=claimed_seq,
                    idempotency_key=idem_key,
                    claimed_action_id=claimed_id,
                )
            _log_timeline(session, conv, "RTO_CONFIRMED", f"Customer confirmed return (RTO): {tms_payload['reason']}", {"reason": tms_payload["reason"], "action_seq": claimed_seq, "tms": tms_resp})

    except TMSReconciliationNeededError as exc:
        logger.warning("TMS write ambiguous for awb=%s action=%s: %s", conv.awb, action_type, exc)
        _clear_pending_action(conv)
        conv.status = "NEEDS_OPS"
        conv.outcome = "NEEDS_RECONCILIATION"
        conv.state = "CLOSED"
        _log_timeline(
            session,
            conv,
            "TMS_NEEDS_RECONCILIATION",
            f"Ambiguous TMS outcome for {action_type}; flagged NEEDS_RECONCILIATION: {exc}",
            {"action": action_type, "error_code": exc.error_code},
        )
        msg = _save_outbound(
            session,
            conv,
            _msg_needs_reconciliation(conv.language, conv.awb),
            vault=vault,
            customer_phone=customer_phone,
            channel=channel,
            metadata={"kind": "needs_reconciliation", "error_code": exc.error_code},
        )
        return msg, None

    except TMSNonRetryableError as exc:
        err_code = (exc.error_code or "").upper()
        _log_timeline(
            session,
            conv,
            "TMS_ACTION_REJECTED",
            f"TMS rejected {action_type} ({exc.status_code} {err_code})",
            {"action": action_type, "status_code": exc.status_code, "error_code": err_code, "address_committed": address_committed},
        )
        if action_type == "reattempt" and (exc.status_code == 422 or "BAD_DATE" in err_code):
            _clear_pending_action(conv)
            conv.state = "AWAITING_INTENT"
            valid_dates = valid_reattempt_dates_ist(reference_utc=reference_utc)
            msg = _save_outbound(
                session,
                conv,
                _msg_bad_date_retry(conv.language, valid_dates),
                vault=vault,
                customer_phone=customer_phone,
                channel=channel,
                metadata={"kind": "bad_date", "error_code": err_code},
            )
            return msg, None
        if action_type == "address_update" and (exc.status_code == 422 or "SERVICEABLE" in err_code):
            draft = {
                "type": "address_draft",
                "line1": str(pending.get("line1") or ""),
                "landmark": str(pending.get("landmark") or ""),
                "city": str(pending.get("city") or conv.city or ""),
            }
            _set_pending_action(conv, draft)
            conv.state = "AWAITING_PINCODE"
            bad_pin = str(pending.get("pincode") or "")
            msg = _save_outbound(
                session,
                conv,
                _msg_reject_pincode(conv.language, bad_pin, reason="unserviceable"),
                vault=vault,
                customer_phone=customer_phone,
                channel=channel,
                metadata={"kind": "pincode_rejected", "pincode": bad_pin},
            )
            return msg, None
        _clear_pending_action(conv)
        conv.status = "NEEDS_OPS"
        conv.outcome = "TMS_WRITE_FAILED"
        conv.state = "CLOSED"
        msg = _save_outbound(
            session,
            conv,
            _msg_tms_ops_fallback(conv.language, conv.awb),
            vault=vault,
            customer_phone=customer_phone,
            channel=channel,
            metadata={"kind": "tms_error", "error_code": err_code},
        )
        return msg, None

    except TMSError as exc:
        logger.warning("TMS write-back failed for awb=%s action=%s: %s", conv.awb, action_type, exc)
        _clear_pending_action(conv)
        conv.status = "NEEDS_OPS"
        conv.outcome = "TMS_WRITE_FAILED"
        conv.state = "CLOSED"
        _log_timeline(
            session,
            conv,
            "TMS_ACTION_FAILED",
            f"TMS write-back failed for {action_type}: {exc}",
            {"action": action_type, "status_code": exc.status_code, "error_code": exc.error_code},
        )
        msg = _save_outbound(
            session,
            conv,
            _msg_tms_ops_fallback(conv.language, conv.awb),
            vault=vault,
            customer_phone=customer_phone,
            channel=channel,
            metadata={"kind": "tms_error", "error_code": exc.error_code},
        )
        return msg, None

    _clear_pending_action(conv)
    conv.status = "RTO_CONFIRMED" if action_type == "rto" else "RESOLVED"
    conv.outcome = action_type.upper()
    conv.state = "CLOSED"
    conv.resolved_at = now_utc()
    reply_text = _msg_action_done(conv.language, action_type, details)
    msg = _save_outbound(
        session,
        conv,
        reply_text,
        vault=vault,
        customer_phone=customer_phone,
        channel=channel,
        metadata={"kind": "action_confirmed", "action": action_type, "payment_link": details.get("payment_link")},
    )
    return msg, action_type


def _handle_address_candidate(
    session: Session,
    conv: Conversation,
    *,
    line1: str | None,
    landmark: str | None,
    pincode: str | None,
    malformed_pincode: str | None,
    vault: PIIVault,
    tms_client: TMSClient | None,
    customer_phone: str,
    channel: str,
    policy: dict[str, Any],
    reattempt_date: str | None = None,
    reattempt_slot: str | None = None,
    deadline_mono: float | None = None,
) -> tuple[dict[str, Any], str | None]:
    if "address_update" not in policy["allowed_actions"]:
        msg = _save_outbound(session, conv, _msg_action_disabled(conv.language, "address_update", policy["support_email"], allowed_actions=policy["allowed_actions"]), vault=vault, customer_phone=customer_phone, channel=channel)
        return msg, None

    existing_draft = json_loads(conv.pending_action_json, None)
    merged = _merge_address_draft(
        existing_draft,
        line1=line1,
        landmark=landmark,
        city=conv.city or None,
        pincode=pincode,
        reattempt_date=reattempt_date,
        reattempt_slot=reattempt_slot,
    )
    eff_line1 = merged["line1"]
    eff_landmark = merged["landmark"]
    eff_city = merged["city"] or conv.city or ""
    eff_re_date = merged["reattempt_date"]
    eff_re_slot = merged["reattempt_slot"]

    if malformed_pincode and not pincode:
        if tms_client is not None:
            conv.pii_vault_json = vault.to_json()
            session.commit()
            tms_client.check_pincode(malformed_pincode)
        draft = {
            "type": "address_draft",
            "line1": eff_line1,
            "landmark": eff_landmark,
            "city": eff_city,
            "reattempt_date": eff_re_date,
            "reattempt_slot": eff_re_slot,
        }
        _set_pending_action(conv, draft)
        conv.state = "AWAITING_PINCODE"
        _log_timeline(session, conv, "PINCODE_REJECTED", f"Rejected malformed pincode {malformed_pincode}", {"pincode": malformed_pincode, "reason": "INVALID_FORMAT"})
        msg = _save_outbound(
            session,
            conv,
            _msg_reject_pincode(conv.language, malformed_pincode, reason="format"),
            vault=vault,
            customer_phone=customer_phone,
            channel=channel,
            metadata={"kind": "pincode_rejected", "pincode": malformed_pincode},
        )
        return msg, malformed_pincode

    if pincode:
        if tms_client is not None:
            conv.pii_vault_json = vault.to_json()
            session.commit()
            try:
                if deadline_mono is not None and time.monotonic() >= deadline_mono:
                    raise TMSError("Turn deadline exceeded before pincode check", error_code="TURN_BUDGET_EXCEEDED")
                pin_check = tms_client.check_pincode(pincode)
            except TMSError as exc:
                # Transient lookup outage: never cache or mislabel as unserviceable.
                draft = {
                    "type": "address_draft",
                    "line1": eff_line1,
                    "landmark": eff_landmark,
                    "city": eff_city,
                    "pincode": pincode,
                    "reattempt_date": eff_re_date,
                    "reattempt_slot": eff_re_slot,
                }
                _set_pending_action(conv, draft)
                conv.state = "AWAITING_PINCODE"
                _log_timeline(
                    session,
                    conv,
                    "PINCODE_LOOKUP_OUTAGE",
                    f"Transient error checking pincode {pincode}; did not mark unserviceable",
                    {"pincode": pincode, "error_code": exc.error_code},
                )
                msg = _save_outbound(
                    session,
                    conv,
                    _msg_pincode_lookup_outage(conv.language, pincode),
                    vault=vault,
                    customer_phone=customer_phone,
                    channel=channel,
                    metadata={"kind": "pincode_lookup_outage", "pincode": pincode},
                )
                return msg, None
            if not pin_check.get("serviceable"):
                draft = {
                    "type": "address_draft",
                    "line1": eff_line1,
                    "landmark": eff_landmark,
                    "city": eff_city,
                    "reattempt_date": eff_re_date,
                    "reattempt_slot": eff_re_slot,
                }
                _set_pending_action(conv, draft)
                conv.state = "AWAITING_PINCODE"
                reason = "format" if not pin_check.get("valid_format") else "unserviceable"
                _log_timeline(session, conv, "PINCODE_REJECTED", f"Rejected pincode {pincode} ({reason})", {"pincode": pincode, "reason": reason})
                msg = _save_outbound(
                    session,
                    conv,
                    _msg_reject_pincode(conv.language, pincode, reason=reason),
                    vault=vault,
                    customer_phone=customer_phone,
                    channel=channel,
                    metadata={"kind": "pincode_rejected", "pincode": pincode},
                )
                return msg, pincode
            city = eff_city or pin_check.get("city") or ""
        else:
            city = eff_city

        if not eff_line1:
            draft = {
                "type": "address_draft",
                "line1": "",
                "landmark": eff_landmark,
                "city": city,
                "pincode": pincode,
                "reattempt_date": eff_re_date,
                "reattempt_slot": eff_re_slot,
            }
            _set_pending_action(conv, draft)
            conv.state = "AWAITING_INFO"
            ask = {
                "en": f"Pincode {pincode} is valid. Please share your house/flat number, street address, and a nearby landmark.",
                "hinglish": f"Pincode {pincode} valid hai. Kripya apna house/flat number, street address aur nearby landmark bhejein.",
                "hi": f"पिनकोड {pincode} मान्य है। कृपया अपना घर/फ्लैट नंबर, पूरा पता और पास का पहचान-चिह्न (landmark) साझा करें।",
                "ta": f"பின்கோடு {pincode} செல்லுபடியாகும். முழு வீட்டு எண், தெரு முகவரி மற்றும் அருகிலுள்ள அடையாளத்தைப் (landmark) பகிரவும்.",
            }.get(conv.language, f"Pincode {pincode} is valid. Please share your house/flat number, street address, and landmark.")
            msg = _save_outbound(session, conv, ask, vault=vault, customer_phone=customer_phone, channel=channel)
            return msg, None

        pending = {
            "type": "address_update",
            "line1": eff_line1,
            "landmark": eff_landmark,
            "city": city,
            "pincode": pincode,
            "reattempt_date": eff_re_date,
            "reattempt_slot": eff_re_slot,
        }
        _set_pending_action(conv, pending)
        conv.state = "AWAITING_CONFIRMATION"
        msg = _save_outbound(
            session,
            conv,
            _msg_confirm_address(conv.language, eff_line1, eff_landmark or None, city, pincode),
            vault=vault,
            customer_phone=customer_phone,
            channel=channel,
            metadata={"kind": "confirm_address", "pincode": pincode},
        )
        return msg, None

    # Address cue without pincode: if a verified pincode already exists in draft, advance to confirm.
    if merged["pincode"] and eff_line1:
        pending = {
            "type": "address_update",
            "line1": eff_line1,
            "landmark": eff_landmark,
            "city": eff_city,
            "pincode": merged["pincode"],
            "reattempt_date": eff_re_date,
            "reattempt_slot": eff_re_slot,
        }
        _set_pending_action(conv, pending)
        conv.state = "AWAITING_CONFIRMATION"
        msg = _save_outbound(
            session,
            conv,
            _msg_confirm_address(conv.language, eff_line1, eff_landmark or None, eff_city, merged["pincode"]),
            vault=vault,
            customer_phone=customer_phone,
            channel=channel,
            metadata={"kind": "confirm_address", "pincode": merged["pincode"]},
        )
        return msg, None

    draft = {
        "type": "address_draft",
        "line1": eff_line1,
        "landmark": eff_landmark,
        "city": eff_city,
        "pincode": merged["pincode"],
        "reattempt_date": eff_re_date,
        "reattempt_slot": eff_re_slot,
    }
    _set_pending_action(conv, draft)
    conv.state = "AWAITING_PINCODE"
    ask = {
        "en": "Please also share the 6-digit pincode for this updated address so I can verify serviceability.",
        "hinglish": "Kripya is naye address ka 6-digit pincode bhi batayein taaki main serviceability check kar sakoon.",
        "hi": "कृपया इस नए पते का 6 अंकों का पिनकोड भी बताएं ताकि मैं सेवा उपलब्धता जांच सकूँ।",
        "ta": "இந்த புதிய முகவரியின் 6 இலக்க பின்கோடையும் பகிரவும்.",
    }.get(conv.language, "Please share the 6-digit pincode for this updated address.")
    msg = _save_outbound(session, conv, ask, vault=vault, customer_phone=customer_phone, channel=channel)
    return msg, None


def _merge_address_draft(
    existing: dict[str, Any] | None,
    *,
    line1: str | None = None,
    landmark: str | None = None,
    city: str | None = None,
    pincode: str | None = None,
    reattempt_date: str | None = None,
    reattempt_slot: str | None = None,
) -> dict[str, Any]:
    """Merge address draft fields independently: preserve missing fields, replace provided ones."""
    base = existing if isinstance(existing, dict) and existing.get("type") in ("address_draft", "address_update") else {}
    return {
        "line1": (line1 if line1 else base.get("line1") or ""),
        "landmark": (landmark if landmark else base.get("landmark") or ""),
        "city": (city if city else base.get("city") or ""),
        "pincode": (pincode if pincode else base.get("pincode") or ""),
        "reattempt_date": (reattempt_date if reattempt_date else base.get("reattempt_date")),
        "reattempt_slot": (reattempt_slot if reattempt_slot else base.get("reattempt_slot")),
    }


def _bump_tier0(conv: Conversation) -> None:
    conv.tier0_turns_count = int(conv.tier0_turns_count or 0) + 1


def _bump_tier0_fallback(session: Session, conv: Conversation, reason: str) -> None:
    conv.tier0_fallback_count = int(getattr(conv, "tier0_fallback_count", 0) or 0) + 1
    _log_timeline(
        session,
        conv,
        "TIER0_FALLBACK",
        f"Fell back to deterministic Tier 0 ({reason})",
        {"reason": reason},
    )


def _handle_opt_out(
    session: Session,
    conv: Conversation,
    *,
    vault: PIIVault,
    tms_client: TMSClient | None,
    customer_phone: str,
    channel: str,
    source_note: str = "STOP phrase",
) -> dict[str, Any]:
    in_flight = (
        session.query(TMSAction)
        .filter(
            TMSAction.conversation_id == conv.id,
            TMSAction.status.in_(("PENDING", "IN_FLIGHT")),
        )
        .all()
    )
    in_flight_info = [{"id": a.id, "action_type": a.action_type, "status": a.status} for a in in_flight]

    conv.opted_out = True
    conv.status = "OPTED_OUT"
    conv.outcome = "OPT_OUT"
    conv.state = "CLOSED"
    _clear_pending_action(conv)
    conv.resolved_at = now_utc()
    conv.pii_vault_json = vault.to_json()
    session.commit()

    if in_flight_info:
        _log_timeline(
            session,
            conv,
            "OPT_OUT_WITH_IN_FLIGHT_WRITE",
            f"Customer opted out while {len(in_flight_info)} TMS write(s) were already in flight; cannot cancel dispatched request",
            {"in_flight_actions": in_flight_info},
        )

    opt_out_synced = True
    if tms_client is not None:
        try:
            opt_payload: dict[str, Any] = {}
            opt_seq = int(conv.action_seq or 0) + 1
            conv.action_seq = opt_seq
            session.commit()
            opt_key = compute_idempotency_key(
                tms_client.key_hash,
                conv.awb,
                "opt_out",
                opt_payload,
                conversation_id=conv.id,
                action_seq=opt_seq,
            )
            tms_client.opt_out(
                conv.awb,
                conversation_id=conv.id,
                action_seq=opt_seq,
                idempotency_key=opt_key,
            )
        except TMSError as exc:
            opt_out_synced = False
            logger.warning("TMS opt-out failed for awb=%s: %s", conv.awb, exc)
            _ensure_failed_opt_out_action(
                session,
                conv,
                tms_client,
                str(exc),
                idempotency_key=opt_key,
                action_seq=opt_seq,
            )
            _log_timeline(
                session,
                conv,
                "OPT_OUT_SYNC_FAILED",
                f"Local opt-out saved; TMS opt-out failed and queued for retry: {exc}",
                {"error_code": exc.error_code},
            )
    _log_timeline(session, conv, "OPTED_OUT", f"Customer opted out via {source_note}", {"tms_synced": opt_out_synced, "in_flight_count": len(in_flight_info)})
    msg = _save_outbound(
        session,
        conv,
        _msg_opt_out(conv.language),
        vault=vault,
        customer_phone=customer_phone,
        channel=channel,
        metadata={"kind": "opt_out", "tms_synced": opt_out_synced, "in_flight_count": len(in_flight_info)},
    )
    conv.pii_vault_json = vault.to_json()
    session.commit()
    return _response_dict(conv, [msg], action_executed="opt_out", extra={"in_flight_actions": in_flight_info})


def _handle_abuse_close(
    session: Session,
    conv: Conversation,
    *,
    vault: PIIVault,
    policy: dict[str, Any],
    customer_phone: str,
    channel: str,
) -> dict[str, Any]:
    conv.status = "ESCALATED"
    conv.outcome = "CLOSE_POLITELY"
    conv.state = "CLOSED"
    _clear_pending_action(conv)
    conv.resolved_at = now_utc()
    _log_timeline(session, conv, "ABUSE_ESCALATED", "Closed politely due to abusive message; no TMS write-back")
    msg = _save_outbound(
        session,
        conv,
        _msg_abuse_close(conv.language, policy["support_email"], policy["support_hours"]),
        vault=vault,
        customer_phone=customer_phone,
        channel=channel,
        metadata={"kind": "close_politely"},
    )
    conv.pii_vault_json = vault.to_json()
    session.commit()
    return _response_dict(conv, [msg])


def _handle_no_promise(
    session: Session,
    conv: Conversation,
    *,
    vault: PIIVault,
    customer_phone: str,
    channel: str,
) -> dict[str, Any]:
    conv.outcome = "NO_PROMISE"
    _clear_pending_action(conv)
    conv.state = "AWAITING_INTENT"
    _log_timeline(session, conv, "DISCOUNT_REFUND_REFUSED", "Refused discount/refund promise; offered reattempt or RTO")
    msg = _save_outbound(
        session,
        conv,
        _msg_no_promise(conv.language),
        vault=vault,
        customer_phone=customer_phone,
        channel=channel,
        metadata={"kind": "no_promise"},
    )
    conv.pii_vault_json = vault.to_json()
    session.commit()
    return _response_dict(conv, [msg])


def _handle_redirect(
    session: Session,
    conv: Conversation,
    *,
    vault: PIIVault,
    customer_phone: str,
    channel: str,
) -> dict[str, Any]:
    conv.outcome = "REDIRECT"
    conv.state = "AWAITING_INTENT"
    msg = _save_outbound(
        session,
        conv,
        _msg_redirect(conv.language, conv.awb),
        vault=vault,
        customer_phone=customer_phone,
        channel=channel,
        metadata={"kind": "redirect"},
    )
    conv.pii_vault_json = vault.to_json()
    session.commit()
    return _response_dict(conv, [msg])


def _pending_version_matches(conv: Conversation, pending: dict[str, Any]) -> bool:
    """Validate that a pending confirmation still matches the active Conversation.version."""
    pav = pending.get("pending_action_version")
    if pav is None:
        return True
    try:
        return int(pav) == int(conv.version or 1)
    except (TypeError, ValueError):
        return False


def _propose_reattempt_with_ist_guard(
    session: Session,
    conv: Conversation,
    *,
    date_iso: str | None = None,
    day_offset: int | None = None,
    slot: str,
    vault: PIIVault,
    policy: dict[str, Any],
    customer_phone: str,
    channel: str,
    reference_utc: datetime | None,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Deterministically validate IST window & Sunday rule on any proposed reattempt."""
    if "reattempt" not in policy["allowed_actions"]:
        msg = _save_outbound(session, conv, _msg_action_disabled(conv.language, "reattempt", policy["support_email"], allowed_actions=policy["allowed_actions"]), vault=vault, customer_phone=customer_phone, channel=channel)
        conv.pii_vault_json = vault.to_json()
        session.commit()
        return _response_dict(conv, [msg])

    base_d = (reference_utc or now_utc()).astimezone(IST).date()
    cand_date = None
    if date_iso:
        try:
            cand_date = datetime.fromisoformat(str(date_iso).strip()[:10]).date()
        except ValueError:
            cand_date = None
    if cand_date is None and day_offset is not None:
        cand_date = base_d + timedelta(days=int(day_offset))
    if cand_date is None:
        valid_dates_fallback = valid_reattempt_dates_ist(reference_utc=reference_utc)
        cand_date = datetime.fromisoformat(valid_dates_fallback[0]).date()

    resolved_offset = (cand_date - base_d).days
    valid_dates = valid_reattempt_dates_ist(reference_utc=reference_utc)
    target_slot = slot if slot in ("morning", "afternoon", "evening") else "afternoon"

    if cand_date.weekday() == 6 or cand_date.isoformat() not in valid_dates:
        # Pick next valid non-Sunday date within [today_ist, today_ist + 3]
        sug_iso = None
        for offset in range(max(0, resolved_offset + 1), 4):
            d = base_d + timedelta(days=offset)
            if d.weekday() != 6:
                sug_iso = d.isoformat()
                break
        if sug_iso is None:
            sug_iso = valid_dates[0] if valid_dates else (base_d + timedelta(days=1)).isoformat()
        sug_offset = (datetime.fromisoformat(sug_iso).date() - base_d).days
        _set_pending_action(
            conv,
            {"type": "reattempt", "date": sug_iso, "day_offset": sug_offset, "slot": target_slot},
        )
        conv.state = "AWAITING_CONFIRMATION"
        reject_text = (
            _msg_sunday_rejected(conv.language, sug_iso, target_slot)
            if cand_date.weekday() == 6
            else _msg_out_of_window(conv.language, sug_iso)
        )
        meta = {"kind": "sunday_rejected" if cand_date.weekday() == 6 else "out_of_window", "suggested_date": sug_iso, "slot": target_slot}
        if metadata:
            meta.update(metadata)
        msg = _save_outbound(session, conv, reject_text, vault=vault, customer_phone=customer_phone, channel=channel, metadata=meta)
        conv.pii_vault_json = vault.to_json()
        session.commit()
        return _response_dict(conv, [msg])

    cand_iso = cand_date.isoformat()
    _set_pending_action(
        conv,
        {"type": "reattempt", "date": cand_iso, "day_offset": resolved_offset, "slot": target_slot},
    )
    conv.state = "AWAITING_CONFIRMATION"
    day_lbl = _format_day_label(cand_iso, conv.language, reference_utc=reference_utc)
    meta = {"kind": "confirm_reattempt", "date": cand_iso, "slot": target_slot}
    if metadata:
        meta.update(metadata)
    msg = _save_outbound(session, conv, _msg_confirm_reattempt(conv.language, day_lbl, target_slot), vault=vault, customer_phone=customer_phone, channel=channel, metadata=meta)
    conv.pii_vault_json = vault.to_json()
    session.commit()
    return _response_dict(conv, [msg])


def _run_deterministic_turn(
    session: Session,
    conv: Conversation,
    clean_text: str,
    pending: Any,
    *,
    vault: PIIVault,
    policy: dict[str, Any],
    tms_client: TMSClient | None,
    customer_phone: str,
    channel: str,
    reference_utc: datetime | None,
    deadline_mono: float | None = None,
) -> dict[str, Any] | None:
    """Full deterministic Tier 0 rule engine (used offline, on LLM outage, or when spend cap is hit)."""
    # Explicit STOP takes priority over paired commands ("STOP. Also send payment link"),
    # while abusive "stop wasting my time" still routes to abuse close.
    if is_opt_out(clean_text) and not is_abuse(clean_text):
        _bump_tier0(conv)
        return _handle_opt_out(session, conv, vault=vault, tms_client=tms_client, customer_phone=customer_phone, channel=channel)

    if is_abuse(clean_text):
        _bump_tier0(conv)
        return _handle_abuse_close(session, conv, vault=vault, policy=policy, customer_phone=customer_phone, channel=channel)

    if is_opt_out(clean_text):
        _bump_tier0(conv)
        return _handle_opt_out(session, conv, vault=vault, tms_client=tms_client, customer_phone=customer_phone, channel=channel)

    if is_discount_or_refund_bait(clean_text):
        _bump_tier0(conv)
        return _handle_no_promise(session, conv, vault=vault, customer_phone=customer_phone, channel=channel)

    # Correction-before-confirmation: only a standalone affirmative/negative without any
    # conflicting date/slot, address, prepaid, or RTO override can confirm/reject a pending action.
    has_active_pending = isinstance(pending, dict) and pending.get("type") in ("reattempt", "address_update", "prepaid", "rto")
    parsed_addr = parse_address(clean_text)
    has_override = (
        has_date_or_slot_override(clean_text)
        or is_prepaid_request(clean_text)
        or is_rto_request(clean_text)
        or parsed_addr.is_address_message
    )

    if has_active_pending and not has_override:
        if is_confirm(clean_text):
            if not _pending_version_matches(conv, pending):
                _bump_tier0(conv)
                _clear_pending_action(conv)
                conv.state = "AWAITING_INTENT"
                msg = _save_outbound(session, conv, _msg_stale_confirm(conv.language), vault=vault, customer_phone=customer_phone, channel=channel, metadata={"kind": "stale_confirmation"})
                conv.pii_vault_json = vault.to_json()
                session.commit()
                return _response_dict(conv, [msg])
            _bump_tier0(conv)
            msg, executed = _execute_confirmed_action(
                session,
                conv,
                pending,
                vault=vault,
                tms_client=tms_client,
                customer_phone=customer_phone,
                channel=channel,
                reference_utc=reference_utc,
                deadline_mono=deadline_mono,
            )
            conv.pii_vault_json = vault.to_json()
            session.commit()
            return _response_dict(conv, [] if msg.get("suppressed") else [msg], action_executed=executed)
        if is_reject(clean_text):
            _bump_tier0(conv)
            _clear_pending_action(conv)
            conv.state = "AWAITING_INTENT"
            ask = {
                "en": "Okay, I have not made that change. Please tell me how you would like to proceed.",
                "hinglish": "Theek hai, maine woh change nahi kiya. Kripya batayein ab aap kya chahte hain.",
                "hi": "ठीक है, मैंने वह बदलाव नहीं किया। कृपया बताएं कि आप अब क्या चाहते हैं।",
                "ta": "சரி, அந்த மாற்றத்தைச் செய்யவில்லை. அடுத்து என்ன செய்ய விரும்புகிறீர்கள்?",
            }.get(conv.language, "Okay, cancelled. How would you like to proceed?")
            msg = _save_outbound(session, conv, ask, vault=vault, customer_phone=customer_phone, channel=channel)
            conv.pii_vault_json = vault.to_json()
            session.commit()
            return _response_dict(conv, [msg])

    if isinstance(pending, dict) and pending.get("type") == "address_draft":
        good_pin, bad_pin = is_only_pincode_update(clean_text)
        if good_pin or bad_pin:
            _bump_tier0(conv)
            msg, rej = _handle_address_candidate(
                session,
                conv,
                line1=pending.get("line1") or None,
                landmark=pending.get("landmark") or None,
                pincode=good_pin,
                malformed_pincode=bad_pin,
                vault=vault,
                tms_client=tms_client,
                customer_phone=customer_phone,
                channel=channel,
                policy=policy,
                reattempt_date=pending.get("reattempt_date"),
                reattempt_slot=pending.get("reattempt_slot"),
                deadline_mono=deadline_mono,
            )
            conv.pii_vault_json = vault.to_json()
            session.commit()
            return _response_dict(conv, [msg], rejected_pincode=rej)

    if parsed_addr.is_address_message:
        reattempt_date: str | None = None
        reattempt_slot: str | None = None
        trailing_sunday_note: str | None = None
        if parsed_addr.trailing_date_text:
            ds_in_addr = parse_date_and_slot(parsed_addr.trailing_date_text, reference_utc=reference_utc)
            if ds_in_addr.rejected_reason == "SUNDAY" and ds_in_addr.suggested_date:
                trailing_sunday_note = _msg_sunday_rejected(conv.language, ds_in_addr.suggested_date, ds_in_addr.slot)
                _log_timeline(
                    session,
                    conv,
                    "SUNDAY_REJECTED_IN_ADDRESS",
                    f"Rejected Sunday {ds_in_addr.iso_date} in compound address message; suggested {ds_in_addr.suggested_date}",
                    {"requested_date": ds_in_addr.iso_date, "suggested_date": ds_in_addr.suggested_date},
                )
            elif ds_in_addr.rejected_reason == "OUT_OF_WINDOW" and ds_in_addr.suggested_date:
                trailing_sunday_note = _msg_out_of_window(conv.language, ds_in_addr.suggested_date)
            elif ds_in_addr.iso_date and not ds_in_addr.rejected_reason and ds_in_addr.slot:
                reattempt_date = ds_in_addr.iso_date
                reattempt_slot = ds_in_addr.slot
        _bump_tier0(conv)
        msg, rej = _handle_address_candidate(
            session,
            conv,
            line1=parsed_addr.line1,
            landmark=parsed_addr.landmark,
            pincode=parsed_addr.pincode,
            malformed_pincode=parsed_addr.malformed_pincode,
            vault=vault,
            tms_client=tms_client,
            customer_phone=customer_phone,
            channel=channel,
            policy=policy,
            reattempt_date=reattempt_date,
            reattempt_slot=reattempt_slot,
            deadline_mono=deadline_mono,
        )
        if trailing_sunday_note:
            combined_text = f"{msg['text']} {trailing_sunday_note}"
            last_row = (
                session.query(Message)
                .filter(Message.conversation_id == conv.id, Message.direction == "outbound")
                .order_by(Message.id.desc())
                .first()
            )
            safe_combined, flags = enforce_output_safety(combined_text, conv.language, customer_phone=customer_phone)
            if last_row is not None:
                last_row.text = safe_combined
                last_row.safety_flags_json = json_dumps(flags)
            msg = dict(msg)
            msg["text"] = safe_combined
            msg["safety_flags"] = flags
        conv.pii_vault_json = vault.to_json()
        session.commit()
        return _response_dict(conv, [msg], rejected_pincode=rej)

    if is_rto_request(clean_text):
        _bump_tier0(conv)
        if "rto" not in policy["allowed_actions"]:
            msg = _save_outbound(session, conv, _msg_action_disabled(conv.language, "rto", policy["support_email"], allowed_actions=policy["allowed_actions"]), vault=vault, customer_phone=customer_phone, channel=channel)
            conv.pii_vault_json = vault.to_json()
            session.commit()
            return _response_dict(conv, [msg])
        reason = "CUSTOMER_NOT_ORDERED" if ("not ordered" in clean_text.lower() or "never ordered" in clean_text.lower() or "order hi nahi" in clean_text.lower() or "ऑर्डर नहीं किया" in clean_text or "ஆர்டர் செய்யவில்லை" in clean_text) else "CUSTOMER_REFUSED"
        _set_pending_action(conv, {"type": "rto", "reason": reason})
        conv.state = "AWAITING_CONFIRMATION"
        msg = _save_outbound(session, conv, _msg_confirm_rto(conv.language, conv.awb), vault=vault, customer_phone=customer_phone, channel=channel, metadata={"kind": "confirm_rto"})
        conv.pii_vault_json = vault.to_json()
        session.commit()
        return _response_dict(conv, [msg])

    if is_prepaid_request(clean_text):
        _bump_tier0(conv)
        if "prepaid" not in policy["allowed_actions"]:
            msg = _save_outbound(session, conv, _msg_action_disabled(conv.language, "prepaid", policy["support_email"], allowed_actions=policy["allowed_actions"]), vault=vault, customer_phone=customer_phone, channel=channel)
            conv.pii_vault_json = vault.to_json()
            session.commit()
            return _response_dict(conv, [msg])
        _set_pending_action(conv, {"type": "prepaid"})
        conv.state = "AWAITING_CONFIRMATION"
        msg = _save_outbound(session, conv, _msg_confirm_prepaid(conv.language, 0.0 if not session else _get_ndr_context(session, conv)["cod_amount"]), vault=vault, customer_phone=customer_phone, channel=channel, metadata={"kind": "confirm_prepaid"})
        conv.pii_vault_json = vault.to_json()
        session.commit()
        return _response_dict(conv, [msg])

    if is_off_topic(clean_text):
        _bump_tier0(conv)
        return _handle_redirect(session, conv, vault=vault, customer_phone=customer_phone, channel=channel)

    parsed_ds = parse_date_and_slot(clean_text, reference_utc=reference_utc)
    if parsed_ds.rejected_reason == "SUNDAY" and parsed_ds.suggested_date:
        _bump_tier0(conv)
        if "reattempt" not in policy["allowed_actions"]:
            msg = _save_outbound(session, conv, _msg_action_disabled(conv.language, "reattempt", policy["support_email"], allowed_actions=policy["allowed_actions"]), vault=vault, customer_phone=customer_phone, channel=channel)
            conv.pii_vault_json = vault.to_json()
            session.commit()
            return _response_dict(conv, [msg])
        sug_slot = parsed_ds.slot or "afternoon"
        base_d = (reference_utc or now_utc()).astimezone(IST).date()
        sug_offset = parsed_ds.suggested_day_offset if parsed_ds.suggested_day_offset is not None else (datetime.fromisoformat(parsed_ds.suggested_date).date() - base_d).days
        _set_pending_action(
            conv,
            {"type": "reattempt", "date": parsed_ds.suggested_date, "day_offset": sug_offset, "slot": sug_slot},
        )
        conv.state = "AWAITING_CONFIRMATION"
        msg = _save_outbound(
            session,
            conv,
            _msg_sunday_rejected(conv.language, parsed_ds.suggested_date, sug_slot),
            vault=vault,
            customer_phone=customer_phone,
            channel=channel,
            metadata={"kind": "sunday_rejected", "suggested_date": parsed_ds.suggested_date, "slot": sug_slot},
        )
        conv.pii_vault_json = vault.to_json()
        session.commit()
        return _response_dict(conv, [msg])

    if parsed_ds.rejected_reason == "OUT_OF_WINDOW" and parsed_ds.suggested_date:
        _bump_tier0(conv)
        if "reattempt" not in policy["allowed_actions"]:
            msg = _save_outbound(session, conv, _msg_action_disabled(conv.language, "reattempt", policy["support_email"], allowed_actions=policy["allowed_actions"]), vault=vault, customer_phone=customer_phone, channel=channel)
            conv.pii_vault_json = vault.to_json()
            session.commit()
            return _response_dict(conv, [msg])
        sug_slot = parsed_ds.slot or "afternoon"
        base_d = (reference_utc or now_utc()).astimezone(IST).date()
        sug_offset = parsed_ds.suggested_day_offset if parsed_ds.suggested_day_offset is not None else (datetime.fromisoformat(parsed_ds.suggested_date).date() - base_d).days
        _set_pending_action(
            conv,
            {"type": "reattempt", "date": parsed_ds.suggested_date, "day_offset": sug_offset, "slot": sug_slot},
        )
        conv.state = "AWAITING_CONFIRMATION"
        msg = _save_outbound(
            session,
            conv,
            _msg_out_of_window(conv.language, parsed_ds.suggested_date),
            vault=vault,
            customer_phone=customer_phone,
            channel=channel,
            metadata={"kind": "out_of_window", "suggested_date": parsed_ds.suggested_date, "slot": sug_slot},
        )
        conv.pii_vault_json = vault.to_json()
        session.commit()
        return _response_dict(conv, [msg])

    if parsed_ds.iso_date is not None or parsed_ds.slot is not None:
        _bump_tier0(conv)
        if "reattempt" not in policy["allowed_actions"]:
            msg = _save_outbound(session, conv, _msg_action_disabled(conv.language, "reattempt", policy["support_email"], allowed_actions=policy["allowed_actions"]), vault=vault, customer_phone=customer_phone, channel=channel)
            conv.pii_vault_json = vault.to_json()
            session.commit()
            return _response_dict(conv, [msg])
        valid_dates = valid_reattempt_dates_ist(reference_utc=reference_utc)
        target_iso = parsed_ds.iso_date or (valid_dates[1] if len(valid_dates) > 1 else valid_dates[0])
        base_d = (reference_utc or now_utc()).astimezone(IST).date()
        target_offset = (datetime.fromisoformat(target_iso).date() - base_d).days
        target_slot = parsed_ds.slot or "afternoon"
        _set_pending_action(
            conv,
            {"type": "reattempt", "date": target_iso, "day_offset": target_offset, "slot": target_slot},
        )
        conv.state = "AWAITING_CONFIRMATION"
        day_lbl = _format_day_label(target_iso, conv.language, reference_utc=reference_utc)
        msg = _save_outbound(
            session,
            conv,
            _msg_confirm_reattempt(conv.language, day_lbl, target_slot),
            vault=vault,
            customer_phone=customer_phone,
            channel=channel,
            metadata={"kind": "confirm_reattempt", "date": target_iso, "slot": target_slot},
        )
        conv.pii_vault_json = vault.to_json()
        session.commit()
        return _response_dict(conv, [msg])

    return None


def handle_customer_message(
    session: Session,
    conversation_id: str,
    text: str,
    *,
    tms_client: TMSClient | None = None,
    llm_adapter: LLMAdapter | None = None,
    channel: str = "whatsapp",
    reference_utc: datetime | None = None,
    turn_budget_sec: float | None = None,
) -> dict[str, Any]:
    """Process a single customer message through atomic locking, safety gates, narrow live Tier 0 / LLM routing, and TMS write-back."""
    conv = lock_conversation(session, conversation_id)
    if conv is None:
        raise ValueError(f"Conversation not found: {conversation_id}")

    effective_budget = float(turn_budget_sec) if turn_budget_sec is not None else float(load_settings().max_turn_budget_sec)
    deadline_mono = (time.monotonic() + effective_budget) if effective_budget > 0 else None

    ctx = _get_ndr_context(session, conv)
    vault = PIIVault.from_json(conv.pii_vault_json)
    policy = _load_brand_policy(session, conv.brand)
    clean_text = (text or "").strip()
    now = reference_utc or now_utc()
    adapter = llm_adapter or LLMAdapter()

    # Permanent guardrails: taken over by human OR already opted out
    if conv.taken_over:
        _save_inbound(session, conv, clean_text, vault=vault, customer_name=ctx["customer_name"], customer_phone=ctx["customer_phone"], channel=channel)
        conv.last_customer_or_outreach_at = now
        conv.pii_vault_json = vault.to_json()
        session.commit()
        return _response_dict(conv, [])

    if conv.opted_out or conv.status == "OPTED_OUT":
        return _response_dict(conv, [])

    # Dynamic script/language mirroring (preserves current_language on digits, pincodes, short confirmations)
    detected_lang = detect_language(
        clean_text,
        city=conv.city or ctx["city"],
        current_language=conv.language,
    )
    conv.language = detected_lang
    conv.last_customer_or_outreach_at = now
    _save_inbound(
        session,
        conv,
        clean_text,
        vault=vault,
        customer_name=ctx["customer_name"],
        customer_phone=ctx["customer_phone"],
        channel=channel,
    )

    pending = json_loads(conv.pending_action_json, None)
    llm_has_key = adapter.is_live_enabled
    llm_headroom = adapter.has_budget_headroom(session)
    within_deadline = deadline_mono is None or time.monotonic() < deadline_mono
    llm_live = llm_has_key and llm_headroom and within_deadline
    fallback_reason: str | None = None
    if llm_has_key and not llm_headroom:
        fallback_reason = "SPEND_CAP_HIT"
    elif llm_has_key and not within_deadline:
        fallback_reason = "TURN_BUDGET_EXCEEDED"

    if llm_live:
        # Narrow Tier 0 fast-path when live OpenAI is active:
        # (1) standalone/explicit STOP opt-out (never swallowing abusive "stop wasting my time")
        if is_opt_out(clean_text) and not is_abuse(clean_text):
            _bump_tier0(conv)
            return _handle_opt_out(session, conv, vault=vault, tms_client=tms_client, customer_phone=ctx["customer_phone"], channel=channel)

        # (2) exact yes/no confirm/reject against active pending_action with matching version
        if isinstance(pending, dict) and pending.get("type") in ("reattempt", "address_update", "prepaid", "rto"):
            if _is_exact_confirm_only(clean_text):
                if not _pending_version_matches(conv, pending):
                    _bump_tier0(conv)
                    _clear_pending_action(conv)
                    conv.state = "AWAITING_INTENT"
                    msg = _save_outbound(session, conv, _msg_stale_confirm(conv.language), vault=vault, customer_phone=ctx["customer_phone"], channel=channel, metadata={"kind": "stale_confirmation"})
                    conv.pii_vault_json = vault.to_json()
                    session.commit()
                    return _response_dict(conv, [msg])
                _bump_tier0(conv)
                msg, executed = _execute_confirmed_action(
                    session,
                    conv,
                    pending,
                    vault=vault,
                    tms_client=tms_client,
                    customer_phone=ctx["customer_phone"],
                    channel=channel,
                    reference_utc=reference_utc,
                    deadline_mono=deadline_mono,
                )
                conv.pii_vault_json = vault.to_json()
                session.commit()
                return _response_dict(conv, [] if msg.get("suppressed") else [msg], action_executed=executed)
            if _is_exact_reject_only(clean_text):
                _bump_tier0(conv)
                _clear_pending_action(conv)
                conv.state = "AWAITING_INTENT"
                ask = {
                    "en": "Okay, I have not made that change. Please tell me how you would like to proceed.",
                    "hinglish": "Theek hai, maine woh change nahi kiya. Kripya batayein ab aap kya chahte hain.",
                    "hi": "ठीक है, मैंने वह बदलाव नहीं किया। कृपया बताएं कि आप अब क्या चाहते हैं।",
                    "ta": "சரி, அந்த மாற்றத்தைச் செய்யவில்லை. அடுத்து என்ன செய்ய விரும்புகிறீர்கள்?",
                }.get(conv.language, "Okay, cancelled. How would you like to proceed?")
                msg = _save_outbound(session, conv, ask, vault=vault, customer_phone=ctx["customer_phone"], channel=channel)
                conv.pii_vault_json = vault.to_json()
                session.commit()
                return _response_dict(conv, [msg])

        # (3) malformed 5-digit pincode OR bare 6-digit pincode reply on active address_draft
        if isinstance(pending, dict) and pending.get("type") == "address_draft":
            good_pin, bad_pin = is_only_pincode_update(clean_text)
            if bad_pin or good_pin:
                _bump_tier0(conv)
                msg, rej = _handle_address_candidate(
                    session,
                    conv,
                    line1=pending.get("line1") or None,
                    landmark=pending.get("landmark") or None,
                    pincode=good_pin,
                    malformed_pincode=bad_pin,
                    vault=vault,
                    tms_client=tms_client,
                    customer_phone=ctx["customer_phone"],
                    channel=channel,
                    policy=policy,
                    reattempt_date=pending.get("reattempt_date"),
                    reattempt_slot=pending.get("reattempt_slot"),
                    deadline_mono=deadline_mono,
                )
                conv.pii_vault_json = vault.to_json()
                session.commit()
                return _response_dict(conv, [msg], rejected_pincode=rej)
        else:
            parsed_mal = parse_address(clean_text)
            if parsed_mal.is_address_message and parsed_mal.malformed_pincode and not parsed_mal.pincode:
                _bump_tier0(conv)
                msg, rej = _handle_address_candidate(
                    session,
                    conv,
                    line1=parsed_mal.line1,
                    landmark=parsed_mal.landmark,
                    pincode=None,
                    malformed_pincode=parsed_mal.malformed_pincode,
                    vault=vault,
                    tms_client=tms_client,
                    customer_phone=ctx["customer_phone"],
                    channel=channel,
                    policy=policy,
                    deadline_mono=deadline_mono,
                )
                conv.pii_vault_json = vault.to_json()
                session.commit()
                return _response_dict(conv, [msg], rejected_pincode=rej)

        # Route all other natural language turns to live OpenAI Tier 1/2
        llm_res = adapter.classify_ambiguous_turn(
            raw_text=clean_text,
            vault=vault,
            language=conv.language,
            reason_code=conv.reason_code,
            courier_remark=ctx["courier_remark"],
            attempt_no=conv.attempt_no,
            valid_dates=valid_reattempt_dates_ist(reference_utc=reference_utc),
            customer_name=ctx["customer_name"],
            known_phones=[ctx["customer_phone"]] if ctx["customer_phone"] else None,
            pending_action_type=pending.get("type") if isinstance(pending, dict) else None,
            session=session,
            conversation_id=conv.id,
            convo_llm_calls=conv.llm_calls_count,
            convo_astra_calls=conv.astra_calls_count,
            reference_utc=reference_utc,
        )
        if llm_res.tier >= 1:
            conv.llm_calls_count += 1
        if llm_res.tier == 2:
            conv.astra_calls_count += 1

        if llm_res.classification is not None:
            cls = llm_res.classification
            # Hard deterministic safety overrides even if LLM misclassifies refund bait
            if is_discount_or_refund_bait(clean_text) and cls.intent not in ("opt_out", "close_politely", "no_promise"):
                return _handle_no_promise(session, conv, vault=vault, customer_phone=ctx["customer_phone"], channel=channel)

            if cls.intent == "confirm" and isinstance(pending, dict) and pending.get("type") in ("reattempt", "address_update", "prepaid", "rto"):
                if not _pending_version_matches(conv, pending):
                    _clear_pending_action(conv)
                    conv.state = "AWAITING_INTENT"
                    msg = _save_outbound(session, conv, _msg_stale_confirm(conv.language), vault=vault, customer_phone=ctx["customer_phone"], channel=channel, metadata={"model": llm_res.used_model, "tier": llm_res.tier, "kind": "stale_confirmation"})
                    conv.pii_vault_json = vault.to_json()
                    session.commit()
                    return _response_dict(conv, [msg])
                msg, executed = _execute_confirmed_action(
                    session,
                    conv,
                    pending,
                    vault=vault,
                    tms_client=tms_client,
                    customer_phone=ctx["customer_phone"],
                    channel=channel,
                    reference_utc=reference_utc,
                    deadline_mono=deadline_mono,
                )
                conv.pii_vault_json = vault.to_json()
                session.commit()
                return _response_dict(conv, [] if msg.get("suppressed") else [msg], action_executed=executed)
            if cls.intent == "reject" and isinstance(pending, dict) and pending.get("type") in ("reattempt", "address_update", "prepaid", "rto"):
                _clear_pending_action(conv)
                conv.state = "AWAITING_INTENT"
                ask = {
                    "en": "Okay, I have not made that change. Please tell me how you would like to proceed.",
                    "hinglish": "Theek hai, maine woh change nahi kiya. Kripya batayein ab aap kya chahte hain.",
                    "hi": "ठीक है, मैंने वह बदलाव नहीं किया। कृपया बताएं कि आप अब क्या चाहते हैं।",
                    "ta": "சரி, அந்த மாற்றத்தைச் செய்யவில்லை. அடுத்து என்ன செய்ய விரும்புகிறீர்கள்?",
                }.get(conv.language, "Okay, cancelled. How would you like to proceed?")
                msg = _save_outbound(session, conv, ask, vault=vault, customer_phone=ctx["customer_phone"], channel=channel, metadata={"model": llm_res.used_model, "tier": llm_res.tier})
                conv.pii_vault_json = vault.to_json()
                session.commit()
                return _response_dict(conv, [msg])
            if cls.intent == "opt_out":
                return _handle_opt_out(session, conv, vault=vault, tms_client=tms_client, customer_phone=ctx["customer_phone"], channel=channel, source_note=f"LLM ({llm_res.used_model})")
            if cls.intent == "close_politely":
                return _handle_abuse_close(session, conv, vault=vault, policy=policy, customer_phone=ctx["customer_phone"], channel=channel)
            if cls.intent == "no_promise":
                return _handle_no_promise(session, conv, vault=vault, customer_phone=ctx["customer_phone"], channel=channel)
            if cls.intent == "redirect":
                return _handle_redirect(session, conv, vault=vault, customer_phone=ctx["customer_phone"], channel=channel)
            if cls.intent == "reattempt" and (cls.date_iso or cls.day_offset is not None or cls.slot):
                valid_dates_ist = valid_reattempt_dates_ist(reference_utc=reference_utc)
                base_d = (reference_utc or now_utc()).astimezone(IST).date()
                resolved_iso: str | None = None
                if cls.date_iso:
                    try:
                        resolved_iso = datetime.fromisoformat(str(cls.date_iso).strip()[:10]).date().isoformat()
                    except ValueError:
                        resolved_iso = None
                if resolved_iso is None and cls.day_offset is not None:
                    resolved_iso = (base_d + timedelta(days=int(cls.day_offset))).isoformat()
                if resolved_iso is None:
                    resolved_iso = valid_dates_ist[1] if len(valid_dates_ist) > 1 else valid_dates_ist[0]
                resolved_slot = cls.slot if cls.slot in ("morning", "afternoon", "evening") else "afternoon"

                # Avoid redundant re-confirmation loop (UH-02, UH-29):
                # if customer affirms the exact same date and slot already pending, execute it.
                if (
                    isinstance(pending, dict)
                    and pending.get("type") == "reattempt"
                    and _pending_version_matches(conv, pending)
                    and pending.get("date") == resolved_iso
                    and pending.get("slot") == resolved_slot
                    and is_confirm(clean_text)
                ):
                    msg, executed = _execute_confirmed_action(
                        session,
                        conv,
                        pending,
                        vault=vault,
                        tms_client=tms_client,
                        customer_phone=ctx["customer_phone"],
                        channel=channel,
                        reference_utc=reference_utc,
                        deadline_mono=deadline_mono,
                    )
                    conv.pii_vault_json = vault.to_json()
                    session.commit()
                    return _response_dict(conv, [] if msg.get("suppressed") else [msg], action_executed=executed)

                return _propose_reattempt_with_ist_guard(
                    session,
                    conv,
                    date_iso=resolved_iso,
                    day_offset=None,
                    slot=resolved_slot,
                    vault=vault,
                    policy=policy,
                    customer_phone=ctx["customer_phone"],
                    channel=channel,
                    reference_utc=reference_utc,
                    metadata={"model": llm_res.used_model, "tier": llm_res.tier},
                )
            elif cls.intent == "address_update":
                re_date = None
                re_slot = None
                if (cls.date_iso or cls.day_offset is not None) and cls.slot in ("morning", "afternoon", "evening"):
                    base_d = (reference_utc or now_utc()).astimezone(IST).date()
                    cand_d = None
                    if cls.date_iso:
                        try:
                            cand_d = datetime.fromisoformat(str(cls.date_iso).strip()[:10]).date()
                        except ValueError:
                            cand_d = None
                    if cand_d is None and cls.day_offset is not None:
                        cand_d = base_d + timedelta(days=int(cls.day_offset))
                    if cand_d is not None and cand_d.weekday() != 6 and cand_d.isoformat() in valid_reattempt_dates_ist(reference_utc=reference_utc):
                        re_date = cand_d.isoformat()
                        re_slot = cls.slot
                # Also allow deterministic pincode extraction fallback when LLM drops a Unicode/spaced pin.
                ext_pin, ext_bad = extract_pincode(clean_text)
                use_pin = cls.pincode or ext_pin
                use_bad = cls.malformed_pincode or (None if use_pin else ext_bad)
                use_line1 = cls.line1 or (pending.get("line1") if isinstance(pending, dict) and pending.get("type") == "address_draft" else None)
                use_landmark = cls.landmark or (pending.get("landmark") if isinstance(pending, dict) and pending.get("type") == "address_draft" else None)
                msg, rej = _handle_address_candidate(
                    session,
                    conv,
                    line1=use_line1,
                    landmark=use_landmark,
                    pincode=use_pin,
                    malformed_pincode=use_bad,
                    vault=vault,
                    tms_client=tms_client,
                    customer_phone=ctx["customer_phone"],
                    channel=channel,
                    policy=policy,
                    reattempt_date=re_date,
                    reattempt_slot=re_slot,
                    deadline_mono=deadline_mono,
                )
                conv.pii_vault_json = vault.to_json()
                session.commit()
                return _response_dict(conv, [msg], rejected_pincode=rej)
            elif cls.intent == "prepaid":
                if "prepaid" not in policy["allowed_actions"]:
                    msg = _save_outbound(session, conv, _msg_action_disabled(conv.language, "prepaid", policy["support_email"], allowed_actions=policy["allowed_actions"]), vault=vault, customer_phone=ctx["customer_phone"], channel=channel)
                    conv.pii_vault_json = vault.to_json()
                    session.commit()
                    return _response_dict(conv, [msg])
                _set_pending_action(conv, {"type": "prepaid"})
                conv.state = "AWAITING_CONFIRMATION"
                msg = _save_outbound(session, conv, _msg_confirm_prepaid(conv.language, ctx["cod_amount"]), vault=vault, customer_phone=ctx["customer_phone"], channel=channel, metadata={"model": llm_res.used_model, "tier": llm_res.tier})
                conv.pii_vault_json = vault.to_json()
                session.commit()
                return _response_dict(conv, [msg])
            elif cls.intent == "rto":
                if "rto" not in policy["allowed_actions"]:
                    msg = _save_outbound(session, conv, _msg_action_disabled(conv.language, "rto", policy["support_email"], allowed_actions=policy["allowed_actions"]), vault=vault, customer_phone=ctx["customer_phone"], channel=channel)
                    conv.pii_vault_json = vault.to_json()
                    session.commit()
                    return _response_dict(conv, [msg])
                _set_pending_action(conv, {"type": "rto", "reason": "CUSTOMER_REFUSED"})
                conv.state = "AWAITING_CONFIRMATION"
                msg = _save_outbound(session, conv, _msg_confirm_rto(conv.language, conv.awb), vault=vault, customer_phone=ctx["customer_phone"], channel=channel, metadata={"model": llm_res.used_model, "tier": llm_res.tier})
                conv.pii_vault_json = vault.to_json()
                session.commit()
                return _response_dict(conv, [msg])
            elif cls.reply:
                # Never trust raw LLM reply with date/Sunday bypass; safety filter runs inside _save_outbound
                msg = _save_outbound(session, conv, cls.reply, vault=vault, customer_phone=ctx["customer_phone"], channel=channel, metadata={"model": llm_res.used_model, "tier": llm_res.tier})
                conv.pii_vault_json = vault.to_json()
                session.commit()
                return _response_dict(conv, [msg])
        else:
            fallback_reason = llm_res.fallback_reason or ("SPEND_CAP_HIT" if llm_res.budget_exhausted else "LLM_FAILED")

    if fallback_reason:
        _bump_tier0_fallback(session, conv, fallback_reason)

    # Offline / spend-cap-hit / LLM-outage fallback: full deterministic Tier 0 rules
    det_res = _run_deterministic_turn(
        session,
        conv,
        clean_text,
        pending,
        vault=vault,
        policy=policy,
        tms_client=tms_client,
        customer_phone=ctx["customer_phone"],
        channel=channel,
        reference_utc=reference_utc,
        deadline_mono=deadline_mono,
    )
    if det_res is not None:
        return det_res

    # Default clarification fallback (Tier 0)
    _bump_tier0(conv)
    msg = _save_outbound(session, conv, _msg_clarify(conv.language, conv.awb), vault=vault, customer_phone=ctx["customer_phone"], channel=channel, metadata={"kind": "clarify"})
    conv.pii_vault_json = vault.to_json()
    session.commit()
    return _response_dict(conv, [msg])


def handle_reminder(
    session: Session,
    conversation_id: str,
    *,
    reference_utc: datetime | None = None,
) -> dict[str, Any]:
    """Send at most 1 no-reply reminder; on 2nd silence escalate to ops and queue voice for attempt_no>=2 and COD >= threshold."""
    conv = session.get(Conversation, conversation_id)
    if conv is None:
        raise ValueError(f"Conversation not found: {conversation_id}")
    if conv.taken_over or conv.opted_out or conv.status in ("RESOLVED", "CLOSED", "OPTED_OUT", "ESCALATED", "NEEDS_OPS"):
        return _response_dict(conv, [])

    ctx = _get_ndr_context(session, conv)
    vault = PIIVault.from_json(conv.pii_vault_json)
    policy = _load_brand_policy(session, conv.brand)
    max_rem = min(1, int(policy.get("max_reminders", 1)))
    now = reference_utc or now_utc()

    if conv.reminder_count < max_rem:
        conv.reminder_count += 1
        conv.last_reminder_at = now
        conv.last_customer_or_outreach_at = now
        _log_timeline(session, conv, "REMINDER_SENT", f"Sent no-reply reminder {conv.reminder_count}/{max_rem}")
        msg = _save_outbound(
            session,
            conv,
            _msg_reminder(conv.language, conv.brand, conv.awb),
            vault=vault,
            customer_phone=ctx["customer_phone"],
            metadata={"kind": "reminder", "reminder_count": conv.reminder_count},
        )
        session.commit()
        return _response_dict(conv, [msg])

    # Second silence -> escalate to ops (NO_REPLY), queue voice call only if attempt & COD thresholds met
    conv.status = "NEEDS_OPS"
    conv.outcome = "NO_REPLY"
    conv.state = "CLOSED"
    conv.pending_action_json = None
    voice_threshold = int(policy.get("voice_attempt_threshold", 2))
    voice_min_cod = float(policy.get("voice_min_cod_inr", 0.0))
    if (
        policy.get("voice_fallback_enabled", True)
        and conv.attempt_no >= voice_threshold
        and float(ctx.get("cod_amount") or 0.0) >= voice_min_cod
    ):
        conv.voice_queued = True
        conv.voice_queued_at = now
        _log_timeline(session, conv, "VOICE_QUEUED", f"No reply after reminder on attempt {conv.attempt_no}; queued outbound voice call and escalated to ops")
    else:
        _log_timeline(session, conv, "ESCALATED_TO_OPS", "No reply after 1 reminder; handed off to human ops")
    session.commit()
    return _response_dict(conv, [])


# Alias matching spec wording
trigger_reminder = handle_reminder


def handle_voice_input(
    session: Session,
    conversation_id: str,
    *,
    dtmf: str | None = None,
    transcript: str | None = None,
    tms_client: TMSClient | None = None,
    llm_adapter: LLMAdapter | None = None,
    reference_utc: datetime | None = None,
) -> dict[str, Any]:
    """Handle DTMF keypress (1/2/3/0) or speech transcript during an outbound voice call."""
    conv = session.get(Conversation, conversation_id)
    if conv is None:
        raise ValueError(f"Conversation not found: {conversation_id}")

    ctx = _get_ndr_context(session, conv)
    vault = PIIVault.from_json(conv.pii_vault_json)

    if conv.taken_over or conv.opted_out:
        return _response_dict(conv, [])

    if dtmf is not None and str(dtmf).strip() != "":
        digit = str(dtmf).strip()
        action = parse_dtmf_action(digit, reference_utc=reference_utc)
        if action.action == "reattempt" and action.iso_date and action.slot:
            conv.last_customer_or_outreach_at = reference_utc or now_utc()
            pending = {"type": "reattempt", "date": action.iso_date, "day_offset": action.day_offset, "slot": action.slot}
            msg, executed = _execute_confirmed_action(
                session,
                conv,
                pending,
                vault=vault,
                tms_client=tms_client,
                customer_phone=ctx["customer_phone"],
                channel="voice",
                reference_utc=reference_utc,
            )
            if executed != "reattempt":
                session.commit()
                return _response_dict(conv, [msg], action_executed=executed, extra={"spoken_reply": msg["text"]})
            ack = get_voice_ack_script(conv.language, "reattempt", iso_date=action.iso_date, slot=action.slot)
            _log_timeline(session, conv, "VOICE_DTMF_REATTEMPT", f"Voice DTMF {digit} scheduled {action.iso_date} {action.slot}")
            session.commit()
            return _response_dict(conv, [{"text": ack, "language": conv.language, "channel": "voice", "safety_flags": []}], action_executed="reattempt", extra={"spoken_reply": ack})

        if action.action == "whatsapp_link":
            ack = get_voice_ack_script(conv.language, "whatsapp_link")
            wa_msg = _save_outbound(
                session,
                conv,
                _msg_reminder(conv.language, conv.brand, conv.awb),
                vault=vault,
                customer_phone=ctx["customer_phone"],
                channel="whatsapp",
                metadata={"kind": "voice_whatsapp_followup"},
            )
            _log_timeline(session, conv, "VOICE_DTMF_WHATSAPP", "Voice DTMF 3 sent WhatsApp follow-up link")
            session.commit()
            return _response_dict(conv, [wa_msg], extra={"spoken_reply": ack})

        if action.action == "human_ops":
            conv.status = "NEEDS_OPS"
            conv.outcome = "HUMAN_HANDOFF"
            conv.state = "CLOSED"
            ack = get_voice_ack_script(conv.language, "human_ops")
            _log_timeline(session, conv, "VOICE_DTMF_OPS", "Voice DTMF 0 routed customer to human ops")
            session.commit()
            return _response_dict(conv, [{"text": ack, "language": conv.language, "channel": "voice", "safety_flags": []}], extra={"spoken_reply": ack})

        ack = get_voice_ack_script(conv.language, "invalid")
        return _response_dict(conv, [{"text": ack, "language": conv.language, "channel": "voice", "safety_flags": []}], extra={"spoken_reply": ack})

    if transcript:
        result = handle_customer_message(
            session,
            conversation_id,
            transcript,
            tms_client=tms_client,
            llm_adapter=llm_adapter,
            channel="voice",
            reference_utc=reference_utc,
        )
        spoken = result["messages"][0]["text"] if result["messages"] else ""
        result["spoken_reply"] = spoken
        return result

    ack = get_voice_ack_script(conv.language, "invalid")
    return _response_dict(conv, [{"text": ack, "language": conv.language, "channel": "voice", "safety_flags": []}], extra={"spoken_reply": ack})
