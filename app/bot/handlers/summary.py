import asyncio
from datetime import datetime
import html
import logging
from typing import Callable

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.types import BufferedInputFile, CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.bot.handlers.onboarding import render_settings_panel_text, safe_edit_text
from app.bot.keyboards.onboarding import (
    cancel_inline_keyboard,
    settings_inline_keyboard,
)
from app.config import Settings
from app.db.models import Customer, Shop, TelegramUser, utcnow
from app.i18n import DEFAULT_LANG, I18nCatalog, catalog
from app.services.customers import get_shop_customer
from app.services.export import generate_shop_ledger_csv_bytes
from app.services.summary import (
    DailySummaryStats,
    ReminderDomainError,
    check_customer_remindable,
    compute_daily_summary,
    find_shops_due_for_daily_summary,
    mark_customer_reminded,
    toggle_shop_daily_summary,
)
from app.utils.ethiopian_cal import format_date_for_lang
from app.utils.money import format_etb

logger = logging.getLogger(__name__)
SCHEDULER_POLL_SECONDS = 30


def render_daily_summary_text(
    shop: Shop,
    stats: DailySummaryStats,
    lang: str,
    t: Callable[..., str],
) -> str:
    return t(
        "daily_summary_card",
        shop_name=shop.name,
        date=format_date_for_lang(stats.reference_dt, lang),
        credit_today=format_etb(stats.credit_today_santim),
        credit_count=stats.credit_count,
        payments_today=format_etb(stats.payments_today_santim),
        payment_count=stats.payment_count,
        total_outstanding=format_etb(stats.total_outstanding_santim),
        debtors_count=stats.debtors_count,
        currency=t("currency_etb"),
    )


def _render_manual_reminder_html(
    intro_text: str,
    shop: Shop,
    customer: Customer,
    lang: str,
    t: Callable[..., str],
) -> str:
    oldest_dt = customer.oldest_unpaid_at or utcnow()
    oldest_str = format_date_for_lang(oldest_dt, lang)
    body = t(
        "share_reminder_body",
        name=customer.display_name,
        shop_name=shop.name,
        amount=format_etb(customer.cached_balance_santim),
        oldest_date=oldest_str,
    )
    return f"{html.escape(intro_text)}\n\n<code>{html.escape(body)}</code>"


async def cb_send_reminder(
    callback: CallbackQuery,
    bot: Bot,
    session: AsyncSession,
    db_shop: Shop | None,
    lang: str,
    i18n: I18nCatalog,
    t: Callable[..., str],
) -> None:
    if db_shop is None or callback.data is None:
        await callback.answer(t("cb_already_processed"))
        return

    raw_id = callback.data.rsplit(":", 1)[-1]
    customer = (
        await get_shop_customer(session, db_shop.id, int(raw_id))
        if raw_id.isdigit()
        else None
    )
    if customer is None:
        await callback.answer(t("err_customer_not_found"), show_alert=True)
        return

    try:
        can_push_now = check_customer_remindable(customer)
    except ReminderDomainError as exc:
        await callback.answer(t(exc.i18n_key), show_alert=True)
        return

    msg = callback.message if isinstance(callback.message, Message) else None

    # Case 1: Unlinked customer -> immediately output ready-to-copy/forward reminder text
    if customer.linked_telegram_id is None:
        await callback.answer()
        if msg is not None:
            intro = t("owner_reminder_unlinked_intro", name=customer.display_name)
            await msg.answer(
                _render_manual_reminder_html(intro, db_shop, customer, lang, t),
                parse_mode="HTML",
            )
        return

    # Case 2: Linked customer within 12-hour push cooldown -> prevent spam & provide copyable fallback
    if not can_push_now:
        await callback.answer()
        if msg is not None:
            intro = t("owner_reminder_cooldown_intro", name=customer.display_name)
            await msg.answer(
                _render_manual_reminder_html(intro, db_shop, customer, lang, t),
                parse_mode="HTML",
            )
        return

    # Case 3: Linked customer ready for 1-tap polite Telegram reminder
    cust_tg_id = customer.linked_telegram_id
    tg_user = await session.get(TelegramUser, cust_tg_id)
    cust_lang = tg_user.language if tg_user is not None else DEFAULT_LANG
    cust_t = i18n.translator(cust_lang)
    oldest_dt = customer.oldest_unpaid_at or utcnow()

    reminder_text = cust_t(
        "customer_polite_reminder_msg",
        name=customer.display_name,
        shop_name=db_shop.name,
        amount=format_etb(customer.cached_balance_santim),
        currency=cust_t("currency_etb"),
        oldest_date=format_date_for_lang(oldest_dt, cust_lang),
    )

    try:
        await bot.send_message(chat_id=cust_tg_id, text=reminder_text)
    except TelegramForbiddenError:
        customer.linked_telegram_id = None
        customer.linked_at = None
        await session.commit()
        logger.warning(
            "Linked customer blocked bot during reminder; auto-unlinked (shop_id=%s, customer_id=%s)",
            db_shop.id,
            customer.id,
        )
        await callback.answer()
        if msg is not None:
            intro = t("owner_reminder_blocked_intro")
            await msg.answer(
                _render_manual_reminder_html(intro, db_shop, customer, lang, t),
                parse_mode="HTML",
            )
        return

    await mark_customer_reminded(session, db_shop.id, customer.id)
    logger.info(
        "Polite payment reminder sent to linked customer (shop_id=%s, customer_id=%s)",
        db_shop.id,
        customer.id,
    )
    await callback.answer(
        t("owner_reminder_sent_toast", name=customer.display_name),
        show_alert=True,
    )


