from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Customer, LedgerEntry
from app.services.customers import (
    CUSTOMERS_PAGE_SIZE,
    get_shop_customer,
    sanitize_customer_name,
)
from app.services.helpers import get_helper_names_map
from app.utils.ethiopian_cal import to_eat

LEDGER_HISTORY_PAGE_SIZE = 6
WHO_OWES_PAGE_SIZE = CUSTOMERS_PAGE_SIZE
SHOP_HISTORY_PAGE_SIZE = 30


@dataclass(frozen=True)
class LedgerLineItem:
    entry_id: int
    entry_type: str
    amount_santim: int
    running_balance_santim: int
    note: str | None
    confirmation_status: str
    created_at: datetime
    recorded_by_name: str | None = None
    is_opening_balance: bool = False


@dataclass(frozen=True)
class CustomerLedgerPage:
    customer: Customer
    items: list[LedgerLineItem]  # Newest first for the requested page
    total_entries: int
    total_credit_santim: int
    total_paid_santim: int
    credit_entries_count: int
    payment_entries_count: int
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


@dataclass(frozen=True)
class ShopHistoryRow:
    entry_id: int
    customer_id: int
    customer_name: str
    entry_type: str
    amount_santim: int
    balance_after_santim: int
    note: str | None
    confirmation_status: str
    created_at: datetime
    recorded_by_name: str | None = None
    is_opening_balance: bool = False


@dataclass(frozen=True)
class ShopHistoryPage:
    items: list[ShopHistoryRow]
    total_entries: int
    filtered_credit_santim: int
    filtered_paid_santim: int
    page: int
    page_size: int


@dataclass(frozen=True)
class DashboardInsights:
    total_customers: int
    linked_customers_count: int
    customer_credit_count: int
    customer_credit_total_santim: int
    disputed_entries_count: int
    overdue_7d_count: int
    overdue_7d_santim: int
    top_debtors: list[DebtorSummaryItem]
    recent_entries: list[ShopHistoryRow]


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
    entry_filter: str = "all",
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
    helper_map = await get_helper_names_map(session, shop_id)

    running = 0
    total_credit = 0
    total_paid = 0
    credit_cnt = 0
    paid_cnt = 0
    chronological_lines: list[LedgerLineItem] = []

    for e in entries:
        if e.entry_type == "credit":
            running += e.amount_santim
            total_credit += e.amount_santim
            credit_cnt += 1
        else:
            running -= e.amount_santim
            total_paid += e.amount_santim
            paid_cnt += 1

        chronological_lines.append(
            LedgerLineItem(
                entry_id=e.id,
                entry_type=e.entry_type,
                amount_santim=e.amount_santim,
                running_balance_santim=running,
                note=e.note,
                confirmation_status=e.confirmation_status,
                created_at=e.created_at,
                recorded_by_name=(
                    helper_map.get(e.recorded_by_telegram_id)
                    if e.recorded_by_telegram_id is not None
                    else None
                ),
                is_opening_balance=bool(e.is_opening_balance),
            )
        )

    newest_first = list(reversed(chronological_lines))
    if entry_filter == "credit":
        newest_first = [x for x in newest_first if x.entry_type == "credit"]
    elif entry_filter == "payment":
        newest_first = [x for x in newest_first if x.entry_type == "payment"]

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
        credit_entries_count=credit_cnt,
        payment_entries_count=paid_cnt,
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


