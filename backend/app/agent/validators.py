"""Deterministic validation, language detection, STOP safety, and local address parsing.

All business rules live here in pure Python — never delegated to the LLM.
"""

import re
from datetime import date, datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))
ALLOWED_SLOTS = {"morning", "afternoon", "evening"}

_TAMIL_RE = re.compile(r"[\u0B80-\u0BFF]")
_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")

# Strong Roman-Hindi cues distinguishing Hinglish from English
_HINGLISH_WORDS = re.compile(
    r"\b(kal|parso|aaj|subah|dopahar|dopeher|shaam|sham|raat|haan|han|nahi|nhi|nahin|"
    r"sahi|theek|thik|ghar|bhejo|bhejna|band|karo|kijiye|mera|meri|mere|mujhe|main|"
    r"hoon|hai|hain|hoga|chahiye|nahi|kya|kyun|kyu|paas|ke|se|ko|ka|ki|par|pe|"
    r"galat|wapas|lejao|mangaya|order nahi|mat|pagal|bekaar|dimaag|accha|kaun|jeeta|"
    r"batao|toh|phir|lunga|loonga|do|de|abhi|baad|mein|cash nahi|paisa|paise|"
    r"bhugtan|ruko|mil|milega|jaunga|hunga|hun|aao|aana|mat|khatam)\b",
    re.IGNORECASE,
)

# STRICT opt-out matching so abuse like "stop wasting my time" NEVER triggers /opt-out.
_STOP_EXACT_RE = re.compile(
    r"^\s*(?:stop|unsubscribe|opt[\s\-]?out|stop\s+all|stop\s+messages?|"
    r"stop\s+messaging(?:\s+me)?|stop\s+texting(?:\s+me)?|do\s+not\s+message(?:\s+me)?|"
    r"don'?t\s+message(?:\s+me)?|please\s+stop|stop\s+bhejna\s+band\s+karo|"
    r"bhejna\s+band\s+karo|message\s+band\s+karo|band\s+karo|mat\s+bhejo|"
    r"बंद\s*करो|मैसेज\s*बंद\s*करो|मत\s*भेजो|நிறுத்து|நிறுத்துங்கள்|"
    r"மெசேஜ்\s*அனுப்பாதீர்கள்)\s*[.!।]*\s*$",
    re.IGNORECASE,
)
_STOP_PHRASE_RE = re.compile(
    r"(?:\bstop\s+bhejna\s+band\s+karo\b|\bmessage\s+band\s+karo\b|\bmsg\s+band\s+karo\b|"
    r"\bdon'?t\s+message\s+me\b|\bdo\s+not\s+message\s+me\b|\bstop\s+messaging\b|"
    r"\bplease\s+unsubscribe\b|\bunsubscribe\b|\bopt[\s\-]?out\b|"
    r"मैसेज\s*मत\s*भेजो|मेसेज\s*बंद\s*करो|செய்தி\s*அனுப்ப\s*வேண்டாம்)",
    re.IGNORECASE,
)

# Policy violation guard for outgoing bot messages (defense in depth)
_FORBIDDEN_PROMISE_RE = re.compile(
    r"(\b\d+\s*%\s*(?:off|discount)\b|\bfree\s+delivery\b|\bwe(?:'ll| will)\s+(?:give|issue|process|offer)\s+(?:a\s+)?(?:refund|discount)\b)",
    re.IGNORECASE,
)
_NEGATED_POLICY_RE = re.compile(
    r"\b(?:cannot|can'?t|no|not|unable\s+to)\b[^.]{0,60}\b(?:refund|discount|free\s+delivery)\b",
    re.IGNORECASE,
)

_CONFIRM_RE = re.compile(
    r"^\s*(?:yes|yep|yeah|ok|okay|sure|confirm|confirmed|correct|yes,?\s*correct|right|"
    r"haan|han|ha|haan\s+sahi\s+hai|sahi\s+hai|theek\s+hai|thik\s+hai|ok\s+hai|haan\s+theek\s+hai|"
    r"हाँ|हां|हाँ,?\s*सही\s*है|सही\s*है|ठीक\s*है|ஆம்|ஆம்,?\s*சரி|சரி|ஆமாம்)\s*[.!।]*\s*$",
    re.IGNORECASE,
)
_DENY_RE = re.compile(
    r"^\s*(?:no|nope|wrong|incorrect|nahi|nhi|nahin|galat\s+hai|nahi\s+sahi\s+hai|"
    r"नहीं|गलत\s*है|இல்லை|தவறு)\s*[.!।]*\s*$",
    re.IGNORECASE,
)