async def cb_todays_summary(
    callback: CallbackQuery,
    session: AsyncSession,
    db_shop: Shop | None,
    lang: str,
    t: Callable[..., str],
) -> None:
    if db_shop is None:
        await callback.answer(t("cb_already_processed"))
        return

    stats = await compute_daily_summary(session, db_shop.id)
    text = render_daily_summary_text(db_shop, stats, lang=lang, t=t)
    msg = callback.message if isinstance(callback.message, Message) else None
    await safe_edit_text(
        msg,
        text=text,
        reply_markup=cancel_inline_keyboard(t, callback_data="cust:list:0"),
    )
    await callback.answer()


async def cb_toggle_daily_summary(
    callback: CallbackQuery,
    session: AsyncSession,
    db_shop: Shop | None,
    is_shop_owner: bool,
    settings: Settings,
    t: Callable[..., str],
) -> None:
    if db_shop is None:
        await callback.answer(t("cb_already_processed"))
        return
    if not is_shop_owner:
        await callback.answer(t("err_owner_only_action"), show_alert=True)
        return

    updated_shop = await toggle_shop_daily_summary(session, db_shop.id)
    if updated_shop is None:
        await callback.answer(t("cb_already_processed"))
        return

    msg = callback.message if isinstance(callback.message, Message) else None
    await safe_edit_text(
        msg,
        text=render_settings_panel_text(updated_shop, t),
        reply_markup=settings_inline_keyboard(
            t, updated_shop.daily_summary_enabled, settings.webapp_public_url
        ),
    )
    await callback.answer(t("cb_summary_toggled"))


async def cb_export_ledger_csv(
    callback: CallbackQuery,
    bot: Bot,
    session: AsyncSession,
    db_shop: Shop | None,
    is_shop_owner: bool,
    lang: str,
    t: Callable[..., str],
) -> None:
    if db_shop is None:
        await callback.answer(t("cb_already_processed"))
        return
    if not is_shop_owner:
        await callback.answer(t("err_owner_only_action"), show_alert=True)
        return

    now_dt = utcnow()
    filename, csv_bytes = await generate_shop_ledger_csv_bytes(
        session, db_shop, lang=lang, t=t, now=now_dt
    )
    await bot.send_document(
        chat_id=callback.from_user.id,
        document=BufferedInputFile(csv_bytes, filename=filename),
        caption=t(
            "export_csv_caption",
            shop_name=db_shop.name,
            date=format_date_for_lang(now_dt, lang),
        ),
    )
    await callback.answer(t("cb_export_sent_toast"), show_alert=True)


async def run_daily_summary_tick(
    bot: Bot,
    session_factory: async_sessionmaker[AsyncSession],
    i18n: I18nCatalog = catalog,
    now: datetime | None = None,
) -> int:
    """Evaluate shops due for their 20:30 EAT daily summary. Sends only on active days."""
    sent_count = 0
    async with session_factory() as session:
        due_shops = await find_shops_due_for_daily_summary(session, now=now)
        for shop in due_shops:
            stats = await compute_daily_summary(session, shop.id, now=now)
            # Mark evaluated for this EAT calendar day so we never spam or re-evaluate every tick
            shop.last_summary_eat_date = stats.eat_date_iso
            await session.commit()

            if not stats.has_activity_today:
                continue

            owner_user = await session.get(TelegramUser, shop.owner_telegram_id)
            owner_lang = (
                owner_user.language if owner_user is not None else DEFAULT_LANG
            )
            owner_t = i18n.translator(owner_lang)
            summary_msg = render_daily_summary_text(
                shop, stats, lang=owner_lang, t=owner_t
            )
            try:
                await bot.send_message(
                    chat_id=shop.owner_telegram_id,
                    text=summary_msg,
                )
                sent_count += 1
                logger.info(
                    "Sent scheduled daily summary (shop_id=%s, eat_date=%s)",
                    shop.id,
                    stats.eat_date_iso,
                )
            except (TelegramForbiddenError, TelegramBadRequest):
                logger.warning(
                    "Could not deliver scheduled daily summary (shop_id=%s)",
                    shop.id,
                )
    return sent_count


async def daily_summary_scheduler_loop(
    bot: Bot,
    session_factory: async_sessionmaker[AsyncSession],
    i18n: I18nCatalog = catalog,
    poll_seconds: int = SCHEDULER_POLL_SECONDS,
) -> None:
    while True:
        try:
            await run_daily_summary_tick(bot, session_factory, i18n=i18n)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Unexpected error in daily summary scheduler tick")
        await asyncio.sleep(poll_seconds)


def build_summary_router() -> Router:
    router = Router(name="summary")
    router.callback_query.register(
        cb_send_reminder, F.data.startswith("rem:send:")
    )
    router.callback_query.register(cb_todays_summary, F.data == "sum:today")
    router.callback_query.register(
        cb_toggle_daily_summary, F.data == "st:toggle_summary"
    )
    router.callback_query.register(
        cb_export_ledger_csv, F.data == "st:export_csv"
    )
    return router
