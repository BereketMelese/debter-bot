import logging
import re

# Matches Ethiopian (+2519..., +2517..., 09..., 07...) and generic phone patterns
_PHONE_RE = re.compile(r"(?:\+?251[\s-]?(?:9|7)\d{2}[\s-]?\d{3}[\s-]?\d{3}|\b0(?:9|7)\d{2}[\s-]?\d{3}[\s-]?\d{3}\b)")
# Matches Telegram bot tokens in URLs or exception messages
_BOT_TOKEN_RE = re.compile(r"\b\d{8,12}:[A-Za-z0-9_-]{30,}\b")
# Matches common repr dumps like text='...' or phone='...'
_SENSITIVE_KWARG_RE = re.compile(
    r"\b(text|phone|display_name|note|invite_token)=(['\"]).*?\2",
    re.DOTALL,
)


def scrub_pii(value: str) -> str:
    """Redact phone numbers, bot tokens, and message/field contents from log strings."""
    scrubbed = _BOT_TOKEN_RE.sub("[REDACTED_TOKEN]", value)
    scrubbed = _PHONE_RE.sub("[REDACTED_PHONE]", scrubbed)
    scrubbed = _SENSITIVE_KWARG_RE.sub(r"\1='[REDACTED]'", scrubbed)
    return scrubbed


class PrivacyRedactingFilter(logging.Filter):
    """Proclamation No. 1321/2024 safeguard: strip PII before records hit any sink."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.args:
            try:
                rendered = record.getMessage()
            except Exception:
                rendered = str(record.msg)
            record.msg = scrub_pii(rendered)
            record.args = ()
        elif isinstance(record.msg, str):
            record.msg = scrub_pii(record.msg)
        return True


def setup_logging(level: str = "INFO") -> None:
    numeric_level = getattr(logging, level.upper(), logging.INFO)
    handler = logging.StreamHandler()
    handler.setFormatter(
        logging.Formatter("%(asctime)s | %(levelname)s | %(name)s | %(message)s")
    )
    handler.addFilter(PrivacyRedactingFilter())

    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(numeric_level)
    root.addHandler(handler)

    # Prevent aiogram, aiohttp & SQLAlchemy from dumping raw updates, URLs or SQL params
    logging.getLogger("aiogram.event").setLevel(logging.WARNING)
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
