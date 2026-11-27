from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import json
from urllib.parse import urlencode

from aiogram.utils.web_app import safe_parse_webapp_init_data


class WebAppAuthError(PermissionError):
    pass


@dataclass(frozen=True)
class AuthenticatedWebUser:
    telegram_id: int
    first_name: str
    language_code: str | None


def verify_telegram_init_data(
    raw_init_data: str,
    bot_token: str,
    max_age_seconds: int = 86400,
    now: datetime | None = None,
) -> AuthenticatedWebUser:
    """Cryptographically verify Telegram WebApp initData HMAC-SHA256 signature and freshness."""
    cleaned = raw_init_data.strip()
    if not cleaned:
        raise WebAppAuthError("Missing X-Telegram-Init-Data header")

    try:
        parsed = safe_parse_webapp_init_data(token=bot_token.strip(), init_data=cleaned)
    except ValueError as exc:
        raise WebAppAuthError("Invalid Telegram WebApp signature") from exc

    if parsed.user is None:
        raise WebAppAuthError("Missing user payload in initData")

    ref_now = now if now is not None else datetime.now(timezone.utc)
    auth_dt = parsed.auth_date
    if auth_dt.tzinfo is None:
        auth_dt = auth_dt.replace(tzinfo=timezone.utc)
    else:
        auth_dt = auth_dt.astimezone(timezone.utc)

    age_seconds = (ref_now - auth_dt).total_seconds()
    # Allow up to 60s of minor clock skew into the future, reject expired payloads
    if age_seconds > max_age_seconds or age_seconds < -60:
        raise WebAppAuthError("Expired Telegram WebApp session")

    return AuthenticatedWebUser(
        telegram_id=int(parsed.user.id),
        first_name=parsed.user.first_name,
        language_code=parsed.user.language_code,
    )


def build_signed_init_data(
    bot_token: str,
    user_id: int,
    first_name: str = "ShopOwner",
    language_code: str = "am",
    auth_date: int | None = None,
) -> str:
    """Generate RFC/Telegram-compliant HMAC-signed initData string (for automated tests)."""
    ts = auth_date if auth_date is not None else int(datetime.now(timezone.utc).timestamp())
    user_json = json.dumps(
        {"id": user_id, "first_name": first_name, "language_code": language_code},
        separators=(",", ":"),
        ensure_ascii=False,
    )
    fields = {
        "auth_date": str(ts),
        "query_id": f"AAHTestQuery{user_id}",
        "user": user_json,
    }
    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret_key = hmac.new(
        key=b"WebAppData", msg=bot_token.strip().encode("utf-8"), digestmod=hashlib.sha256
    ).digest()
    sig = hmac.new(
        key=secret_key,
        msg=data_check_string.encode("utf-8"),
        digestmod=hashlib.sha256,
    ).hexdigest()
    fields["hash"] = sig
    return urlencode(fields)
