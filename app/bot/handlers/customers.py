import logging
from typing import Callable

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.handlers.lists import render_customer_ledger_view
from app.bot.handlers.onboarding import (
    ALL_MAIN_MENU_BTNS,
    BTN_CUSTOMERS_SETTINGS,
    safe_clear_markup,
    safe_edit_text,
)
from app.bot.keyboards.customers import (
    confirm_delete_keyboard,
    customer_card_keyboard,
    customers_hub_keyboard,
    duplicate_name_keyboard,
    edit_customer_menu_keyboard,
    edit_phone_keyboard,
    format_balance_parts,
    search_results_keyboard,
    skip_phone_keyboard,
)
from app.bot.keyboards.onboarding import cancel_inline_keyboard, language_keyboard
from app.bot.states import CustomerStates, OnboardingStates
from app.config import Settings
from app.db.models import Customer, Shop
from app.i18n import I18nCatalog
from app.services.lists import get_customer_ledger_page
from app.services.customers import (
    CustomerValidationError,
    create_customer,
    delete_customer,
    find_duplicate_customer,
    get_shop_customer,
    list_customers_page,
    search_customers,
    update_customer_name,
    update_customer_phone,
    validate_customer_name,
    validate_customer_phone,
)

logger = logging.getLogger(__name__)


def _render_customer_card_text(customer: Customer, t: Callable[..., str]) -> str:
    bal_label, bal_amount = format_balance_parts(customer.cached_balance_santim, t)
    phone_display = customer.phone if customer.phone else t("phone_none")
    return t(
        "customer_card",
        name=customer.display_name,
        phone=phone_display,
        balance_label=bal_label,
        balance_amount=bal_amount,
        currency=t("currency_etb"),
    )


async def _build_customers_list_view(
    session: AsyncSession,
    shop_id: int,
    page: int,
    t: Callable[..., str],
    public_https_url: str = "",
) -> tuple[str, object]:
    items, total, safe_page = await list_customers_page(session, shop_id, page=page)
    kb = customers_hub_keyboard(
        t,
        items,
        page=safe_page,
        total=total,
        public_https_url=public_https_url,
    )
    text = (
        t("customers_empty")
        if total == 0
        else t("customers_list_header", total=total)
    )
    return text, kb


async def msg_open_customers_hub(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    db_shop: Shop | None,
    settings: Settings,
    i18n: I18nCatalog,
    t: Callable[..., str],
) -> None:
    await state.clear()
    if db_shop is None:
        await state.set_state(OnboardingStates.waiting_language)
        await message.answer(
            t("welcome_choose_lang"),
            reply_markup=language_keyboard(i18n),
        )
        return

    text, kb = await _build_customers_list_view(
        session,
        db_shop.id,
        page=0,
        t=t,
        public_https_url=settings.webapp_public_url,
    )
    await state.set_state(CustomerStates.browsing_customers)
    await message.answer(text, reply_markup=kb)


async def cb_customers_list(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    db_shop: Shop | None,
    t: Callable[..., str],
) -> None:
    if db_shop is None or callback.data is None:
        await callback.answer(t("cb_already_processed"))
        return

    raw_page = callback.data.rsplit(":", 1)[-1]
    page = int(raw_page) if raw_page.isdigit() else 0

    await state.clear()
    await state.set_state(CustomerStates.browsing_customers)
    text, kb = await _build_customers_list_view(session, db_shop.id, page=page, t=t)

    msg = callback.message if isinstance(callback.message, Message) else None
    await safe_edit_text(msg, text=text, reply_markup=kb)
    await callback.answer()


async def msg_search_customers(
    message: Message,
    session: AsyncSession,
    db_shop: Shop | None,
    t: Callable[..., str],
) -> None:
    if db_shop is None or message.text is None:
        return

    query = message.text.strip()
    matches = await search_customers(session, db_shop.id, query)
    kb = search_results_keyboard(t, matches)
    if not matches:
        await message.answer(t("customers_search_none", query=query), reply_markup=kb)
    else:
        await message.answer(
            t("customers_search_results", query=query, count=len(matches)),
            reply_markup=kb,
        )