async def get_shop_history_page(
    session: AsyncSession,
    shop_id: int,
    filter_type: str = "all",  # "all" | "credit" | "payment" | "disputed"
    search_query: str = "",
    page: int = 0,
    page_size: int = SHOP_HISTORY_PAGE_SIZE,
) -> ShopHistoryPage:
    """Return paginated shop-wide transaction history (filterable by type & customer/item note)."""
    conditions = [
        LedgerEntry.shop_id == shop_id,
        LedgerEntry.is_voided.is_(False),
    ]
    if filter_type == "credit":
        conditions.append(LedgerEntry.entry_type == "credit")
    elif filter_type == "payment":
        conditions.append(LedgerEntry.entry_type == "payment")
    elif filter_type == "disputed":
        conditions.append(LedgerEntry.confirmation_status == "disputed")

    clean_q = sanitize_customer_name(search_query).casefold()
    if clean_q:
        conditions.append(
            or_(
                Customer.normalized_name.contains(clean_q, autoescape=True),
                func.lower(func.coalesce(LedgerEntry.note, "")).contains(
                    clean_q, autoescape=True
                ),
            )
        )

    agg_stmt = (
        select(
            func.count(LedgerEntry.id),
            func.coalesce(
                func.sum(
                    case(
                        (LedgerEntry.entry_type == "credit", LedgerEntry.amount_santim),
                        else_=0,
                    )
                ),
                0,
            ),
            func.coalesce(
                func.sum(
                    case(
                        (
                            LedgerEntry.entry_type == "payment",
                            LedgerEntry.amount_santim,
                        ),
                        else_=0,
                    )
                ),
                0,
            ),
        )
        .select_from(LedgerEntry)
        .join(Customer, Customer.id == LedgerEntry.customer_id)
        .where(*conditions)
    )
    cnt_raw, cr_raw, pay_raw = (await session.execute(agg_stmt)).one()
    total_entries = int(cnt_raw or 0)
    filtered_credit = int(cr_raw or 0)
    filtered_paid = int(pay_raw or 0)

    max_page = max(0, (total_entries - 1) // page_size) if total_entries > 0 else 0
    safe_page = max(0, min(page, max_page))

    rows_stmt = (
        select(LedgerEntry, Customer.display_name)
        .join(Customer, Customer.id == LedgerEntry.customer_id)
        .where(*conditions)
        .order_by(LedgerEntry.created_at.desc(), LedgerEntry.id.desc())
        .offset(safe_page * page_size)
        .limit(page_size)
    )
    rows = (await session.execute(rows_stmt)).all()
    helper_map = await get_helper_names_map(session, shop_id)
    items = [
        ShopHistoryRow(
            entry_id=e.id,
            customer_id=e.customer_id,
            customer_name=cust_name,
            entry_type=e.entry_type,
            amount_santim=e.amount_santim,
            balance_after_santim=e.balance_after_santim,
            note=e.note,
            confirmation_status=e.confirmation_status,
            created_at=e.created_at,
            recorded_by_name=(
                helper_map.get(e.recorded_by_telegram_id)
                if e.recorded_by_telegram_id is not None
                else None
            ),
            is_opening_balance=bool(e.is_opening_balance),
        )
        for e, cust_name in rows
    ]
    return ShopHistoryPage(
        items=items,
        total_entries=total_entries,
        filtered_credit_santim=filtered_credit,
        filtered_paid_santim=filtered_paid,
        page=safe_page,
        page_size=page_size,
    )


async def get_dashboard_insights(
    session: AsyncSession,
    shop_id: int,
    now: datetime | None = None,
) -> DashboardInsights:
    ref_now = now if now is not None else datetime.now(timezone.utc)
    cutoff_7d = ref_now - timedelta(days=7)

    cust_agg = select(
        func.count(Customer.id),
        func.coalesce(
            func.sum(case((Customer.linked_telegram_id.is_not(None), 1), else_=0)),
            0,
        ),
        func.coalesce(
            func.sum(case((Customer.cached_balance_santim < 0, 1), else_=0)),
            0,
        ),
        func.coalesce(
            func.sum(
                case(
                    (
                        Customer.cached_balance_santim < 0,
                        -Customer.cached_balance_santim,
                    ),
                    else_=0,
                )
            ),
            0,
        ),
        func.coalesce(
            func.sum(
                case(
                    (
                        (Customer.cached_balance_santim > 0)
                        & (Customer.oldest_unpaid_at.is_not(None))
                        & (Customer.oldest_unpaid_at <= cutoff_7d),
                        1,
                    ),
                    else_=0,
                )
            ),
            0,
        ),
        func.coalesce(
            func.sum(
                case(
                    (
                        (Customer.cached_balance_santim > 0)
                        & (Customer.oldest_unpaid_at.is_not(None))
                        & (Customer.oldest_unpaid_at <= cutoff_7d),
                        Customer.cached_balance_santim,
                    ),
                    else_=0,
                )
            ),
            0,
        ),
    ).where(Customer.shop_id == shop_id)
    (
        total_custs,
        linked_custs,
        surplus_cnt,
        surplus_sum,
        overdue_cnt,
        overdue_sum,
    ) = (await session.execute(cust_agg)).one()

    disputed_stmt = (
        select(func.count(LedgerEntry.id))
        .where(
            LedgerEntry.shop_id == shop_id,
            LedgerEntry.is_voided.is_(False),
            LedgerEntry.confirmation_status == "disputed",
        )
    )
    disputed_cnt = int((await session.execute(disputed_stmt)).scalar_one() or 0)

    top_owes = await get_who_owes_me_page(
        session, shop_id, sort_by="amount", page=0, page_size=5, now=ref_now
    )
    recent_hist = await get_shop_history_page(
        session, shop_id, filter_type="all", page=0, page_size=8
    )

    return DashboardInsights(
        total_customers=int(total_custs or 0),
        linked_customers_count=int(linked_custs or 0),
        customer_credit_count=int(surplus_cnt or 0),
        customer_credit_total_santim=int(surplus_sum or 0),
        disputed_entries_count=disputed_cnt,
        overdue_7d_count=int(overdue_cnt or 0),
        overdue_7d_santim=int(overdue_sum or 0),
        top_debtors=top_owes.items,
        recent_entries=recent_hist.items,
    )
