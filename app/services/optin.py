from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import secrets

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Customer, LedgerEntry, Shop, TelegramUser, utcnow
from app.i18n import DEFAULT_LANG
from app.services.customers import get_shop_customer
from app.services.ledger import recalculate_customer_summary

INVITE_TOKEN_TTL_DAYS = 7


class OptInDomainError(ValueError):
    def __init__(self, i18n_key: str) -> None:
        super().__init__(i18n_key)
        self.i18n_key = i18n_key


@dataclass(frozen=True)
class InvitePreview:
    customer: Customer
    shop: Shop


@dataclass(frozen=True)
class CustomerTabItem:
    customer: Customer
    shop: Shop


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


async def count_linked_shops_for_user(
    session: AsyncSession, telegram_id: int
) -> int:
    stmt = (
        select(func.count())
        .select_from(Customer)
        .where(Customer.linked_telegram_id == telegram_id)
    )
    return int((await session.execute(stmt)).scalar_one())


async def list_linked_tabs_for_user(
    session: AsyncSession, telegram_id: int
) -> list[CustomerTabItem]:
    stmt = (
        select(Customer, Shop)
        .join(Shop, Shop.id == Customer.shop_id)
        .where(Customer.linked_telegram_id == telegram_id)
        .order_by(Shop.name.asc(), Customer.id.asc())
    )
    rows = (await session.execute(stmt)).all()
    return [CustomerTabItem(customer=row[0], shop=row[1]) for row in rows]


async def get_linked_tab_for_user(
    session: AsyncSession, telegram_id: int, customer_id: int
) -> CustomerTabItem | None:
    stmt = (
        select(Customer, Shop)
        .join(Shop, Shop.id == Customer.shop_id)
        .where(
            Customer.id == customer_id,
            Customer.linked_telegram_id == telegram_id,
        )
    )
    row = (await session.execute(stmt)).one_or_none()
    if row is None:
        return None
    return CustomerTabItem(customer=row[0], shop=row[1])


async def generate_customer_invite_token(
    session: AsyncSession, shop_id: int, customer_id: int
) -> str:
    """Create & persist a fresh 128-bit single-use invite token valid for 7 days."""
    customer = await get_shop_customer(session, shop_id, customer_id)
    if customer is None:
        raise OptInDomainError("err_customer_not_found")

    token = secrets.token_urlsafe(16)
    customer.invite_token = token
    customer.invite_token_created_at = utcnow()
    customer.updated_at = utcnow()
    await session.commit()
    return token


async def resolve_invite_token(
    session: AsyncSession,
    token: str,
    viewer_telegram_id: int,
    now: datetime | None = None,
) -> InvitePreview:
    if not token or len(token) > 64:
        raise OptInDomainError("err_invite_invalid")

    stmt = (
        select(Customer, Shop)
        .join(Shop, Shop.id == Customer.shop_id)
        .where(Customer.invite_token == token)
    )
    row = (await session.execute(stmt)).one_or_none()
    if row is None:
        raise OptInDomainError("err_invite_invalid")

    customer, shop = row
    if shop.owner_telegram_id == viewer_telegram_id:
        raise OptInDomainError("err_cannot_link_own_shop")

    if customer.invite_token_created_at is None:
        raise OptInDomainError("err_invite_invalid")

    ref_now = _ensure_utc(now) if now is not None else utcnow()
    created_utc = _ensure_utc(customer.invite_token_created_at)
    if ref_now - created_utc > timedelta(days=INVITE_TOKEN_TTL_DAYS):
        raise OptInDomainError("err_invite_invalid")

    return InvitePreview(customer=customer, shop=shop)