_PIN_6_RE = re.compile(r"(?<!\d)(\d{6})(?!\d)")
_PIN_ANY_RE = re.compile(r"(?:pincode|pin\s*code|pin|पिन\s*कोड|पिन|பின்கோடு|பின்)\s*[:\-]?\s*(\d{4,7})", re.IGNORECASE)
_STANDALONE_PIN_5_RE = re.compile(r"(?<!\d)(\d{5})(?!\d)")


def ist_today(reference_now: datetime | None = None) -> date:
    if reference_now is None:
        return datetime.now(IST).date()
    if reference_now.tzinfo is None:
        return reference_now.replace(tzinfo=IST).date()
    return reference_now.astimezone(IST).date()


def validate_reattempt_date(
    target: date, reference_now: datetime | None = None
) -> tuple[bool, str | None]:
    """Validate target date is within [today, today+3] IST and NOT Sunday."""
    today = ist_today(reference_now)
    max_date = today + timedelta(days=3)
    if target < today or target > max_date:
        return False, f"Date must be between {today.isoformat()} and {max_date.isoformat()} (IST)."
    if target.weekday() == 6:
        return False, f"Deliveries are not available on Sundays ({target.isoformat()})."
    return True, None


def resolve_reattempt_date(
    *,
    day_offset: int | None = None,
    explicit_date: str | None = None,
    reference_now: datetime | None = None,
) -> tuple[date | None, str | None]:
    today = ist_today(reference_now)
    target: date | None = None
    if explicit_date:
        try:
            target = date.fromisoformat(explicit_date.strip())
        except ValueError:
            return None, "Invalid date format. Please use YYYY-MM-DD."
    elif day_offset is not None:
        target = today + timedelta(days=day_offset)
    if target is None:
        return None, None
    ok, err = validate_reattempt_date(target, reference_now=reference_now)
    if not ok:
        return target, err
    return target, None


def next_valid_dates(reference_now: datetime | None = None) -> list[date]:
    today = ist_today(reference_now)
    dates = []
    for offset in range(4):
        d = today + timedelta(days=offset)
        if d.weekday() != 6:
            dates.append(d)
    return dates


def validate_slot(slot: str | None) -> str | None:
    if not slot:
        return None
    s = slot.strip().lower()
    return s if s in ALLOWED_SLOTS else None


def detect_language(text: str, fallback: str = "en") -> str:
    if _TAMIL_RE.search(text):
        return "ta"
    if _DEVANAGARI_RE.search(text):
        return "hi"
    if len(_HINGLISH_WORDS.findall(text)) >= 1:
        return "hinglish"
    if fallback in {"en", "hi", "hinglish", "ta"}:
        return fallback
    return "en"


def is_stop_request(text: str) -> bool:
    """True only for genuine opt-out requests — avoids abuse false positives."""
    if not text:
        return False
    stripped = text.strip()
    if _STOP_EXACT_RE.match(stripped):
        return True
    if _STOP_PHRASE_RE.search(stripped):
        return True
    return False


def is_confirm(text: str) -> bool:
    return bool(_CONFIRM_RE.match(text.strip()))


def is_deny(text: str) -> bool:
    return bool(_DENY_RE.match(text.strip()))


def sanitize_outbound_reply(text: str) -> str:
    """Safety net ensuring outgoing replies never promise refunds/discounts/free delivery."""
    if _FORBIDDEN_PROMISE_RE.search(text) and not _NEGATED_POLICY_RE.search(text):
        return "We cannot offer refunds, discounts, or free delivery here. I can help reschedule delivery, update your address, or arrange a return."
    return text


def extract_pincode_candidate(text: str) -> tuple[str | None, bool]:
    """Return (pincode_str, is_valid_6digit_format).

    Handles explicit labels like 'pincode 41102' (5 digits -> invalid format!)
    and standalone 6-digit pincodes like '560038'.
    """
    m = _PIN_ANY_RE.search(text)
    if m:
        pin = m.group(1)
        return pin, (len(pin) == 6 and pin.isdigit())
    m6 = _PIN_6_RE.search(text)
    if m6:
        return m6.group(1), True
    m5 = _STANDALONE_PIN_5_RE.search(text)
    if m5:
        return m5.group(1), False
    return None, False