async def cb_start_add_customer(
    callback: CallbackQuery,
    state: FSMContext,
    db_shop: Shop | None,
    t: Callable[..., str],
) -> None:
    if db_shop is None:
        await callback.answer(t("cb_already_processed"))
        return

    current_state = await state.get_state()
    if current_state == CustomerStates.waiting_name.state:
        await callback.answer(t("cb_already_processed"))
        return

    await state.clear()
    await state.set_state(CustomerStates.waiting_name)
    msg = callback.message if isinstance(callback.message, Message) else None
    await safe_edit_text(
        msg,
        text=t("ask_customer_name"),
        reply_markup=cancel_inline_keyboard(t, callback_data="cust:list:0"),
    )
    await callback.answer()


async def msg_new_customer_name(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    db_shop: Shop | None,
    t: Callable[..., str],
) -> None:
    if db_shop is None:
        return
    if message.text is None:
        await message.answer(t("err_customer_name_non_text"))
        return

    try:
        clean_display, norm_name = validate_customer_name(message.text)
    except CustomerValidationError as exc:
        await message.answer(t(exc.i18n_key))
        return

    duplicate = await find_duplicate_customer(session, db_shop.id, norm_name)
    await state.update_data(pending_customer_name=clean_display)

    if duplicate is not None:
        await state.set_state(CustomerStates.confirm_duplicate_name)
        await message.answer(
            t("dup_customer_warning", existing_name=duplicate.display_name),
            reply_markup=duplicate_name_keyboard(t, duplicate.id),
        )
        return

    await state.set_state(CustomerStates.waiting_phone)
    await message.answer(
        t("ask_customer_phone", name=clean_display),
        reply_markup=skip_phone_keyboard(t),
    )


async def cb_duplicate_proceed(
    callback: CallbackQuery,
    state: FSMContext,
    db_shop: Shop | None,
    t: Callable[..., str],
) -> None:
    if db_shop is None:
        await callback.answer(t("cb_already_processed"))
        return

    current_state = await state.get_state()
    if current_state != CustomerStates.confirm_duplicate_name.state:
        await callback.answer(t("cb_already_processed"))
        return

    data = await state.get_data()
    pending_name = data.get("pending_customer_name")
    if not isinstance(pending_name, str) or not pending_name:
        await state.clear()
        await callback.answer(t("cb_already_processed"))
        return

    await state.set_state(CustomerStates.waiting_phone)
    msg = callback.message if isinstance(callback.message, Message) else None
    await safe_edit_text(
        msg,
        text=t("ask_customer_phone", name=pending_name),
        reply_markup=skip_phone_keyboard(t),
    )
    await callback.answer()


async def cb_skip_phone(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    db_shop: Shop | None,
    is_shop_owner: bool,
    t: Callable[..., str],
) -> None:
    if db_shop is None:
        await callback.answer(t("cb_already_processed"))
        return

    current_state = await state.get_state()
    if current_state != CustomerStates.waiting_phone.state:
        await callback.answer(t("cb_already_processed"))
        return

    data = await state.get_data()
    pending_name = data.get("pending_customer_name")
    if not isinstance(pending_name, str) or not pending_name:
        await state.clear()
        await callback.answer(t("cb_already_processed"))
        return

    customer = await create_customer(
        session, shop_id=db_shop.id, display_name=pending_name, phone=None
    )
    await state.clear()
    await state.set_state(CustomerStates.browsing_customers)
    logger.info(
        "Customer created without phone (shop_id=%s, customer_id=%s)",
        db_shop.id,
        customer.id,
    )

    card = f"{t('customer_created', name=customer.display_name)}\n\n{_render_customer_card_text(customer, t)}"
    msg = callback.message if isinstance(callback.message, Message) else None
    await safe_edit_text(
        msg,
        text=card,
        reply_markup=customer_card_keyboard(
            t, customer.id, is_shop_owner=is_shop_owner
        ),
    )
    await callback.answer()


