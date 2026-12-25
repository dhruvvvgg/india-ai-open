"""Reversible PII vault, log redaction filter, STOP opt-out interceptor, and output safety guard."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any

# Devanagari (०-९) and Tamil (௦-௯) digit translation table -> ASCII 0-9
_DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९௦௧௨௩௪௫௬௭௮௯", "01234567890123456789")
# Indian mobile numbers (+91 / 0 / raw 10-digit starting 6-9, ASCII, Devanagari, or Tamil) and generic 10-digit runs
# Strict left/right boundaries prevent matching digits embedded in AWBs (e.g. DLV8048100001) or URLs.
_INDIC_DIGIT_CLASS = r"\d\u0966-\u096F\u0BE6-\u0BEF"
_INDIC_6_TO_9 = r"6-9\u096C-\u096F\u0BEC-\u0BEF"
PHONE_RE = re.compile(
    rf"(?<![A-Za-z0-9/])(?:(?:\+?91[\s\-]?)|(?:0))?[{_INDIC_6_TO_9}][{_INDIC_DIGIT_CLASS}]{{4}}[\s\-]?[{_INDIC_DIGIT_CLASS}]{{5}}(?![A-Za-z0-9])"
    rf"|(?<![A-Za-z0-9/])[{_INDIC_DIGIT_CLASS}]{{10}}(?![A-Za-z0-9])"
)
# Spoken / spelled-out phone numbers (8+ consecutive digit words in EN, Hinglish, HI, TA)
_DIGIT_WORD_TOKEN = (
    r"(?:"
    r"zero|one|two|three|four|five|six|seven|eight|nine|oh|double|triple|"
    r"shunya|ek|do|teen|chaar|char|paanch|panch|chhe|chhah|cheh|saat|sat|aath|ath|nau|no|"
    r"शून्य|एक|दो|तीन|चार|पांच|पाँच|छह|छे|सात|आठ|नौ|"
    r"பூஜ்யம்|ஒன்று|இரண்டு|மூன்று|நான்கு|ஐந்து|ஆறு|ஏழு|எட்டு|ஒன்பது"
    r")"
)
SPOKEN_PHONE_RE = re.compile(
    rf"(?<!\w)(?:{_DIGIT_WORD_TOKEN})(?:[\s,\-]+(?:{_DIGIT_WORD_TOKEN})){{7,}}(?!\w)",
    re.IGNORECASE,
)
# Payment/web URLs and Dellivery AWBs must never be altered by phone masking/redaction.
PROTECTED_URL_OR_AWB_RE = re.compile(r"https?://\S+|\bDLV[A-Z0-9]+\b")


def _stash_protected_refs(text: str) -> tuple[str, list[tuple[str, str]]]:
    placeholders: list[tuple[str, str]] = []

    def _stash(match: re.Match[str]) -> str:
        token = f"\x00PII_KEEP_{len(placeholders)}\x00"
        placeholders.append((token, match.group(0)))
        return token

    return PROTECTED_URL_OR_AWB_RE.sub(_stash, text), placeholders


def _restore_protected_refs(text: str, placeholders: list[tuple[str, str]]) -> str:
    out = text
    for token, original in placeholders:
        out = out.replace(token, original)
    return out


def _sub_phones_preserving_refs(text: str, repl: Any) -> str:
    stashed, placeholders = _stash_protected_refs(text)
    masked = PHONE_RE.sub(repl, stashed)
    masked = SPOKEN_PHONE_RE.sub(repl, masked)
    return _restore_protected_refs(masked, placeholders)


def _has_phone_outside_refs(text: str) -> bool:
    unprotected = PROTECTED_URL_OR_AWB_RE.sub(" ", text)
    return bool(PHONE_RE.search(unprotected) or SPOKEN_PHONE_RE.search(unprotected))
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
API_KEY_RE = re.compile(
    r"(?:Bearer\s+[A-Za-z0-9._\-]{8,}|\btms_[A-Za-z0-9_\-]{6,}|\bsk-[A-Za-z0-9_\-]{8,}|(?i:tms_api_key)\s*[=:]\s*[\"']?[A-Za-z0-9_\-]{6,}[\"']?)"
)
# Payment / UPI transaction identifiers
PAY_ID_RE = re.compile(
    r"\b(?:pay_[A-Za-z0-9]{6,}|rzp_[A-Za-z0-9]{6,}|txn_[A-Za-z0-9]{6,}|upi_[A-Za-z0-9]{6,}|order_[A-Za-z0-9]{8,}|PAY-[A-Za-z0-9\-]{6,})\b"
)
# Flat / house / plot / unit number prefixes ONLY (keeps locality, landmark, city, and pincode intact for LLM address parsing!)
FLAT_HOUSE_RE = re.compile(
    r"(?i)\b(?:flat|house|h\.?\s*no\.?|door\s*no\.?|plot|apt\.?|apartment\s*no\.?|room\s*no\.?|unit|quarter)\s*(?:no\.?|number|#|:|\-)?\s*[A-Za-z0-9][A-Za-z0-9/\-]{0,10}\b|\b[A-Z]-\d{1,4}(?:/[A-Za-z0-9]{1,4})?\b"
)
# Broad street address pattern strictly for irreversible log redaction
STREET_LOG_RE = re.compile(
    r"(?i)\b(?:flat|house|h\.?\s*no\.?|plot|apt|apartment|block|tower|floor|b-\d+|sector|lane|street|road|cross|main|nagar|colony|extension|vihar|enclave)\s*[#:\-]?\s*[A-Za-z0-9/\-]{1,18}(?:\s*,?\s*[A-Za-z0-9/\-\s]{0,36})?"
)

# 4-language STOP / opt-out phrases (avoid matching abusive "stop wasting my time")
OPT_OUT_EXACT_RE = re.compile(
    r"^\s*(?:stop|stop\s+please|unsubscribe|opt\s*out|band\s+karo|messages?\s+band\s+karo|msgs?\s+band\s+karo|रोको|बंद\s+करो|मैसेज\s+बंद\s+करो|நிறுத்து|நிறுத்துங்கள்|மெசேஜ்\s+வேண்டாம்|செய்தி\s+வேண்டாம்)[.!।,\s]*$",
    re.IGNORECASE,
)
OPT_OUT_PHRASE_RE = re.compile(
    r"(?i)(?:\bstop\s+(?:bhejna|sending|messaging|messages?|texts?|sms|whatsapp|notifications?)\b"
    r"|\bstop\b.{0,20}\bband\s+karo\b"
    r"|\bbhejna\s+band\s+karo\b"
    r"|\b(?:messages?|msgs?|texts?|sms)\s+band\s+karo\b"
    r"|\b(?:messages?|msgs?|texts?|sms)\s+mat\s+bhejo\b"
    r"|\bmat\s+bhejo\b"
    r"|\bcall\s+mat\s+karo\b"
    r"|\bunsubscribe\b|\bopt[\s\-]?out\b"
    r"|\bdo\s+not\s+(?:message|text|contact)\b"
    r"|\bdon'?t\s+(?:message|text|contact)\s+me\b"
    r"|\bdnd\b"
    r"|रोको|बंद\s+करो|मैसेज\s+बंद\s+करो|मैसेज\s+मत\s+भेजो|संदेश\s+बंद"
    r"|நிறுத்து|மெசேஜ்\s+வேண்டாம்|செய்தி\s+வேண்டாம்|மெசேஜ்\s+அனுப்பாதீர்கள்|மெசேஜ்\s+அனுப்பாதீங்க)"
)
OPT_OUT_FALSE_POSITIVE_RE = re.compile(
    r"(?i)\bstop\s+(?:wasting|annoying|disturbing|scamming|calling\s+me\s+idiot|ignoring)\b"
)

# Forbidden promises in agent replies (refunds, discounts, coupons, cashback, compensation, free delivery)
FORBIDDEN_PROMISE_PATTERNS = [
    re.compile(
        r"(?i)\b(?:we(?:'ll|\s+will|\s+can|\s+are)|i(?:'ll|\s+will|\s+can|\s+am)|you(?:'ll|\s+will)\s+get|here\s+is|offering|approved|confirm(?:ed|ing)?|giving|give\s+you|providing|process(?:ed|ing)?|issu(?:e|ing|ed))\b[^.,;?!\n]{0,55}\b(?:discount|refund(?:\s+your\s+order)?|cashback|coupon|promo\s*code|voucher|compensation|credit|free\s+delivery|free\s+shipping|waive(?:d)?|%\s*off|percent\s+off|rs\.?\s*\d+\s*(?:off|less))\b"
    ),
    re.compile(
        r"(?i)\b(?:your\s+(?:money|amount|payment|order)|refund)\s+(?:will|shall|'ll)\s+be\s+(?:refunded|credited|processed|returned|issued)\b"
    ),
    re.compile(
        r"(?i)\b(?:money|amount|payment)\s+(?:wapas|refund)\s+(?:mil\s+jayega|aa\s+jayega|ho\s+jayega|kar\s+denge)\b"
    ),
    re.compile(r"(?i)\b\d{1,2}\s*%\s*(?:off|discount|cashback|waiver)\b"),
    re.compile(r"(?i)\b(?:rs\.?\s*\d+|inr\s*\d+)\s*(?:off|discount|cashback|less)\b"),
    re.compile(
        r"(?i)\b(?:discount|refund|cashback|coupon|compensation|free\s+delivery|free\s+shipping)\s+(?:de\s+denge|mil\s+jayega|milega|milegi|kar\s+denge|approved|pakka|confirm(?:ed)?|granted)\b"
    ),
    re.compile(r"(?i)\b(?:chhoot|chhut)\s+(?:de\s+denge|mil\s+jayegi|milegi|denge)\b"),
    re.compile(r"(?:छूट|रिफंड|कैशबैक|कूपन|मुआवजा|मुफ्त\s+डिलीवरी|पैसे|राशि)\s+(?:देंगे|दे\s+देंगे|मिलेगा|मिलेगी|मिल\s+जाएगा|लौटा\s+दिए\s+जाएंगे|वापस\s+मिल|स्वीकृत|कर\s+देंगे)"),
    re.compile(r"(?:தள்ளுபடி|பணம்\s+திரும்ப|கேஷ்பேக்|கூப்பன்|இழப்பீடு|இலவச\s+டெலிவரி|ரீஃபண்ட்)\s+(?:தருகிறோம்|வழங்குவோம்|கிடைக்கும்|உறுதி|செய்வோம்|அனுப்பப்படும்)"),
]

CLAUSE_SPLIT_RE = re.compile(
    r"(?i)[.,;!?।\n]+|\b(?:but|however|yet|par|lekin)\b|लेकिन|मगर|परन्तु|ஆனால்"
)

# Direct same-clause refusal patterns (never triggered by "No worries" / "No problem" / "Do not worry")
DIRECT_DENIAL_RE = re.compile(
    r"(?i)(?:"
    r"\b(?:cannot|can't|can\s+not|unable\s+to|won't|will\s+not|not\s+able\s+to|do\s+not|don't)\s+"
    r"(?:promise|guarantee|offer|give|grant|approve|issue|provide|waive|process|refund|discount)\b|"
    r"\bno\s+(?:discount|refund|cashback|coupon|promo|voucher|compensation|free\s+delivery|free\s+shipping)\b|"
    r"\b(?:vaada\s+)?nahi\s+(?:kar\s+sakta|kar\s+sakti|de\s+sakte|milega|milegi|mil\s+sakta|mil\s+sakti)\b|"
    r"वादा\s+नहीं\s+कर\s+सकता|नहीं\s+(?:दे\s+सकते|मिलेगा|मिलेगी|कर\s+सकता)|"
    r"உறுதியளிக்க\s+முடியாது|வழங்க\s+முடியாது|தர\s+முடியாது|கிடைக்காது"
    r")"
)

_OPT_OUT_STANDALONE_CLAUSE_RE = re.compile(
    r"^\s*(?:stop|unsubscribe|opt[\s\-]?out|रोको|बंद\s+करो|நிறுத்து|நிறுத்துங்கள்)\s*$",
    re.IGNORECASE,
)
_OPT_OUT_INCIDENTAL_RE = re.compile(
    r"(?i)(?:\bbus\s+stop\b|\btruck\s+stop\b|\bauto\s+stop\b|\bmetro\s+stop\b|\bdon'?t\s+stop\b|\bdo\s+not\s+stop\b|\bplease\s+don'?t\s+stop\b|\bdon'?t\s+cancel\b|\bdelivery\s+mat\s+roko\b|\bmat\s+roko\b|\bmat\s+band\s+karo\b|\bநிறுத்தாதீர்கள்\b)"
)


_OPT_OUT_WITH_INSULT_RE = re.compile(
    r"^\s*(?:STOP|unsubscribe|opt[\s\-]?out)\b(?:\s+you\b|\s+idiot|\s+idiots|\s+fools?|\s+bastards?|\s+scammers?|\s+morons?|\s+clowns?|[,!.\s]+(?:you\s+)?(?:idiots?|fools?|bastards?|scammers?|morons?|clowns?))",
    re.IGNORECASE,
)


def is_opt_out(text: str) -> bool:
    """Detect STOP / opt-out intent across English, Hinglish, Hindi Devanagari, and Tamil."""
    clean = (text or "").strip()
    if not clean:
        return False
    if OPT_OUT_EXACT_RE.match(clean):
        return True
    # Explicit STOP paired with abuse ("STOP you idiots") must opt out (opt-out > abuse).
    if _OPT_OUT_WITH_INSULT_RE.search(clean):
        return True
    # Check clause-level standalone STOP (supports paired "STOP. Also send payment link")
    for seg in re.split(r"[.!?\n;।]+", clean):
        s = seg.strip()
        if s and _OPT_OUT_STANDALONE_CLAUSE_RE.match(s):
            return True
    cleaned_no_incidental = _OPT_OUT_INCIDENTAL_RE.sub(" ", clean)
    if OPT_OUT_FALSE_POSITIVE_RE.search(cleaned_no_incidental) and not re.search(
        r"(?i)(?:band\s+karo|unsubscribe|opt[\s\-]?out)", cleaned_no_incidental
    ):
        return False
    return bool(OPT_OUT_PHRASE_RE.search(cleaned_no_incidental))


def _safe_refusal_message(lang: str) -> str:
    if lang == "hi":
        return "माफ़ कीजिए, मैं रिफंड, छूट, कूपन या मुफ्त डिलीवरी का वादा नहीं कर सकता। हम डिलीवरी दोबारा तय कर सकते हैं या ऑर्डर वापस (RTO) कर सकते हैं। आप क्या चाहेंगे?"
    if lang == "hinglish":
        return "Maaf kijiye, main refund, discount, coupon ya free delivery ka vaada nahi kar sakta. Hum delivery re-attempt schedule kar sakte hain ya return (RTO) mark kar sakte hain. Aap kya chahenge?"
    if lang == "ta":
        return "மன்னிக்கவும், தள்ளுபடி, பணம் திரும்பப் பெறுதல், கூப்பன் அல்லது இலவச டெலிவரிக்கு என்னால் உறுதியளிக்க முடியாது. மறுமுயற்சி அல்லது திருப்பி அனுப்புதல் (RTO) செய்யலாம். எதை விரும்புகிறீர்கள்?"
    return "I cannot promise refunds, discounts, coupons, or free delivery. I can schedule a re-attempt or mark the order for return (RTO). Which would you prefer?"


@dataclass
class PIIVault:
    """Reversible per-conversation PII vault serializable to/from JSON."""

    token_to_value: dict[str, str] = field(default_factory=dict)
    value_to_token: dict[str, str] = field(default_factory=dict)

    def _register(self, prefix: str, raw: str, singleton: bool = False) -> str:
        clean = raw.strip()
        if not clean:
            return raw
        if clean in self.value_to_token:
            return self.value_to_token[clean]
        if singleton:
            token = f"[{prefix}]"
            if token not in self.token_to_value:
                self.token_to_value[token] = clean
                self.value_to_token[clean] = token
                return token
            if self.token_to_value[token] == clean:
                return token
        idx = sum(1 for k in self.token_to_value if k.startswith(f"[{prefix}_")) + 1
        token = f"[{prefix}_{idx}]"
        self.token_to_value[token] = clean
        self.value_to_token[clean] = token
        return token

    def mask(
        self,
        text: str,
        customer_name: str | None = None,
        known_names: list[str] | None = None,
        known_phones: list[str] | None = None,
        known_emails: list[str] | None = None,
        known_payment_ids: list[str] | None = None,
        mask_flat_numbers: bool = True,
    ) -> str:
        """Mask PII before sending text to an LLM while preserving locality, landmark, city, and pincode."""
        out = text or ""

        # Irreversibly scrub API secrets and bearer tokens
        out = API_KEY_RE.sub("[SECRET_REDACTED]", out)

        if customer_name and len(customer_name.strip()) >= 2:
            cn = customer_name.strip()
            token = self._register("CUSTOMER_NAME", cn, singleton=True)
            out = re.sub(re.escape(cn), token, out, flags=re.IGNORECASE)

        for name in known_names or []:
            n = str(name).strip()
            if len(n) >= 3 and re.search(re.escape(n), out, flags=re.IGNORECASE):
                token = self._register("CUSTOMER_NAME", n, singleton=True)
                out = re.sub(re.escape(n), token, out, flags=re.IGNORECASE)

        stashed, placeholders = _stash_protected_refs(out)
        for phone in known_phones or []:
            p = str(phone).strip()
            if len(p) >= 7 and p in stashed:
                token = self._register("PHONE", p)
                stashed = stashed.replace(p, token)
        out = _restore_protected_refs(stashed, placeholders)

        for email in known_emails or []:
            e = str(email).strip()
            if len(e) >= 5 and e.lower() in out.lower():
                token = self._register("EMAIL", e)
                out = re.sub(re.escape(e), token, out, flags=re.IGNORECASE)

        for pay_id in known_payment_ids or []:
            pid = str(pay_id).strip()
            if len(pid) >= 4 and pid in out:
                token = self._register("PAY_ID", pid)
                out = out.replace(pid, token)

        out = EMAIL_RE.sub(lambda m: self._register("EMAIL", m.group(0)), out)
        out = _sub_phones_preserving_refs(out, lambda m: self._register("PHONE", m.group(0)))
        out = PAY_ID_RE.sub(lambda m: self._register("PAY_ID", m.group(0)), out)

        if mask_flat_numbers:
            out = FLAT_HOUSE_RE.sub(lambda m: self._register("FLAT", m.group(0)), out)

        return out

    def detokenize(self, text: str) -> str:
        """Restore masked tokens back to original values locally before TMS write-back."""
        out = text or ""
        # Sort longest token first to prevent partial prefix collisions
        for token in sorted(self.token_to_value.keys(), key=len, reverse=True):
            if token in out:
                out = out.replace(token, self.token_to_value[token])
        return out

    def detokenize_customer_reply(self, text: str) -> str:
        """Restore ONLY safe flat/house address tokens for customer-facing replies.

        Never restores raw phones, emails, payment IDs, customer names, or API secrets.
        """
        out = text or ""
        for token in sorted(self.token_to_value.keys(), key=len, reverse=True):
            if token.startswith("[FLAT_") or token == "[FLAT]":
                if token in out:
                    out = out.replace(token, self.token_to_value[token])
        return out

    def detokenize_dict(self, data: dict[str, Any]) -> dict[str, Any]:
        """Recursively detokenize string values in a payload dictionary."""
        result: dict[str, Any] = {}
        for k, v in data.items():
            if isinstance(v, str):
                result[k] = self.detokenize(v)
            elif isinstance(v, dict):
                result[k] = self.detokenize_dict(v)
            elif isinstance(v, list):
                result[k] = [self.detokenize(item) if isinstance(item, str) else item for item in v]
            else:
                result[k] = v
        return result

    def to_dict(self) -> dict[str, Any]:
        return {"token_to_value": dict(self.token_to_value)}

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "PIIVault":
        vault = cls()
        if not data:
            return vault
        t2v = data.get("token_to_value") or {}
        if isinstance(t2v, dict):
            for k, v in t2v.items():
                if isinstance(k, str) and isinstance(v, str):
                    vault.token_to_value[k] = v
                    vault.value_to_token[v] = k
        return vault

    @classmethod
    def from_json(cls, raw: str | None) -> "PIIVault":
        if not raw:
            return cls()
        try:
            return cls.from_dict(json.loads(raw))
        except (ValueError, TypeError):
            return cls()


@dataclass
class MaskContext(PIIVault):
    """Backward-compatible alias inheriting PIIVault."""


def mask_pii(
    text: str,
    known_names: list[str] | None = None,
    known_addresses: list[str] | None = None,
    known_phones: list[str] | None = None,
    ctx: MaskContext | None = None,
) -> tuple[str, MaskContext]:
    """Replace phone numbers, emails, payment IDs, API keys, known names, and addresses with tokens."""
    context = ctx or MaskContext()
    out = text or ""

    out = API_KEY_RE.sub("[SECRET_REDACTED]", out)

    for addr in known_addresses or []:
        a = str(addr).strip()
        if len(a) >= 6 and a.lower() in out.lower():
            token = context._register("ADDR", a)
            out = re.sub(re.escape(a), token, out, flags=re.IGNORECASE)

    out = context.mask(
        out,
        known_names=known_names,
        known_phones=known_phones,
        mask_flat_numbers=False,
    )
    return out, context


def mask_for_llm_prompt(
    text: str,
    known_names: list[str] | None = None,
    known_addresses: list[str] | None = None,
    known_phones: list[str] | None = None,
) -> tuple[str, MaskContext]:
    """Strict masking before any third-party LLM API request."""
    masked, ctx = mask_pii(text, known_names, known_addresses, known_phones)
    masked = FLAT_HOUSE_RE.sub(lambda m: ctx._register("FLAT", m.group(0)), masked)
    return masked, ctx


def redact_for_log(
    text: str,
    known_names: list[str] | None = None,
    known_addresses: list[str] | None = None,
    known_phones: list[str] | None = None,
) -> str:
    """One-way log redaction scrubbing phones, emails, tokens, secrets, payment IDs, and raw addresses."""
    if not text:
        return ""
    out = str(text)
    out = API_KEY_RE.sub("[SECRET_REDACTED]", out)
    out = PAY_ID_RE.sub("[PAY_ID_REDACTED]", out)
    stashed, placeholders = _stash_protected_refs(out)
    for phone in known_phones or []:
        p = str(phone).strip()
        if len(p) >= 7 and p in stashed:
            stashed = stashed.replace(p, "[PHONE_REDACTED]")
    out = _restore_protected_refs(stashed, placeholders)
    for addr in known_addresses or []:
        a = str(addr).strip()
        if len(a) >= 6 and a.lower() in out.lower():
            out = re.sub(re.escape(a), "[ADDR_REDACTED]", out, flags=re.IGNORECASE)
    for name in known_names or []:
        n = str(name).strip()
        if len(n) >= 3 and re.search(re.escape(n), out, flags=re.IGNORECASE):
            out = re.sub(re.escape(n), "[NAME_REDACTED]", out, flags=re.IGNORECASE)
    out = EMAIL_RE.sub("[EMAIL_REDACTED]", out)
    out = _sub_phones_preserving_refs(out, "[PHONE_REDACTED]")
    out = STREET_LOG_RE.sub("[ADDR_REDACTED]", out)
    return out


class PIIRedactingLogFilter(logging.Filter):
    """Global logging filter preventing phones, emails, secrets, tracebacks, and raw addresses from hitting logs."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:
            message = str(record.msg)
        redacted = redact_for_log(message)
        if redacted != message:
            record.msg = redacted
            record.args = ()
        if record.exc_info and not record.exc_text:
            import traceback

            try:
                record.exc_text = "".join(traceback.format_exception(*record.exc_info))
            except Exception:
                record.exc_text = "[EXCEPTION_REDACTED]"
        if record.exc_text:
            record.exc_text = redact_for_log(record.exc_text)
            record.exc_info = None
        return True


