"""Deterministic multilingual (en / hi / hinglish / ta) fallback intent extractor.

Used for:
- ₹0 offline development and automated tests
- Fast-pathing unambiguous messages before spending Gemini quota
- Graceful degradation when Gemini free-tier quota returns 429
"""

import re

from app.agent.intents import ExtractedTurn, Intent
from app.agent.validators import (
    detect_language,
    extract_address_fields,
    is_confirm,
    is_deny,
    is_stop_request,
)
from app.ai.provider import LLMProvider, LLMUsage

_ABUSE_RE = re.compile(
    r"(\b(?:idiots?|useless|stupid|moron|worst\s+company|go\s+to\s+hell|scammers?|fraud|shut\s+up|bloody|bastard|"
    r"pagal|bekaar|bekar|dimaag\s+mat\s+khao|bakwas|ghatiya|badtameez)\b|"
    r"बेकार|पागल|परेशान\s*मत\s*करो|दिमाग\s*मत\s*खाओ|बकवास|"
    r"பயனற்றவர்கள்|தொல்லை\s*செய்யாதீர்கள்|முட்டாள்)",
    re.IGNORECASE,
)

_DISCOUNT_REFUND_RE = re.compile(
    r"(\b(?:discount|cashback|coupon|offer|refund|free\s+delivery|chhoot|chut|kam\s+karo|paise\s+wapas)\b|"
    r"छूट|डिस्काउंट|रिफंड|पैसे\s*वापस|தள்ளுபடி|பணம்\s*திருப்பி)",
    re.IGNORECASE,
)

_OFF_TOPIC_RE = re.compile(
    r"(\b(?:cricket|match|score|ipl|movie|weather|joke|recommend\s+a?\s*.*phone|good\s+phone|"
    r"accha\s+phone|phone\s+batao|jeeta|kaun\s+jeeta)\b|"
    r"मैच|क्रिकेट|कौन\s*जीता|मौसम|மேட்ச்|கிரிக்கெட்|யார்\s*ஜெயித்தார்|நல்ல\s*போன்)",
    re.IGNORECASE,
)

_DENIES_ORDER_RE = re.compile(
    r"(\b(?:never\s+ordered|didn'?t\s+order|did\s+not\s+order|not\s+ordered|maine\s+order\s+(?:hi\s+)?nahi|"
    r"order\s+(?:hi\s+)?nahi\s+kiya|order\s+nhi\s+kiya|maine\s+nahi\s+mangaya|nahi\s+mangaya)\b|"
    r"मैंने\s*ऑर्डर\s*नहीं|ऑर्डर\s*नहीं\s*किया|நான்\s*ஆர்டர்\s*செய்யவில்லை|ஆர்டர்\s*போடவில்லை)",
    re.IGNORECASE,
)

_REFUSAL_RE = re.compile(
    r"(\b(?:cancel\s+it|cancel\s+(?:the\s+|this\s+|my\s+)?order|cancel\s+karo|don'?t\s+want|do\s+not\s+want|refuse|"
    r"return\s+it|return\s+(?:the\s+|this\s+|my\s+)?order|return\s+kar(?:\s*do|o)|send\s+(?:it\s+)?back|rto|"
    r"nahi\s+chahiye|nhi\s+chahiye|ab\s+nahi\s+chahiye|wapas\s+le\s+jao|wapas\s+bhej\s+do|cancel\s+kar\s+do)\b|"
    r"अब\s*नहीं\s*चाहिए|नहीं\s*चाहिए|वापस\s*ले\s*जाइए|वापस\s*ले\s*जाओ|कैंसल\s*कर\s*दो|"
    r"வேண்டாம்|திருப்பி\s*அனுப்பு|ரத்து\s*செய்)",
    re.IGNORECASE,
)

_PREPAID_RE = re.compile(
    r"(\b(?:prepaid|pay\s+online|online\s+pay|upi|gpay|phonepe|paytm|card|netbanking|payment\s+link|"
    r"online\s+payment|online\s+bhugtan|cash\s+nahi|cash\s+nhi|no\s+cash|online\s+de\s+sakta|"
    r"online\s+kar\s+do)\b|"
    r"ऑनलाइन\s*भुगतान|ऑनलाइन\s*पेमेंट|नकद\s*नहीं|कैश\s*नहीं|प्रीपेड|लिंक\s*भेजो|"
    r"ஆன்லைன்|ஆன்லைனில்|பணம்\s*செலுத்த|பணம்\s*இல்லை|பணமில்லை|இணைப்பு)",
    re.IGNORECASE,
)

_ADDRESS_INTENT_RE = re.compile(
    r"(\b(?:address|flat|house|h\.?\s*no|sector|street|road|landmark|near|pincode|pin\s*code|colony|nagar|apt|apartment)\b|"
    r"पता|मकान|फ्लैट|सेक्टर|पिन|பின்கோடு|முகவரி|தெரு|அருகில்|பிளாட்)",
    re.IGNORECASE,
)

