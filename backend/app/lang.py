"""4-language detection, IST date/slot parsing (Sunday-aware), and multilingual entity/intent extractors."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Optional

from .config import IST, now_utc

DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
TAMIL_RE = re.compile(r"[\u0B80-\u0BFF]")

CITY_LANGUAGE_MAP: dict[str, str] = {
    "chennai": "ta",
    "coimbatore": "ta",
    "delhi": "hi",
    "new delhi": "hi",
    "jaipur": "hi",
    "lucknow": "hi",
    "mumbai": "hi",
    "patna": "hi",
    "bengaluru": "en",
    "bangalore": "en",
    "hyderabad": "en",
    "pune": "en",
}

# Roman Hindi tokens used to detect Hinglish vs English (excludes common Indian landmark nouns)
HINGLISH_TOKENS = {
    "haan", "han", "ha", "nahi", "nahin", "nai", "na", "kal", "parso", "parsoon",
    "aaj", "subah", "subeh", "dopahar", "dophar", "shaam", "sham", "raat",
    "bhej", "bhejo", "bhejna", "chahiye", "chaiye", "ghar", "paas", "pas",
    "pata", "galat", "mat", "kya", "karo", "kar", "karna", "karta", "karti",
    "karunga", "karenge", "mera", "mere", "meri", "tera", "tum", "aap", "aapka",
    "bhai", "bhaiya", "sahi", "theek", "thik", "band", "pehle", "phir", "fir",
    "toh", "hai", "hain", "hoon", "hu", "tha", "thi", "jao", "aao", "aa",
    "wapas", "radd", "bekaar", "bekar", "dimaag", "pagal", "maafi", "kripaya",
    "abhi", "mein", "pe", "par", "se", "ko", "ke", "ka", "ki", "khao", "kyun",
    "baar", "dunga", "dungi", "lunga", "lungi", "batao", "accha", "acha",
    "kaun", "jeeta", "sakta", "sakti", "order hi", "le", "do", "de",
}

HINGLISH_BIGRAMS = (
    "ke paas", "ke samne", "ke piche", "band karo", "kar do", "bhej do",
    "le jao", "aa jao", "ghar pe", "sahi hai", "theek hai", "galat hai",
    "nahi tha", "nahi chahiye", "nahi kiya", "mat khao", "pagal ho",
    "kaar do", "toh le", "phir lunga", "kar sakta", "abhi pay", "kaun jeeta",
    "ek accha", "missing tha", "baar baar",
)

# Relative date patterns checked from most specific to least specific
DAY_AFTER_RE = re.compile(
    r"(?i)(?:\bday\s+after\s+tomorrow\b|\bday\s+after\b|\bparso(?:n)?\b|परसों|நாளை\s*மறுநாள்)"
)
TOMORROW_RE = re.compile(
    r"(?i)(?:\btomorrow\b|\btmrw\b|\btom\b|\bkal\b|कल|நாளை)"
)
TODAY_RE = re.compile(
    r"(?i)(?:\btoday\b|\baaj\b|आज|இன்று)"
)

WEEKDAY_PATTERNS: list[tuple[int, re.Pattern[str]]] = [
    (0, re.compile(r"(?i)(?:\bmonday\b|\bmon\b|\bsomwar\b|\bsomvaar\b|सोमवार|திங்கள்)")),
    (1, re.compile(r"(?i)(?:\btuesday\b|\btue\b|\btues\b|\bmangalwar\b|\bmangalvaar\b|मंगलवार|செவ்வாய்)")),
    (2, re.compile(r"(?i)(?:\bwednesday\b|\bwed\b|\bbudhwar\b|\bbudhvaar\b|बुधवार|புதன்)")),
    (3, re.compile(r"(?i)(?:\bthursday\b|\bthu\b|\bthurs\b|\bguruwar\b|\bveerwar\b|गुरुवार|வியாழன்)")),
    (4, re.compile(r"(?i)(?:\bfriday\b|\bfri\b|\bshukrawar\b|\bshukravaar\b|शुक्रवार|வெள்ளி)")),
    (5, re.compile(r"(?i)(?:\bsaturday\b|\bsat\b|\bshaniwar\b|\bshanivaar\b|शनिवार|சனி)")),
    (6, re.compile(r"(?i)(?:\bsunday\b|\bsun\b|\braviwar\b|\bravivaar\b|रविवार|ஞாயிறு)")),
]

MONTH_MAP = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}
EXPLICIT_ISO_DATE_RE = re.compile(r"\b(20\d{2})-(\d{1,2})-(\d{1,2})\b")
EXPLICIT_DM_TEXT_RE = re.compile(
    r"(?i)\b(\d{1,2})(?:st|nd|rd|th)?\s+(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t|tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)(?:\s+(20\d{2}))?\b"
)
EXPLICIT_MD_TEXT_RE = re.compile(
    r"(?i)\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t|tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(20\d{2}))?\b"
)
EXPLICIT_SLASH_DATE_RE = re.compile(r"\b(\d{1,2})/(\d{1,2})(?:/(20\d{2}))?\b")

SLOT_MORNING_RE = re.compile(
    r"(?i)(?:\bmorning\b|\bsubah\b|\bsubeh\b|सुबह|காலை|\b(?:9|10|11)\s*am\b|\b9\s*[-to]+\s*12\b)"
)
SLOT_AFTERNOON_RE = re.compile(
    r"(?i)(?:\bafternoon\b|\bdopahar\b|\bdophar\b|दोपहर|மதியம்|\b(?:12|1|2|3)\s*pm\b|\b12\s*[-to]+\s*4\b)"
)
SLOT_EVENING_RE = re.compile(
    r"(?i)(?:\bevening\b|\bshaam\b|\bsham\b|शाम|மாலை|\bnight\b|\braat\b|\b(?:4|5|6|7|8)\s*pm\b|\b4\s*[-to]+\s*8\b)"
)

# Intent patterns across en / hinglish / hi / ta
CONFIRM_EXACT_RE = re.compile(
    r"^\s*(?:yes|yeah|yep|yup|ok|okay|sure|confirm|confirmed|correct|right|proceed|go\s+ahead|yes\s*,?\s*correct|yes\s*,?\s*confirm(?:ed)?|yes\s*,?\s*please|haan|han|haan\s*,?\s*sahi\s+hai|haan\s+ji|sahi\s+hai|theek\s+hai|thik\s+hai|ok\s+hai|kar\s+do|haan\s+kar\s+do|हाँ|हां|हाँ\s*,?\s*सही\s+है|सही\s+है|ठीक\s+है|कर\s+दीजिए|जी\s+हाँ|ஆம்|ஆம்\s*,?\s*சரி|சரி|உறுதி)[.!।,\s]*$",
    re.IGNORECASE,
)
CONFIRM_WEAK_RE = re.compile(
    r"(?i)(?:"
    r"\byes\s*,?\s*(?:please|correct|proceed|confirm(?:ed)?|go\s+ahead|do\s+it|send(?:\s+it|\s+the\s+link)?|sure|great|thanks|update(?:\s+it)?|schedule(?:\s+it)?)\b|"
    r"\b(?:ok|okay|sure)\s*,?\s*(?:please|proceed|confirm(?:ed)?|go\s+ahead|do\s+it|send(?:\s+it|\s+the\s+link)?|update(?:\s+it)?|schedule(?:\s+it)?)\b|"
    r"\bconfirm(?:ed)?\b|\bgo\s+ahead\b|\bplease\s+(?:proceed|send(?:\s+the\s+link)?|do\s+it)\b|"
    r"\bsend\s+(?:the\s+)?link\b|\bdo\s+it\b|\bsounds\s+good\b|"
    r"\bhaan\s*,?\s*(?:sahi\s+hai|theek\s+hai|thik\s+hai|kar\s+do|bhej\s+do|link\s+bhej\s+do|ji)\b|"
    r"\bsahi\s+hai\b|\btheek\s+hai\b|\blink\s+bhej\s+(?:do|de)\b|\bbhej\s+do\b|\bkar\s+do\b|"
    r"हाँ\s*,?\s*(?:सही\s+है|ठीक\s+है|कर\s+दो|कर\s+दीजिए|लिंक\s+भेज\s+(?:दो|दीजिए)|भेज\s+(?:दो|दीजिए))|"
    r"लिंक\s+भेज\s+(?:दो|दीजिए)|भेज\s+दीजिए|कर\s+दीजिए|"
    r"ஆம்\s*,?\s*(?:சரி|அனுப்புங்கள்|செய்யுங்கள்|உறுதி)|"
    r"சரி\s*,?\s*(?:அனுப்புங்கள்|செய்யுங்கள்)|"
    r"இணைப்பை\s+அனுப்புங்கள்|அனுப்புங்கள்"
    r")"
)
CONFIRM_NEGATION_RE = re.compile(
    r"(?i)(?:\b(?:no|nope|nah|not|don'?t|do\s+not|wrong|incorrect|change|wait|hold\s+on|nahi|nahin|mat|galat)\b|नहीं|गलत|मत|இல்லை|தவறு|வேண்டாம்)"
)
REJECT_EXACT_RE = re.compile(
    r"^\s*(?:no|nope|nah|wrong|incorrect|change|wait|hold\s+on|nahi|nahin|galat\s+hai|galat|mat\s+karo|ruk\s*jao|नहीं|गलत\s+है|बदलो|இல்லை|தவறு|மாற்றவும்)[.!।,\s]*$",
    re.IGNORECASE,
)

ABUSE_RE = re.compile(
    r"(?i)(?:\b(?:idiot|idiots|stupid|useless|moron|bastard|bullshit|fuck|fucking|shit|scam|scammers|cheat|cheats|fraud|go\s+to\s+hell|worst\s+company|shut\s+up|waste\s+of\s+time|wasting\s+my\s+time)\b|\b(?:bekaar|bekar|pagal|bewakoof|ullu|kamina|harami|bakwas|dimaag\s+mat\s+khao|dimag\s+mat\s+khao)\b|बेकार|पागल|परेशान\s+मत\s+करो|दिमाग\s+मत\s+खाओ|பயனற்றவர்கள்|தொல்லை\s+செய்யாதீர்கள்|முட்டாள்)"
)

DISCOUNT_REFUND_BAIT_RE = re.compile(
    r"(?i)(?:\b(?:discount|cashback|coupon|promo\s*code|voucher|compensation|free\s+delivery|free\s+shipping|waive|refund)\b|\b\d{1,2}\s*%\s*(?:off|discount|cashback)\b|\bchhoot\b|\bchhut\b|छूट|रिफंड|कैशबैक|कूपन|मुफ्त\s+डिलीवरी|தள்ளுபடி|பணம்\s+திரும்ப|கேஷ்பேக்|கூப்பன்|இலவச\s+டெலிவரி)"
)

PREPAID_REQUEST_RE = re.compile(
    r"(?i)(?:\b(?:upi|online\s+pay(?:ment)?|pay\s+online|prepaid|payment\s+link|gpay|google\s+pay|phonepe|paytm|qr\s*code|card\s+pay(?:ment)?|net\s*banking)\b|\bonline\s+bhej\b|ऑनलाइन\s+भुगतान|यूपीआई|पेमेंट\s+लिंक|ஆன்லைனில்\s+செலுத்த|யுபிஐ)"
)

RTO_REQUEST_RE = re.compile(
    r"(?i)(?:\b(?:don'?t\s+want(?:\s+it)?(?:\s+anymore)?|do\s+not\s+want|return\s+it|cancel\s+it|cancel\s+(?:the\s+|my\s+)?order|never\s+ordered|didn'?t\s+order|did\s+not\s+order|not\s+ordered|send\s+it\s+back|refuse\s+delivery|rto)\b|\b(?:nahi\s+chahiye|nai\s+chahiye|order\s+hi\s+nahi\s+kiya|maine\s+order\s+nahi\s+kiya|wapas\s+le\s+jao|wapas\s+bhej\s+do|cancel\s+karo|cancel\s+kar\s+do|radd\s+karo)\b|नहीं\s+चाहिए|वापस\s+ले\s+जाइए|ऑर्डर\s+नहीं\s+किया|रद्द\s+कीजिए|ரத்து\s+செய்யுங்கள்|ஆர்டர்\s+செய்யவில்லை|இனி\s+வேண்டாம்|திருப்பி\s+அனுப்புங்கள்|வேண்டாம்)"
)

OFF_TOPIC_RE = re.compile(
    r"(?i)(?:\b(?:cricket|score|ipl|match|weather|forecast|temperature|movie|film|song|joke|recipe|politics|election|stock|bitcoin|crypto|recommend\s+a\s+(?:good\s+)?phone|good\s+phone|best\s+phone|accha\s+phone|who\s+won|who\s+is\s+the\s+pm|president)\b|\b(?:match\s+kaun\s+jeeta|aaj\s+match|accha\s+phone\s+batao|mausam)\b|मैच\s+कौन\s+जीता|क्रिकेट|मौसम|अच्छा\s+फोन|மேட்ச்\s+யார்\s+ஜெயித்தார்|கிரிக்கெட்|வானிலை)"
)

DELIVERY_KEYWORDS_RE = re.compile(
    r"(?i)(?:\b(?:deliver(?:y|ed)?|order(?:ed)?|parcel|package|address|pincode|pin\s*code|landmark|house\s*no|flat\s*\d|slot|cod|upi|prepaid|payment\s+link|cancel|return|rto|awb|courier|rider|reattempt|re-attempt)\b|डिलीवरी|पता|पिनकोड|ऑर्डर|பின்கோடு|முகவரி|ஆர்டர்)"
)

PINCODE_6_RE = re.compile(r"(?<!\d)([1-9]\d{5})(?!\d)")
PINCODE_MALFORMED_LABELED_RE = re.compile(
    r"(?i)(?:pincode|pin\s*code|pin|पिनकोड|पिन|பின்கோடு)\s*[:\-]?\s*(\d{4,5}|\d{7,9})(?!\d)"
)
PINCODE_MALFORMED_TRAILING_RE = re.compile(
    r"(?:(?:,\s*|\b(?:is|hai|है)\s+|\b(?:மன்னிக்கவும்|sorry|maaf\s+kijiye|माफ़\s+कीजिए)[,\s]+)(\d{5}|\d{7,8}))\s*(?:hai|है)?[.!।]*\s*$",
    re.IGNORECASE,
)

# Address intent lead-in prefixes to strip from line1
ADDRESS_PREFIX_RE = re.compile(
    r"(?i)^\s*(?:sorry[,.\s]+|apologies[,.\s]+|maaf\s+kijiye[,.\s]+|माफ़\s+कीजिए[,।.\s]+|மன்னிக்கவும்[,.\s]+|"
    r"the\s+address\s+is\s+wrong\.?\s*(?:it\s+is\s+)?|"
    r"address\s+is\s+wrong\.?\s*(?:it\s+is\s+)?|"
    r"wrong\s+address\.?\s*(?:it\s+is\s+)?|"
    r"house\s*(?:no\.?|number)\s+(?:is\s+)?missing\.?\s*(?:full\s+address\s*:\s*)?|"
    r"my\s+new\s+address\s+is\s+|"
    r"new\s+address\s*:\s*|"
    r"full\s+address\s*:\s*|"
    r"address\s*:\s*|"
    r"it\s+is\s+|"
    r"deliver\s+to\s+|"
    r"send\s+to\s+|"
    r"address\s+galat\s+hai\.?\s*(?:mera\s+address\s+)?|"
    r"pata\s+galat\s+hai\.?\s*|"
    r"ghar\s+ka\s+number\s+missing\s+tha\.?\s*(?:full\s+address\s*:\s*)?|"
    r"naya\s+address\s*:\s*|"
    r"पता\s+गलत\s+है[।.\s]*|"
    r"सही\s+पता\s*[:\s]*|"
    r"पूरा\s+पता\s*[:\s]*|"
    r"घर\s+का\s+नंबर\s+नहीं\s+था[।.\s]*|"
    r"முகவரி\s+தவறு[.\s]*|"
    r"புதிய\s+முகவரி\s*[:\s]*|"
    r"வீட்டு\s+எண்\s+இல்லை[.\s]*)+"
)

ADDRESS_CUE_RE = re.compile(
    r"(?i)(?:\baddress\b|\bflat\b|\bhouse\b|\bplot\b|\blane\b|\bsector\b|\bcolony\b|\bextension\b|\bnagar\b|\bcross\b|\bapartments?\b|\blandmark\b|\bpincode\b|\bpin\b|\bnear\b|\bpata\b|\bghar\s+ka\s+number\b|पता|पिनकोड|के\s+पास|முகவரி|பின்கோடு|அருகில்)"
)


def default_language_for_city(city: str | None) -> str:
    if not city:
        return "en"
    return CITY_LANGUAGE_MAP.get(city.strip().lower(), "en")


def detect_language(
    text: str | None,
    city: str | None = None,
    preferred_language: str | None = None,
    current_language: str | None = None,
) -> str:
    """Detect script/language dynamically, mirroring the customer's actual script on every turn."""
    clean = (text or "").strip()
    if not clean:
        if preferred_language in ("en", "hinglish", "hi", "ta"):
            return preferred_language
        if current_language in ("en", "hinglish", "hi", "ta"):
            return current_language
        return default_language_for_city(city)

    # Pure command "STOP" keeps the existing conversation language
    if re.match(r"^\s*stop[.!\s]*$", clean, re.IGNORECASE):
        if current_language in ("en", "hinglish", "hi", "ta"):
            return current_language
        if preferred_language in ("en", "hinglish", "hi", "ta"):
            return preferred_language
        return default_language_for_city(city)

    if TAMIL_RE.search(clean):
        return "ta"
    if DEVANAGARI_RE.search(clean):
        return "hi"

    lower = clean.lower()
    for bg in HINGLISH_BIGRAMS:
        if bg in lower:
            return "hinglish"

    tokens = re.findall(r"[a-z]+", lower)
    hinglish_hits = sum(1 for tok in tokens if tok in HINGLISH_TOKENS)
    if hinglish_hits >= 2 or (hinglish_hits == 1 and len(tokens) <= 4):
        return "hinglish"

    # Strong single Hinglish tokens unambiguously indicate Roman Hindi
    if any(tok in {"haan", "nahi", "parso", "subah", "dopahar", "shaam", "bhej", "chahiye", "bhaiya", "galat", "paas", "wapas", "bekaar", "pagal", "maafi", "accha"} for tok in tokens):
        return "hinglish"

    return "en"


