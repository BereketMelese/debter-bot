from decimal import Decimal, InvalidOperation
import re
import unicodedata

SANTIM_PER_ETB = 100
MAX_AMOUNT_SANTIM = 10_000_000_00  # 10,000,000.00 ETB sanity ceiling
MAX_NOTE_LEN = 120

_AMOUNT_CLEAN_RE = re.compile(r"[,\s_]")
_WHITESPACE_RE = re.compile(r"\s+")
# Matches a leading numeric token (including optional negative sign so we give a clear non-positive error)
_LEADING_AMOUNT_RE = re.compile(r"^([+-]?(?:\d[\d,]*\.?\d*|\.\d+))(?:\s+(.*))?$", re.DOTALL)
_CURRENCY_PREFIX_RE = re.compile(r"^(?:ብር|etb|birr)\b\s*", re.IGNORECASE)


class MoneyParseError(ValueError):
    def __init__(self, i18n_key: str) -> None:
        super().__init__(i18n_key)
        self.i18n_key = i18n_key


def sanitize_note(raw: str | None) -> str | None:
    if raw is None:
        return None
    normalized = unicodedata.normalize("NFC", raw)
    cleaned_chars = [
        ch
        for ch in normalized
        if unicodedata.category(ch)[0] != "C" or ch in (" ", "\t", "\n")
    ]
    compact = _WHITESPACE_RE.sub(" ", "".join(cleaned_chars)).strip()
    if not compact:
        return None
    if len(compact) > MAX_NOTE_LEN:
        raise MoneyParseError("err_note_too_long")
    return compact


def parse_etb_to_santim(raw: str) -> int:
    """Parse an ETB string (whole or up to 2 decimals) into integer santim without floats."""
    cleaned = _AMOUNT_CLEAN_RE.sub("", raw.strip())
    if not cleaned:
        raise MoneyParseError("err_amount_invalid")

    try:
        dec = Decimal(cleaned)
    except InvalidOperation as exc:
        raise MoneyParseError("err_amount_invalid") from exc

    if not dec.is_finite():
        raise MoneyParseError("err_amount_invalid")
    if dec <= 0:
        raise MoneyParseError("err_amount_non_positive")

    exponent = dec.as_tuple().exponent
    if isinstance(exponent, int) and exponent < -2:
        raise MoneyParseError("err_amount_too_many_decimals")

    santim = int((dec * SANTIM_PER_ETB).to_integral_exact())
    if santim > MAX_AMOUNT_SANTIM:
        raise MoneyParseError("err_amount_too_large")
    return santim


def parse_amount_and_note(raw: str) -> tuple[int, str | None]:
    """Parse '150', '150 ብር', '150 ዳቦ እና ስኳር', or '1,250.50 ዘይት' into (santim, note)."""
    trimmed = raw.strip()
    if not trimmed:
        raise MoneyParseError("err_amount_invalid")

    match = _LEADING_AMOUNT_RE.match(trimmed)
    if match is None:
        raise MoneyParseError("err_amount_invalid")

    num_token, remainder = match.group(1), match.group(2)
    santim = parse_etb_to_santim(num_token)

    if remainder is None:
        return santim, None

    # Strip optional currency unit right after the number (e.g. "150 ብር" or "150 ብር ዳቦ")
    rest = _CURRENCY_PREFIX_RE.sub("", remainder.strip())
    note = sanitize_note(rest)
    return santim, note


def format_etb(santim: int) -> str:
    """Format non-negative or signed integer santim as plain ETB numbers (e.g. '450' or '450.50')."""
    sign = "-" if santim < 0 else ""
    abs_val = abs(santim)
    whole, frac = divmod(abs_val, SANTIM_PER_ETB)
    if frac == 0:
        return f"{sign}{whole:,}"
    return f"{sign}{whole:,}.{frac:02d}"