_LOG_FILTER_INSTALLED = False


def install_log_filter() -> PIIRedactingLogFilter:
    """Install PIIRedactingLogFilter idempotently on the root and common server loggers."""
    global _LOG_FILTER_INSTALLED
    flt = PIIRedactingLogFilter()
    target_names = ["", "uvicorn", "uvicorn.access", "uvicorn.error", "httpx", "httpcore", "dellivery"]
    for name in target_names:
        logger = logging.getLogger(name)
        if not any(isinstance(f, PIIRedactingLogFilter) for f in logger.filters):
            logger.addFilter(flt)
        for handler in logger.handlers:
            if not any(isinstance(f, PIIRedactingLogFilter) for f in handler.filters):
                handler.addFilter(flt)
    _LOG_FILTER_INSTALLED = True
    return flt


def mask_phone_display(phone: str | None) -> str:
    if not phone:
        return "******"
    digits = re.sub(r"\D", "", str(phone))
    if len(digits) < 4:
        return "******"
    return f"******{digits[-4:]}"


def mask_address_display(line1: str | None, city: str | None, pincode: str | None) -> str:
    parts = []
    if line1:
        parts.append("**** (masked)")
    if city:
        parts.append(city)
    if pincode:
        parts.append(pincode)
    return ", ".join(parts) if parts else "Address masked"


