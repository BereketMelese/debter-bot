import html
import logging
from typing import Callable

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.fsm.context import FSMContext
from aiogram.types import BufferedInputFile, CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.handlers.lists import render_customer_ledger_view
from app.bot.keyboards.customers import format_balance_parts
from app.bot.keyboards.onboarding import (
    customer_only_reply_keyboard,
    home_reply_keyboard,
)
from app.bot.keyboards.optin import (
    confirm_self_unlink_keyboard,
    customer_entry_confirm_keyboard,
    customer_optin_keyboard,
    customer_tab_detail_keyboard,
    linked_manage_keyboard,
    my_tabs_list_keyboard,
    owner_dispute_alert_keyboard,
)
from app.config import Settings
from app.db.models import Customer, LedgerEntry, Shop, TelegramUser
from app.i18n import DEFAULT_LANG, I18nCatalog, catalog
from app.services.customers import get_shop_customer
from app.services.lists import get_customer_ledger_page
from app.services.onboarding import upsert_user_language
from app.services.optin import (
    InvitePreview,
    OptInDomainError,
    accept_customer_invite,
    count_linked_shops_for_user,
    generate_customer_invite_token,
    get_linked_tab_for_user,
    list_linked_tabs_for_user,
    mark_entry_confirmed_or_disputed,
    resolve_invite_token,
    unlink_customer_by_owner,
    unlink_customer_self,
    void_disputed_entry_by_owner,
)
from app.utils.ethiopian_cal import format_date_for_lang
from app.utils.money import format_etb
from app.utils.qr import generate_qr_png_bytes

logger = logging.getLogger(__name__)

BTN_MY_TABS = catalog.all_variants("btn_my_tabs")
BTN_CUSTOMER_LANG = catalog.all_variants("btn_customer_lang")


async def _safe_edit(
    message: Message | None, text: str, reply_markup: object = None
) -> None:
    if message is None:
        return
    try:
        await message.edit_text(text=text, reply_markup=reply_markup)
    except TelegramBadRequest as exc:
        if "message is not modified" not in str(exc).lower():
            raise


def _render_optin_prompt_text(
    preview: InvitePreview, t: Callable[..., str]
) -> str:
    bal_label, bal_amount = format_balance_parts(
        preview.customer.cached_balance_santim, t
    )
    return t(
        "customer_optin_prompt",
        shop_name=preview.shop.name,
        customer_name=preview.customer.display_name,
        balance_label=bal_label,
        balance_amount=bal_amount,
        currency=t("currency_etb"),
    )


def _render_customer_notif_body(
    shop: Shop,
    entry: LedgerEntry,
    customer: Customer,
    cust_lang: str,
    cust_t: Callable[..., str],
) -> str:
    date_str = format_date_for_lang(entry.created_at, cust_lang)
    note_line = cust_t("receipt_note_line", note=entry.note) if entry.note else ""
    bal_label, bal_amount = format_balance_parts(
        customer.cached_balance_santim, cust_t
    )
    key = (
        "cust_notif_credit"
        if entry.entry_type == "credit"
        else "cust_notif_payment"
    )
    return cust_t(
        key,
        shop_name=shop.name,
        date=date_str,
        amount=format_etb(entry.amount_santim),
        currency=cust_t("currency_etb"),
        note_line=note_line,
        balance_label=bal_label,
        balance_amount=bal_amount,
    )


async def notify_linked_customer_on_entry(
    bot: Bot,
    session: AsyncSession,
    shop: Shop,
    entry: LedgerEntry,
    customer: Customer,
    i18n: I18nCatalog,
) -> str:
    """Send live confirmation message to linked customer. Returns '', 'notified', or 'blocked'."""
    if customer.linked_telegram_id is None:
        return ""

    cust_tg_id = customer.linked_telegram_id
    tg_user = await session.get(TelegramUser, cust_tg_id)
    cust_lang = tg_user.language if tg_user is not None else DEFAULT_LANG
    cust_t = i18n.translator(cust_lang)

    body = _render_customer_notif_body(shop, entry, customer, cust_lang, cust_t)
    kb = customer_entry_confirm_keyboard(cust_t, entry.id)

    try:
        sent = await bot.send_message(
            chat_id=cust_tg_id, text=body, reply_markup=kb
        )
        entry.customer_notif_msg_id = sent.message_id
        await session.commit()
        return "notified"
    except TelegramForbiddenError:
        # Graceful degradation: customer blocked bot -> unlink & downgrade entry
        customer.linked_telegram_id = None
        customer.linked_at = None
        entry.confirmation_status = "unlinked"
        await session.commit()
        logger.warning(
            "Linked customer blocked bot; auto-unlinked (shop_id=%s, customer_id=%s)",
            shop.id,
            customer.id,
        )
        return "blocked"
    except TelegramBadRequest:
        logger.warning(
            "Could not deliver Telegram notification to customer (shop_id=%s, customer_id=%s)",
            shop.id,
            customer.id,
        )
        return ""


