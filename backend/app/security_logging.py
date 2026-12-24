"""Logging filter that strips secrets, auth headers, and raw phone numbers."""

import logging
import re

_BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]+", re.IGNORECASE)
_APIKEY_RE = re.compile(
    r"((?:api[_-]?key|tms_api_key|gemini_api_key|x-goog-api-key|authorization)[\"']?\s*[:=]\s*[\"']?)([^\s,\"'}\]]+)",
    re.IGNORECASE,
)
# Indian 10-digit mobile numbers (optional +91 / 91 prefix)
_PHONE_RE = re.compile(r"(?<!\d)(?:\+?91[\s\-]?)?[6-9]\d{9}(?!\d)")


def redact_sensitive(text: str) -> str:
    """Redact API keys, Bearer tokens, and raw phone numbers from log text."""
    text = _BEARER_RE.sub(r"\1[REDACTED]", text)
    text = _APIKEY_RE.sub(r"\1[REDACTED]", text)
    text = _PHONE_RE.sub("[PHONE]", text)
    return text


class SensitiveDataFilter(logging.Filter):
    """Attach to root/app handlers to prevent accidental PII/secret logging."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
            redacted = redact_sensitive(rendered)
            if redacted != rendered:
                record.msg = redacted
                record.args = ()
        except Exception:
            pass
        return True


def configure_logging(level: int = logging.INFO) -> None:
    root = logging.getLogger()
    if not root.handlers:
        logging.basicConfig(
            level=level,
            format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        )
    else:
        root.setLevel(level)
    flt = SensitiveDataFilter()
    for handler in root.handlers:
        if not any(isinstance(f, SensitiveDataFilter) for f in handler.filters):
            handler.addFilter(flt)
    # Silence noisy httpx request-line/header debug logs
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