async def msg_new_customer_phone(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    db_shop: Shop | None,
    is_shop_owner: bool,
    t: Callable[..., str],
) -> None:
    if db_shop is None:
        return

    raw_phone: str | None = None
    if message.contact is not None and message.contact.phone_number:
        raw_phone = message.contact.phone_number
    elif message.text is not None:
        raw_phone = message.text

    if raw_phone is None:
        await message.answer(
            t("err_customer_phone_invalid"),
            reply_markup=skip_phone_keyboard(t),
        )
        return

    try:
        clean_phone = validate_customer_phone(raw_phone)
    except CustomerValidationError as exc:
        await message.answer(
            t(exc.i18n_key),
            reply_markup=skip_phone_keyboard(t),
        )
        return

    data = await state.get_data()
    pending_name = data.get("pending_customer_name")
    if not isinstance(pending_name, str) or not pending_name:
        await state.clear()
        return

    customer = await create_customer(
        session, shop_id=db_shop.id, display_name=pending_name, phone=clean_phone
    )
    await state.clear()
    await state.set_state(CustomerStates.browsing_customers)
    logger.info(
        "Customer created with phone (shop_id=%s, customer_id=%s)",
        db_shop.id,
        customer.id,
    )

    card = f"{t('customer_created', name=customer.display_name)}\n\n{_render_customer_card_text(customer, t)}"
    await message.answer(
        card,
        reply_markup=customer_card_keyboard(
            t, customer.id, is_shop_owner=is_shop_owner
        ),
    )