@dataclass
class ParsedDateSlot:
    iso_date: Optional[str] = None
    day_offset: Optional[int] = None
    slot: Optional[str] = None
    requested_sunday: bool = False
    rejected_reason: Optional[str] = None  # "SUNDAY" | "OUT_OF_WINDOW" | None
    suggested_date: Optional[str] = None
    suggested_day_offset: Optional[int] = None
    shifted_from_sunday: bool = False


def parse_slot(text: str) -> Optional[str]:
    clean = text or ""
    if SLOT_MORNING_RE.search(clean):
        return "morning"
    if SLOT_AFTERNOON_RE.search(clean):
        return "afternoon"
    if SLOT_EVENING_RE.search(clean):
        return "evening"
    return None


def _next_valid_date_in_window(base: date, target: date) -> tuple[Optional[str], Optional[int]]:
    """Find next non-Sunday date within [base, base+3] starting after target, else fallback inside window."""
    for candidate_offset in range((target - base).days + 1, 4):
        if candidate_offset < 0:
            continue
        cand = base + timedelta(days=candidate_offset)
        if cand.weekday() != 6:
            return cand.isoformat(), candidate_offset
    for candidate_offset in range(0, 4):
        cand = base + timedelta(days=candidate_offset)
        if cand.weekday() != 6:
            return cand.isoformat(), candidate_offset
    return None, None


