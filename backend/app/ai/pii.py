"""PII detection, masking, and redaction helpers.

Legal constraint: never send raw customer phone numbers or addresses to
third-party AI providers or logs.
"""

import hashlib
import re

_PHONE_RE = re.compile(r"(?<!\d)(?:\+?91[\s\-]?)?[6-9]\d{9}(?!\d)")
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
_UPI_RE = re.compile(r"\b[A-Za-z0-9._\-]{2,}@(?:upi|ybl|okaxis|okhdfcbank|okicici|oksbi|paytm|ibl|axl)\b", re.IGNORECASE)
_PINCODE_RE = re.compile(r"(?<!\d)\d{5,6}(?!\d)")

# Address cues in English / Hinglish / Hindi / Tamil
_ADDRESS_CUE_RE = re.compile(
    r"(flat|house|h\.?\s*no|plot|apt|apartment|sector|block|street|st\.?|road|rd\.?|lane|nagar|colony|vihar|"
    r"enclave|society|floor|tower|building|bldg|near|opposite|opp\.?|behind|landmark|pincode|pin\s*code|pin|"
    r"पता|मकान|फ्लैट|सेक्टर|रोड|नगर|पास|पिन|முகவரி|பிளாட்|தெரு|சாலை|அருகில்|பின்கோடு)",
    re.IGNORECASE,
)


def mask_phone(phone: str | None) -> str:
    """Return last-4 masked display string, e.g. '******1521'."""
    if not phone:
        return ""
    digits = re.sub(r"\D", "", phone)
    if len(digits) <= 4:
        return "****"
    return "*" * (len(digits) - 4) + digits[-4:]


def hash_phone(phone: str | None) -> str:
    if not phone:
        return ""
    digits = re.sub(r"\D", "", phone)
    return hashlib.sha256(digits.encode("utf-8")).hexdigest()[:24]


def redact_pii_text(text: str) -> str:
    """Mask phone numbers, emails, and UPI IDs in text (safe for storage/logs)."""
    text = _UPI_RE.sub("[UPI]", text)
    text = _EMAIL_RE.sub("[EMAIL]", text)
    text = _PHONE_RE.sub("[PHONE]", text)
    return text


def mask_for_llm(text: str) -> str:
    """Strictly redact phones, emails, UPI IDs, pincodes, and address content before LLM calls."""
    cleaned = redact_pii_text(text)
    if _ADDRESS_CUE_RE.search(cleaned):
        # Do not transmit raw street/house/landmark details to third-party AI APIs.
        return "[ADDRESS_UPDATE_DETAILS_REDACTED]"
    cleaned = _PINCODE_RE.sub("[PINCODE]", cleaned)
    return cleaned