async def notify_linked_customer_on_undo(
    bot: Bot,
    session: AsyncSession,
    shop: Shop,
    entry: LedgerEntry,
    customer: Customer,
    i18n: I18nCatalog,
) -> None:
    if customer.linked_telegram_id is None:
        return

    cust_tg_id = customer.linked_telegram_id
    tg_user = await session.get(TelegramUser, cust_tg_id)
    cust_lang = tg_user.language if tg_user is not None else DEFAULT_LANG
    cust_t = i18n.translator(cust_lang)

    if entry.customer_notif_msg_id is not None:
        try:
            await bot.edit_message_reply_markup(
                chat_id=cust_tg_id,
                message_id=entry.customer_notif_msg_id,
                reply_markup=None,
            )
        except (TelegramBadRequest, TelegramForbiddenError):
            pass

    bal_label, bal_amount = format_balance_parts(
        customer.cached_balance_santim, cust_t
    )
    try:
        await bot.send_message(
            chat_id=cust_tg_id,
            text=cust_t(
                "cust_notif_undone",
                shop_name=shop.name,
                amount=format_etb(entry.amount_santim),
                currency=cust_t("currency_etb"),
                balance_label=bal_label,
                balance_amount=bal_amount,
            ),
        )
    except (TelegramBadRequest, TelegramForbiddenError):
        pass


async def handle_deep_link_invite(
    message: Message,
    token: str,
    session: AsyncSession,
    lang: str,
    t: Callable[..., str],
) -> None:
    if message.from_user is None:
        return
    try:
        preview = await resolve_invite_token(
            session, token=token, viewer_telegram_id=message.from_user.id
        )
    except OptInDomainError as exc:
        await message.answer(t(exc.i18n_key))
        return

    await message.answer(
        _render_optin_prompt_text(preview, t),
        reply_markup=customer_optin_keyboard(t, token, current_lang=lang),
    )


async def send_customer_my_tabs_message(
    message: Message,
    session: AsyncSession,
    user_id: int,
    db_shop: Shop | None,
    t: Callable[..., str],
) -> None:
    tabs = await list_linked_tabs_for_user(session, user_id)
    reply_kb = (
        home_reply_keyboard(t, include_my_tabs=len(tabs) > 0)
        if db_shop is not None
        else customer_only_reply_keyboard(t)
    )
    if not tabs:
        await message.answer(t("my_tabs_empty"), reply_markup=reply_kb)
        return

    await message.answer(
        t("my_tabs_header", count=len(tabs)),
        reply_markup=my_tabs_list_keyboard(t, tabs),
    )


async def _send_invite_qr_to_owner(
    bot: Bot,
    target_message: Message,
    session: AsyncSession,
    shop: Shop,
    customer: Customer,
    t: Callable[..., str],
) -> None:
    token = await generate_customer_invite_token(session, shop.id, customer.id)
    me = await bot.get_me()
    bot_username = me.username or "debter_bot"
    deep_link = f"https://t.me/{bot_username}?start=inv_{token}"

    snippet = t(
        "invite_forward_snippet",
        name=customer.display_name,
        shop_name=shop.name,
        deep_link=deep_link,
    )
    caption = t(
        "invite_qr_caption",
        name=html.escape(customer.display_name),
        invite_text=f"<code>{html.escape(snippet)}</code>",
    )
    png_bytes = generate_qr_png_bytes(deep_link)
    photo = BufferedInputFile(png_bytes, filename=f"invite_{customer.id}.png")
    await target_message.answer_photo(
        photo=photo,
        caption=caption,
        parse_mode="HTML",
    )