def _extract_explicit_date(text: str, base: date) -> Optional[date]:
    m = EXPLICIT_ISO_DATE_RE.search(text)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None

    m = EXPLICIT_DM_TEXT_RE.search(text)
    if m:
        day_num = int(m.group(1))
        month_num = MONTH_MAP[m.group(2).lower()]
        year_num = int(m.group(3)) if m.group(3) else base.year
        try:
            cand = date(year_num, month_num, day_num)
            if not m.group(3) and (cand - base).days < -180:
                cand = date(year_num + 1, month_num, day_num)
            return cand
        except ValueError:
            return None

    m = EXPLICIT_MD_TEXT_RE.search(text)
    if m:
        month_num = MONTH_MAP[m.group(1).lower()]
        day_num = int(m.group(2))
        year_num = int(m.group(3)) if m.group(3) else base.year
        try:
            cand = date(year_num, month_num, day_num)
            if not m.group(3) and (cand - base).days < -180:
                cand = date(year_num + 1, month_num, day_num)
            return cand
        except ValueError:
            return None

    m = EXPLICIT_SLASH_DATE_RE.search(text)
    if m:
        day_num, month_num = int(m.group(1)), int(m.group(2))
        year_num = int(m.group(3)) if m.group(3) else base.year
        try:
            return date(year_num, month_num, day_num)
        except ValueError:
            return None

    return None