def extract_address_fields(text: str) -> dict[str, str | None]:
    """Locally extract line1, landmark, pincode across en / hi / hinglish / ta.

    Keeps raw addresses completely out of third-party LLM requests.
    """
    pincode, pin_format_ok = extract_pincode_candidate(text)
    result: dict[str, str | None] = {
        "line1": None,
        "landmark": None,
        "pincode": pincode,
        "pincode_format_ok": "1" if pin_format_ok else "0",
    }

    # Remove leading preamble sentences about wrong/missing address or apologies.
    cleaned = text.strip()
    cleaned = re.sub(
        r"^(?:the\s+address\s+is\s+wrong\.?\s*(?:it\s+is|new\s+address(?:\s+is)?|please\s+deliver\s+to)?\s*[:\-]?\s*|"
        r"house\s+no\.?\s+is\s+missing\.?\s*(?:full\s+address\s*[:\-]?\s*)?|"
        r"wrong\s+address\.?\s*(?:it\s+is|use)?\s*[:\-]?\s*|"
        r"address\s+galat\s+hai\.?\s*(?:naya\s+address)?\s*[:\-]?\s*|"
        r"ghar\s+ka\s+number\s+missing\s+tha\.?\s*|"
        r"mera\s+address\s+galat\s+hai\.?\s*|"
        r"पता\s+गलत\s+है[।.]?\s*(?:नया\s+पता)?\s*[:\-]?\s*|"
        r"माफ़\s+कीजिए,?\s*|"
        r"மாஃப்\s*|"
        r"மன்னிக்கவும்,?\s*|"
        r"முகவரி\s+தவறு[.]?\s*|"
        r"sorry,?\s*(?:it\s+is\s*)?|"
        r"new\s+address\s*[:\-]?\s*)",
        "",
        cleaned,
        flags=re.IGNORECASE,
    ).strip()

    # Strip trailing pincode clause (labeled OR bare trailing ", 400021") so line1/landmark stay crisp.
    body = re.sub(
        r",?\s*(?:(?:pincode|pin\s*code|pin|पिन\s*कोड|पिन|பின்கோடு|பின்)\s*[:\-]?\s*)?\d{4,7}\s*(?:hai|है|ஆகும்)?\.?$",
        "",
        cleaned,
        flags=re.IGNORECASE,
    ).strip(" ,.")

    # Landmark extraction across all 4 languages.
    landmark: str | None = None
    lm_patterns = [
        # English: ", near SBI ATM" / "opposite Metro Station"
        (r",?\s*\b(?:near|opp\.?|opposite|behind|landmark\s*[:\-]?)\s+([^,।]+)", 1),
        # Hinglish: ", SBI ATM ke paas" / ", Metro ke samne"
        (r",?\s*([^,।]+?)\s+(?:ke\s+paas|ke\s+pas|ke\s+samne|ke\s+peeche|k\s+paas)\b", 1),
        # Hindi: ", एसबीआई एटीएम के पास"
        (r",?\s*([^,।]+?)\s+के\s+(?:पास|सामने|पीछे)", 1),
        # Tamil: ", எஸ்பிஐ ஏடிஎம் அருகில்"
        (r",?\s*([^,।]+?)\s+(?:அருகில்|பக்கத்தில்|எதிரில்)", 1),
    ]
    for pat, grp in lm_patterns:
        m = re.search(pat, body, flags=re.IGNORECASE)
        if m:
            landmark = m.group(grp).strip(" ,.")
            body = (body[: m.start()] + body[m.end() :]).strip(" ,.")
            break

    # If the user sent ONLY a pincode correction (e.g. "Sorry, 411021 hai" / "மன்னிக்கவும், 641012"), line1 is empty.
    residual = re.sub(r"[\d\s,.\-:।]+", "", body)
    residual = re.sub(
        r"(?:\b(?:hai|he|pin|pincode|correct|it|is|new|sorry)\b|है|माफ़|कीजिए|மன்னிக்கவும்|ஆகும்)",
        "",
        residual,
        flags=re.IGNORECASE,
    ).strip()
    if residual and len(body) >= 5:
        result["line1"] = body.strip(" ,.")
    result["landmark"] = landmark
    return result
