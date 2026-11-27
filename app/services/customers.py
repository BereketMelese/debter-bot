import re
import unicodedata

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Customer, utcnow

MIN_CUSTOMER_NAME_LEN = 2
MAX_CUSTOMER_NAME_LEN = 60
CUSTOMERS_PAGE_SIZE = 8

_WHITESPACE_RE = re.compile(r"\s+")
_PHONE_SEPARATORS_RE = re.compile(r"[\s().-]+")
_E164_INTL_RE = re.compile(r"^\+[1-9]\d{7,14}$")


class CustomerValidationError(ValueError):
    def __init__(self, i18n_key: str) -> None:
        super().__init__(i18n_key)
        self.i18n_key = i18n_key


def sanitize_customer_name(raw: str) -> str:
    normalized = unicodedata.normalize("NFC", raw)
    cleaned_chars = [
        ch
        for ch in normalized
        if unicodedata.category(ch)[0] != "C" or ch in (" ", "\t", "\n")
    ]
    return _WHITESPACE_RE.sub(" ", "".join(cleaned_chars)).strip()


def normalize_customer_name(clean_name: str) -> str:
    return clean_name.casefold()


def validate_customer_name(raw: str) -> tuple[str, str]:
    """Return (display_name, normalized_name) or raise CustomerValidationError."""
    display = sanitize_customer_name(raw)
    if len(display) < MIN_CUSTOMER_NAME_LEN:
        raise CustomerValidationError("err_customer_name_short")
    if len(display) > MAX_CUSTOMER_NAME_LEN:
        raise CustomerValidationError("err_customer_name_long")
    return display, normalize_customer_name(display)


def validate_customer_phone(raw: str) -> str:
    """Validate & normalize Ethiopian (09/07/011/+251) or international E.164 phone numbers."""
    trimmed = raw.strip()
    if not trimmed or trimmed.startswith("-"):
        raise CustomerValidationError("err_customer_phone_invalid")
    compact = _PHONE_SEPARATORS_RE.sub("", trimmed)
    if not compact:
        raise CustomerValidationError("err_customer_phone_invalid")

    # Convert 00 prefix to +
    if compact.startswith("00"):
        compact = "+" + compact[2:]

    # Local Ethiopian 10-digit format: 09..., 07..., or 01...–05... landlines
    if re.fullmatch(r"0[1-9]\d{8}", compact):
        return "+251" + compact[1:]

    # Bare 251 without leading +
    if re.fullmatch(r"251[1-9]\d{8}", compact):
        return "+" + compact

    # Explicit +251: must have exactly 9 national digits starting 1-9
    if compact.startswith("+251"):
        if re.fullmatch(r"\+251[1-9]\d{8}", compact):
            return compact
        raise CustomerValidationError("err_customer_phone_invalid")

    # Other valid international E.164 numbers (+1..., +44..., +971..., etc.)
    if _E164_INTL_RE.fullmatch(compact):
        return compact

    raise CustomerValidationError("err_customer_phone_invalid")


async def find_duplicate_customer(
    session: AsyncSession,
    shop_id: int,
    normalized_name: str,
    exclude_customer_id: int | None = None,
) -> Customer | None:
    stmt = select(Customer).where(
        Customer.shop_id == shop_id,
        Customer.normalized_name == normalized_name,
    )
    if exclude_customer_id is not None:
        stmt = stmt.where(Customer.id != exclude_customer_id)
    stmt = stmt.order_by(Customer.id.asc()).limit(1)
    return (await session.execute(stmt)).scalar_one_or_none()


async def create_customer(
    session: AsyncSession,
    shop_id: int,
    display_name: str,
    phone: str | None = None,
) -> Customer:
    clean_display, norm_name = validate_customer_name(display_name)
    clean_phone = validate_customer_phone(phone) if phone is not None else None

    customer = Customer(
        shop_id=shop_id,
        display_name=clean_display,
        normalized_name=norm_name,
        phone=clean_phone,
        cached_balance_santim=0,
    )
    session.add(customer)
    await session.commit()
    await session.refresh(customer)
    return customer


async def get_shop_customer(
    session: AsyncSession, shop_id: int, customer_id: int
) -> Customer | None:
    stmt = select(Customer).where(
        Customer.id == customer_id,
        Customer.shop_id == shop_id,
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def list_customers_page(
    session: AsyncSession,
    shop_id: int,
    page: int = 0,
    page_size: int = CUSTOMERS_PAGE_SIZE,
) -> tuple[list[Customer], int, int]:
    """Return (items, total_count, clamped_page)."""
    count_stmt = (
        select(func.count())
        .select_from(Customer)
        .where(Customer.shop_id == shop_id)
    )
    total = int((await session.execute(count_stmt)).scalar_one())
    max_page = max(0, (total - 1) // page_size) if total > 0 else 0
    safe_page = max(0, min(page, max_page))

    stmt = (
        select(Customer)
        .where(Customer.shop_id == shop_id)
        .order_by(Customer.normalized_name.asc(), Customer.id.asc())
        .offset(safe_page * page_size)
        .limit(page_size)
    )
    items = list((await session.execute(stmt)).scalars().all())
    return items, total, safe_page


async def search_customers(
    session: AsyncSession,
    shop_id: int,
    raw_query: str,
    limit: int = CUSTOMERS_PAGE_SIZE,
) -> list[Customer]:
    clean_q = sanitize_customer_name(raw_query)
    if not clean_q:
        return []
    norm_q = normalize_customer_name(clean_q)
    stmt = (
        select(Customer)
        .where(
            Customer.shop_id == shop_id,
            Customer.normalized_name.contains(norm_q, autoescape=True),
        )
        .order_by(Customer.normalized_name.asc(), Customer.id.asc())
        .limit(limit)
    )
    return list((await session.execute(stmt)).scalars().all())


async def update_customer_name(
    session: AsyncSession,
    shop_id: int,
    customer_id: int,
    raw_name: str,
) -> Customer | None:
    customer = await get_shop_customer(session, shop_id, customer_id)
    if customer is None:
        return None
    clean_display, norm_name = validate_customer_name(raw_name)
    customer.display_name = clean_display
    customer.normalized_name = norm_name
    customer.updated_at = utcnow()
    await session.commit()
    await session.refresh(customer)
    return customer


async def update_customer_phone(
    session: AsyncSession,
    shop_id: int,
    customer_id: int,
    raw_phone: str | None,
) -> Customer | None:
    customer = await get_shop_customer(session, shop_id, customer_id)
    if customer is None:
        return None
    customer.phone = (
        validate_customer_phone(raw_phone) if raw_phone is not None else None
    )
    customer.updated_at = utcnow()
    await session.commit()
    await session.refresh(customer)
    return customer


async def delete_customer(
    session: AsyncSession, shop_id: int, customer_id: int
) -> str | None:
    """Hard-delete customer & cascade-delete ledger entries. Returns deleted display_name or None."""
    customer = await get_shop_customer(session, shop_id, customer_id)
    if customer is None:
        return None
    deleted_name = customer.display_name
    await session.delete(customer)
    await session.commit()
    return deleted_name