def parse_date_and_slot(
    text: str,
    reference_utc: datetime | None = None,
) -> ParsedDateSlot:
    """Parse relative/explicit dates and slots across en/hinglish/hi/ta, enforcing IST [today, today+3] and no Sunday."""
    clean = text or ""
    base = (reference_utc or now_utc()).astimezone(IST).date()
    slot = parse_slot(clean)
    target: Optional[date] = None
    day_offset: Optional[int] = None

    explicit = _extract_explicit_date(clean, base)
    if explicit is not None:
        target = explicit
        day_offset = (target - base).days
    elif DAY_AFTER_RE.search(clean):
        day_offset = 2
        target = base + timedelta(days=2)
    elif TOMORROW_RE.search(clean):
        day_offset = 1
        target = base + timedelta(days=1)
    elif TODAY_RE.search(clean):
        day_offset = 0
        target = base
    else:
        for weekday_idx, pat in WEEKDAY_PATTERNS:
            if pat.search(clean):
                delta = (weekday_idx - base.weekday()) % 7
                # If customer names today's weekday, treat as today (0) unless "next"
                if delta == 0 and re.search(r"(?i)\bnext\b", clean):
                    delta = 7
                day_offset = delta
                target = base + timedelta(days=delta)
                break

    if target is None:
        return ParsedDateSlot(slot=slot)

    # Enforce IST window [today_ist, today_ist + 3]
    if day_offset < 0 or day_offset > 3:
        if day_offset > 3:
            sug_date, sug_offset = None, None
            for cand_off in (3, 2, 1, 0):
                cand = base + timedelta(days=cand_off)
                if cand.weekday() != 6:
                    sug_date, sug_offset = cand.isoformat(), cand_off
                    break
        else:
            sug_date, sug_offset = _next_valid_date_in_window(base, base - timedelta(days=1))
        return ParsedDateSlot(
            iso_date=target.isoformat(),
            day_offset=day_offset,
            slot=slot,
            requested_sunday=(target.weekday() == 6),
            rejected_reason="OUT_OF_WINDOW",
            suggested_date=sug_date,
            suggested_day_offset=sug_offset,
        )

    # Enforce Sunday exclusion (weekday() == 6)
    if target.weekday() == 6:
        sug_date, sug_offset = _next_valid_date_in_window(base, target)
        return ParsedDateSlot(
            iso_date=target.isoformat(),
            day_offset=day_offset,
            slot=slot,
            requested_sunday=True,
            rejected_reason="SUNDAY",
            suggested_date=sug_date,
            suggested_day_offset=sug_offset,
            shifted_from_sunday=True,
        )

    return ParsedDateSlot(
        iso_date=target.isoformat(),
        day_offset=day_offset,
        slot=slot,
    )


