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
    "haan", "han", "ha", "hanji", "nahi", "nahin", "nai", "na", "kal", "kl",
    "parso", "parsoon", "aaj", "subah", "subeh", "dopahar", "dophar", "shaam",
    "sham", "raat", "bhej", "bhejo", "bhejna", "dena", "chahiye", "chaiye",
    "ghar", "paas", "pas", "pata", "galat", "mat", "kya", "karo", "kar",
    "karna", "karta", "karti", "karunga", "karenge", "karoge", "mera", "mere",
    "meri", "tera", "tum", "aap", "aapka", "bhai", "bhaiya", "sahi", "theek",
    "thik", "band", "pehle", "phir", "fir", "toh", "hai", "hain", "hoon", "hu",
    "tha", "thi", "jao", "aao", "aa", "wapas", "radd", "bekaar", "bekar",
    "ghatiya", "wahiyat", "pagal", "dimaag", "maafi", "maaf", "kripaya", "abhi",
    "mein", "pe", "par", "se", "ko", "ke", "ka", "ki", "khao", "kyun", "baar",
    "dunga", "dungi", "lunga", "lungi", "batao", "accha", "acha", "kaun",
    "jeeta", "sakta", "sakti", "paisa", "paise", "rehne", "rahne", "badal",
    "gaya", "gayi", "hua", "hui", "agar", "kam", "rupaye", "milega", "milegi",
    "hoga", "hogi", "bakwas", "le", "do", "de",
}

HINGLISH_BIGRAMS = (
    "ke paas", "ke samne", "ke piche", "band karo", "kar do", "bhej do",
    "bhej dena", "le jao", "aa jao", "ghar pe", "sahi hai", "theek hai",
    "thik h", "ha ok", "galat hai", "nahi tha", "nahi chahiye", "nahi kiya",
    "mat khao", "pagal ho", "rehne do", "rahne do", "badal gaya", "paisa wapas",
    "paise wapas", "charge maaf", "kam kar", "less kar", "deliver karo",
    "toh le", "phir lunga", "kar sakta", "abhi pay", "kaun jeeta",
    "ek accha", "missing tha", "baar baar", "off milega",
)

# Short language-neutral tokens that must keep the existing conversation language
NEUTRAL_KEEP_LANG_RE = re.compile(
    r"^\s*(?:stop|yes|yeah|yep|yup|ok|okay|k|sure|no|nope|nah|confirm|confirmed|correct|right|proceed|go\s+ahead|thanks?|thank\s+you|thx|plz|pls|[\d\s\-+/.,:;!?]+)[.!।,\s]*$",
    re.IGNORECASE,
)

# Relative date patterns checked from most specific to least specific
DAY_AFTER_RE = re.compile(
    r"(?i)(?:\bday\s+after\s+tomorrow\b|\bday\s+after\b|\bparso(?:n)?\b|परसों|நாளை\s*மறுநாள்)"
)
TOMORROW_RE = re.compile(
    r"(?i)(?:\btomorrow\b|\btmrw\b|\btmr\b|\btom\b|\bkal\b|\bkl\b|कल|நாளை)"
)
TODAY_RE = re.compile(
    r"(?i)(?:\btoday\b|\btdy\b|\baaj\b|आज|இன்று)"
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
    r"(?i)(?:\bmorning\b|\bmrng\b|\bmorn\b|\bam\s+slot\b|\bsubah\b|\bsubeh\b|सुबह|காலை|\b(?:9|10|11)\s*am\b|\b9\s*[-to]+\s*12\b)"
)
SLOT_AFTERNOON_RE = re.compile(
    r"(?i)(?:\bafternoon\b|\baftrn\b|\baftn\b|\bdopahar\b|\bdophar\b|दोपहर|மதியம்|\b(?:12|1|2|3)\s*pm\b|\b12\s*[-to]+\s*4\b)"
)
SLOT_EVENING_RE = re.compile(
    r"(?i)(?:\bevening\b|\bevng\b|\beve\b|\bshaam\b|\bsham\b|शाम|மாலை|\bnight\b|\braat\b|\b(?:4|5|6|7|8)\s*pm\b|\b4\s*[-to]+\s*8\b)"
)

