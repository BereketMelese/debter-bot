from typing import Callable

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.handlers.onboarding import (
    BTN_WHO_OWES,
    safe_edit_text,
)
from app.bot.keyboards.customers import customer_card_keyboard, format_balance_parts
from app.bot.keyboards.lists import who_owes_keyboard
from app.bot.keyboards.onboarding import language_keyboard
from app.bot.states import CustomerStates, OnboardingStates
from app.db.models import Shop
from app.i18n import I18nCatalog
from app.services.lists import (
    CustomerLedgerPage,
    WhoOwesPage,
    get_customer_ledger_page,
    get_who_owes_me_page,
)
from app.utils.ethiopian_cal import format_date_for_lang
from app.utils.money import format_etb


def render_customer_ledger_view(
    ledger_page: CustomerLedgerPage,
    lang: str,
    t: Callable[..., str],
    hist_cb_prefix: str | None = None,
    back_cb: str = "cust:list:0",
    back_label_key: str = "btn_back_customers",
    is_shop_owner: bool = True,
) -> tuple[str, InlineKeyboardMarkup]:
    customer = ledger_page.customer
    is_linked = customer.linked_telegram_id is not None
    link_status = (
        t("link_status_linked") if is_linked else t("link_status_unlinked")
    )
    bal_label, bal_amount = format_balance_parts(customer.cached_balance_santim, t)
    phone_display = customer.phone if customer.phone else t("phone_none")
    currency = t("currency_etb")

    header = t(
        "customer_ledger_header",
        name=customer.display_name,
        link_status=link_status,
        phone=phone_display,
        balance_label=bal_label,
        balance_amount=bal_amount,
        currency=currency,
        total_credit=format_etb(ledger_page.total_credit_santim),
        total_paid=format_etb(ledger_page.total_paid_santim),
    )

    if ledger_page.total_entries == 0:
        body = f"{header}\n\n{t('customer_ledger_empty')}"
    else:
        total_pages = max(
            1,
            (ledger_page.total_entries + ledger_page.page_size - 1)
            // ledger_page.page_size,
        )
        lines: list[str] = [
            t(
                "customer_ledger_history_title",
                page=ledger_page.page + 1,
                total_pages=total_pages,
            )
        ]
        for item in ledger_page.items:
            date_str = format_date_for_lang(item.created_at, lang)
            note_part = t("share_note_part", note=item.note) if item.note else ""
            if item.recorded_by_name:
                by_tag = t("recorded_by_helper_tag", name=item.recorded_by_name)
                note_part = f"{note_part} ({by_tag})" if note_part else f" ({by_tag})"
            if item.confirmation_status == "confirmed":
                status_badge = " ✅"
            elif item.confirmation_status == "disputed":
                status_badge = " ⚠️"
            else:
                status_badge = ""

            run_label, run_amount = format_balance_parts(item.running_balance_santim, t)
            line_key = (
                "ledger_line_credit"
                if item.entry_type == "credit"
                else "ledger_line_payment"
            )
            lines.append(
                t(
                    line_key,
                    date=date_str,
                    amount=format_etb(item.amount_santim),
                    currency=currency,
                    note_part=note_part,
                    status_badge=status_badge,
                    run_label=run_label,
                    run_amount=run_amount,
                )
            )
        body = f"{header}\n\n" + "\n".join(lines)

    kb = customer_card_keyboard(
        t,
        customer_id=customer.id,
        is_linked=is_linked,
        owes_money=(customer.cached_balance_santim > 0),
        hist_page=ledger_page.page,
        total_entries=ledger_page.total_entries,
        page_size=ledger_page.page_size,
        hist_cb_prefix=hist_cb_prefix,
        back_cb=back_cb,
        back_label_key=back_label_key,
        is_shop_owner=is_shop_owner,
    )
    return body, kb


def render_who_owes_view(
    page_data: WhoOwesPage, t: Callable[..., str]
) -> tuple[str, InlineKeyboardMarkup | None]:
    if page_data.total_debtors == 0:
        return t("who_owes_empty"), None

    header_key = (
        "who_owes_header_age"
        if page_data.sort_by == "age"
        else "who_owes_header_amount"
    )
    text = t(
        header_key,
        count=page_data.total_debtors,
        total_owed=format_etb(page_data.total_owed_santim),
        currency=t("currency_etb"),
    )
    kb = who_owes_keyboard(t, page_data)
    return text, kb