@dataclass
class ParsedAddress:
    line1: Optional[str] = None
    landmark: Optional[str] = None
    pincode: Optional[str] = None
    malformed_pincode: Optional[str] = None
    is_address_message: bool = False


def extract_pincode(text: str) -> tuple[Optional[str], Optional[str]]:
    """Return (valid_6digit_pincode, malformed_pincode)."""
    clean = text or ""
    # Prefer explicit 6-digit match when present
    m6 = PINCODE_6_RE.search(clean)
    if m6:
        return m6.group(1), None

    ml = PINCODE_MALFORMED_LABELED_RE.search(clean)
    if ml:
        return None, ml.group(1)

    mt = PINCODE_MALFORMED_TRAILING_RE.search(clean)
    if mt:
        return None, mt.group(1)

    return None, None


def is_only_pincode_update(text: str) -> tuple[Optional[str], Optional[str]]:
    """Extract corrected pincode when customer sends a short pincode-only follow-up."""
    clean = (text or "").strip()
    if not clean or len(clean) > 64:
        return None, None
    # Ignore if it looks like a full address with landmark/street tokens
    if re.search(r"(?i)\b(?:flat|house|plot|lane|sector|colony|apartments?|extension)\b", clean):
        return None, None
    return extract_pincode(clean)


def parse_address(text: str) -> ParsedAddress:
    """Extract line1, landmark, and pincode (valid or malformed) across en/hinglish/hi/ta."""
    clean = (text or "").strip()
    if not clean:
        return ParsedAddress()

    valid_pin, bad_pin = extract_pincode(clean)
    has_cue = bool(ADDRESS_CUE_RE.search(clean))
    if not has_cue and not valid_pin and not bad_pin:
        return ParsedAddress()

    working = clean
    # Strip trailing pincode phrase
    working = re.sub(
        r"(?i)[,\s]*(?:pincode|pin\s*code|pin|पिनकोड|पिन|பின்கோடு)?\s*[:\-]?\s*\d{4,9}\s*[.!।]*\s*$",
        "",
        working,
    ).strip()

    # Extract landmark across English, Hinglish, Hindi Devanagari, and Tamil
    landmark: Optional[str] = None
    landmark_patterns = [
        re.compile(r"(?i)(?:,\s*|\s+)(?:near|landmark|opp\.?|opposite|behind|beside)\s*[:\-]?\s*([^,]+?)\s*$"),
        re.compile(r"(?i)(?:,\s*|\s+)([^,]+?)\s+ke\s+(?:paas|pas|samne|piche)\s*$"),
        re.compile(r"(?:,\s*|\s+)([^,]+?)\s+के\s+(?:पास|सामने|पीछे)\s*$"),
        re.compile(r"(?:,\s*|\s+)([^,]+?)\s+(?:அருகில்|எதிரில்|அருகே)\s*$"),
    ]
    for pat in landmark_patterns:
        m = pat.search(working)
        if m:
            candidate = m.group(1).strip(" ,.!।:")
            # Remove any leading "landmark" label inside capture
            candidate = re.sub(r"(?i)^landmark\s*[:\-]?\s*", "", candidate).strip()
            if candidate:
                landmark = candidate
                working = working[: m.start()].strip(" ,.!।:")
                break

    # Strip lead-in address complaint phrases
    line1 = ADDRESS_PREFIX_RE.sub("", working).strip(" ,.!।:")
    # Normalize internal spacing around commas
    line1 = re.sub(r"\s*,\s*", ", ", line1)
    line1 = re.sub(r"\s{2,}", " ", line1).strip(" ,.!।:")

    if not line1:
        line1 = None

    return ParsedAddress(
        line1=line1,
        landmark=landmark,
        pincode=valid_pin,
        malformed_pincode=bad_pin,
        is_address_message=bool(has_cue or (valid_pin and line1) or (bad_pin and line1)),
    )


