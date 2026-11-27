from datetime import datetime, timedelta, timezone
import secrets

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Shop, ShopHelper, TelegramUser, utcnow
from app.i18n import DEFAULT_LANG
from app.services.customers import sanitize_customer_name

HELPER_INVITE_TTL_HOURS = 24
MAX_HELPERS_PER_SHOP = 5


class HelperDomainError(ValueError):
    def __init__(self, i18n_key: str) -> None:
        super().__init__(i18n_key)
        self.i18n_key = i18n_key


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def sanitize_helper_display_name(raw_name: str | None, fallback_id: int) -> str:
    cleaned = sanitize_customer_name(raw_name or "")[:60]
    return cleaned if cleaned else f"Helper #{fallback_id % 10000}"


async def list_shop_helpers(
    session: AsyncSession, shop_id: int
) -> list[ShopHelper]:
    stmt = (
        select(ShopHelper)
        .where(ShopHelper.shop_id == shop_id)
        .order_by(ShopHelper.added_at.asc(), ShopHelper.id.asc())
    )
    return list((await session.execute(stmt)).scalars().all())


async def get_helper_names_map(
    session: AsyncSession, shop_id: int
) -> dict[int, str]:
    helpers = await list_shop_helpers(session, shop_id)
    return {h.telegram_id: h.display_name for h in helpers}


async def generate_helper_invite_token(
    session: AsyncSession, shop_id: int
) -> str:
    """Create & persist a fresh 128-bit single-use helper invite token valid for 24h."""
    shop = await session.get(Shop, shop_id)
    if shop is None:
        raise HelperDomainError("err_owner_only_action")

    count_stmt = (
        select(func.count())
        .select_from(ShopHelper)
        .where(ShopHelper.shop_id == shop_id)
    )
    current_count = int((await session.execute(count_stmt)).scalar_one() or 0)
    if current_count >= MAX_HELPERS_PER_SHOP:
        raise HelperDomainError("err_helper_limit_reached")

    token = secrets.token_urlsafe(16)
    shop.helper_invite_token = token
    shop.helper_invite_created_at = utcnow()
    shop.updated_at = utcnow()
    await session.commit()
    return token


async def resolve_helper_invite_token(
    session: AsyncSession,
    token: str,
    viewer_telegram_id: int,
    now: datetime | None = None,
) -> Shop:
    if not token or len(token) > 64:
        raise HelperDomainError("err_helper_invite_invalid")

    stmt = select(Shop).where(Shop.helper_invite_token == token)
    shop = (await session.execute(stmt)).scalar_one_or_none()
    if shop is None or shop.helper_invite_created_at is None:
        raise HelperDomainError("err_helper_invite_invalid")

    ref_now = _ensure_utc(now) if now is not None else utcnow()
    created_utc = _ensure_utc(shop.helper_invite_created_at)
    if ref_now - created_utc > timedelta(hours=HELPER_INVITE_TTL_HOURS):
        raise HelperDomainError("err_helper_invite_invalid")

    if shop.owner_telegram_id == viewer_telegram_id:
        raise HelperDomainError("err_cannot_link_own_shop")

    owned_stmt = select(Shop.id).where(Shop.owner_telegram_id == viewer_telegram_id)
    if (await session.execute(owned_stmt)).scalar_one_or_none() is not None:
        raise HelperDomainError("err_helper_already_owns_shop")

    existing_helper = (
        await session.execute(
            select(ShopHelper).where(ShopHelper.telegram_id == viewer_telegram_id)
        )
    ).scalar_one_or_none()
    if existing_helper is not None and existing_helper.shop_id != shop.id:
        raise HelperDomainError("err_helper_already_linked_other_shop")

    count_stmt = (
        select(func.count())
        .select_from(ShopHelper)
        .where(ShopHelper.shop_id == shop.id)
    )
    current_count = int((await session.execute(count_stmt)).scalar_one() or 0)
    if existing_helper is None and current_count >= MAX_HELPERS_PER_SHOP:
        raise HelperDomainError("err_helper_limit_reached")

    return shop


async def accept_helper_invite(
    session: AsyncSession,
    token: str,
    helper_telegram_id: int,
    raw_display_name: str | None,
    privacy_version: str,
    now: datetime | None = None,
) -> tuple[ShopHelper, Shop]:
    """Record helper consent, bind Telegram ID as add-only staff, and consume token."""
    shop = await resolve_helper_invite_token(
        session, token, viewer_telegram_id=helper_telegram_id, now=now
    )
    ref_now = _ensure_utc(now) if now is not None else utcnow()

    tg_user = await session.get(TelegramUser, helper_telegram_id)
    if tg_user is None:
        tg_user = TelegramUser(
            telegram_id=helper_telegram_id,
            language=DEFAULT_LANG,
            privacy_accepted_at=ref_now,
            privacy_version=privacy_version,
        )
        session.add(tg_user)
        await session.flush()
    else:
        if (
            tg_user.privacy_accepted_at is None
            or tg_user.privacy_version != privacy_version
        ):
            tg_user.privacy_accepted_at = ref_now
            tg_user.privacy_version = privacy_version
            tg_user.updated_at = ref_now

    display_name = sanitize_helper_display_name(raw_display_name, helper_telegram_id)
    existing = (
        await session.execute(
            select(ShopHelper).where(ShopHelper.telegram_id == helper_telegram_id)
        )
    ).scalar_one_or_none()

    if existing is None:
        helper = ShopHelper(
            shop_id=shop.id,
            telegram_id=helper_telegram_id,
            display_name=display_name,
            added_at=ref_now,
        )
        session.add(helper)
    else:
        existing.display_name = display_name
        helper = existing

    # Consume single-use helper invite token immediately
    shop.helper_invite_token = None
    shop.helper_invite_created_at = None
    shop.updated_at = ref_now

    await session.commit()
    await session.refresh(helper)
    await session.refresh(shop)
    return helper, shop


async def remove_shop_helper_by_owner(
    session: AsyncSession, shop_id: int, helper_id: int
) -> ShopHelper | None:
    stmt = select(ShopHelper).where(
        ShopHelper.id == helper_id,
        ShopHelper.shop_id == shop_id,
    )
    helper = (await session.execute(stmt)).scalar_one_or_none()
    if helper is None:
        return None
    await session.delete(helper)
    await session.commit()
    return helper


async def leave_shop_as_helper(
    session: AsyncSession, helper_telegram_id: int
) -> tuple[ShopHelper, Shop] | None:
    stmt = (
        select(ShopHelper, Shop)
        .join(Shop, Shop.id == ShopHelper.shop_id)
        .where(ShopHelper.telegram_id == helper_telegram_id)
    )
    row = (await session.execute(stmt)).one_or_none()
    if row is None:
        return None
    helper, shop = row
    await session.delete(helper)
    await session.commit()
    return helper, shop
