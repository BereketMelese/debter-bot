import csv
from datetime import datetime, timezone
import io
from typing import Callable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Customer, LedgerEntry, Shop
from app.utils.ethiopian_cal import format_date_for_lang, format_time_eat, to_eat
from app.utils.money import format_etb

UTF8_BOM = "\ufeff"
_DANGEROUS_CSV_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def sanitize_csv_text(value: str | None) -> str:
    """Prevent spreadsheet formula injection (=, +, -, @) and preserve leading '+' on phones."""
    if not value:
        return ""
    cleaned = value.replace("\r\n", " ").replace("\n", " ").strip()
    if cleaned.startswith(_DANGEROUS_CSV_PREFIXES):
        return f"'{cleaned}"
    return cleaned


async def generate_shop_ledger_csv_bytes(
    session: AsyncSession,
    shop: Shop,
    lang: str,
    t: Callable[..., str],
    now: datetime | None = None,
) -> tuple[str, bytes]:
    """Build an Excel-friendly UTF-8-BOM CSV of all customer balances and chronological entries."""
    ref_now = now if now is not None else datetime.now(timezone.utc)
    eat_date_iso = to_eat(ref_now).date().isoformat()
    filename = f"debter_{shop.id}_{eat_date_iso}.csv"

    cust_stmt = (
        select(Customer)
        .where(Customer.shop_id == shop.id)
        .order_by(Customer.cached_balance_santim.desc(), Customer.normalized_name.asc())
    )
    customers = list((await session.execute(cust_stmt)).scalars().all())
    cust_by_id = {c.id: c for c in customers}

    entry_stmt = (
        select(LedgerEntry)
        .where(
            LedgerEntry.shop_id == shop.id,
            LedgerEntry.is_voided.is_(False),
        )
        .order_by(LedgerEntry.created_at.asc(), LedgerEntry.id.asc())
    )
    entries = list((await session.execute(entry_stmt)).scalars().all())

    # Compute exact chronological running balance per customer
    running_by_cust: dict[int, int] = {}
    enriched_entries: list[tuple[LedgerEntry, int]] = []
    for e in entries:
        prev = running_by_cust.get(e.customer_id, 0)
        nxt = prev + e.amount_santim if e.entry_type == "credit" else prev - e.amount_santim
        running_by_cust[e.customer_id] = nxt
        enriched_entries.append((e, nxt))

    total_owed_santim = sum(
        c.cached_balance_santim for c in customers if c.cached_balance_santim > 0
    )
    debtors_count = sum(1 for c in customers if c.cached_balance_santim > 0)

    buf = io.StringIO()
    buf.write(UTF8_BOM)
    writer = csv.writer(buf, lineterminator="\r\n")

    # Section 0: Shop Header
    writer.writerow([t("csv_shop_label"), sanitize_csv_text(shop.name)])
    writer.writerow([t("csv_export_date_label"), format_date_for_lang(ref_now, lang)])
    writer.writerow(
        [
            t("wa_kpi_total_owed"),
            f"{format_etb(total_owed_santim)} {t('currency_etb')}",
            f"({debtors_count})",
        ]
    )
    writer.writerow([])

    # Section 1: Customer Balances Summary
    writer.writerow([f"=== {t('csv_section_customers')} ==="])
    writer.writerow(
        [
            t("wa_col_customer"),
            t("csv_col_phone"),
            t("csv_col_telegram_link"),
            t("wa_col_status"),
            f"{t('wa_col_balance')} ({t('currency_etb')})",
        ]
    )
    for c in customers:
        if c.cached_balance_santim > 0:
            bal_status = t("label_owed")
            bal_str = format_etb(c.cached_balance_santim)
        elif c.cached_balance_santim < 0:
            bal_status = t("label_credit_surplus")
            bal_str = format_etb(abs(c.cached_balance_santim))
        else:
            bal_status = t("wa_settled_zero")
            bal_str = "0"

        writer.writerow(
            [
                sanitize_csv_text(c.display_name),
                sanitize_csv_text(c.phone) if c.phone else "",
                t("link_status_linked")
                if c.linked_telegram_id is not None
                else t("link_status_unlinked"),
                bal_status,
                bal_str,
            ]
        )

    writer.writerow([])

    # Section 2: Full Itemized Transaction Ledger (Newest First)
    writer.writerow([f"=== {t('csv_section_ledger')} ==="])
    writer.writerow(
        [
            t("wa_col_date"),
            t("csv_col_time_eat"),
            t("wa_col_customer"),
            t("wa_col_item"),
            f"{t('wa_col_credit')} ({t('currency_etb')})",
            f"{t('wa_col_paid')} ({t('currency_etb')})",
            f"{t('wa_col_balance')} ({t('currency_etb')})",
            t("wa_col_status"),
        ]
    )

    for e, run_santim in reversed(enriched_entries):
        cust = cust_by_id.get(e.customer_id)
        cust_name = cust.display_name if cust else f"#{e.customer_id}"
        is_cr = e.entry_type == "credit"
        item_desc = (
            sanitize_csv_text(e.note)
            if e.note
            else (
                t("wa_default_credit_item")
                if is_cr
                else t("wa_default_payment_item")
            )
        )
        if run_santim > 0:
            run_str = f"{t('label_owed')} {format_etb(run_santim)}"
        elif run_santim < 0:
            run_str = f"{t('label_credit_surplus')} {format_etb(abs(run_santim))}"
        else:
            run_str = "0"

        writer.writerow(
            [
                format_date_for_lang(e.created_at, lang),
                format_time_eat(e.created_at),
                sanitize_csv_text(cust_name),
                item_desc,
                format_etb(e.amount_santim) if is_cr else "",
                format_etb(e.amount_santim) if not is_cr else "",
                run_str,
                e.confirmation_status,
            ]
        )

    return filename, buf.getvalue().encode("utf-8")
