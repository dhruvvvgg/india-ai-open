"""Per-brand configuration (G2) covering all 10 brands in the Dellivery pilot dataset plus default."""

from __future__ import annotations

from typing import Any

ALL_ACTIONS = ["reattempt", "address_update", "prepaid", "rto"]
ALL_LANGUAGES = ["en", "hinglish", "hi", "ta"]

DEFAULT_BRAND_CONFIGS: dict[str, dict[str, Any]] = {
    "default": {
        "brand": "default",
        "tone": "warm_professional",
        "allowed_actions": list(ALL_ACTIONS),
        "languages": list(ALL_LANGUAGES),
        "max_reminders": 1,
        "reminder_delay_min": 120,
        "voice_fallback_enabled": True,
        "voice_min_cod_inr": 700,
        "voice_attempt_threshold": 2,
        "allow_discounts": False,
        "support_email": "ops@dellivery.example",
        "support_hours": "9 AM to 8 PM IST",
    },
    "The Souled Store": {
        "brand": "The Souled Store",
        "tone": "friendly_casual",
        "allowed_actions": list(ALL_ACTIONS),
        "languages": list(ALL_LANGUAGES),
        "max_reminders": 1,
        "reminder_delay_min": 120,
        "voice_fallback_enabled": True,
        "voice_min_cod_inr": 600,
        "voice_attempt_threshold": 2,
        "allow_discounts": False,
        "support_email": "ops@dellivery.example",
        "support_hours": "9 AM to 8 PM IST",
    },
    "Bombay Shaving Co": {
        "brand": "Bombay Shaving Co",
        "tone": "concise_professional",
        "allowed_actions": list(ALL_ACTIONS),
        "languages": list(ALL_LANGUAGES),
        "max_reminders": 1,
        "reminder_delay_min": 120,
        "voice_fallback_enabled": True,
        "voice_min_cod_inr": 650,
        "voice_attempt_threshold": 2,
        "allow_discounts": False,
        "support_email": "ops@dellivery.example",
        "support_hours": "9 AM to 8 PM IST",
    },
    "boAt": {
        "brand": "boAt",
        "tone": "energetic_concise",
        "allowed_actions": list(ALL_ACTIONS),
        "languages": list(ALL_LANGUAGES),
        "max_reminders": 1,
        "reminder_delay_min": 90,
        "voice_fallback_enabled": True,
        "voice_min_cod_inr": 800,
        "voice_attempt_threshold": 2,
        "allow_discounts": False,
        "support_email": "ops@dellivery.example",
        "support_hours": "9 AM to 8 PM IST",
    },
    "Lenskart Lite": {
        "brand": "Lenskart Lite",
        "tone": "empathetic_care",
        "allowed_actions": list(ALL_ACTIONS),
        "languages": list(ALL_LANGUAGES),
        "max_reminders": 1,
        "reminder_delay_min": 120,
        "voice_fallback_enabled": True,
        "voice_min_cod_inr": 500,
        "voice_attempt_threshold": 2,
        "allow_discounts": False,
        "support_email": "ops@dellivery.example",
        "support_hours": "9 AM to 8 PM IST",
    },
    "Sugar Cosmetics": {
        "brand": "Sugar Cosmetics",
        "tone": "warm_professional",
        "allowed_actions": list(ALL_ACTIONS),
        "languages": list(ALL_LANGUAGES),
        "max_reminders": 1,
        "reminder_delay_min": 120,
        "voice_fallback_enabled": True,
        "voice_min_cod_inr": 600,
        "voice_attempt_threshold": 2,
        "allow_discounts": False,
        "support_email": "ops@dellivery.example",
        "support_hours": "9 AM to 8 PM IST",
    },
    "Snitch": {
        "brand": "Snitch",
        "tone": "friendly_casual",
        "allowed_actions": list(ALL_ACTIONS),
        "languages": list(ALL_LANGUAGES),
        "max_reminders": 1,
        "reminder_delay_min": 120,
        "voice_fallback_enabled": True,
        "voice_min_cod_inr": 750,
        "voice_attempt_threshold": 2,
        "allow_discounts": False,
        "support_email": "ops@dellivery.example",
        "support_hours": "9 AM to 8 PM IST",
    },
    "Wakefit": {
        "brand": "Wakefit",
        "tone": "empathetic_care",
        "allowed_actions": list(ALL_ACTIONS),
        "languages": list(ALL_LANGUAGES),
        "max_reminders": 1,
        "reminder_delay_min": 180,
        "voice_fallback_enabled": True,
        "voice_min_cod_inr": 700,
        "voice_attempt_threshold": 2,
        "allow_discounts": False,
        "support_email": "ops@dellivery.example",
        "support_hours": "9 AM to 8 PM IST",
    },
    "Bewakoof": {
        "brand": "Bewakoof",
        "tone": "friendly_casual",
        "allowed_actions": list(ALL_ACTIONS),
        "languages": list(ALL_LANGUAGES),
        "max_reminders": 1,
        "reminder_delay_min": 120,
        "voice_fallback_enabled": True,
        "voice_min_cod_inr": 600,
        "voice_attempt_threshold": 2,
        "allow_discounts": False,
        "support_email": "ops@dellivery.example",
        "support_hours": "9 AM to 8 PM IST",
    },
    "Plum": {
        "brand": "Plum",
        "tone": "empathetic_care",
        "allowed_actions": list(ALL_ACTIONS),
        "languages": list(ALL_LANGUAGES),
        "max_reminders": 1,
        "reminder_delay_min": 120,
        "voice_fallback_enabled": True,
        "voice_min_cod_inr": 550,
        "voice_attempt_threshold": 2,
        "allow_discounts": False,
        "support_email": "ops@dellivery.example",
        "support_hours": "9 AM to 8 PM IST",
    },
    "Mamaearth": {
        "brand": "Mamaearth",
        "tone": "warm_professional",
        "allowed_actions": list(ALL_ACTIONS),
        "languages": list(ALL_LANGUAGES),
        "max_reminders": 1,
        "reminder_delay_min": 120,
        "voice_fallback_enabled": True,
        "voice_min_cod_inr": 500,
        "voice_attempt_threshold": 2,
        "allow_discounts": False,
        "support_email": "ops@dellivery.example",
        "support_hours": "9 AM to 8 PM IST",
    },
}