async def accept_customer_invite(
    session: AsyncSession,
    token: str,
    customer_telegram_id: int,
    privacy_version: str,
    now: datetime | None = None,
) -> InvitePreview:
    """Record customer consent, bind Telegram ID, and consume the single-use invite token."""
    preview = await resolve_invite_token(
        session, token, viewer_telegram_id=customer_telegram_id, now=now
    )
    customer, shop = preview.customer, preview.shop

    ref_now = _ensure_utc(now) if now is not None else utcnow()
    tg_user = await session.get(TelegramUser, customer_telegram_id)
    if tg_user is None:
        tg_user = TelegramUser(
            telegram_id=customer_telegram_id,
            language=DEFAULT_LANG,
            privacy_accepted_at=ref_now,
            privacy_version=privacy_version,
        )
        session.add(tg_user)
        await session.flush()
    else:
        if tg_user.privacy_accepted_at is None or tg_user.privacy_version != privacy_version:
            tg_user.privacy_accepted_at = ref_now
            tg_user.privacy_version = privacy_version
            tg_user.updated_at = ref_now

    customer.linked_telegram_id = customer_telegram_id
    customer.linked_at = ref_now
    # Single-use token: invalidate once claimed
    customer.invite_token = None
    customer.invite_token_created_at = None
    customer.updated_at = ref_now

    await session.commit()
    await session.refresh(customer)
    await session.refresh(shop)
    return InvitePreview(customer=customer, shop=shop)


async def unlink_customer_self(
    session: AsyncSession, customer_telegram_id: int, customer_id: int
) -> CustomerTabItem | None:
    tab = await get_linked_tab_for_user(session, customer_telegram_id, customer_id)
    if tab is None:
        return None

    tab.customer.linked_telegram_id = None
    tab.customer.linked_at = None
    tab.customer.updated_at = utcnow()
    await session.commit()
    return tab


async def unlink_customer_by_owner(
    session: AsyncSession, shop_id: int, customer_id: int
) -> tuple[Customer, int | None] | None:
    customer = await get_shop_customer(session, shop_id, customer_id)
    if customer is None:
        return None
    prev_tg_id = customer.linked_telegram_id
    customer.linked_telegram_id = None
    customer.linked_at = None
    customer.invite_token = None
    customer.invite_token_created_at = None
    customer.updated_at = utcnow()
    await session.commit()
    await session.refresh(customer)
    return customer, prev_tg_id


async def mark_entry_confirmed_or_disputed(
    session: AsyncSession,
    customer_telegram_id: int,
    entry_id: int,
    decision: str,  # "confirmed" | "disputed"
) -> tuple[LedgerEntry, Customer, Shop]:
    if decision not in ("confirmed", "disputed"):
        raise ValueError(f"Invalid decision: {decision}")

    stmt = (
        select(LedgerEntry, Customer, Shop)
        .join(Customer, Customer.id == LedgerEntry.customer_id)
        .join(Shop, Shop.id == LedgerEntry.shop_id)
        .where(LedgerEntry.id == entry_id)
    )
    row = (await session.execute(stmt)).one_or_none()
    if row is None:
        raise OptInDomainError("err_entry_not_found")

    entry, customer, shop = row
    if customer.linked_telegram_id != customer_telegram_id:
        raise OptInDomainError("err_not_authorized_entry")
    if entry.is_voided:
        raise OptInDomainError("err_entry_already_voided")
    if entry.confirmation_status == decision:
        raise OptInDomainError("cb_already_processed")

    entry.confirmation_status = decision
    entry.confirmed_or_disputed_at = utcnow()
    await session.commit()
    await session.refresh(entry)
    return entry, customer, shop


async def void_disputed_entry_by_owner(
    session: AsyncSession,
    shop_id: int,
    entry_id: int,
) -> tuple[LedgerEntry, Customer]:
    """Allow shop owner to void a disputed entry even after the 5-minute Undo window."""
    stmt = (
        select(LedgerEntry, Customer)
        .join(Customer, Customer.id == LedgerEntry.customer_id)
        .where(LedgerEntry.id == entry_id, LedgerEntry.shop_id == shop_id)
    )
    row = (await session.execute(stmt)).one_or_none()
    if row is None:
        raise OptInDomainError("err_entry_not_found")

    entry, customer = row
    if entry.is_voided:
        raise OptInDomainError("cb_already_processed")
    if entry.confirmation_status != "disputed":
        raise OptInDomainError("cb_already_processed")

    now = utcnow()
    entry.is_voided = True
    entry.voided_at = now
    entry.void_reason = "dispute_void"

    await recalculate_customer_summary(session, customer)
    await session.commit()
    await session.refresh(entry)
    await session.refresh(customer)
    return entry, customer
