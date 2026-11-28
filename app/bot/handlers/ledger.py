import html
import logging
import secrets
from typing import Callable

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.handlers.onboarding import (
    ALL_MAIN_MENU_BTNS,
    BTN_RECORD_CREDIT,
    BTN_RECORD_PAYMENT,
    safe_edit_text,
)
from app.bot.handlers.optin import (
    notify_linked_customer_on_entry,
    notify_linked_customer_on_undo,
)
from app.bot.keyboards.customers import format_balance_parts
from app.bot.keyboards.ledger import (
    confirm_overpayment_keyboard,
    credit_note_keyboard,
    ledger_customer_picker_keyboard,
    ledger_empty_customers_keyboard,
    ledger_search_picker_keyboard,
    payment_amount_keyboard,
    saved_receipt_keyboard,
    undone_receipt_keyboard,
)
from app.bot.keyboards.onboarding import cancel_inline_keyboard, language_keyboard
from app.bot.states import LedgerStates, OnboardingStates
from app.db.models import Customer, LedgerEntry, Shop
from app.i18n import I18nCatalog
from app.services.customers import get_shop_customer, search_customers
from app.services.ledger import (
    LedgerDomainError,
    get_shop_entry,
    list_customers_for_entry,
    record_ledger_entry,
    undo_ledger_entry,
)
from app.utils.ethiopian_cal import format_date_for_lang
from app.utils.money import (
    MoneyParseError,
    format_etb,
    parse_amount_and_note,
    sanitize_note,
)

logger = logging.getLogger(__name__)


def _new_nonce() -> str:
    return secrets.token_hex(6)


def _render_receipt_text(
    entry: LedgerEntry,
    customer: Customer,
    lang: str,
    t: Callable[..., str],
    notif_status: str = "",
) -> str:
    date_str = format_date_for_lang(entry.created_at, lang)
    amount_str = format_etb(entry.amount_santim)
    bal_label, bal_amount = format_balance_parts(customer.cached_balance_santim, t)
    note_line = t("receipt_note_line", note=entry.note) if entry.note else ""
    key = (
        "credit_saved_receipt"
        if entry.entry_type == "credit"
        else "payment_saved_receipt"
    )
    base = t(
        key,
        date=date_str,
        name=customer.display_name,
        amount=amount_str,
        currency=t("currency_etb"),
        note_line=note_line,
        balance_label=bal_label,
        balance_amount=bal_amount,
    )
    if notif_status == "notified":
        return base + t("owner_receipt_notified_suffix")
    if notif_status == "blocked":
        return base + t("owner_receipt_blocked_fallback")
    return base


def _render_shareable_customer_text(
    shop: Shop,
    entry: LedgerEntry,
    customer: Customer,
    lang: str,
    t: Callable[..., str],
) -> str:
    date_str = format_date_for_lang(entry.created_at, lang)
    amount_str = format_etb(entry.amount_santim)
    bal_label, bal_amount = format_balance_parts(customer.cached_balance_santim, t)
    note_part = t("share_note_part", note=entry.note) if entry.note else ""
    body_key = (
        "share_credit_body"
        if entry.entry_type == "credit"
        else "share_payment_body"
    )
    body = t(
        body_key,
        name=customer.display_name,
        shop_name=shop.name,
        date=date_str,
        amount=amount_str,
        note_part=note_part,
        balance_label=bal_label,
        balance_amount=bal_amount,
    )
    return f"{html.escape(t('share_receipt_intro'))}\n\n<code>{html.escape(body)}</code>"


async def _open_picker(
    session: AsyncSession,
    shop_id: int,
    entry_type: str,
    page: int,
    t: Callable[..., str],
) -> tuple[str, object]:
    items, total, safe_page = await list_customers_for_entry(
        session, shop_id, entry_type=entry_type, page=page
    )
    if total == 0:
        return t("ledger_no_customers"), ledger_empty_customers_keyboard(t)

    header_key = (
        "pick_customer_credit"
        if entry_type == "credit"
        else "pick_customer_payment"
    )
    kb = ledger_customer_picker_keyboard(
        t, items, entry_type=entry_type, page=safe_page, total=total
    )
    return t(header_key), kb