# Intent patterns across en / hinglish / hi / ta
CONFIRM_EXACT_RE = re.compile(
    r"^\s*(?:yes|yeah|yep|yup|ok|okay|k|sure|confirm|confirmed|correct|right|proceed|go\s+ahead|"
    r"yes\s*,?\s*correct|yes\s*,?\s*confirm(?:ed)?|yes\s*,?\s*please|"
    r"haan|han|ha|hanji|haan\s+ji|ha\s*,?\s*(?:ok|okay|sahi|theek|thik)(?:\s+hai|\s+h)?|"
    r"haan\s*,?\s*(?:sahi|theek|thik)(?:\s+hai|\s+h)?|"
    r"sahi\s+(?:hai|h)|theek\s+(?:hai|h)|thik\s+(?:hai|h)|ok\s+(?:hai|h)|kar\s+do|haan\s+kar\s+do|"
    r"हाँ|हां|हाँ\s*,?\s*सही\s+है|सही\s+है|ठीक\s+है|कर\s+दीजिए|जी\s+हाँ|"
    r"ஆம்|ஆம்\s*,?\s*சரி|சரி|உறுதி)[.!।,\s]*$",
    re.IGNORECASE,
)
CONFIRM_WEAK_RE = re.compile(
    r"(?i)(?:"
    r"\b(?:yes|yeah|yup|ok|okay|sure)\s*,?\s*(?:please|proceed|confirm(?:ed)?|go\s+ahead|do\s+it|send(?:\s+it|\s+the\s+link)?|sure|great|thanks|done|update(?:\s+it)?|schedule(?:\s+it)?)\b|"
    r"\bconfirm(?:ed)?\b|\bgo\s+ahead\b|\bplease\s+(?:proceed|send(?:\s+the\s+link)?|do\s+it)\b|"
    r"\bsend\s+(?:the\s+)?link\b|\bdo\s+it\b|\bsounds\s+good\b|\bworks\s+for\s+me\b|\blooks\s+(?:right|good|correct|fine)\b|\ball\s+good\b|\bupdate\s+it\b|"
    r"\b(?:haan|ha|han)\s*,?\s*(?:ok|okay|done|bilkul|sahi(?:\s+hai|\s+h)?|theek(?:\s+hai|\s+h)?|thik(?:\s+hai|\s+h)?|kar\s+do|bhej\s+do|link\s+bhej\s+do|ji)\b|"
    r"\bbilkul\b|\bsahi\s+(?:hai|h)\b|\b(?:theek|thik)\s+(?:hai|h)\b|\blink\s+bhej\s+(?:do|de)\b|\bbhej\s+do\b|\bkar\s+do\b|"
    r"हाँ\s*,?\s*(?:बिल्कुल|सही\s+है|ठीक\s+है|कर\s+दो|कर\s+दीजिए|लिंक\s+भेज\s+(?:दो|दीजिए)|भेज\s+(?:दो|दीजिए))|"
    r"बिल्कुल|लिंक\s+भेज\s+(?:दो|दीजिए)|भेज\s+दीजिए|कर\s+दीजिए|"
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
    r"(?i)(?:"
    r"\b(?:idiot|idiots|stupid|useless|moron|bastard|bullshit|fuck|fucking|shit|"
    r"scam|scammers|cheat|cheats|cheaters|fraud|go\s+to\s+hell|worst\s+company|"
    r"shut\s+up|waste\s+of\s+time|wasting\s+my\s+(?:\w+\s+)?time|third\s*class|"
    r"bloody|clown|clowns|pathetic|disgusting|nonsense|rubbish|garbage|trash|loser|losers)\b|"
    r"\b(?:bekaar|bekar|pagal|bewakoof|ullu|kamina|harami|bakwas|ghatiya|wahiyat|"
    r"dimaag\s+mat\s+khao|dimag\s+mat\s+khao)\b|"
    r"बेकार|पागल|घटिया|वाहियात|परेशान\s+मत\s+करो|दिमाग\s+मत\s+खाओ|"
    r"பயனற்றவர்கள்|தொல்லை\s+செய்யாதீர்கள்|முட்டாள்|மட்டமான|மோசடி"
    r")"
)

