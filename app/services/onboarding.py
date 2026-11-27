import re
import unicodedata

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Shop, ShopHelper, TelegramUser, utcnow
from app.i18n import DEFAULT_LANG, SUPPORTED_LANGS

MIN_SHOP_NAME_LEN = 2
MAX_SHOP_NAME_LEN = 60

_WHITESPACE_RE = re.compile(r"\s+")


class ShopNameValidationError(ValueError):
    def __init__(self, i18n_key: str) -> None:
        super().__init__(i18n_key)
        self.i18n_key = i18n_key


def sanitize_shop_name(raw: str) -> str:
    """Normalize Unicode (NFC), strip control chars, and collapse whitespace."""
    normalized = unicodedata.normalize("NFC", raw)
    cleaned_chars = [
        ch
        for ch in normalized
        if unicodedata.category(ch)[0] != "C" or ch in (" ", "\t", "\n")
    ]
    return _WHITESPACE_RE.sub(" ", "".join(cleaned_chars)).strip()


def validate_shop_name(raw: str) -> str:
    cleaned = sanitize_shop_name(raw)
    if len(cleaned) < MIN_SHOP_NAME_LEN:
        raise ShopNameValidationError("err_shop_name_short")
    if len(cleaned) > MAX_SHOP_NAME_LEN:
        raise ShopNameValidationError("err_shop_name_long")
    return cleaned


async def get_user_shop_and_role(
    session: AsyncSession, telegram_id: int
) -> tuple[TelegramUser | None, Shop | None, str | None]:
    """Return (user, shop, role) where role is 'owner', 'helper', or None."""
    user = await session.get(TelegramUser, telegram_id)
    if user is None:
        return None, None, None

    owned_stmt = select(Shop).where(Shop.owner_telegram_id == telegram_id)
    owned_shop = (await session.execute(owned_stmt)).scalar_one_or_none()
    if owned_shop is not None:
        return user, owned_shop, "owner"

    helper_stmt = (
        select(Shop)
        .join(ShopHelper, ShopHelper.shop_id == Shop.id)
        .where(ShopHelper.telegram_id == telegram_id)
    )
    helper_shop = (await session.execute(helper_stmt)).scalar_one_or_none()
    if helper_shop is not None:
        return user, helper_shop, "helper"

    return user, None, None


async def get_user_and_shop(
    session: AsyncSession, telegram_id: int
) -> tuple[TelegramUser | None, Shop | None]:
    user, shop, _ = await get_user_shop_and_role(session, telegram_id)
    return user, shop


async def upsert_user_language(
    session: AsyncSession, telegram_id: int, language: str
) -> TelegramUser:
    resolved_lang = language if language in SUPPORTED_LANGS else DEFAULT_LANG
    user = await session.get(TelegramUser, telegram_id)
    if user is None:
        user = TelegramUser(telegram_id=telegram_id, language=resolved_lang)
        session.add(user)
    else:
        user.language = resolved_lang
        user.updated_at = utcnow()
    await session.commit()
    await session.refresh(user)
    return user


async def accept_privacy_notice(
    session: AsyncSession, telegram_id: int, privacy_version: str
) -> TelegramUser:
    user = await session.get(TelegramUser, telegram_id)
    if user is None:
        user = TelegramUser(
            telegram_id=telegram_id,
            language=DEFAULT_LANG,
            privacy_accepted_at=utcnow(),
            privacy_version=privacy_version,
        )
        session.add(user)
    else:
        if user.privacy_accepted_at is None or user.privacy_version != privacy_version:
            user.privacy_accepted_at = utcnow()
            user.privacy_version = privacy_version
            user.updated_at = utcnow()
    await session.commit()
    await session.refresh(user)
    return user


async def create_or_rename_shop(
    session: AsyncSession, telegram_id: int, raw_name: str, privacy_version: str
) -> tuple[Shop, bool]:
    """Create or rename the owner's shop. Returns (shop, created_new)."""
    clean_name = validate_shop_name(raw_name)

    helper_link = (
        await session.execute(
            select(ShopHelper.id).where(ShopHelper.telegram_id == telegram_id)
        )
    ).scalar_one_or_none()
    if helper_link is not None:
        raise ShopNameValidationError("err_helper_must_leave_first")

    user = await session.get(TelegramUser, telegram_id)
    if user is None:
        user = TelegramUser(
            telegram_id=telegram_id,
            language=DEFAULT_LANG,
            privacy_accepted_at=utcnow(),
            privacy_version=privacy_version,
        )
        session.add(user)
        await session.flush()

    stmt = select(Shop).where(Shop.owner_telegram_id == telegram_id)
    shop = (await session.execute(stmt)).scalar_one_or_none()
    if shop is None:
        shop = Shop(owner_telegram_id=telegram_id, name=clean_name)
        session.add(shop)
        created = True
    else:
        shop.name = clean_name
        shop.updated_at = utcnow()
        created = False

    await session.commit()
    await session.refresh(shop)
    return shop, created