def get_default_brand_config(brand_name: str | None) -> dict[str, Any]:
    if not brand_name:
        return _clone_config(DEFAULT_BRAND_CONFIGS["default"])
    if brand_name in DEFAULT_BRAND_CONFIGS:
        return _clone_config(DEFAULT_BRAND_CONFIGS[brand_name])
    lower_map = {k.lower(): v for k, v in DEFAULT_BRAND_CONFIGS.items()}
    return _clone_config(lower_map.get(brand_name.lower(), DEFAULT_BRAND_CONFIGS["default"]))


def list_default_brand_configs() -> list[dict[str, Any]]:
    return [_clone_config(cfg) for cfg in DEFAULT_BRAND_CONFIGS.values()]


def _clone_config(cfg: dict[str, Any]) -> dict[str, Any]:
    cloned = dict(cfg)
    cloned["allowed_actions"] = list(cfg.get("allowed_actions", ALL_ACTIONS))
    cloned["languages"] = list(cfg.get("languages", ALL_LANGUAGES))
    cloned["max_reminders"] = 1
    cloned["allow_discounts"] = False
    cloned.setdefault("reminder_delay_min", 120)
    cloned.setdefault("voice_attempt_threshold", 2)
    return cloned


TONE_GREETING_SUFFIX: dict[str, dict[str, str]] = {
    "friendly_casual": {
        "en": "Happy to help get this sorted quickly.",
        "hinglish": "Jaldi sort kar dete hain.",
        "hi": "इसे जल्दी ठीक कर देते हैं।",
        "ta": "இதை விரைவில் சரிசெய்ய உதவுகிறோம்.",
    },
    "empathetic_care": {
        "en": "Sorry for the inconvenience. Let us make the next delivery smooth.",
        "hinglish": "Asuridha ke liye maafi. Agli delivery aasaan bana dete hain.",
        "hi": "असुविधा के लिए खेद है। अगली डिलीवरी आसान बनाते हैं।",
        "ta": "சிரமத்திற்கு வருந்துகிறோம். அடுத்த டெலிவரியை எளிதாக்குவோம்.",
    },
    "concise_professional": {
        "en": "Please share your preference to update your delivery.",
        "hinglish": "Delivery update karne ke liye apni pasand batayein.",
        "hi": "डिलीवरी अपडेट करने के लिए अपनी पसंद बताएं।",
        "ta": "டெலிவரியைப் புதுப்பிக்க உங்கள் விருப்பத்தைப் பகிரவும்.",
    },
    "energetic_concise": {
        "en": "Let us get your order to you quickly.",
        "hinglish": "Chaliye aapka order jaldi pahunchate hain.",
        "hi": "चलिए आपका ऑर्डर जल्दी पहुँचाते हैं।",
        "ta": "உங்கள் ஆர்டரை விரைவில் சேர்க்க உதவுகிறோம்.",
    },
    "warm_professional": {
        "en": "We are here to help complete your delivery.",
        "hinglish": "Hum aapki delivery complete karne mein madad karenge.",
        "hi": "हम आपकी डिलीवरी पूरी करने में मदद करेंगे।",
        "ta": "உங்கள் டெலிவரியை முடிக்க நாங்கள் உதவுகிறோம்.",
    },
}
