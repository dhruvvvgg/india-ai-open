"""Interactive voice call engine (4 languages + DTMF) with pluggable TwilioVoiceProvider adapter."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

import httpx

from .config import Settings, load_settings, now_utc, resolve_day_offset_ist


@dataclass
class DTMFAction:
    digit: str
    action: str  # "reattempt" | "whatsapp_link" | "human_ops" | "invalid"
    day_offset: int | None = None
    iso_date: str | None = None
    slot: str | None = None
    shifted_from_sunday: bool = False


def get_next_valid_delivery_info(
    language: str = "en",
    reference_utc: datetime | None = None,
) -> tuple[str, str, int, bool]:
    """Return (iso_date, localized_label, day_offset, shifted_from_sunday) in IST."""
    from .config import IST

    ist_today = (reference_utc or now_utc()).astimezone(IST).date()
    iso_date, shifted = resolve_day_offset_ist(1, reference_utc=reference_utc)
    target = datetime.fromisoformat(iso_date).date()
    day_offset = (target - ist_today).days
    pretty = target.strftime("%a %d %b")
    if day_offset == 1:
        label = {
            "en": f"tomorrow ({pretty})",
            "hinglish": f"kal ({pretty})",
            "hi": f"कल ({pretty})",
            "ta": f"நாளை ({pretty})",
        }.get(language, f"tomorrow ({pretty})")
    elif day_offset == 2:
        label = {
            "en": f"day after tomorrow ({pretty})",
            "hinglish": f"parso ({pretty})",
            "hi": f"परसों ({pretty})",
            "ta": f"நாளை மறுநாள் ({pretty})",
        }.get(language, pretty)
    else:
        label = pretty
    return iso_date, label, day_offset, shifted


def get_voice_greeting_script(
    language: str,
    brand: str,
    awb: str,
    cod_amount: float | int = 0,
    next_date_label: str | None = None,
    reference_utc: datetime | None = None,
) -> str:
    """Return localized IVR spoken script for outbound NDR confirmation calls."""
    if not next_date_label:
        _iso, next_date_label, _off, _shifted = get_next_valid_delivery_info(
            language=language, reference_utc=reference_utc
        )
    amt_str = f"{int(round(cod_amount))}" if cod_amount else "your"
    if language == "hi":
        return (
            f"नमस्ते, मैं डेलीवरी से {brand} के ऑर्डर {awb} (राशि रुपये {amt_str}) के बारे में कॉल कर रहा हूँ। "
            f"{next_date_label} सुबह डिलीवरी के लिए 1 दबाएं। "
            f"{next_date_label} शाम के लिए 2 दबाएं। "
            f"व्हाट्सएप लिंक पाने के लिए 3 दबाएं। "
            f"हमारी सहायता टीम से बात करने के लिए 0 दबाएं। "
            f"या आप अपनी पसंद बोलकर भी बता सकते हैं।"
        )
    if language == "hinglish":
        return (
            f"Namaste, main Dellivery se {brand} ke order {awb} (amount INR {amt_str}) ke liye call kar raha hoon. "
            f"{next_date_label} subah delivery ke liye 1 dabayein. "
            f"{next_date_label} shaam ke liye 2 dabayein. "
            f"WhatsApp link pane ke liye 3 dabayein. "
            f"Support team se baat karne ke liye 0 dabayein. "
            f"Aap apni pasand bolkar bhi bata sakte hain."
        )
    if language == "ta":
        return (
            f"வணக்கம், டெலிவரி நிறுவனத்திலிருந்து {brand} ஆர்டர் {awb} (தொகை ரூபாய் {amt_str}) குறித்து அழைக்கிறேன். "
            f"{next_date_label} காலை டெலிவரிக்கு 1 ஐ அழுத்தவும். "
            f"{next_date_label} மாலைக்கு 2 ஐ அழுத்தவும். "
            f"வாட்ஸ்அப் இணைப்பைப் பெற 3 ஐ அழுத்தவும். "
            f"உதவி குழுவுடன் பேச 0 ஐ அழுத்தவும். "
            f"அல்லது உங்கள் விருப்பத்தைப் பேசலாம்."
        )
    return (
        f"Hello, this is Dellivery calling about your {brand} order {awb} "
        f"(COD INR {amt_str}). Press 1 to re-attempt {next_date_label} morning. "
        f"Press 2 for {next_date_label} evening. Press 3 to receive a WhatsApp link. "
        f"Press 0 to speak with human operations. You may also say your preference."
    )


def get_voice_ack_script(language: str, action: str, iso_date: str | None = None, slot: str | None = None) -> str:
    """Return concise spoken confirmation for a DTMF or voice action."""
    if action == "reattempt":
        if language == "hi":
            return f"धन्यवाद। आपकी डिलीवरी {iso_date} {slot} के लिए तय कर दी गई है। नमस्ते।"
        if language == "hinglish":
            return f"Dhanyavaad. Aapki delivery {iso_date} {slot} ke liye schedule ho gayi hai. Namaste."
        if language == "ta":
            return f"நன்றி. உங்கள் டெலிவரி {iso_date} {slot} நேரத்திற்கு உறுதி செய்யப்பட்டது. வணக்கம்."
        return f"Thank you. Your delivery is scheduled for {iso_date} in the {slot}. Goodbye."
    if action == "whatsapp_link":
        if language == "hi":
            return "हमने आपको व्हाट्सएप पर अपडेट लिंक भेज दिया है। कृपया वहां अपनी पसंद चुनें। धन्यवाद।"
        if language == "hinglish":
            return "Humne aapko WhatsApp par link bhej diya hai. Kripya wahan apni pasand batayein. Dhanyavaad."
        if language == "ta":
            return "உங்களுக்கு வாட்ஸ்அப் இணைப்பு அனுப்பப்பட்டுள்ளது. அங்கே உங்கள் விருப்பத்தைத் தெரிவிக்கவும். நன்றி."
        return "We have sent a confirmation link on WhatsApp. Please reply there anytime. Thank you."
    if action == "human_ops":
        if language == "hi":
            return "मैं आपको हमारी मानव सहायता टीम से जोड़ रहा हूँ। वे जल्द ही आपसे संपर्क करेंगे।"
        if language == "hinglish":
            return "Main aapko hamari human ops team ko assign kar raha hoon. Woh jald call back karenge."
        if language == "ta":
            return "உங்கள் கோரிக்கையை எங்கள் உதவி குழுவிற்கு மாற்றுகிறேன். அவர்கள் விரைவில் தொடர்பு கொள்வார்கள்."
        return "I am routing your request to our human operations team. An agent will follow up shortly."
    if language == "hi":
        return "क्षमा करें, यह विकल्प मान्य नहीं है। कृपया 1, 2, 3 या 0 दबाएं।"
    if language == "hinglish":
        return "Maaf kijiye, yeh option valid nahi hai. Kripya 1, 2, 3 ya 0 dabayein."
    if language == "ta":
        return "மன்னிக்கவும், இது தவறான தேர்வு. தயவுசெய்து 1, 2, 3 அல்லது 0 ஐ அழுத்தவும்."
    return "Sorry, that option is not valid. Please press 1, 2, 3, or 0."


def parse_dtmf_action(digit: str, reference_utc: datetime | None = None) -> DTMFAction:
    """Map DTMF keypress to delivery action honoring IST Sunday exclusion."""
    clean = (digit or "").strip()
    if clean in ("1", "2"):
        slot = "morning" if clean == "1" else "evening"
        iso_date, shifted = resolve_day_offset_ist(1, reference_utc=reference_utc)
        from .config import IST
        ist_today = (reference_utc or now_utc()).astimezone(IST).date()
        day_offset = (datetime.fromisoformat(iso_date).date() - ist_today).days
        return DTMFAction(
            digit=clean,
            action="reattempt",
            day_offset=day_offset,
            iso_date=iso_date,
            slot=slot,
            shifted_from_sunday=shifted,
        )
    if clean == "3":
        return DTMFAction(digit=clean, action="whatsapp_link")
    if clean == "0":
        return DTMFAction(digit=clean, action="human_ops")
    return DTMFAction(digit=clean, action="invalid")


def build_twiml_gather(prompt_text: str, action_url: str, language: str = "en") -> str:
    """Build TwiML response with DTMF and speech recognition gather."""
    lang_map = {"en": "en-IN", "hinglish": "hi-IN", "hi": "hi-IN", "ta": "ta-IN"}
    tw_lang = lang_map.get(language, "en-IN")
    escaped_prompt = (
        prompt_text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    )
    escaped_url = action_url.replace("&", "&amp;")
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<Response><Gather input="dtmf speech" numDigits="1" timeout="6" language="{tw_lang}" action="{escaped_url}">'
        f'<Say language="{tw_lang}">{escaped_prompt}</Say>'
        "</Gather></Response>"
    )


class VoiceProvider(Protocol):
    name: str

    def place_call(
        self,
        to_phone: str,
        script_text: str,
        language: str,
        callback_url: str | None = None,
    ) -> dict[str, Any]: ...


class SimulatorVoiceProvider:
    """Default interactive browser voice simulator (no external telephony credentials needed)."""

    name = "simulator"

    def place_call(
        self,
        to_phone: str,
        script_text: str,
        language: str,
        callback_url: str | None = None,
    ) -> dict[str, Any]:
        return {
            "provider": self.name,
            "external_call_sid": None,
            "status": "CONNECTED",
            "script": script_text,
            "language": language,
            "callback_url": callback_url,
            "simulated": True,
        }


class TwilioVoiceProvider:
    """Pluggable Twilio outbound voice adapter activated when Twilio env vars are configured."""

    name = "twilio"

    def __init__(
        self,
        account_sid: str,
        auth_token: str,
        from_number: str,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.account_sid = account_sid
        self.auth_token = auth_token
        self.from_number = from_number
        self._transport = transport

    def place_call(
        self,
        to_phone: str,
        script_text: str,
        language: str,
        callback_url: str | None = None,
    ) -> dict[str, Any]:
        url = f"https://api.twilio.com/2010-04-01/Accounts/{self.account_sid}/Calls.json"
        twiml = build_twiml_gather(script_text, callback_url or "/api/voice/twiml", language=language)
        kwargs: dict[str, Any] = {"timeout": 15.0}
        if self._transport is not None:
            kwargs["transport"] = self._transport
        with httpx.Client(**kwargs) as client:
            resp = client.post(
                url,
                auth=(self.account_sid, self.auth_token),
                data={
                    "To": to_phone,
                    "From": self.from_number,
                    "Twiml": twiml,
                },
            )
            resp.raise_for_status()
            data = resp.json()
        return {
            "provider": self.name,
            "external_call_sid": data.get("sid"),
            "status": str(data.get("status") or "RINGING").upper(),
            "script": script_text,
            "language": language,
            "simulated": False,
        }


def get_voice_provider(settings: Settings | None = None) -> VoiceProvider:
    """Return TwilioVoiceProvider when Twilio env vars are complete, else SimulatorVoiceProvider."""
    cfg = settings or load_settings()
    if (
        cfg.voice_provider.lower() == "twilio"
        or (cfg.twilio_account_sid and cfg.twilio_auth_token and cfg.twilio_from_number)
    ) and (cfg.twilio_account_sid and cfg.twilio_auth_token and cfg.twilio_from_number):
        return TwilioVoiceProvider(
            account_sid=cfg.twilio_account_sid,
            auth_token=cfg.twilio_auth_token,
            from_number=cfg.twilio_from_number,
        )
    return SimulatorVoiceProvider()


def estimate_voice_cost_inr(duration_sec: int, settings: Settings | None = None) -> float:
    """Estimate outbound India voice cost based on Exotel historical rate card (per billed minute)."""
    cfg = settings or load_settings()
    if duration_sec <= 0:
        return 0.0
    billed_minutes = max(1, (duration_sec + 59) // 60)
    return round(billed_minutes * cfg.voice_cost_per_min_inr, 4)


def verify_twilio_signature(
    url: str,
    params: dict[str, str],
    signature: str | None,
    auth_token: str,
) -> bool:
    """Validate Twilio X-Twilio-Signature (HMAC-SHA1 over URL + sorted key/value pairs, base64)."""
    import base64
    import hashlib
    import hmac

    if not auth_token:
        return True
    if not signature:
        return False
    payload = url + "".join(f"{k}{params[k]}" for k in sorted(params.keys()))
    digest = hmac.new(auth_token.encode("utf-8"), payload.encode("utf-8"), hashlib.sha1).digest()
    expected = base64.b64encode(digest).decode("ascii")
    return hmac.compare_digest(expected, signature.strip())


def parse_twilio_gather_dtmf(digit: str, reference_utc: datetime | None = None) -> DTMFAction:
    """Map Twilio <Gather> DTMF digits: 1=reattempt next valid IST, 2=prepaid, 3=human_ops, 9=opt_out."""
    clean = (digit or "").strip()
    if clean == "1":
        iso_date, shifted = resolve_day_offset_ist(1, reference_utc=reference_utc)
        from .config import IST

        ist_today = (reference_utc or now_utc()).astimezone(IST).date()
        day_offset = (datetime.fromisoformat(iso_date).date() - ist_today).days
        return DTMFAction(
            digit=clean,
            action="reattempt",
            day_offset=day_offset,
            iso_date=iso_date,
            slot="morning",
            shifted_from_sunday=shifted,
        )
    if clean == "2":
        return DTMFAction(digit=clean, action="prepaid")
    if clean == "3":
        return DTMFAction(digit=clean, action="human_ops")
    if clean == "9":
        return DTMFAction(digit=clean, action="opt_out")
    return DTMFAction(digit=clean, action="invalid")


# Bounded in-memory TTS cache so repeat audio clicks cost $0.00.
_TTS_CACHE: dict[str, tuple[bytes, str]] = {}
_TTS_CACHE_MAX = 64


def synthesize_wav_tone_fallback(duration_sec: float = 0.5, sample_rate: int = 8000) -> bytes:
    """Generate a lightweight playable PCM 16-bit mono WAV fallback chime (zero external dependencies)."""
    import io
    import math
    import struct
    import wave

    n_frames = max(1, int(duration_sec * sample_rate))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        frames = bytearray()
        for i in range(n_frames):
            env = min(1.0, i / 400.0, (n_frames - i) / 400.0)
            freq = 523.25 if i < n_frames // 2 else 659.25
            val = int(12000 * env * math.sin(2.0 * math.pi * freq * (i / sample_rate)))
            frames.extend(struct.pack("<h", val))
        wf.writeframes(bytes(frames))
    return buf.getvalue()


_MONTH_EXPANSIONS: tuple[tuple[str, str], ...] = (
    (r"\bJan\.?\b", "January"),
    (r"\bFeb\.?\b", "February"),
    (r"\bMar\.?\b", "March"),
    (r"\bApr\.?\b", "April"),
    (r"\bJun\.?\b", "June"),
    (r"\bJul\.?\b", "July"),
    (r"\bAug\.?\b", "August"),
    (r"\bSep\.?\b", "September"),
    (r"\bSept\.?\b", "September"),
    (r"\bOct\.?\b", "October"),
    (r"\bNov\.?\b", "November"),
    (r"\bDec\.?\b", "December"),
    (r"\bMon\.?\b", "Monday"),
    (r"\bTue\.?\b", "Tuesday"),
    (r"\bWed\.?\b", "Wednesday"),
    (r"\bThu\.?\b", "Thursday"),
    (r"\bFri\.?\b", "Friday"),
    (r"\bSat\.?\b", "Saturday"),
    (r"\bSun\.?\b", "Sunday"),
)


TTS_PRIMARY_MODEL = "gpt-4o-mini-tts"
TTS_PRIMARY_VOICE = "coral"
TTS_INSTRUCTIONS = (
    "Speak in a warm, clear, natural Indian customer support tone at a steady pace."
)
TTS_FALLBACK_MODEL = "tts-1"
TTS_FALLBACK_VOICE = "alloy"


def format_landmark(landmark: str | None) -> str:
    """Format landmark without prepending 'near ' when a positional phrase is already present."""
    import re

    clean = (landmark or "").strip().strip(",")
    if not clean:
        return ""
    positional_re = re.compile(
        r"\b(?:near|opposite|opp\.?|behind|beside|next\s+to|in\s+front\s+of|"
        r"ke\s+samne|ke\s+saamne|ke\s+paas|ke\s+pas|ke\s+piche|ke\s+peeche|ke\s+bagal)\b|"
        r"(?:सामने|पास|पीछे|अरुगिल्|அருகில்|எதிரில்)",
        re.IGNORECASE,
    )
    if positional_re.search(clean):
        return f", {clean}"
    return f", near {clean}"


def adapt_text_for_voice(text: str, language: str = "en") -> str:
    """Convert chat-oriented wording into natural spoken phone-call phrasing across 4 languages."""
    import re

    out = (text or "").strip()
    if not out:
        return out
    # Fix duplicated or redundant 'near' before positional landmarks in spoken output
    out = re.sub(
        r"\bnear\s+([^,.;?!]*\b(?:near|opposite|opp\.?|behind|beside|ke\s+samne|ke\s+saamne|ke\s+paas|ke\s+piche|ke\s+peeche)\b)",
        r"\1",
        out,
        flags=re.IGNORECASE,
    )
    out = re.sub(r"\bnear\s+([^,.;?!]*(?:सामने|पास|पीछे))", r"\1", out, flags=re.IGNORECASE)
    # English chat -> spoken
    out = re.sub(r"\bReply\s+Yes\s+to\s+confirm\s+or\s+No\s+to\s+change\b", "Say Yes to confirm or No to change", out, flags=re.IGNORECASE)
    out = re.sub(r"\bReply\s+Yes\s+to\s+confirm\s+or\s+No\s+to\s+cancel\b", "Say Yes to confirm or No to cancel", out, flags=re.IGNORECASE)
    out = re.sub(r"\bPlease\s+reply\s+with\b", "Please say", out, flags=re.IGNORECASE)
    out = re.sub(r"\bReply\s+STOP\b", "Say STOP", out, flags=re.IGNORECASE)
    # Hinglish chat -> spoken
    out = re.sub(r"\bHaan\s+ya\s+nahi\s+likhein\b", "Haan ya nahi bolein", out, flags=re.IGNORECASE)
    out = re.sub(r"\bhaan\s+ya\s+nahi\s+likho\b", "haan ya nahi bolo", out, flags=re.IGNORECASE)
    out = re.sub(r"\blikhein\b", "bolein", out, flags=re.IGNORECASE)
    out = re.sub(r"\blikho\b", "bolo", out, flags=re.IGNORECASE)
    out = re.sub(r"\breply\s+karein\b", "bolein", out, flags=re.IGNORECASE)
    # Hindi Devanagari chat -> spoken
    out = out.replace("लिखें", "बोलें")
    out = out.replace("जवाब दें", "बोलें")
    # Tamil chat -> spoken
    out = out.replace("எனப் பதிலளிக்கவும்", "என்று கூறவும்")
    out = out.replace("தெரிவிக்கவும்", "கூறவும்")
    _ = language
    return re.sub(r"\s+", " ", out).strip()


def classify_voice_intent(
    text: str,
    language: str = "en",
    *,
    has_pending_action: bool = False,
) -> str:
    """Classify a spoken voice turn into handoff, whatsapp_link, repeat_menu, ndr_action, or off_topic."""
    import re

    clean = (text or "").strip().lower()
    if not clean:
        return "off_topic"
    _ = language

    handoff_patterns = (
        r"\b(?:human|person|someone|agent|operator|executive|representative|supervisor|manager|support|customer\s*care|ops\s*team|real\s+person|call\s*back|callback|talk\s+to\s+(?:a\s+)?(?:person|human|agent|someone|support))\b",
        r"\b(?:insaan|insan|kisi\s+se\s+baat|baat\s+karwado|baat\s+karwa\s*do|baat\s+karni|agent\s+se|team\s+se|customer\s+care)\b",
        r"(?:इंसान|मानव|एजेंट|सहायता\s*टीम|कस्टमर\s*केयर|किसी\s*से\s*बात|बात\s*करवा)",
        r"(?:மனிதர்|ஏஜென்ட்|உதவி\s*குழு|கஸ்டமர்\s*கேர்|யாராவது\s*பேச|அதிகாரியுடன்\s*பேச)",
    )
    if any(re.search(pat, clean, re.IGNORECASE) for pat in handoff_patterns):
        return "handoff"

    whatsapp_patterns = (
        r"\b(?:whatsapp\s*link|send\s+(?:on\s+)?whatsapp|link\s+bhej|whatsapp\s+pe|whatsapp\s+par|whatsapp\s+msg)\b",
        r"(?:व्हाट्सएप\s*लिंक|व्हाट्सएप\s*पर\s*भेज)",
        r"(?:வாட்ஸ்அப்\s*இணைப்பு|வாட்ஸ்அப்பில்\s*அனுப்ப)",
    )
    if any(re.search(pat, clean, re.IGNORECASE) for pat in whatsapp_patterns):
        return "whatsapp_link"

    repeat_patterns = (
        r"\b(?:repeat|say\s+again|menu|options|what\s+are\s+my\s+options|dobare|dobara|dubara|phir\s+se|firse|ek\s+baar\s+aur)\b",
        r"(?:दोबारा|फिर\s*से|विकल्प|मेनू)",
        r"(?:மீண்டும்|மறுபடியும்|ஆப்ஷன்|விருப்பங்கள்)",
    )
    if any(re.search(pat, clean, re.IGNORECASE) for pat in repeat_patterns):
        return "repeat_menu"

    ndr_patterns = (
        r"\b(?:yes|yeah|yep|yup|confirm|ok|okay|sure|haan|han|hanji|ha|ji|thik\s*h|theek|no|nope|nahi|nahin|cancel|rto|return|refuse|refused|stop|unsubscribe|opt\s*out|don'?t\s+want|not\s+ordered)\b",
        r"\b(?:reschedule|reattempt|deliver|delivery|tomorrow|kal|kl|parso|monday|tuesday|wednesday|thursday|friday|saturday|sunday|morning|afternoon|evening|subah|dopahar|shaam|sham|slot|address|pincode|pin|landmark|flat|house|road|street|prepaid|online|upi|gpay|phonepe|paytm|link|pay|cash|cod)\b",
        r"\b\d{6}\b",
        r"(?:हाँ|हां|नहीं|कन्फर्म|रद्द|कैंसल|वापस|कल|परसों|सुबह|दोपहर|शाम|डिलीवरी|पता|पिनकोड|ऑनलाइन|यूपीआई|बंद\s*करो)",
        r"(?:ஆம்|ஆமா|இல்லை|வேண்டாம்|ரத்து|கேன்சல்|திருப்பி|நாளை|காலை|மதியம்|மாலை|டெலிவரி|முகவரி|பின்கோடு|ஆன்லைன்|நிறுத்து)",
    )
    if any(re.search(pat, clean, re.IGNORECASE) for pat in ndr_patterns):
        return "ndr_action"

    if has_pending_action and len(clean.split()) <= 4:
        return "ndr_action"

    return "off_topic"


def get_voice_reconciliation_script(language: str, awb: str) -> str:
    """Inform caller that shipment is under ops review (NEEDS_RECONCILIATION) and escalate."""
    if language == "hi":
        return f"आपका ऑर्डर {awb} अभी हमारी सहायता टीम की समीक्षा में है ताकि कोई दोहरी बुकिंग न हो। हमारी टीम जल्द ही आपसे संपर्क करेगी। धन्यवाद।"
    if language == "hinglish":
        return f"Aapka order {awb} abhi hamari human ops team review kar rahi hai taaki double booking na ho. Woh jald hi aapse call par connect karenge. Dhanyavaad."
    if language == "ta":
        return f"உங்கள் ஆர்டர் {awb} இரட்டைப் பதிவைத் தவிர்க்க எங்கள் உதவி குழுவின் ஆய்வில் உள்ளது. அவர்கள் விரைவில் தொடர்பு கொள்வார்கள். நன்றி."
    return f"Your order {awb} is currently under review by our human operations team to prevent a duplicate reschedule. An agent will follow up with you shortly. Thank you."


def get_voice_unclear_script(language: str, attempt: int = 1) -> str:
    """Return voice prompt for first unclear turn, or handoff notice on second consecutive turn."""
    if attempt >= 2:
        return get_voice_ack_script(language, "human_ops")
    if language == "hi":
        return "क्षमा करें, मैं समझ नहीं पाया। कृपया कल सुबह डिलीवरी के लिए 1 बोलें, शाम के लिए 2 बोलें, व्हाट्सएप लिंक के लिए 3 बोलें, या टीम से बात करने के लिए 0 बोलें।"
    if language == "hinglish":
        return "Maaf kijiye, main samajh nahi paya. Kal delivery ke liye 1 bolein, shaam ke liye 2, WhatsApp link ke liye 3, ya human ops team ke liye 0 bolein."
    if language == "ta":
        return "மன்னிக்கவும், எனக்குப் புரியவில்லை. நாளை காலை டெலிவரிக்கு 1, மாலைக்கு 2, வாட்ஸ்அப் இணைப்பிற்கு 3, அல்லது உதவி குழுவிற்கு 0 என்று கூறவும்."
    return "Sorry, I did not catch that. Press or say 1 for morning re-attempt, 2 for evening, 3 for a WhatsApp link, or 0 for human operations."


def get_voice_repeat_menu_script(language: str, next_date_label: str) -> str:
    """Repeat voice options cleanly without ending the call."""
    if language == "hi":
        return f"{next_date_label} सुबह के लिए 1 दबाएं, शाम के लिए 2, व्हाट्सएप लिंक के लिए 3, या सहायता टीम के लिए 0 दबाएं। आप बोलकर भी बता सकते हैं।"
    if language == "hinglish":
        return f"{next_date_label} subah ke liye 1 dabayein, shaam ke liye 2, WhatsApp link ke liye 3, ya human ops team ke liye 0. Aap bolkar bhi bata sakte hain."
    if language == "ta":
        return f"{next_date_label} காலைக்கு 1, மாலைக்கு 2, வாட்ஸ்அப் இணைப்பிற்கு 3, அல்லது உதவி குழுவிற்கு 0 ஐ அழுத்தவும்."
    return f"Press 1 for {next_date_label} morning, 2 for evening, 3 for a WhatsApp link, or 0 for human operations. You may also speak your choice."


_ONES = (
    "", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine",
    "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen",
    "seventeen", "eighteen", "nineteen",
)
_TENS = ("", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety")


def _number_to_english_words(n: int) -> str:
    """Convert a non-negative integer into explicit English words for reliable TTS pronunciation."""
    if n < 0:
        return f"minus {_number_to_english_words(-n)}"
    if n == 0:
        return "zero"
    if n < 20:
        return _ONES[n]
    if n < 100:
        rem = n % 10
        return _TENS[n // 10] + (f" {_ONES[rem]}" if rem else "")
    if n < 1000:
        rem = n % 100
        return f"{_ONES[n // 100]} hundred" + (f" {_number_to_english_words(rem)}" if rem else "")
    if n < 1_000_000:
        rem = n % 1000
        return f"{_number_to_english_words(n // 1000)} thousand" + (f" {_number_to_english_words(rem)}" if rem else "")
    rem = n % 1_000_000
    return f"{_number_to_english_words(n // 1_000_000)} million" + (f" {_number_to_english_words(rem)}" if rem else "")


def _normalize_for_tts(text: str) -> str:
    """Normalize months, rupee amounts (explicit English words), pincodes, and AWBs for TTS."""
    import re

    out = text or ""
    for pat, full in _MONTH_EXPANSIONS:
        out = re.sub(pat, full, out)

    def _rupee_repl(match: re.Match[str]) -> str:
        raw_num = match.group(1).replace(",", "")
        if "." in raw_num:
            whole_s, frac_s = raw_num.split(".", 1)
            whole = int(whole_s or "0")
            if int(frac_s or "0") == 0:
                return f"{_number_to_english_words(whole)} rupees"
            return f"{_number_to_english_words(whole)} point {' '.join(frac_s)} rupees"
        return f"{_number_to_english_words(int(raw_num))} rupees"

    # Expand INR / Rs. / ₹ amounts (with or without commas) into explicit English words
    out = re.sub(r"\b(?:INR|Rs\.?)\s*([0-9][0-9,]*(?:\.[0-9]+)?)\b", _rupee_repl, out, flags=re.IGNORECASE)
    out = re.sub(r"₹\s*([0-9][0-9,]*(?:\.[0-9]+)?)", _rupee_repl, out)
    # Space out AWB digit tails (e.g. DLV8048100001 -> DLV 8 0 4 8 1 0 0 0 0 1, DEMO-1008 -> DEMO 1 0 0 8)
    out = re.sub(
        r"\b([A-Za-z]{2,5})-?(\d{4,})\b",
        lambda m: f"{m.group(1)} {' '.join(m.group(2))}",
        out,
    )
    # Space out standalone 6-digit pincodes (e.g. 411021 -> 4 1 1 0 2 1)
    out = re.sub(r"(?<!\d)(\d{6})(?!\d)", lambda m: " ".join(m.group(1)), out)
    return re.sub(r"\s+", " ", out).strip()


def expand_spoken_months(text: str) -> str:
    """Backward-compatible wrapper around _normalize_for_tts."""
    return _normalize_for_tts(text)


def synthesize_voice_audio_with_model(
    text: str,
    language: str,
    settings: Settings | None = None,
    transport: httpx.BaseTransport | None = None,
) -> tuple[bytes, str, str, str]:
    """Return (audio_bytes, media_type, source, model_used) using cached gpt-4o-mini-tts -> tts-1 -> WAV fallback."""
    import hashlib

    cfg = settings or load_settings()
    clean = _normalize_for_tts((text or "").strip())[:1200]
    norm_lang = (language or "en").strip().lower()

    primary_cache_key = hashlib.sha256(
        f"{TTS_PRIMARY_MODEL}:{TTS_PRIMARY_VOICE}:{norm_lang}:{clean}".encode("utf-8")
    ).hexdigest()
    fallback_cache_key = hashlib.sha256(
        f"{TTS_FALLBACK_MODEL}:{TTS_FALLBACK_VOICE}:{norm_lang}:{clean}".encode("utf-8")
    ).hexdigest()
    if primary_cache_key in _TTS_CACHE:
        data, media_type = _TTS_CACHE[primary_cache_key]
        return data, media_type, "openai_tts", TTS_PRIMARY_MODEL
    if fallback_cache_key in _TTS_CACHE:
        data, media_type = _TTS_CACHE[fallback_cache_key]
        return data, media_type, "openai_tts", TTS_FALLBACK_MODEL

    if cfg.openai_api_key and clean:
        attempts = (
            (
                primary_cache_key,
                TTS_PRIMARY_MODEL,
                {
                    "model": TTS_PRIMARY_MODEL,
                    "voice": TTS_PRIMARY_VOICE,
                    "input": clean,
                    "instructions": TTS_INSTRUCTIONS,
                    "response_format": "mp3",
                },
            ),
            (
                fallback_cache_key,
                TTS_FALLBACK_MODEL,
                {
                    "model": TTS_FALLBACK_MODEL,
                    "voice": TTS_FALLBACK_VOICE,
                    "input": clean,
                    "response_format": "mp3",
                },
            ),
        )
        try:
            kwargs: dict[str, Any] = {"timeout": 20.0}
            if transport is not None:
                kwargs["transport"] = transport
            with httpx.Client(**kwargs) as client:
                for cache_key, model_name, payload in attempts:
                    try:
                        resp = client.post(
                            "https://api.openai.com/v1/audio/speech",
                            headers={"Authorization": f"Bearer {cfg.openai_api_key}"},
                            json=payload,
                        )
                        if resp.status_code == 200 and len(resp.content) > 128:
                            if len(_TTS_CACHE) >= _TTS_CACHE_MAX:
                                _TTS_CACHE.pop(next(iter(_TTS_CACHE)))
                            _TTS_CACHE[cache_key] = (resp.content, "audio/mpeg")
                            return resp.content, "audio/mpeg", "openai_tts", model_name
                    except Exception:
                        continue
        except Exception:
            pass

    wav_bytes = synthesize_wav_tone_fallback()
    return wav_bytes, "audio/wav", "wav_fallback", "wav_fallback"


def synthesize_voice_audio(
    text: str,
    language: str,
    settings: Settings | None = None,
    transport: httpx.BaseTransport | None = None,
) -> tuple[bytes, str, str]:
    """Backward-compatible wrapper returning (audio_bytes, media_type, source)."""
    data, media_type, source, _model = synthesize_voice_audio_with_model(
        text, language, settings=settings, transport=transport
    )
    return data, media_type, source
