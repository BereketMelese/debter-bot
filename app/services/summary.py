from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Customer, LedgerEntry, Shop, utcnow
from app.services.customers import get_shop_customer
from app.utils.ethiopian_cal import EAT_TZ, to_eat

REMINDER_COOLDOWN_HOURS = 12


class ReminderDomainError(ValueError):
    def __init__(self, i18n_key: str) -> None:
        super().__init__(i18n_key)
        self.i18n_key = i18n_key


@dataclass(frozen=True)
class DailySummaryStats:
    eat_date_iso: str
    reference_dt: datetime
    credit_today_santim: int
    credit_count: int
    payments_today_santim: int
    payment_count: int
    total_outstanding_santim: int
    debtors_count: int

    @property
    def has_activity_today(self) -> bool:
        return (self.credit_count + self.payment_count) > 0


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def eat_day_utc_bounds(ref_now: datetime | None = None) -> tuple[str, datetime, datetime, datetime]:
    """Return (eat_iso_date, start_utc, end_utc, eat_now) for the EAT calendar day."""
    now_utc = _ensure_utc(ref_now) if ref_now is not None else utcnow()
    eat_now = to_eat(now_utc)
    eat_date = eat_now.date()
    start_eat = datetime.combine(eat_date, time.min, tzinfo=EAT_TZ)
    end_eat = start_eat + timedelta(days=1)
    return (
        eat_date.isoformat(),
        start_eat.astimezone(timezone.utc),
        end_eat.astimezone(timezone.utc),
        eat_now,
    )


def check_customer_remindable(
    customer: Customer, now: datetime | None = None
) -> bool:
    """Validate customer owes > 0. Returns True if linked push cooldown allows sending now."""
    if customer.cached_balance_santim <= 0:
        raise ReminderDomainError("err_remind_nothing_owed")

    if customer.linked_telegram_id is None:
        return False

    if customer.last_reminded_at is None:
        return True

    ref_now = _ensure_utc(now) if now is not None else utcnow()
    last_utc = _ensure_utc(customer.last_reminded_at)
    return (ref_now - last_utc) >= timedelta(hours=REMINDER_COOLDOWN_HOURS)


async def mark_customer_reminded(
    session: AsyncSession,
    shop_id: int,
    customer_id: int,
    now: datetime | None = None,
) -> Customer | None:
    customer = await get_shop_customer(session, shop_id, customer_id)
    if customer is None:
        return None
    ref_now = _ensure_utc(now) if now is not None else utcnow()
    customer.last_reminded_at = ref_now
    customer.updated_at = ref_now
    await session.commit()
    await session.refresh(customer)
    return customer


async def compute_daily_summary(
    session: AsyncSession,
    shop_id: int,
    now: datetime | None = None,
) -> DailySummaryStats:
    eat_iso, start_utc, end_utc, eat_now = eat_day_utc_bounds(now)

    entry_stmt = select(
        func.coalesce(
            func.sum(
                case(
                    (
                        (LedgerEntry.entry_type == "credit")
                        & LedgerEntry.is_opening_balance.is_(False),
                        LedgerEntry.amount_santim,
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
                        (LedgerEntry.entry_type == "credit")
                        & LedgerEntry.is_opening_balance.is_(False),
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
                    (LedgerEntry.entry_type == "payment", LedgerEntry.amount_santim),
                    else_=0,
                )
            ),
            0,
        ),
        func.coalesce(
            func.sum(case((LedgerEntry.entry_type == "payment", 1), else_=0)),
            0,
        ),
    ).where(
        LedgerEntry.shop_id == shop_id,
        LedgerEntry.is_voided.is_(False),
        LedgerEntry.created_at >= start_utc,
        LedgerEntry.created_at < end_utc,
    )
    cr_sum, cr_cnt, pay_sum, pay_cnt = (await session.execute(entry_stmt)).one()

    debt_stmt = select(
        func.count(Customer.id),
        func.coalesce(func.sum(Customer.cached_balance_santim), 0),
    ).where(
        Customer.shop_id == shop_id,
        Customer.cached_balance_santim > 0,
    )
    debtors_cnt, total_owed = (await session.execute(debt_stmt)).one()

    return DailySummaryStats(
        eat_date_iso=eat_iso,
        reference_dt=eat_now,
        credit_today_santim=int(cr_sum or 0),
        credit_count=int(cr_cnt or 0),
        payments_today_santim=int(pay_sum or 0),
        payment_count=int(pay_cnt or 0),
        total_outstanding_santim=int(total_owed or 0),
        debtors_count=int(debtors_cnt or 0),
    )


async def find_shops_due_for_daily_summary(
    session: AsyncSession, now: datetime | None = None
) -> list[Shop]:
    eat_iso, _, _, eat_now = eat_day_utc_bounds(now)
    current_minutes = eat_now.hour * 60 + eat_now.minute

    stmt = select(Shop).where(
        Shop.daily_summary_enabled.is_(True),
        (Shop.last_summary_eat_date.is_(None))
        | (Shop.last_summary_eat_date != eat_iso),
    )
    candidates = list((await session.execute(stmt)).scalars().all())
    return [
        shop
        for shop in candidates
        if (shop.summary_hour_eat * 60 + shop.summary_minute_eat) <= current_minutes
    ]


async def toggle_shop_daily_summary(
    session: AsyncSession, shop_id: int
) -> Shop | None:
    shop = await session.get(Shop, shop_id)
    if shop is None:
        return None
    shop.daily_summary_enabled = not shop.daily_summary_enabled
    shop.updated_at = utcnow()
    await session.commit()
    await session.refresh(shop)
    return shop