async def cb_open_customer(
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

    raw_id = callback.data.rsplit(":", 1)[-1]
    if not raw_id.isdigit():
        await callback.answer(t("err_customer_not_found"))
        return

    ledger_page = await get_customer_ledger_page(session, db_shop.id, int(raw_id), page=0)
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


async def cb_edit_customer_menu(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    db_shop: Shop | None,
    is_shop_owner: bool,
    t: Callable[..., str],
) -> None:
    if db_shop is None or callback.data is None:
        await callback.answer(t("cb_already_processed"))
        return
    if not is_shop_owner:
        await callback.answer(t("err_owner_only_action"), show_alert=True)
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
    msg = callback.message if isinstance(callback.message, Message) else None
    await safe_edit_text(
        msg,
        text=_render_customer_card_text(customer, t),
        reply_markup=edit_customer_menu_keyboard(t, customer.id),
    )
    await callback.answer()


async def cb_start_edit_name(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    db_shop: Shop | None,
    is_shop_owner: bool,
    t: Callable[..., str],
) -> None:
    if db_shop is None or callback.data is None:
        await callback.answer(t("cb_already_processed"))
        return
    if not is_shop_owner:
        await callback.answer(t("err_owner_only_action"), show_alert=True)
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

    await state.set_state(CustomerStates.editing_name)
    await state.update_data(editing_customer_id=customer.id)
    msg = callback.message if isinstance(callback.message, Message) else None
    await safe_edit_text(
        msg,
        text=t("ask_edit_customer_name", name=customer.display_name),
        reply_markup=cancel_inline_keyboard(t, callback_data=f"cust:open:{customer.id}"),
    )
    await callback.answer()


async def msg_save_edited_name(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    db_shop: Shop | None,
    is_shop_owner: bool,
    t: Callable[..., str],
) -> None:
    if db_shop is None:
        return
    if not is_shop_owner:
        await state.clear()
        await message.answer(t("err_owner_only_action"))
        return
    if message.text is None:
        await message.answer(t("err_customer_name_non_text"))
        return

    data = await state.get_data()
    cid = data.get("editing_customer_id")
    if not isinstance(cid, int):
        await state.clear()
        return

    try:
        customer = await update_customer_name(session, db_shop.id, cid, message.text)
    except CustomerValidationError as exc:
        await message.answer(t(exc.i18n_key))
        return

    await state.clear()
    await state.set_state(CustomerStates.browsing_customers)
    if customer is None:
        await message.answer(t("err_customer_not_found"))
        return

    logger.info("Customer renamed (shop_id=%s, customer_id=%s)", db_shop.id, customer.id)
    await message.answer(
        f"{t('customer_updated')}\n\n{_render_customer_card_text(customer, t)}",
        reply_markup=customer_card_keyboard(t, customer.id),
    )


async def cb_start_edit_phone(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    db_shop: Shop | None,
    is_shop_owner: bool,
    t: Callable[..., str],
) -> None:
    if db_shop is None or callback.data is None:
        await callback.answer(t("cb_already_processed"))
        return
    if not is_shop_owner:
        await callback.answer(t("err_owner_only_action"), show_alert=True)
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

    await state.set_state(CustomerStates.editing_phone)
    await state.update_data(editing_customer_id=customer.id)
    msg = callback.message if isinstance(callback.message, Message) else None
    await safe_edit_text(
        msg,
        text=t("ask_edit_customer_phone", name=customer.display_name),
        reply_markup=edit_phone_keyboard(
            t, customer.id, has_phone=customer.phone is not None
        ),
    )
    await callback.answer()


async def cb_clear_customer_phone(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    db_shop: Shop | None,
    is_shop_owner: bool,
    t: Callable[..., str],
) -> None:
    if db_shop is None or callback.data is None:
        await callback.answer(t("cb_already_processed"))
        return
    if not is_shop_owner:
        await callback.answer(t("err_owner_only_action"), show_alert=True)
        return

    raw_id = callback.data.rsplit(":", 1)[-1]
    customer = (
        await update_customer_phone(session, db_shop.id, int(raw_id), None)
        if raw_id.isdigit()
        else None
    )
    await state.clear()
    await state.set_state(CustomerStates.browsing_customers)
    if customer is None:
        await callback.answer(t("err_customer_not_found"), show_alert=True)
        return

    logger.info(
        "Customer phone cleared (shop_id=%s, customer_id=%s)", db_shop.id, customer.id
    )
    msg = callback.message if isinstance(callback.message, Message) else None
    await safe_edit_text(
        msg,
        text=f"{t('customer_updated')}\n\n{_render_customer_card_text(customer, t)}",
        reply_markup=customer_card_keyboard(t, customer.id),
    )
    await callback.answer()


async def msg_save_edited_phone(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    db_shop: Shop | None,
    is_shop_owner: bool,
    t: Callable[..., str],
) -> None:
    if db_shop is None:
        return
    if not is_shop_owner:
        await state.clear()
        await message.answer(t("err_owner_only_action"))
        return

    raw_phone: str | None = None
    if message.contact is not None and message.contact.phone_number:
        raw_phone = message.contact.phone_number
    elif message.text is not None:
        raw_phone = message.text

    if raw_phone is None:
        await message.answer(t("err_customer_phone_invalid"))
        return

    data = await state.get_data()
    cid = data.get("editing_customer_id")
    if not isinstance(cid, int):
        await state.clear()
        return

    try:
        customer = await update_customer_phone(session, db_shop.id, cid, raw_phone)
    except CustomerValidationError as exc:
        await message.answer(t(exc.i18n_key))
        return

    await state.clear()
    await state.set_state(CustomerStates.browsing_customers)
    if customer is None:
        await message.answer(t("err_customer_not_found"))
        return

    logger.info(
        "Customer phone updated (shop_id=%s, customer_id=%s)", db_shop.id, customer.id
    )
    await message.answer(
        f"{t('customer_updated')}\n\n{_render_customer_card_text(customer, t)}",
        reply_markup=customer_card_keyboard(t, customer.id),
    )


async def cb_ask_delete_customer(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    db_shop: Shop | None,
    is_shop_owner: bool,
    t: Callable[..., str],
) -> None:
    if db_shop is None or callback.data is None:
        await callback.answer(t("cb_already_processed"))
        return
    if not is_shop_owner:
        await callback.answer(t("err_owner_only_action"), show_alert=True)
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
    bal_label, bal_amount = format_balance_parts(customer.cached_balance_santim, t)
    msg = callback.message if isinstance(callback.message, Message) else None
    await safe_edit_text(
        msg,
        text=t(
            "confirm_delete_customer",
            name=customer.display_name,
            balance_label=bal_label,
            balance_amount=bal_amount,
            currency=t("currency_etb"),
        ),
        reply_markup=confirm_delete_keyboard(t, customer.id),
    )
    await callback.answer()


async def cb_confirm_delete_customer(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    db_shop: Shop | None,
    is_shop_owner: bool,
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
    deleted_name = await delete_customer(session, db_shop.id, cid)
    if deleted_name is None:
        await safe_clear_markup(
            callback.message if isinstance(callback.message, Message) else None
        )
        await callback.answer(t("err_customer_not_found"))
        return

    logger.info(
        "Customer hard-deleted by owner (shop_id=%s, customer_id=%s)", db_shop.id, cid
    )
    await state.clear()
    await state.set_state(CustomerStates.browsing_customers)
    list_text, kb = await _build_customers_list_view(session, db_shop.id, page=0, t=t)

    msg = callback.message if isinstance(callback.message, Message) else None
    await safe_edit_text(
        msg,
        text=f"{t('customer_deleted', name=deleted_name)}\n\n{list_text}",
        reply_markup=kb,
    )
    await callback.answer()


async def cb_upcoming_ledger_shortcuts(
    callback: CallbackQuery,
    t: Callable[..., str],
) -> None:
    await callback.answer(t("feature_coming_soon"), show_alert=True)


def build_customers_router() -> Router:
    router = Router(name="customers")

    # Main menu button: Customers & Settings
    router.message.register(
        msg_open_customers_hub, F.text.in_(BTN_CUSTOMERS_SETTINGS)
    )

    # Inline callbacks
    router.callback_query.register(cb_customers_list, F.data.startswith("cust:list:"))
    router.callback_query.register(cb_start_add_customer, F.data == "cust:add")
    router.callback_query.register(cb_duplicate_proceed, F.data == "cust:dup_proceed")
    router.callback_query.register(cb_skip_phone, F.data == "cust:skip_phone")
    router.callback_query.register(cb_open_customer, F.data.startswith("cust:open:"))
    router.callback_query.register(
        cb_edit_customer_menu, F.data.startswith("cust:edit:")
    )
    router.callback_query.register(
        cb_start_edit_name, F.data.startswith("cust:edit_name:")
    )
    router.callback_query.register(
        cb_start_edit_phone, F.data.startswith("cust:edit_phone:")
    )
    router.callback_query.register(
        cb_clear_customer_phone, F.data.startswith("cust:clear_phone:")
    )
    router.callback_query.register(
        cb_ask_delete_customer, F.data.startswith("cust:del_ask:")
    )
    router.callback_query.register(
        cb_confirm_delete_customer, F.data.startswith("cust:del_yes:")
    )

    # FSM text / contact steps (never swallow main ReplyKeyboard buttons)
    router.message.register(
        msg_new_customer_name,
        CustomerStates.waiting_name,
        ~F.text.in_(ALL_MAIN_MENU_BTNS),
    )
    # In confirm_duplicate_name, typing a new nickname directly re-runs name check!
    router.message.register(
        msg_new_customer_name,
        CustomerStates.confirm_duplicate_name,
        ~F.text.in_(ALL_MAIN_MENU_BTNS),
    )
    router.message.register(
        msg_new_customer_phone,
        CustomerStates.waiting_phone,
        ~F.text.in_(ALL_MAIN_MENU_BTNS),
    )
    router.message.register(
        msg_save_edited_name,
        CustomerStates.editing_name,
        ~F.text.in_(ALL_MAIN_MENU_BTNS),
    )
    router.message.register(
        msg_save_edited_phone,
        CustomerStates.editing_phone,
        ~F.text.in_(ALL_MAIN_MENU_BTNS),
    )
    router.message.register(
        msg_search_customers,
        CustomerStates.browsing_customers,
        ~F.text.in_(ALL_MAIN_MENU_BTNS),
    )
    return router