async def cb_owner_invite_or_manage(
    callback: CallbackQuery,
    bot: Bot,
    session: AsyncSession,
    db_shop: Shop | None,
    is_shop_owner: bool,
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

    msg = callback.message if isinstance(callback.message, Message) else None
    if customer.linked_telegram_id is not None:
        if not is_shop_owner:
            await callback.answer(t("err_owner_only_action"), show_alert=True)
            return
        await _safe_edit(
            msg,
            text=t("linked_manage_text", name=customer.display_name),
            reply_markup=linked_manage_keyboard(t, customer.id),
        )
        await callback.answer()
        return

    await callback.answer()
    if msg is not None:
        await _send_invite_qr_to_owner(bot, msg, session, db_shop, customer, t)


async def cb_owner_regenerate_invite(
    callback: CallbackQuery,
    bot: Bot,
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

    msg = callback.message if isinstance(callback.message, Message) else None
    await callback.answer()
    if msg is not None:
        await _send_invite_qr_to_owner(bot, msg, session, db_shop, customer, t)


async def cb_owner_unlink_customer(
    callback: CallbackQuery,
    session: AsyncSession,
    db_shop: Shop | None,
    is_shop_owner: bool,
    lang: str,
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
        await callback.answer(t("err_customer_not_found"))
        return

    cid = int(raw_id)
    res = await unlink_customer_by_owner(session, db_shop.id, cid)
    if res is None:
        await callback.answer(t("err_customer_not_found"), show_alert=True)
        return

    customer, _ = res
    ledger_page = await get_customer_ledger_page(session, db_shop.id, cid, page=0)
    msg = callback.message if isinstance(callback.message, Message) else None
    if ledger_page is not None:
        text, kb = render_customer_ledger_view(ledger_page, lang=lang, t=t)
        await _safe_edit(
            msg,
            text=f"{t('owner_unlinked_customer_done', name=customer.display_name)}\n\n{text}",
            reply_markup=kb,
        )
    await callback.answer()


async def cb_optin_switch_lang(
    callback: CallbackQuery,
    session: AsyncSession,
    i18n: I18nCatalog,
    t: Callable[..., str],
) -> None:
    if callback.from_user is None or callback.data is None:
        return

    # Format: opt:lang:{next_lang}:{token}
    parts = callback.data.split(":", 3)
    if len(parts) != 4:
        await callback.answer(t("cb_already_processed"))
        return

    next_lang, token = parts[2], parts[3]
    await upsert_user_language(session, callback.from_user.id, next_lang)
    new_t = i18n.translator(next_lang)

    try:
        preview = await resolve_invite_token(
            session, token=token, viewer_telegram_id=callback.from_user.id
        )
    except OptInDomainError as exc:
        await callback.answer(new_t(exc.i18n_key), show_alert=True)
        return

    msg = callback.message if isinstance(callback.message, Message) else None
    await _safe_edit(
        msg,
        text=_render_optin_prompt_text(preview, new_t),
        reply_markup=customer_optin_keyboard(new_t, token, current_lang=next_lang),
    )
    await callback.answer(new_t("cb_language_updated"))


async def cb_optin_accept(
    callback: CallbackQuery,
    bot: Bot,
    session: AsyncSession,
    db_shop: Shop | None,
    settings: Settings,
    i18n: I18nCatalog,
    t: Callable[..., str],
) -> None:
    if callback.from_user is None or callback.data is None:
        return

    token = callback.data.split(":", 2)[-1]
    try:
        linked = await accept_customer_invite(
            session,
            token=token,
            customer_telegram_id=callback.from_user.id,
            privacy_version=settings.privacy_version,
        )
    except OptInDomainError as exc:
        await callback.answer(t(exc.i18n_key), show_alert=True)
        return

    customer, shop = linked.customer, linked.shop
    logger.info(
        "Customer opted in via deep link (shop_id=%s, customer_id=%s)",
        shop.id,
        customer.id,
    )

    msg = callback.message if isinstance(callback.message, Message) else None
    if msg is not None:
        try:
            await msg.edit_reply_markup(reply_markup=None)
        except TelegramBadRequest:
            pass

    bal_label, bal_amount = format_balance_parts(customer.cached_balance_santim, t)
    reply_kb = (
        home_reply_keyboard(t, include_my_tabs=True)
        if db_shop is not None
        else customer_only_reply_keyboard(t)
    )
    await callback.answer()
    if msg is not None:
        await msg.answer(
            t(
                "customer_optin_success",
                shop_name=shop.name,
                balance_label=bal_label,
                balance_amount=bal_amount,
                currency=t("currency_etb"),
            ),
            reply_markup=reply_kb,
        )

    # Notify shop owner in their own preferred language
    owner_user = await session.get(TelegramUser, shop.owner_telegram_id)
    owner_lang = owner_user.language if owner_user is not None else DEFAULT_LANG
    owner_t = i18n.translator(owner_lang)
    try:
        await bot.send_message(
            chat_id=shop.owner_telegram_id,
            text=owner_t("owner_notified_customer_linked", name=customer.display_name),
        )
    except (TelegramBadRequest, TelegramForbiddenError):
        pass


async def cb_customer_confirm_or_dispute_entry(
    callback: CallbackQuery,
    bot: Bot,
    session: AsyncSession,
    lang: str,
    i18n: I18nCatalog,
    t: Callable[..., str],
) -> None:
    if callback.from_user is None or callback.data is None:
        return

    parts = callback.data.split(":")
    if len(parts) != 3 or parts[1] not in ("cf", "dp") or not parts[2].isdigit():
        await callback.answer(t("cb_already_processed"))
        return

    decision = "confirmed" if parts[1] == "cf" else "disputed"
    entry_id = int(parts[2])

    try:
        entry, customer, shop = await mark_entry_confirmed_or_disputed(
            session,
            customer_telegram_id=callback.from_user.id,
            entry_id=entry_id,
            decision=decision,
        )
    except OptInDomainError as exc:
        await callback.answer(
            t(exc.i18n_key),
            show_alert=(exc.i18n_key != "cb_already_processed"),
        )
        return

    base_body = _render_customer_notif_body(shop, entry, customer, lang, t)
    suffix = (
        t("cust_notif_confirmed_suffix")
        if decision == "confirmed"
        else t("cust_notif_disputed_suffix")
    )
    msg = callback.message if isinstance(callback.message, Message) else None
    await _safe_edit(msg, text=base_body + suffix, reply_markup=None)
    await callback.answer()

    if decision == "disputed":
        logger.info(
            "Entry flagged as disputed by customer (shop_id=%s, entry_id=%s)",
            shop.id,
            entry.id,
        )
        owner_user = await session.get(TelegramUser, shop.owner_telegram_id)
        owner_lang = owner_user.language if owner_user is not None else DEFAULT_LANG
        owner_t = i18n.translator(owner_lang)

        type_label = (
            owner_t("label_owed")
            if entry.entry_type == "credit"
            else owner_t("label_paid")
        )
        note_part = owner_t("share_note_part", note=entry.note) if entry.note else ""
        bal_label, bal_amount = format_balance_parts(
            customer.cached_balance_santim, owner_t
        )
        alert_text = owner_t(
            "owner_dispute_alert",
            name=customer.display_name,
            date=format_date_for_lang(entry.created_at, owner_lang),
            type_label=type_label,
            amount=format_etb(entry.amount_santim),
            currency=owner_t("currency_etb"),
            note_part=note_part,
            balance_label=bal_label,
            balance_amount=bal_amount,
        )
        try:
            await bot.send_message(
                chat_id=shop.owner_telegram_id,
                text=alert_text,
                reply_markup=owner_dispute_alert_keyboard(
                    owner_t, entry.id, customer.id
                ),
            )
        except (TelegramBadRequest, TelegramForbiddenError):
            pass


async def cb_owner_void_disputed_entry(
    callback: CallbackQuery,
    bot: Bot,
    session: AsyncSession,
    db_shop: Shop | None,
    is_shop_owner: bool,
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

    try:
        entry, customer = await void_disputed_entry_by_owner(
            session, db_shop.id, int(raw_id)
        )
    except OptInDomainError as exc:
        await callback.answer(t(exc.i18n_key))
        return

    logger.info(
        "Disputed entry voided by shop owner (shop_id=%s, entry_id=%s)",
        db_shop.id,
        entry.id,
    )
    bal_label, bal_amount = format_balance_parts(customer.cached_balance_santim, t)
    msg = callback.message if isinstance(callback.message, Message) else None
    await _safe_edit(
        msg,
        text=t(
            "disputed_entry_voided_owner",
            name=customer.display_name,
            amount=format_etb(entry.amount_santim),
            currency=t("currency_etb"),
            balance_label=bal_label,
            balance_amount=bal_amount,
        ),
        reply_markup=None,
    )
    await callback.answer()

    if customer.linked_telegram_id is not None:
        cust_user = await session.get(TelegramUser, customer.linked_telegram_id)
        cust_lang = cust_user.language if cust_user is not None else DEFAULT_LANG
        cust_t = i18n.translator(cust_lang)
        c_label, c_amount = format_balance_parts(
            customer.cached_balance_santim, cust_t
        )
        try:
            await bot.send_message(
                chat_id=customer.linked_telegram_id,
                text=cust_t(
                    "cust_notif_dispute_voided",
                    shop_name=db_shop.name,
                    amount=format_etb(entry.amount_santim),
                    currency=cust_t("currency_etb"),
                    balance_label=c_label,
                    balance_amount=c_amount,
                ),
            )
        except (TelegramBadRequest, TelegramForbiddenError):
            pass


async def msg_open_my_tabs(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    db_shop: Shop | None,
    t: Callable[..., str],
) -> None:
    if message.from_user is None:
        return
    await state.clear()
    await send_customer_my_tabs_message(
        message, session, message.from_user.id, db_shop, t
    )


async def msg_customer_toggle_language(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    db_shop: Shop | None,
    lang: str,
    i18n: I18nCatalog,
) -> None:
    if message.from_user is None:
        return
    await state.clear()
    next_lang = "en" if lang == "am" else "am"
    await upsert_user_language(session, message.from_user.id, next_lang)
    new_t = i18n.translator(next_lang)
    tabs_count = await count_linked_shops_for_user(session, message.from_user.id)
    reply_kb = (
        home_reply_keyboard(new_t, include_my_tabs=tabs_count > 0)
        if db_shop is not None
        else customer_only_reply_keyboard(new_t)
    )
    await message.answer(new_t("cb_language_updated"), reply_markup=reply_kb)


async def cb_my_tabs_list(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    t: Callable[..., str],
) -> None:
    if callback.from_user is None:
        return
    await state.clear()
    tabs = await list_linked_tabs_for_user(session, callback.from_user.id)
    msg = callback.message if isinstance(callback.message, Message) else None
    if not tabs:
        await _safe_edit(msg, text=t("my_tabs_empty"), reply_markup=None)
    else:
        await _safe_edit(
            msg,
            text=t("my_tabs_header", count=len(tabs)),
            reply_markup=my_tabs_list_keyboard(t, tabs),
        )
    await callback.answer()


async def cb_open_customer_tab_detail(
    callback: CallbackQuery,
    session: AsyncSession,
    lang: str,
    t: Callable[..., str],
) -> None:
    if callback.from_user is None or callback.data is None:
        return

    # Format: opt:tab:{customer_id}:{page}
    parts = callback.data.split(":")
    if len(parts) != 4 or not parts[2].isdigit() or not parts[3].isdigit():
        await callback.answer(t("cb_already_processed"))
        return

    cid = int(parts[2])
    page = int(parts[3])
    tab = await get_linked_tab_for_user(session, callback.from_user.id, cid)
    if tab is None:
        await callback.answer(t("err_customer_not_found"), show_alert=True)
        return

    ledger_page = await get_customer_ledger_page(
        session, tab.shop.id, tab.customer.id, page=page
    )
    if ledger_page is None:
        await callback.answer(t("err_customer_not_found"), show_alert=True)
        return

    currency = t("currency_etb")
    bal_label, bal_amount = format_balance_parts(
        tab.customer.cached_balance_santim, t
    )
    header = t(
        "customer_tab_detail_header",
        shop_name=tab.shop.name,
        customer_name=tab.customer.display_name,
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
        lines = [
            t(
                "customer_ledger_history_title",
                page=ledger_page.page + 1,
                total_pages=total_pages,
            )
        ]
        for item in ledger_page.items:
            date_str = format_date_for_lang(item.created_at, lang)
            note_part = t("share_note_part", note=item.note) if item.note else ""
            badge = (
                " ✅"
                if item.confirmation_status == "confirmed"
                else (" ⚠️" if item.confirmation_status == "disputed" else "")
            )
            run_label, run_amount = format_balance_parts(
                item.running_balance_santim, t
            )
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
                    status_badge=badge,
                    run_label=run_label,
                    run_amount=run_amount,
                )
            )
        body = f"{header}\n\n" + "\n".join(lines)

    kb = customer_tab_detail_keyboard(
        t,
        customer_id=tab.customer.id,
        page=ledger_page.page,
        total_entries=ledger_page.total_entries,
        page_size=ledger_page.page_size,
    )
    msg = callback.message if isinstance(callback.message, Message) else None
    await _safe_edit(msg, text=body, reply_markup=kb)
    await callback.answer()


async def cb_ask_self_unlink(
    callback: CallbackQuery,
    session: AsyncSession,
    t: Callable[..., str],
) -> None:
    if callback.from_user is None or callback.data is None:
        return

    raw_id = callback.data.rsplit(":", 1)[-1]
    tab = (
        await get_linked_tab_for_user(session, callback.from_user.id, int(raw_id))
        if raw_id.isdigit()
        else None
    )
    if tab is None:
        await callback.answer(t("err_customer_not_found"), show_alert=True)
        return

    msg = callback.message if isinstance(callback.message, Message) else None
    await _safe_edit(
        msg,
        text=t("confirm_unlink_self", shop_name=tab.shop.name),
        reply_markup=confirm_self_unlink_keyboard(t, tab.customer.id),
    )
    await callback.answer()


async def cb_confirm_self_unlink(
    callback: CallbackQuery,
    bot: Bot,
    session: AsyncSession,
    db_shop: Shop | None,
    i18n: I18nCatalog,
    t: Callable[..., str],
) -> None:
    if callback.from_user is None or callback.data is None:
        return

    raw_id = callback.data.rsplit(":", 1)[-1]
    if not raw_id.isdigit():
        await callback.answer(t("cb_already_processed"))
        return

    unlinked = await unlink_customer_self(session, callback.from_user.id, int(raw_id))
    if unlinked is None:
        await callback.answer(t("cb_already_processed"))
        return

    logger.info(
        "Customer unlinked themselves (shop_id=%s, customer_id=%s)",
        unlinked.shop.id,
        unlinked.customer.id,
    )
    remaining_tabs = await count_linked_shops_for_user(session, callback.from_user.id)
    msg = callback.message if isinstance(callback.message, Message) else None
    await _safe_edit(
        msg,
        text=t("customer_unlinked_done", shop_name=unlinked.shop.name),
        reply_markup=None,
    )
    await callback.answer()

    if db_shop is not None and msg is not None and remaining_tabs == 0:
        # Refresh owner's reply keyboard to hide My Tabs once 0 linked tabs remain
        await msg.answer(
            t("home_dashboard", shop_name=db_shop.name),
            reply_markup=home_reply_keyboard(t, include_my_tabs=False),
        )

    # Inform shop owner
    owner_user = await session.get(TelegramUser, unlinked.shop.owner_telegram_id)
    owner_lang = owner_user.language if owner_user is not None else DEFAULT_LANG
    owner_t = i18n.translator(owner_lang)
    try:
        await bot.send_message(
            chat_id=unlinked.shop.owner_telegram_id,
            text=owner_t(
                "owner_notified_customer_unlinked",
                name=unlinked.customer.display_name,
            ),
        )
    except (TelegramBadRequest, TelegramForbiddenError):
        pass


def build_optin_router() -> Router:
    router = Router(name="optin")
    router.message.register(msg_open_my_tabs, F.text.in_(BTN_MY_TABS))
    router.message.register(
        msg_customer_toggle_language, F.text.in_(BTN_CUSTOMER_LANG)
    )
    router.callback_query.register(
        cb_owner_invite_or_manage, F.data.startswith("opt:invite:")
    )
    router.callback_query.register(
        cb_owner_regenerate_invite, F.data.startswith("opt:regen:")
    )
    router.callback_query.register(
        cb_owner_unlink_customer, F.data.startswith("opt:own_unlink:")
    )
    router.callback_query.register(
        cb_optin_switch_lang, F.data.startswith("opt:lang:")
    )
    router.callback_query.register(cb_optin_accept, F.data.startswith("opt:accept:"))
    router.callback_query.register(
        cb_customer_confirm_or_dispute_entry,
        F.data.startswith(("opt:cf:", "opt:dp:")),
    )
    router.callback_query.register(
        cb_owner_void_disputed_entry, F.data.startswith("opt:void_dp:")
    )
    router.callback_query.register(cb_my_tabs_list, F.data == "opt:tabs")
    router.callback_query.register(
        cb_open_customer_tab_detail, F.data.startswith("opt:tab:")
    )
    router.callback_query.register(
        cb_ask_self_unlink, F.data.startswith("opt:unlink_ask:")
    )
    router.callback_query.register(
        cb_confirm_self_unlink, F.data.startswith("opt:unlink_yes:")
    )
    return router