async def msg_start_record_credit(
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

    text, kb = await _open_picker(session, db_shop.id, "credit", page=0, t=t)
    await state.set_state(LedgerStates.picking_customer_credit)
    await message.answer(text, reply_markup=kb)


async def msg_start_record_payment(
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

    text, kb = await _open_picker(session, db_shop.id, "payment", page=0, t=t)
    await state.set_state(LedgerStates.picking_customer_payment)
    await message.answer(text, reply_markup=kb)


async def cb_paginate_picker(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    db_shop: Shop | None,
    t: Callable[..., str],
) -> None:
    if db_shop is None or callback.data is None:
        await callback.answer(t("cb_already_processed"))
        return

    parts = callback.data.split(":")
    if len(parts) != 4 or parts[2] not in ("credit", "payment") or not parts[3].isdigit():
        await callback.answer(t("cb_already_processed"))
        return

    entry_type = parts[2]
    page = int(parts[3])
    await state.clear()
    await state.set_state(
        LedgerStates.picking_customer_credit
        if entry_type == "credit"
        else LedgerStates.picking_customer_payment
    )
    text, kb = await _open_picker(session, db_shop.id, entry_type, page=page, t=t)
    msg = callback.message if isinstance(callback.message, Message) else None
    await safe_edit_text(msg, text=text, reply_markup=kb)
    await callback.answer()


async def msg_picker_search(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    db_shop: Shop | None,
    t: Callable[..., str],
) -> None:
    if db_shop is None or message.text is None:
        return

    current_state = await state.get_state()
    entry_type = (
        "credit"
        if current_state == LedgerStates.picking_customer_credit.state
        else "payment"
    )
    query = message.text.strip()
    matches = await search_customers(session, db_shop.id, query)
    kb = ledger_search_picker_keyboard(t, matches, entry_type=entry_type)
    if not matches:
        await message.answer(t("customers_search_none", query=query), reply_markup=kb)
    else:
        await message.answer(
            t("customers_search_results", query=query, count=len(matches)),
            reply_markup=kb,
        )


async def cb_select_customer_for_credit(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    db_shop: Shop | None,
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

    await state.clear()
    await state.set_state(LedgerStates.waiting_credit_amount)
    await state.update_data(ledger_customer_id=customer.id)

    bal_label, bal_amount = format_balance_parts(customer.cached_balance_santim, t)
    msg = callback.message if isinstance(callback.message, Message) else None
    await safe_edit_text(
        msg,
        text=t(
            "ask_credit_amount",
            name=customer.display_name,
            balance_label=bal_label,
            balance_amount=bal_amount,
            currency=t("currency_etb"),
        ),
        reply_markup=cancel_inline_keyboard(t, callback_data="nav:cancel"),
    )
    await callback.answer()


async def msg_credit_amount_input(
    message: Message,
    bot: Bot,
    state: FSMContext,
    session: AsyncSession,
    db_shop: Shop | None,
    is_shop_owner: bool,
    lang: str,
    i18n: I18nCatalog,
    t: Callable[..., str],
) -> None:
    if db_shop is None:
        return
    if message.text is None:
        await message.answer(t("err_amount_invalid"))
        return

    try:
        amount_santim, inline_note = parse_amount_and_note(message.text)
    except MoneyParseError as exc:
        await message.answer(t(exc.i18n_key))
        return

    data = await state.get_data()
    cid = data.get("ledger_customer_id")
    if not isinstance(cid, int):
        await state.clear()
        return

    customer = await get_shop_customer(session, db_shop.id, cid)
    if customer is None:
        await state.clear()
        await message.answer(t("err_customer_not_found"))
        return

    if inline_note is not None:
        idem_key = f"msg_cr:{db_shop.id}:{message.message_id}"
        entry, updated_customer, created = await record_ledger_entry(
            session,
            shop_id=db_shop.id,
            customer_id=cid,
            entry_type="credit",
            amount_santim=amount_santim,
            idempotency_key=idem_key,
            note=inline_note,
            recorded_by_telegram_id=(
                message.from_user.id if message.from_user is not None else None
            ),
        )
        await state.clear()
        notif_status = (
            await notify_linked_customer_on_entry(
                bot, session, db_shop, entry, updated_customer, i18n
            )
            if created
            else ""
        )
        logger.info(
            "Credit entry recorded with inline note (shop_id=%s, entry_id=%s)",
            db_shop.id,
            entry.id,
        )
        await message.answer(
            _render_receipt_text(entry, updated_customer, lang, t, notif_status),
            reply_markup=saved_receipt_keyboard(
                t, entry.id, updated_customer.id, include_undo=is_shop_owner
            ),
        )
        return

    nonce = _new_nonce()
    await state.set_state(LedgerStates.waiting_credit_note)
    await state.update_data(
        ledger_customer_id=cid,
        pending_amount_santim=amount_santim,
        draft_nonce=nonce,
    )
    await message.answer(
        t(
            "ask_credit_note",
            amount=format_etb(amount_santim),
            currency=t("currency_etb"),
            name=customer.display_name,
        ),
        reply_markup=credit_note_keyboard(t, nonce),
    )


async def cb_save_credit_without_note(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
    session: AsyncSession,
    db_shop: Shop | None,
    is_shop_owner: bool,
    lang: str,
    i18n: I18nCatalog,
    t: Callable[..., str],
) -> None:
    if db_shop is None or callback.data is None:
        await callback.answer(t("cb_already_processed"))
        return

    nonce = callback.data.rsplit(":", 1)[-1]
    current_state = await state.get_state()
    data = await state.get_data()

    if (
        current_state != LedgerStates.waiting_credit_note.state
        or data.get("draft_nonce") != nonce
    ):
        await callback.answer(t("cb_already_processed"))
        return

    cid = data.get("ledger_customer_id")
    amount_santim = data.get("pending_amount_santim")
    if not isinstance(cid, int) or not isinstance(amount_santim, int):
        await state.clear()
        await callback.answer(t("cb_already_processed"))
        return

    is_opening_bal = callback.data.startswith("led:save_ob:")
    chosen_note = t("note_opening_balance") if is_opening_bal else None

    try:
        entry, customer, created = await record_ledger_entry(
            session,
            shop_id=db_shop.id,
            customer_id=cid,
            entry_type="credit",
            amount_santim=amount_santim,
            idempotency_key=f"btn_cr:{db_shop.id}:{cid}:{nonce}",
            note=chosen_note,
            recorded_by_telegram_id=(
                callback.from_user.id if callback.from_user is not None else None
            ),
            is_opening_balance=is_opening_bal,
        )
    except LedgerDomainError as exc:
        await state.clear()
        await callback.answer(t(exc.i18n_key), show_alert=True)
        return

    await state.clear()
    notif_status = (
        await notify_linked_customer_on_entry(
            bot, session, db_shop, entry, customer, i18n
        )
        if created
        else ""
    )
    logger.info(
        "Credit entry recorded without note (shop_id=%s, entry_id=%s)",
        db_shop.id,
        entry.id,
    )
    msg = callback.message if isinstance(callback.message, Message) else None
    await safe_edit_text(
        msg,
        text=_render_receipt_text(entry, customer, lang, t, notif_status),
        reply_markup=saved_receipt_keyboard(
            t, entry.id, customer.id, include_undo=is_shop_owner
        ),
    )
    await callback.answer()


async def msg_credit_note_input(
    message: Message,
    bot: Bot,
    state: FSMContext,
    session: AsyncSession,
    db_shop: Shop | None,
    is_shop_owner: bool,
    lang: str,
    i18n: I18nCatalog,
    t: Callable[..., str],
) -> None:
    if db_shop is None:
        return
    if message.text is None:
        await message.answer(t("err_note_too_long"))
        return

    try:
        clean_note = sanitize_note(message.text)
    except MoneyParseError as exc:
        await message.answer(t(exc.i18n_key))
        return

    data = await state.get_data()
    cid = data.get("ledger_customer_id")
    amount_santim = data.get("pending_amount_santim")
    nonce = data.get("draft_nonce")
    if (
        not isinstance(cid, int)
        or not isinstance(amount_santim, int)
        or not isinstance(nonce, str)
    ):
        await state.clear()
        return

    try:
        entry, customer, created = await record_ledger_entry(
            session,
            shop_id=db_shop.id,
            customer_id=cid,
            entry_type="credit",
            amount_santim=amount_santim,
            idempotency_key=f"note_cr:{db_shop.id}:{cid}:{nonce}",
            note=clean_note,
            recorded_by_telegram_id=(
                message.from_user.id if message.from_user is not None else None
            ),
        )
    except LedgerDomainError as exc:
        await state.clear()
        await message.answer(t(exc.i18n_key))
        return

    await state.clear()
    notif_status = (
        await notify_linked_customer_on_entry(
            bot, session, db_shop, entry, customer, i18n
        )
        if created
        else ""
    )
    logger.info(
        "Credit entry recorded with note (shop_id=%s, entry_id=%s)",
        db_shop.id,
        entry.id,
    )
    await message.answer(
        _render_receipt_text(entry, customer, lang, t, notif_status),
        reply_markup=saved_receipt_keyboard(
            t, entry.id, customer.id, include_undo=is_shop_owner
        ),
    )


async def cb_select_customer_for_payment(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    db_shop: Shop | None,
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

    nonce = _new_nonce()
    await state.clear()
    await state.set_state(LedgerStates.waiting_payment_amount)
    await state.update_data(ledger_customer_id=customer.id, draft_nonce=nonce)

    bal_label, bal_amount = format_balance_parts(customer.cached_balance_santim, t)
    msg = callback.message if isinstance(callback.message, Message) else None
    await safe_edit_text(
        msg,
        text=t(
            "ask_payment_amount",
            name=customer.display_name,
            balance_label=bal_label,
            balance_amount=bal_amount,
            currency=t("currency_etb"),
        ),
        reply_markup=payment_amount_keyboard(t, customer, nonce),
    )
    await callback.answer()


async def cb_pay_full_balance(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
    session: AsyncSession,
    db_shop: Shop | None,
    is_shop_owner: bool,
    lang: str,
    i18n: I18nCatalog,
    t: Callable[..., str],
) -> None:
    if db_shop is None or callback.data is None:
        await callback.answer(t("cb_already_processed"))
        return

    parts = callback.data.split(":")
    if len(parts) != 4 or not parts[2].isdigit():
        await callback.answer(t("cb_already_processed"))
        return

    cid = int(parts[2])
    nonce = parts[3]

    current_state = await state.get_state()
    data = await state.get_data()
    if (
        current_state != LedgerStates.waiting_payment_amount.state
        or data.get("draft_nonce") != nonce
        or data.get("ledger_customer_id") != cid
    ):
        await callback.answer(t("cb_already_processed"))
        return

    customer = await get_shop_customer(session, db_shop.id, cid)
    if customer is None:
        await state.clear()
        await callback.answer(t("err_customer_not_found"), show_alert=True)
        return
    if customer.cached_balance_santim <= 0:
        await state.clear()
        await callback.answer(t("cb_already_processed"))
        return

    full_owed = customer.cached_balance_santim
    entry, updated_customer, created = await record_ledger_entry(
        session,
        shop_id=db_shop.id,
        customer_id=cid,
        entry_type="payment",
        amount_santim=full_owed,
        idempotency_key=f"full_pay:{db_shop.id}:{cid}:{nonce}",
        note=None,
        recorded_by_telegram_id=(
            callback.from_user.id if callback.from_user is not None else None
        ),
    )
    await state.clear()
    notif_status = (
        await notify_linked_customer_on_entry(
            bot, session, db_shop, entry, updated_customer, i18n
        )
        if created
        else ""
    )
    logger.info(
        "Full payment recorded (shop_id=%s, entry_id=%s)", db_shop.id, entry.id
    )

    msg = callback.message if isinstance(callback.message, Message) else None
    await safe_edit_text(
        msg,
        text=_render_receipt_text(entry, updated_customer, lang, t, notif_status),
        reply_markup=saved_receipt_keyboard(
            t, entry.id, updated_customer.id, include_undo=is_shop_owner
        ),
    )
    await callback.answer()


async def msg_payment_amount_input(
    message: Message,
    bot: Bot,
    state: FSMContext,
    session: AsyncSession,
    db_shop: Shop | None,
    is_shop_owner: bool,
    lang: str,
    i18n: I18nCatalog,
    t: Callable[..., str],
) -> None:
    if db_shop is None:
        return
    if message.text is None:
        await message.answer(t("err_amount_invalid"))
        return

    try:
        amount_santim, inline_note = parse_amount_and_note(message.text)
    except MoneyParseError as exc:
        await message.answer(t(exc.i18n_key))
        return

    data = await state.get_data()
    cid = data.get("ledger_customer_id")
    if not isinstance(cid, int):
        await state.clear()
        return

    customer = await get_shop_customer(session, db_shop.id, cid)
    if customer is None:
        await state.clear()
        await message.answer(t("err_customer_not_found"))
        return

    current_owed = max(0, customer.cached_balance_santim)
    if amount_santim > current_owed:
        nonce = _new_nonce()
        resulting_credit_santim = abs(customer.cached_balance_santim - amount_santim)
        await state.set_state(LedgerStates.confirm_overpayment)
        await state.update_data(
            ledger_customer_id=cid,
            pending_amount_santim=amount_santim,
            pending_note=inline_note,
            draft_nonce=nonce,
        )
        await message.answer(
            t(
                "confirm_overpayment",
                name=customer.display_name,
                owed_amount=format_etb(current_owed),
                paid_amount=format_etb(amount_santim),
                surplus_amount=format_etb(resulting_credit_santim),
                currency=t("currency_etb"),
            ),
            reply_markup=confirm_overpayment_keyboard(t, nonce),
        )
        return

    entry, updated_customer, created = await record_ledger_entry(
        session,
        shop_id=db_shop.id,
        customer_id=cid,
        entry_type="payment",
        amount_santim=amount_santim,
        idempotency_key=f"msg_pay:{db_shop.id}:{message.message_id}",
        note=inline_note,
        recorded_by_telegram_id=(
            message.from_user.id if message.from_user is not None else None
        ),
    )
    await state.clear()
    notif_status = (
        await notify_linked_customer_on_entry(
            bot, session, db_shop, entry, updated_customer, i18n
        )
        if created
        else ""
    )
    logger.info(
        "Payment entry recorded (shop_id=%s, entry_id=%s)", db_shop.id, entry.id
    )
    await message.answer(
        _render_receipt_text(entry, updated_customer, lang, t, notif_status),
        reply_markup=saved_receipt_keyboard(
            t, entry.id, updated_customer.id, include_undo=is_shop_owner
        ),
    )


async def cb_confirm_overpayment(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
    session: AsyncSession,
    db_shop: Shop | None,
    is_shop_owner: bool,
    lang: str,
    i18n: I18nCatalog,
    t: Callable[..., str],
) -> None:
    if db_shop is None or callback.data is None:
        await callback.answer(t("cb_already_processed"))
        return

    nonce = callback.data.rsplit(":", 1)[-1]
    current_state = await state.get_state()
    data = await state.get_data()

    if (
        current_state != LedgerStates.confirm_overpayment.state
        or data.get("draft_nonce") != nonce
    ):
        await callback.answer(t("cb_already_processed"))
        return

    cid = data.get("ledger_customer_id")
    amount_santim = data.get("pending_amount_santim")
    note = data.get("pending_note")
    if not isinstance(cid, int) or not isinstance(amount_santim, int):
        await state.clear()
        await callback.answer(t("cb_already_processed"))
        return

    try:
        entry, updated_customer, created = await record_ledger_entry(
            session,
            shop_id=db_shop.id,
            customer_id=cid,
            entry_type="payment",
            amount_santim=amount_santim,
            idempotency_key=f"ovp_pay:{db_shop.id}:{cid}:{nonce}",
            note=note if isinstance(note, str) else None,
            recorded_by_telegram_id=(
                callback.from_user.id if callback.from_user is not None else None
            ),
        )
    except LedgerDomainError as exc:
        await state.clear()
        await callback.answer(t(exc.i18n_key), show_alert=True)
        return

    await state.clear()
    notif_status = (
        await notify_linked_customer_on_entry(
            bot, session, db_shop, entry, updated_customer, i18n
        )
        if created
        else ""
    )
    logger.info(
        "Overpayment entry confirmed and recorded (shop_id=%s, entry_id=%s)",
        db_shop.id,
        entry.id,
    )
    msg = callback.message if isinstance(callback.message, Message) else None
    await safe_edit_text(
        msg,
        text=_render_receipt_text(entry, updated_customer, lang, t, notif_status),
        reply_markup=saved_receipt_keyboard(
            t, entry.id, updated_customer.id, include_undo=is_shop_owner
        ),
    )
    await callback.answer()


async def cb_undo_entry(
    callback: CallbackQuery,
    bot: Bot,
    session: AsyncSession,
    db_shop: Shop | None,
    is_shop_owner: bool,
    lang: str,
    i18n: I18nCatalog,
    t: Callable[..., str],
) -> None:
    if db_shop is None or callback.data is None:
        await callback.answer(t("cb_already_processed"))
        return
    if not is_shop_owner:
        await callback.answer(t("err_owner_only_action"), show_alert=True)
        return

    raw_id = callback.data.rsplit(":", 1)[-1]
    if not raw_id.isdigit():
        await callback.answer(t("err_entry_not_found"))
        return

    entry_id = int(raw_id)
    msg = callback.message if isinstance(callback.message, Message) else None

    try:
        entry, customer = await undo_ledger_entry(session, db_shop.id, entry_id)
    except LedgerDomainError as exc:
        if exc.i18n_key == "err_undo_expired":
            pair = await get_shop_entry(session, db_shop.id, entry_id)
            if pair is not None and msg is not None:
                e_obj, c_obj = pair
                await safe_edit_text(
                    msg,
                    text=_render_receipt_text(e_obj, c_obj, lang, t),
                    reply_markup=saved_receipt_keyboard(
                        t, e_obj.id, c_obj.id, include_undo=False
                    ),
                )
            await callback.answer(t("err_undo_expired"), show_alert=True)
            return
        await callback.answer(t(exc.i18n_key))
        return

    await notify_linked_customer_on_undo(
        bot, session, db_shop, entry, customer, i18n
    )
    logger.info("Ledger entry undone (shop_id=%s, entry_id=%s)", db_shop.id, entry.id)
    bal_label, bal_amount = format_balance_parts(customer.cached_balance_santim, t)
    await safe_edit_text(
        msg,
        text=t(
            "entry_undone_receipt",
            name=customer.display_name,
            amount=format_etb(entry.amount_santim),
            currency=t("currency_etb"),
            balance_label=bal_label,
            balance_amount=bal_amount,
        ),
        reply_markup=undone_receipt_keyboard(t, customer.id),
    )
    await callback.answer()


async def cb_share_receipt_text(
    callback: CallbackQuery,
    session: AsyncSession,
    db_shop: Shop | None,
    lang: str,
    t: Callable[..., str],
) -> None:
    if db_shop is None or callback.data is None:
        await callback.answer(t("cb_already_processed"))
        return

    raw_id = callback.data.rsplit(":", 1)[-1]
    pair = (
        await get_shop_entry(session, db_shop.id, int(raw_id))
        if raw_id.isdigit()
        else None
    )
    if pair is None or pair[0].is_voided:
        await callback.answer(t("err_entry_not_found"), show_alert=True)
        return

    entry, customer = pair
    msg = callback.message if isinstance(callback.message, Message) else None
    await callback.answer()
    if msg is not None:
        await msg.answer(
            _render_shareable_customer_text(db_shop, entry, customer, lang, t),
            parse_mode="HTML",
        )


def build_ledger_router() -> Router:
    router = Router(name="ledger")

    router.message.register(msg_start_record_credit, F.text.in_(BTN_RECORD_CREDIT))
    router.message.register(msg_start_record_payment, F.text.in_(BTN_RECORD_PAYMENT))

    router.callback_query.register(cb_paginate_picker, F.data.startswith("led:pick:"))
    router.callback_query.register(
        cb_select_customer_for_credit, F.data.startswith("led:credit:")
    )
    router.callback_query.register(
        cb_select_customer_for_payment, F.data.startswith("led:pay:")
    )
    router.callback_query.register(
        cb_save_credit_without_note,
        F.data.startswith(("led:save_cr:", "led:save_ob:")),
    )
    router.callback_query.register(
        cb_pay_full_balance, F.data.startswith("led:pay_full:")
    )
    router.callback_query.register(
        cb_confirm_overpayment, F.data.startswith("led:overpay_yes:")
    )
    router.callback_query.register(cb_undo_entry, F.data.startswith("led:undo:"))
    router.callback_query.register(
        cb_share_receipt_text, F.data.startswith("led:share:")
    )

    router.message.register(
        msg_picker_search,
        LedgerStates.picking_customer_credit,
        ~F.text.in_(ALL_MAIN_MENU_BTNS),
    )
    router.message.register(
        msg_picker_search,
        LedgerStates.picking_customer_payment,
        ~F.text.in_(ALL_MAIN_MENU_BTNS),
    )
    router.message.register(
        msg_credit_amount_input,
        LedgerStates.waiting_credit_amount,
        ~F.text.in_(ALL_MAIN_MENU_BTNS),
    )
    router.message.register(
        msg_credit_note_input,
        LedgerStates.waiting_credit_note,
        ~F.text.in_(ALL_MAIN_MENU_BTNS),
    )
    router.message.register(
        msg_payment_amount_input,
        LedgerStates.waiting_payment_amount,
        ~F.text.in_(ALL_MAIN_MENU_BTNS),
    )
    return router