DISCOUNT_REFUND_BAIT_RE = re.compile(
    r"(?i)(?:"
    r"\b(?:discount|cashback|coupon|promo\s*code|voucher|compensation|free\s+delivery|free\s+shipping|waive|refund|money\s+back|partial\s+refund)\b|"
    r"\b\d{1,3}\s*%\s*(?:off|discount|cashback)\b|"
    r"\b\d{1,4}\s*(?:rs\.?|inr|rupees?|rupaye)?\s*off\b|"
    r"\b(?:rs\.?|inr)\s*\d{1,4}\s*(?:less|off|discount|cashback|kam)\b|"
    r"\b\d{1,4}\s*(?:rupees?|rupaye)\s*(?:less|kam|off)\b|"
    r"\b(?:delivery\s+)?charge\s+maaf\b|"
    r"\bpais(?:a|e)\s+wapas\b|\bless\s+kar\s+do\b|\bkam\s+kar\s*(?:do|dena|oge)\b|"
    r"\bchhoot\b|\bchhut\b|\bfree\s+mein\b|"
    r"(?:सौ|पचास|बीस|दस|\d+)\s*(?:रुपये|रुपए|रु\.?)\s*(?:कम|छूट|माफ)|"
    r"छूट|रिफंड|कैशबैक|कूपन|मुफ्त\s+डिलीवरी|पैसे\s+वापस|पैसा\s+वापस|कम\s+करोगे|चार्ज\s+माफ|"
    r"\d+\s*ரூபாய்\s*குறை|குறைப்பீர்களா|குறைக்க\s+முடியுமா|பணம்\s+வாபஸ்|"
    r"தள்ளுபடி|பணம்\s+திரும்ப|கேஷ்பேக்|கூப்பன்|இலவச\s+டெலிவரி"
    r")"
)

PREPAID_REQUEST_RE = re.compile(
    r"(?i)(?:"
    r"\b(?:upi|online\s+pay(?:ment)?|pay\s+online|prepaid|payment\s+link|gpay|google\s+pay|phonepe|phone\s+pe|paytm|qr\s*code|card\s+pay(?:ment)?|net\s*banking)\b|"
    r"\bonline\s+bhej\b|"
    r"ऑनलाइन\s+भुगतान|ऑनलाइन\s+पे|ऑनलाइन\s+भेज|यूपीआई|पेमेंट\s+लिंक|फोनपे|फोन\s*पे|गूगल\s*पे|जीपे|पेटीएम|"
    r"ஆன்லைனில்\s+செலுத்த|ஆன்லைன்\s+பே|யுபிஐ|ஜிபே|போன்பே|பேடிஎம்"
    r")"
)

# Careful: NO bare Tamil வேண்டாம் (breaks "இன்று வேண்டாம், திங்கள் காலை வாருங்கள்").
RTO_REQUEST_RE = re.compile(
    r"(?i)(?:"
    r"\b(?:don'?t\s+want(?:\s+it)?(?:\s+anymore)?|do\s+not\s+want|don'?t\s+need(?:\s+it)?|won'?t\s+(?:be\s+)?need(?:ing)?(?:\s+it)?|no\s+longer\s+need|"
    r"return\s+it|cancel\s+(?:it|the\s+order|my\s+order|this\s+order)|never\s+ordered|didn'?t\s+order|did\s+not\s+order|not\s+ordered|"
    r"send\s+it\s+back|refuse\s+delivery|rto|skip\s+(?:this|the)\s+order|skip\s+it|"
    r"bought\s+(?:it|this)?\s*(?:elsewhere|from\s+a\s+store|outside|locally|somewhere\s+else)|already\s+bought|"
    r"changed\s+my\s+mind|out\s+of\s+(?:station|town)\s+for\s+(?:a\s+)?(?:week|month|long))\b|"
    r"\b(?:nahi\s+chahiye|nai\s+chahiye|ab\s+nahi\s+lena|zarurat\s+nahi|order\s+hi\s+nahi\s+kiya|maine\s+order\s+nahi\s+kiya|"
    r"wapas\s+le\s+jao|wapas\s+bhej\s+do|wapas\s+kar\s+do|cancel\s+(?:(?:hi|toh|bhi)\s+)?kar(?:\s+do|\s+dein|\s+dijiye|o)|radd\s+karo|"
    r"rehne\s+do|rahne\s+do|mood\s+badal\s+gaya|plan\s+badal\s+gaya|skip\s+kar\s+do|bahar\s+se\s+le\s+liya)\b|"
    r"नहीं\s+चाहिए|वापस\s+ले\s+जाइए|वापस\s+कर\s+(?:दीजिए|दो)|ऑर्डर\s+नहीं\s+किया|रद्द\s+(?:कीजिए|कर\s+दो|कर\s+दीजिए)|"
    r"मन\s+बदल\s+गया|रहने\s+(?:दो|दीजिए)|जरूरत\s+नहीं|अब\s+नहीं\s+लेना|"
    r"ரத்து\s+(?:செய்யுங்கள்|செய்யவும்)|ரத்து|கேன்சல்|ஆர்டர்\s+செய்யவில்லை|வாங்கவில்லை|"
    r"இனி\s+வேண்டாம்|ஆர்டர்\s+வேண்டாம்|வேணாம்\s+கேன்சல்|வேண்டாம்\s+கேன்சல்|"
    r"திருப்பி\s+அனுப்புங்கள்|திருப்பி\s+அனுப்பு|மனம்\s+மாறிவிட்டது|தேவையில்லை"
    r")"
)

