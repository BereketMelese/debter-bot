from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Customer, LedgerEntry
from app.services.customers import CUSTOMERS_PAGE_SIZE, get_shop_customer
from app.utils.ethiopian_cal import to_eat

LEDGER_HISTORY_PAGE_SIZE = 6
WHO_OWES_PAGE_SIZE = CUSTOMERS_PAGE_SIZE


@dataclass(frozen=True)
class LedgerLineItem:
    entry_id: int
    entry_type: str
    amount_santim: int
    running_balance_santim: int
    note: str | None
    confirmation_status: str
    created_at: datetime


@dataclass(frozen=True)
class CustomerLedgerPage:
    customer: Customer
    items: list[LedgerLineItem]  # Newest first for the requested page
    total_entries: int
    total_credit_santim: int
    total_paid_santim: int
    page: int
    page_size: int


@dataclass(frozen=True)
class DebtorSummaryItem:
    customer: Customer
    owed_santim: int
    days_overdue: int


@dataclass(frozen=True)
class WhoOwesPage:
    items: list[DebtorSummaryItem]
    total_debtors: int
    total_owed_santim: int
    page: int
    page_size: int
    sort_by: str  # "amount" | "age"


def compute_days_since_eat(
    oldest_unpaid_at: datetime | None, now: datetime | None = None
) -> int:
    if oldest_unpaid_at is None:
        return 0
    ref_now = now if now is not None else datetime.now(timezone.utc)
    eat_now_date = to_eat(ref_now).date()
    eat_oldest_date = to_eat(oldest_unpaid_at).date()
    return max(0, (eat_now_date - eat_oldest_date).days)


async def get_customer_ledger_page(
    session: AsyncSession,
    shop_id: int,
    customer_id: int,
    page: int = 0,
    page_size: int = LEDGER_HISTORY_PAGE_SIZE,
) -> CustomerLedgerPage | None:
    """Compute exact chronological running balances over active entries, returning newest-first page."""
    customer = await get_shop_customer(session, shop_id, customer_id)
    if customer is None:
        return None

    stmt = (
        select(LedgerEntry)
        .where(
            LedgerEntry.customer_id == customer.id,
            LedgerEntry.shop_id == shop_id,
            LedgerEntry.is_voided.is_(False),
        )
        .order_by(LedgerEntry.created_at.asc(), LedgerEntry.id.asc())
    )
    entries = list((await session.execute(stmt)).scalars().all())

    running = 0
    total_credit = 0
    total_paid = 0
    chronological_lines: list[LedgerLineItem] = []

    for e in entries:
        if e.entry_type == "credit":
            running += e.amount_santim
            total_credit += e.amount_santim
        else:
            running -= e.amount_santim
            total_paid += e.amount_santim

        chronological_lines.append(
            LedgerLineItem(
                entry_id=e.id,
                entry_type=e.entry_type,
                amount_santim=e.amount_santim,
                running_balance_santim=running,
                note=e.note,
                confirmation_status=e.confirmation_status,
                created_at=e.created_at,
            )
        )

    # Reverse so newest transactions appear at the top (page 0)
    newest_first = list(reversed(chronological_lines))
    total = len(newest_first)
    max_page = max(0, (total - 1) // page_size) if total > 0 else 0
    safe_page = max(0, min(page, max_page))

    start = safe_page * page_size
    sliced = newest_first[start : start + page_size]

    return CustomerLedgerPage(
        customer=customer,
        items=sliced,
        total_entries=total,
        total_credit_santim=total_credit,
        total_paid_santim=total_paid,
        page=safe_page,
        page_size=page_size,
    )


async def get_who_owes_me_page(
    session: AsyncSession,
    shop_id: int,
    sort_by: str = "amount",
    page: int = 0,
    page_size: int = WHO_OWES_PAGE_SIZE,
    now: datetime | None = None,
) -> WhoOwesPage:
    """Return paginated debtors (cached_balance_santim > 0) sorted by amount or age of oldest debt."""
    resolved_sort = "age" if sort_by == "age" else "amount"

    agg_stmt = select(
        func.count(Customer.id),
        func.coalesce(func.sum(Customer.cached_balance_santim), 0),
    ).where(
        Customer.shop_id == shop_id,
        Customer.cached_balance_santim > 0,
    )
    total_debtors_raw, total_owed_raw = (await session.execute(agg_stmt)).one()
    total_debtors = int(total_debtors_raw or 0)
    total_owed_santim = int(total_owed_raw or 0)

    max_page = max(0, (total_debtors - 1) // page_size) if total_debtors > 0 else 0
    safe_page = max(0, min(page, max_page))

    null_oldest_last = case((Customer.oldest_unpaid_at.is_(None), 1), else_=0)
    stmt = select(Customer).where(
        Customer.shop_id == shop_id,
        Customer.cached_balance_santim > 0,
    )
    if resolved_sort == "age":
        stmt = stmt.order_by(
            null_oldest_last.asc(),
            Customer.oldest_unpaid_at.asc(),
            Customer.cached_balance_santim.desc(),
            Customer.id.asc(),
        )
    else:
        stmt = stmt.order_by(
            Customer.cached_balance_santim.desc(),
            null_oldest_last.asc(),
            Customer.oldest_unpaid_at.asc(),
            Customer.id.asc(),
        )

    stmt = stmt.offset(safe_page * page_size).limit(page_size)
    rows = list((await session.execute(stmt)).scalars().all())

    items = [
        DebtorSummaryItem(
            customer=c,
            owed_santim=c.cached_balance_santim,
            days_overdue=compute_days_since_eat(c.oldest_unpaid_at, now=now),
        )
        for c in rows
    ]
    return WhoOwesPage(
        items=items,
        total_debtors=total_debtors,
        total_owed_santim=total_owed_santim,
        page=safe_page,
        page_size=page_size,
        sort_by=resolved_sort,
    )
