from datetime import datetime, timezone

from sqlalchemy import case, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Customer, LedgerEntry, utcnow
from app.services.customers import CUSTOMERS_PAGE_SIZE, get_shop_customer
from app.utils.money import sanitize_note

UNDO_WINDOW_SECONDS = 300  # 5 minutes


class LedgerDomainError(ValueError):
    def __init__(self, i18n_key: str) -> None:
        super().__init__(i18n_key)
        self.i18n_key = i18n_key


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


async def recalculate_customer_summary(
    session: AsyncSession, customer: Customer
) -> None:
    """Recompute cached_balance_santim and FIFO oldest_unpaid_at from active entries."""
    stmt = (
        select(LedgerEntry)
        .where(
            LedgerEntry.customer_id == customer.id,
            LedgerEntry.is_voided.is_(False),
        )
        .order_by(LedgerEntry.created_at.asc(), LedgerEntry.id.asc())
    )
    entries = list((await session.execute(stmt)).scalars().all())

    total_credit = 0
    total_payment = 0
    credits_chron: list[LedgerEntry] = []

    for entry in entries:
        if entry.entry_type == "credit":
            total_credit += entry.amount_santim
            credits_chron.append(entry)
        elif entry.entry_type == "payment":
            total_payment += entry.amount_santim

    net_balance = total_credit - total_payment
    oldest_unpaid: datetime | None = None
    if net_balance > 0:
        cum_credit = 0
        for credit_entry in credits_chron:
            cum_credit += credit_entry.amount_santim
            if cum_credit > total_payment:
                oldest_unpaid = _ensure_utc(credit_entry.created_at)
                break

    customer.cached_balance_santim = net_balance
    customer.oldest_unpaid_at = oldest_unpaid
    customer.updated_at = utcnow()


async def record_ledger_entry(
    session: AsyncSession,
    shop_id: int,
    customer_id: int,
    entry_type: str,
    amount_santim: int,
    idempotency_key: str,
    note: str | None = None,
    created_at: datetime | None = None,
    recorded_by_telegram_id: int | None = None,
    is_opening_balance: bool = False,
) -> tuple[LedgerEntry, Customer, bool]:
    """Atomically record a credit or payment entry. Returns (entry, customer, created_new)."""
    if entry_type not in ("credit", "payment"):
        raise ValueError(f"Invalid entry_type: {entry_type}")
    if amount_santim <= 0:
        raise LedgerDomainError("err_amount_non_positive")

    clean_note = sanitize_note(note)

    # Check idempotency key first (protects double-taps)
    existing_stmt = select(LedgerEntry).where(
        LedgerEntry.idempotency_key == idempotency_key
    )
    existing = (await session.execute(existing_stmt)).scalar_one_or_none()
    if existing is not None:
        customer = await get_shop_customer(session, shop_id, existing.customer_id)
        if customer is None:
            raise LedgerDomainError("err_customer_not_found")
        return existing, customer, False

    customer = await get_shop_customer(session, shop_id, customer_id)
    if customer is None:
        raise LedgerDomainError("err_customer_not_found")

    delta = amount_santim if entry_type == "credit" else -amount_santim
    predicted_after = customer.cached_balance_santim + delta
    conf_status = (
        "pending" if customer.linked_telegram_id is not None else "unlinked"
    )
    ts = _ensure_utc(created_at) if created_at is not None else utcnow()

    entry = LedgerEntry(
        shop_id=shop_id,
        customer_id=customer.id,
        entry_type=entry_type,
        amount_santim=amount_santim,
        balance_after_santim=predicted_after,
        note=clean_note,
        idempotency_key=idempotency_key,
        confirmation_status=conf_status,
        is_voided=False,
        is_opening_balance=(bool(is_opening_balance) and entry_type == "credit"),
        recorded_by_telegram_id=recorded_by_telegram_id,
        created_at=ts,
    )
    session.add(entry)
    try:
        await session.flush()
    except IntegrityError:
        await session.rollback()
        existing = (await session.execute(existing_stmt)).scalar_one()
        refreshed_cust = await get_shop_customer(session, shop_id, customer_id)
        if refreshed_cust is None:
            raise LedgerDomainError("err_customer_not_found")
        return existing, refreshed_cust, False

    await recalculate_customer_summary(session, customer)
    entry.balance_after_santim = customer.cached_balance_santim
    await session.commit()
    await session.refresh(entry)
    await session.refresh(customer)
    return entry, customer, True


async def get_shop_entry(
    session: AsyncSession, shop_id: int, entry_id: int
) -> tuple[LedgerEntry, Customer] | None:
    stmt = (
        select(LedgerEntry, Customer)
        .join(Customer, Customer.id == LedgerEntry.customer_id)
        .where(LedgerEntry.id == entry_id, LedgerEntry.shop_id == shop_id)
    )
    row = (await session.execute(stmt)).one_or_none()
    if row is None:
        return None
    return row[0], row[1]


async def undo_ledger_entry(
    session: AsyncSession,
    shop_id: int,
    entry_id: int,
    now: datetime | None = None,
    window_seconds: int = UNDO_WINDOW_SECONDS,
) -> tuple[LedgerEntry, Customer]:
    """Soft-void an entry within the 5-minute undo window and recalculate customer balance."""
    pair = await get_shop_entry(session, shop_id, entry_id)
    if pair is None:
        raise LedgerDomainError("err_entry_not_found")
    entry, customer = pair

    if entry.is_voided:
        raise LedgerDomainError("cb_already_processed")

    ref_now = _ensure_utc(now) if now is not None else utcnow()
    created_utc = _ensure_utc(entry.created_at)
    elapsed = (ref_now - created_utc).total_seconds()
    if elapsed > window_seconds:
        raise LedgerDomainError("err_undo_expired")

    entry.is_voided = True
    entry.voided_at = ref_now
    entry.void_reason = "owner_undo"

    await recalculate_customer_summary(session, customer)
    await session.commit()
    await session.refresh(entry)
    await session.refresh(customer)
    return entry, customer


async def list_customers_for_entry(
    session: AsyncSession,
    shop_id: int,
    entry_type: str,
    page: int = 0,
    page_size: int = CUSTOMERS_PAGE_SIZE,
) -> tuple[list[Customer], int, int]:
    """Return customers ordered for fast selection (debtors first when recording payment)."""
    count_stmt = (
        select(func.count())
        .select_from(Customer)
        .where(Customer.shop_id == shop_id)
    )
    total = int((await session.execute(count_stmt)).scalar_one())
    max_page = max(0, (total - 1) // page_size) if total > 0 else 0
    safe_page = max(0, min(page, max_page))

    stmt = select(Customer).where(Customer.shop_id == shop_id)
    if entry_type == "payment":
        owes_rank = case((Customer.cached_balance_santim > 0, 0), else_=1)
        stmt = stmt.order_by(
            owes_rank.asc(),
            Customer.cached_balance_santim.desc(),
            Customer.updated_at.desc(),
            Customer.id.desc(),
        )
    else:
        stmt = stmt.order_by(Customer.updated_at.desc(), Customer.id.desc())

    stmt = stmt.offset(safe_page * page_size).limit(page_size)
    items = list((await session.execute(stmt)).scalars().all())
    return items, total, safe_page