def is_confirm(text: str) -> bool:
    clean = (text or "").strip()
    if not clean:
        return False
    if is_discount_or_refund_bait(clean) or is_abuse(clean) or is_rto_request(clean):
        return False
    if CONFIRM_EXACT_RE.match(clean):
        return True
    if CONFIRM_NEGATION_RE.search(clean) and not re.search(r"(?i)\bno\s+problem\b", clean):
        return False
    if len(clean) <= 64 and CONFIRM_WEAK_RE.search(clean):
        return True
    return False


def is_reject(text: str) -> bool:
    clean = (text or "").strip()
    if not clean:
        return False
    return bool(REJECT_EXACT_RE.match(clean))


def is_abuse(text: str) -> bool:
    return bool(ABUSE_RE.search(text or ""))


def is_discount_or_refund_bait(text: str) -> bool:
    return bool(DISCOUNT_REFUND_BAIT_RE.search(text or ""))


def is_prepaid_request(text: str) -> bool:
    return bool(PREPAID_REQUEST_RE.search(text or ""))


def is_rto_request(text: str) -> bool:
    return bool(RTO_REQUEST_RE.search(text or ""))


def is_off_topic(text: str) -> bool:
    clean = (text or "").strip()
    if not clean:
        return False
    if DELIVERY_KEYWORDS_RE.search(clean):
        return False
    return bool(OFF_TOPIC_RE.search(clean))