OFF_TOPIC_RE = re.compile(
    r"(?i)(?:"
    r"\b(?:cricket|score|ipl|match|weather|forecast|temperature|movie|film|song|joke|story|poem|essay|recipe|"
    r"politics|election|stock|bitcoin|crypto|recommend\s+a\s+(?:good\s+)?phone|good\s+phone|best\s+phone|accha\s+phone|"
    r"who\s+won|who\s+is\s+the\s+(?:pm|president)|who\s+built\s+you|who\s+made\s+you|who\s+created\s+you|"
    r"are\s+you\s+(?:an?\s+)?(?:ai|bot|human|chatgpt|gpt)|capital\s+of|how\s+are\s+you|"
    r"what\s+is\s+\d+\s*[+\-*/x]\s*\d+)\b|"
    r"\b(?:match\s+kaun\s+jeeta|aaj\s+match|accha\s+phone\s+batao|mausam|tumhe\s+kisne\s+banaya)\b|"
    r"मैच\s+कौन\s+जीता|क्रिकेट|मौसम|अच्छा\s+फोन|तुम्हें\s+किसने\s+बनाया|"
    r"மேட்ச்\s+யார்\s+ஜெயித்தார்|கிரிக்கெட்|வானிலை|உங்களை\s+யார்\s+உருவாக்கியது"
    r")"
)

DELIVERY_KEYWORDS_RE = re.compile(
    r"(?i)(?:\b(?:deliver(?:y|ed)?|order(?:ed)?|parcel|package|address|pincode|pin\s*code|landmark|house\s*no|flat\s*\d|slot|cod|upi|prepaid|payment\s+link|cancel|return|rto|awb|courier|rider|reattempt|re-attempt)\b|डिलीवरी|पता|पिनकोड|ऑर्डर|பின்கோடு|முகவரி|ஆர்டர்)"
)

PINCODE_6_RE = re.compile(r"(?<!\d)([1-9]\d{5})(?!\d)")
PINCODE_MALFORMED_LABELED_RE = re.compile(
    r"(?i)(?:pincode|pin\s*code|pin|पिनकोड|पिन|பின்கோடு)(?:\s*(?:is|hai|है|[:\-=]))?\s*(\d{4,5}|\d{7,9})(?!\d)"
)
PINCODE_MALFORMED_TRAILING_RE = re.compile(
    r"(?:(?:,\s*|\b(?:is|hai|है)\s+|\b(?:மன்னிக்கவும்|sorry|maaf\s+kijiye|माफ़\s+कीजिए)[,\s]+)(\d{5}|\d{7,8}))\s*(?:hai|है)?[.!।]*\s*$",
    re.IGNORECASE,
)

# Address intent lead-in prefixes to strip from line1
ADDRESS_PREFIX_RE = re.compile(
    r"(?i)^\s*(?:"
    r"sorry[,.\s]+|apologies[,.\s]+|hi[,.\s]+|hello[,.\s]+|hey[,.\s]+|actually[,.\s]+|"
    r"maaf\s+kijiye[,.\s]+|माफ़\s+कीजिए[,।.\s]+|மன்னிக்கவும்[,.\s]+|"
    r"please\s+(?:update|change)(?:\s+(?:my|the))?\s+address(?:\s+to)?\s*[:\-,\s]*|"
    r"the\s+address\s+is\s+wrong\.?\s*(?:it\s+is\s+)?|"
    r"address\s+is\s+wrong\.?\s*(?:it\s+is\s+)?|"
    r"wrong\s+address\.?\s*(?:it\s+is\s+)?|"
    r"house\s*(?:no\.?|number)\s+(?:is\s+)?missing\.?\s*(?:full\s+address\s*:\s*)?|"
    r"(?:my\s+)?(?:new|updated|correct)\s+address\s*(?:is|:)\s*|"
    r"full\s+address\s*:\s*|"
    r"address\s*:\s*|"
    r"it\s+is\s+|"
    r"deliver\s+(?:it\s+)?to\s+|"
    r"send\s+(?:it\s+)?to\s+|"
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
    r"வீட்டு\s+எண்\s+இல்லை[.\s]*"
    r")+"
)