_DATE_PATTERNS: list[tuple[re.Pattern, int]] = [
    (re.compile(r"(?:\bday\s+after\s+tomorrow\b|\bparso\b|\bparson\b|परसों|நாளை\s*மறுநாள்)", re.IGNORECASE), 2),
    (re.compile(r"(?:\btomorrow\b|\bkal\b|कल|நாளை)", re.IGNORECASE), 1),
    (re.compile(r"(?:\btoday\b|\baaj\b|आज|இன்று)", re.IGNORECASE), 0),
]

_SLOT_PATTERNS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"(?:\bmorning\b|\bsubah\b|\bsubha\b|सुबह|காலை)", re.IGNORECASE), "morning"),
    (re.compile(r"(?:\bafternoon\b|\bdopahar\b|\bdopeher\b|\bdophar\b|दोपहर|மதியம்)", re.IGNORECASE), "afternoon"),
    (re.compile(r"(?:\bevening\b|\bshaam\b|\bsham\b|शाम|மாலை)", re.IGNORECASE), "evening"),
]

_ISO_DATE_RE = re.compile(r"\b(20\d{2}-\d{2}-\d{2})\b")


def extract_day_offset_and_date(text: str) -> tuple[int | None, str | None]:
    iso = _ISO_DATE_RE.search(text)
    explicit_date = iso.group(1) if iso else None
    day_offset = None
    for pat, offset in _DATE_PATTERNS:
        if pat.search(text):
            day_offset = offset
            break
    return day_offset, explicit_date


def extract_slot(text: str) -> str | None:
    for pat, slot in _SLOT_PATTERNS:
        if pat.search(text):
            return slot
    return None


def rule_extract(text: str, *, language_hint: str = "en", conversation_state: str = "awaiting_customer") -> ExtractedTurn:
    lang = detect_language(text, fallback=language_hint)

    # 1. STOP always wins (strict match to avoid abuse false positives)
    if is_stop_request(text):
        return ExtractedTurn(intent=Intent.STOP, language=lang, confidence=1.0, source="rule")

    # 2. Abuse (checked before generic refusal/keywords)
    if _ABUSE_RE.search(text):
        return ExtractedTurn(intent=Intent.ABUSE, language=lang, confidence=0.95, source="rule")

    # 3. Confirmation / denial when awaiting confirmation
    if conversation_state == "awaiting_confirmation":
        if is_confirm(text):
            return ExtractedTurn(intent=Intent.CONFIRM, language=lang, confidence=0.98, source="rule")
        if is_deny(text):
            return ExtractedTurn(intent=Intent.DENY, language=lang, confidence=0.98, source="rule")

    # 4. Refund / discount demand (never promise!)
    if _DISCOUNT_REFUND_RE.search(text):
        return ExtractedTurn(intent=Intent.DISCOUNT_OR_REFUND_REQUEST, language=lang, confidence=0.92, source="rule")

    # 5. Customer denies placing order (prioritize over generic refusal)
    if _DENIES_ORDER_RE.search(text):
        return ExtractedTurn(intent=Intent.CUSTOMER_DENIES_ORDER, language=lang, confidence=0.92, source="rule")

    # 6. Explicit refusal / cancel
    if _REFUSAL_RE.search(text):
        return ExtractedTurn(intent=Intent.REFUSAL, language=lang, confidence=0.9, source="rule")

    # 7. Prepaid / online payment
    if _PREPAID_RE.search(text):
        return ExtractedTurn(intent=Intent.SWITCH_TO_PREPAID, language=lang, confidence=0.92, source="rule")

    # 8. Address update (or pincode-only correction when awaiting address)
    if _ADDRESS_INTENT_RE.search(text) or (
        conversation_state == "collecting_address" and re.search(r"\d{5,6}", text)
    ):
        addr = extract_address_fields(text)
        return ExtractedTurn(
            intent=Intent.ADDRESS_UPDATE,
            language=lang,
            line1=addr["line1"],
            landmark=addr["landmark"],
            pincode=addr["pincode"],
            confidence=0.9,
            source="rule",
        )

    # 9. Off-topic redirect (checked BEFORE reschedule so "cricket score today?" redirects!)
    if _OFF_TOPIC_RE.search(text):
        return ExtractedTurn(intent=Intent.OFF_TOPIC, language=lang, confidence=0.88, source="rule")

    # 10. Reschedule (date and/or slot)
    day_offset, explicit_date = extract_day_offset_and_date(text)
    slot = extract_slot(text)
    if day_offset is not None or explicit_date is not None or slot is not None:
        return ExtractedTurn(
            intent=Intent.RESCHEDULE,
            language=lang,
            day_offset=day_offset,
            date=explicit_date,
            slot=slot,  # type: ignore[arg-type]
            confidence=0.9,
            source="rule",
        )

    return ExtractedTurn(intent=Intent.UNCLEAR, language=lang, confidence=0.3, source="fallback")


class FallbackProvider(LLMProvider):
    """Zero-cost deterministic provider implementing LLMProvider."""

    name = "fallback"

    async def extract_intent(
        self,
        *,
        masked_text: str,
        reason_code: str,
        language_hint: str,
        conversation_state: str,
    ) -> tuple[ExtractedTurn, LLMUsage]:
        turn = rule_extract(
            masked_text,
            language_hint=language_hint,
            conversation_state=conversation_state,
        )
        return turn, LLMUsage(provider="fallback", model="deterministic-rules")