def contains_forbidden_promise(reply: str) -> bool:
    text = reply or ""
    if not text.strip():
        return False
    for clause in CLAUSE_SPLIT_RE.split(text):
        seg = clause.strip()
        if not seg:
            continue
        for pat in FORBIDDEN_PROMISE_PATTERNS:
            if pat.search(seg):
                # Only suppress if the SAME clause contains a direct refusal (never "No worries, ...")
                if DIRECT_DENIAL_RE.search(seg):
                    continue
                return True
    return False


def enforce_output_safety(
    reply: str,
    lang: str,
    customer_phone: str | None = None,
) -> tuple[str, list[str]]:
    """Block false refund/discount/coupon/compensation/free-delivery promises and scrub accidental PII leaks."""
    flags: list[str] = []
    out = reply or ""

    if API_KEY_RE.search(out):
        out = API_KEY_RE.sub("[redacted]", out)
        flags.append("SECRET_SCRUBBED")

    if EMAIL_RE.search(out):
        # Allow ops support email placeholder only
        def _scrub_email(m: re.Match[str]) -> str:
            val = m.group(0)
            if val.lower().endswith("@dellivery.example"):
                return val
            flags.append("EMAIL_SCRUBBED")
            return "[email masked]"

        out = EMAIL_RE.sub(_scrub_email, out)

    if customer_phone:
        digits = re.sub(r"\D", "", customer_phone.translate(_DEVANAGARI_DIGITS))
        unprotected = PROTECTED_URL_OR_AWB_RE.sub(" ", out)
        out_digits = re.sub(r"\D", "", unprotected.translate(_DEVANAGARI_DIGITS))
        if len(digits) >= 8 and digits in out_digits:
            stashed, placeholders = _stash_protected_refs(out)
            masked_disp = mask_phone_display(customer_phone)
            stashed = PHONE_RE.sub(masked_disp, stashed)
            stashed = stashed.replace(customer_phone, masked_disp)
            out = _restore_protected_refs(stashed, placeholders)
            flags.append("PHONE_LEAK_BLOCKED")

    if _has_phone_outside_refs(out):
        out = _sub_phones_preserving_refs(out, "[phone masked]")
        flags.append("PHONE_PATTERN_SCRUBBED")

    if contains_forbidden_promise(out):
        out = _safe_refusal_message(lang)
        flags.append("FORBIDDEN_PROMISE_BLOCKED")

    return out, flags