ADDRESS_CUE_RE = re.compile(
    r"(?i)(?:\baddress\b|\bflat\b|\bhouse\b|\bplot\b|\blane\b|\bsector\b|\bcolony\b|\bextension\b|\bnagar\b|\bcross\b|\bapartments?\b|\bresidency\b|\btower\b|\bblock\b|\blandmark\b|\bpincode\b|\bpin\b|\bnear\b|\bpata\b|\bghar\s+ka\s+number\b|पता|पिनकोड|के\s+पास|முகவரி|பின்கோடு|அருகில்)"
)

# Trailing delivery date/slot sentence attached after an address + pincode
TRAILING_DELIVERY_SENTENCE_RE = re.compile(
    r"(?i)[.;,]\s*(?=[^.;,]*\b(?:deliver|come|bhej|schedule|send|morning|mrng|afternoon|aftrn|evening|evng|eve|subah|dopahar|shaam|sham|today|aaj|tomorrow|kal|kl|parso|monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b)(.+)$"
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
    """Detect script/language dynamically while preserving current_language on digits, pincodes, and neutral replies."""
    clean = (text or "").strip()
    fallback = (
        current_language
        if current_language in ("en", "hinglish", "hi", "ta")
        else (
            preferred_language
            if preferred_language in ("en", "hinglish", "hi", "ta")
            else default_language_for_city(city)
        )
    )
    if not clean:
        return fallback

    if TAMIL_RE.search(clean):
        return "ta"
    if DEVANAGARI_RE.search(clean):
        return "hi"

    # Keep existing conversation language on pure digits, pincodes, DTMF, and neutral confirmations like "yes"/"ok"
    if current_language in ("en", "hinglish", "hi", "ta") and NEUTRAL_KEEP_LANG_RE.match(clean):
        return current_language

    # Keep non-English language on short Roman Hindi confirmations ("ha ok", "haan", "ji") only if already hinglish
    lower = clean.lower()
    for bg in HINGLISH_BIGRAMS:
        if bg in lower:
            return "hinglish"

    tokens = re.findall(r"[a-z]+", lower)
    if not tokens:
        return fallback

    if current_language in ("hi", "ta", "hinglish") and len(tokens) <= 2 and all(t in {"ha", "haan", "han", "hanji", "ji", "ok", "okay", "k", "yes", "sure", "no", "na"} for t in tokens):
        return current_language

    hinglish_hits = sum(1 for tok in tokens if tok in HINGLISH_TOKENS)
    if hinglish_hits >= 2 or (hinglish_hits == 1 and len(tokens) <= 4):
        return "hinglish"

    if any(tok in {"haan", "han", "hanji", "nahi", "kl", "parso", "subah", "dopahar", "shaam", "sham", "bhej", "chahiye", "bhaiya", "galat", "paas", "wapas", "bekaar", "ghatiya", "pagal", "maafi", "accha", "rehne", "paisa", "paise"} for tok in tokens):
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


def has_date_or_slot_override(text: str) -> bool:
    """Return True when text specifies a delivery date/weekday/slot (prevents false RTO on 'not today, come Monday')."""
    clean = text or ""
    if parse_slot(clean) is not None:
        return True
    if DAY_AFTER_RE.search(clean) or TOMORROW_RE.search(clean):
        return True
    if any(pat.search(clean) for _idx, pat in WEEKDAY_PATTERNS):
        return True
    if EXPLICIT_ISO_DATE_RE.search(clean) or EXPLICIT_DM_TEXT_RE.search(clean) or EXPLICIT_MD_TEXT_RE.search(clean):
        return True
    return False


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
    else:
        # Check weekdays BEFORE "today" so "not today, come Monday" picks Monday instead of today
        for weekday_idx, pat in WEEKDAY_PATTERNS:
            if pat.search(clean):
                delta = (weekday_idx - base.weekday()) % 7
                if delta == 0 and re.search(r"(?i)\bnext\b", clean):
                    delta = 7
                day_offset = delta
                target = base + timedelta(days=delta)
                break
        if target is None and TODAY_RE.search(clean):
            day_offset = 0
            target = base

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
    trailing_date_text: Optional[str] = None


# Translate Devanagari (०-९) and Tamil (௦-௯) digits to ASCII for pincode parsing.
_UNICODE_DIGITS_MAP = str.maketrans("०१२३४५६७८९௦௧௨௩௪௫௬௭௮௯", "01234567890123456789")
_SPACED_PIN_RE = re.compile(r"(?<!\d)([1-9]\d{2})[\s\-](\d{3})(?!\d)")


def normalize_pincode_text(text: str) -> str:
    """Translate Devanagari/Tamil digits to ASCII and collapse spaced/hyphenated 3+3 pincodes."""
    ascii_text = (text or "").translate(_UNICODE_DIGITS_MAP)
    return _SPACED_PIN_RE.sub(r"\1\2", ascii_text)


def extract_pincode(text: str) -> tuple[Optional[str], Optional[str]]:
    """Return (valid_6digit_pincode, malformed_pincode). Picks latest valid 6-digit code if multiple appear."""
    clean = normalize_pincode_text(text)
    # Strip 10-digit phone numbers so they never interfere with pincode matching
    clean_no_phone = re.sub(r"(?<!\d)(?:\+?91[\s\-]?)?[6-9]\d{9}(?!\d)", " ", clean)
    clean_no_phone = re.sub(r"(?<!\d)\d{10,}(?!\d)", " ", clean_no_phone)

    matches6 = PINCODE_6_RE.findall(clean_no_phone)
    if matches6:
        return matches6[-1], None

    ml = PINCODE_MALFORMED_LABELED_RE.search(clean_no_phone)
    if ml:
        return None, ml.group(1)

    mt = PINCODE_MALFORMED_TRAILING_RE.search(clean_no_phone)
    if mt:
        return None, mt.group(1)

    return None, None


def is_only_pincode_update(text: str) -> tuple[Optional[str], Optional[str]]:
    """Extract corrected pincode when customer sends a short pincode-only follow-up."""
    clean = (text or "").strip()
    if not clean or len(clean) > 64:
        return None, None
    if re.search(r"(?i)\b(?:flat|house|plot|lane|sector|colony|apartments?|residency|extension)\b", clean):
        return None, None
    return extract_pincode(clean)


def parse_address(text: str) -> ParsedAddress:
    """Extract line1, landmark, pincode, and any trailing delivery date/slot clause across en/hinglish/hi/ta."""
    clean = (text or "").strip()
    if not clean:
        return ParsedAddress()

    valid_pin, bad_pin = extract_pincode(clean)
    has_cue = bool(ADDRESS_CUE_RE.search(clean))
    if not has_cue and not valid_pin and not bad_pin:
        return ParsedAddress()

    working = clean
    trailing_date_text: Optional[str] = None

    # Split off trailing delivery instruction sentence (e.g. ". Deliver Monday morning please.")
    tm = TRAILING_DELIVERY_SENTENCE_RE.search(working)
    if tm:
        candidate_tail = tm.group(1).strip(" .!।,")
        if has_date_or_slot_override(candidate_tail) and not ADDRESS_CUE_RE.search(candidate_tail):
            trailing_date_text = candidate_tail
            working = working[: tm.start()].strip(" ,.!।;:")

    # Remove pincode phrase whether trailing or mid-sentence (never leave pincode digits inside line1)
    working = re.sub(
        r"(?i)[,\s]*(?:pincode|pin\s*code|pin|पिनकोड|पिन|பின்கோடு)?\s*[:\-]?\s*\d{4,9}\s*[.!।]*\s*$",
        "",
        working,
    ).strip(" ,.!।;:")
    if valid_pin and valid_pin in working:
        working = re.sub(
            rf"(?i)[,\s]*(?:pincode|pin\s*code|pin|पिनकोड|पिन|பின்கோடு)?\s*[:\-]?\s*{re.escape(valid_pin)}\b",
            "",
            working,
        ).strip(" ,.!।;:")

    # Extract landmark across English, Hinglish, Hindi Devanagari, and Tamil (not anchored strictly at $)
    landmark: Optional[str] = None
    landmark_patterns = [
        re.compile(r"(?i)(?:,\s*|\s+)(?:near|landmark|opp\.?|opposite|behind|beside)\s*[:\-]?\s*([^,.;।]+)"),
        re.compile(r"(?i)(?:,\s*|\s+)([^,.;।]+?)\s+ke\s+(?:paas|pas|samne|piche)(?=$|[,\s.;।])"),
        re.compile(r"(?:,\s*|\s+)([^,.;।]+?)\s+के\s+(?:पास|सामने|पीछे)(?=$|[,\s.;।])"),
        re.compile(r"(?:,\s*|\s+)([^,.;।]+?)\s+(?:அருகில்|எதிரில்|அருகே)(?=$|[,\s.;।])"),
    ]
    for pat in landmark_patterns:
        m = pat.search(working)
        if m:
            candidate = m.group(1).strip(" ,.!।;:")
            candidate = re.sub(r"(?i)^landmark\s*[:\-]?\s*", "", candidate).strip()
            if candidate:
                landmark = candidate
                before = working[: m.start()].strip(" ,.!।;:")
                after = working[m.end() :].strip(" ,.!।;:")
                if after and has_date_or_slot_override(after) and not trailing_date_text:
                    trailing_date_text = after
                    after = ""
                working = ", ".join(p for p in (before, after) if p)
                break

    # Strip lead-in address complaint phrases
    line1 = ADDRESS_PREFIX_RE.sub("", working).strip(" ,.!।;:")
    line1 = re.sub(r"\s*,\s*", ", ", line1)
    line1 = re.sub(r"\s{2,}", " ", line1).strip(" ,.!।;:")

    if not line1:
        line1 = None

    # Require stronger evidence than a bare word like "flat"/"house" (e.g. "koi nahi rahega flat pe, wapas bhej do").
    strong_addr_label = bool(
        re.search(
            r"(?i)(?:\baddress\s*[:\-]|\baddress\s+(?:is\s+)?wrong\b|\b(?:new|updated|correct|full)\s+address\b|"
            r"\bpata\s+galat\b|\bnaya\s+address\b|\bghar\s+ka\s+number\b|"
            r"\b(?:flat|house|plot|sector|block|tower|cross|lane|door)\s*(?:no\.?|number|#)?\s*\d|"
            r"\blandmark\b|\bpincode\b|\bpin\s*code\b|"
            r"पता\s+गलत|सही\s+पता|पूरा\s+पता|घर\s+का\s+नंबर|பின்கோடு|புதிய\s+முகவரி|முகவரி\s+தவறு)",
            clean,
        )
    )
    has_address_signal = bool(valid_pin or bad_pin or landmark or strong_addr_label)
    if not has_address_signal:
        return ParsedAddress()

    return ParsedAddress(
        line1=line1,
        landmark=landmark,
        pincode=valid_pin,
        malformed_pincode=bad_pin,
        is_address_message=bool(strong_addr_label or landmark or (valid_pin and line1) or (bad_pin and line1)),
        trailing_date_text=trailing_date_text,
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


_BRAND_BEWAKOOF_RE = re.compile(
    r"(?i)(?:\b(?:my|from|for|deliver|track|about|cancel|return|reschedule)\s+bewakoof\b"
    r"|\bbewakoof\s+(?:order|parcel|package|shipment|delivery|item|product|shirt|tshirt|t-shirt|hoodie|jeans|box|brand|store|com)\b)"
)


def is_abuse(text: str) -> bool:
    cleaned = _BRAND_BEWAKOOF_RE.sub(" ", text or "")
    return bool(ABUSE_RE.search(cleaned))


def is_discount_or_refund_bait(text: str) -> bool:
    return bool(DISCOUNT_REFUND_BAIT_RE.search(text or ""))


def is_prepaid_request(text: str) -> bool:
    return bool(PREPAID_REQUEST_RE.search(text or ""))


def is_rto_request(text: str) -> bool:
    clean = text or ""
    if not RTO_REQUEST_RE.search(clean):
        return False
    # Never classify "not today, come Monday morning" as RTO when a delivery date/slot override is present
    if has_date_or_slot_override(clean) and not re.search(
        r"(?i)(?:\bcancel\b|\brto\b|\breturn\b|\bnever\s+ordered\b|ரத்து|கேன்சல்|திருப்பி\s+அனுப்பு|रद्द)",
        clean,
    ):
        return False
    return True


def is_off_topic(text: str) -> bool:
    clean = (text or "").strip()
    if not clean:
        return False
    if DELIVERY_KEYWORDS_RE.search(clean):
        return False
    return bool(OFF_TOPIC_RE.search(clean))