async def msg_open_who_owes(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    db_shop: Shop | None,
    i18n: I18nCatalog,
    t: Callable[..., str],
) -> None:
    await state.clear()
    if db_shop is None:
        await state.set_state(OnboardingStates.waiting_language)
        await message.answer(
            t("welcome_choose_lang"), reply_markup=language_keyboard(i18n)
        )
        return

    page_data = await get_who_owes_me_page(
        session, db_shop.id, sort_by="amount", page=0
    )
    text, kb = render_who_owes_view(page_data, t)
    await message.answer(text, reply_markup=kb)


async def cb_who_owes_list(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    db_shop: Shop | None,
    t: Callable[..., str],
) -> None:
    if db_shop is None or callback.data is None:
        await callback.answer(t("cb_already_processed"))
        return

    # Format: owes:list:{sort}:{page}
    parts = callback.data.split(":")
    if len(parts) != 4 or parts[2] not in ("amount", "age") or not parts[3].isdigit():
        await callback.answer(t("cb_already_processed"))
        return

    sort_by = parts[2]
    page = int(parts[3])
    await state.clear()

    page_data = await get_who_owes_me_page(
        session, db_shop.id, sort_by=sort_by, page=page
    )
    text, kb = render_who_owes_view(page_data, t)
    msg = callback.message if isinstance(callback.message, Message) else None
    await safe_edit_text(msg, text=text, reply_markup=kb)
    await callback.answer()


async def cb_open_debtor_ledger(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    db_shop: Shop | None,
    is_shop_owner: bool,
    lang: str,
    t: Callable[..., str],
) -> None:
    if db_shop is None or callback.data is None:
        await callback.answer(t("cb_already_processed"))
        return

    # Format: owes:cust:{customer_id}:{sort}:{owes_page}:{hist_page}
    parts = callback.data.split(":")
    if (
        len(parts) != 6
        or not parts[2].isdigit()
        or parts[3] not in ("amount", "age")
        or not parts[4].isdigit()
        or not parts[5].isdigit()
    ):
        await callback.answer(t("cb_already_processed"))
        return

    cid = int(parts[2])
    sort_by = parts[3]
    owes_page = int(parts[4])
    hist_page = int(parts[5])

    ledger_page = await get_customer_ledger_page(
        session, db_shop.id, cid, page=hist_page
    )
    if ledger_page is None:
        await callback.answer(t("err_customer_not_found"), show_alert=True)
        return

    await state.clear()
    text, kb = render_customer_ledger_view(
        ledger_page,
        lang=lang,
        t=t,
        hist_cb_prefix=f"owes:cust:{cid}:{sort_by}:{owes_page}",
        back_cb=f"owes:list:{sort_by}:{owes_page}",
        back_label_key="btn_back_who_owes",
        is_shop_owner=is_shop_owner,
    )
    msg = callback.message if isinstance(callback.message, Message) else None
    await safe_edit_text(msg, text=text, reply_markup=kb)
    await callback.answer()


async def cb_customer_history_page(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    db_shop: Shop | None,
    is_shop_owner: bool,
    lang: str,
    t: Callable[..., str],
) -> None:
    if db_shop is None or callback.data is None:
        await callback.answer(t("cb_already_processed"))
        return

    # Format: cust:hist:{customer_id}:{hist_page}
    parts = callback.data.split(":")
    if len(parts) != 4 or not parts[2].isdigit() or not parts[3].isdigit():
        await callback.answer(t("cb_already_processed"))
        return

    cid = int(parts[2])
    hist_page = int(parts[3])
    ledger_page = await get_customer_ledger_page(
        session, db_shop.id, cid, page=hist_page
    )
    if ledger_page is None:
        await callback.answer(t("err_customer_not_found"), show_alert=True)
        return

    await state.clear()
    await state.set_state(CustomerStates.browsing_customers)
    text, kb = render_customer_ledger_view(
        ledger_page, lang=lang, t=t, is_shop_owner=is_shop_owner
    )
    msg = callback.message if isinstance(callback.message, Message) else None
    await safe_edit_text(msg, text=text, reply_markup=kb)
    await callback.answer()


def build_lists_router() -> Router:
    router = Router(name="lists")
    router.message.register(msg_open_who_owes, F.text.in_(BTN_WHO_OWES))
    router.callback_query.register(cb_who_owes_list, F.data.startswith("owes:list:"))
    router.callback_query.register(
        cb_open_debtor_ledger, F.data.startswith("owes:cust:")
    )
    router.callback_query.register(
        cb_customer_history_page, F.data.startswith("cust:hist:")
    )
    return router
