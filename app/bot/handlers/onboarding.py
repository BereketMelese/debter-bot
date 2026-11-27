import logging
from typing import Callable

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardMarkup,
    MenuButtonWebApp,
    Message,
    WebAppInfo,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.keyboards.onboarding import (
    cancel_inline_keyboard,
    helper_settings_inline_keyboard,
    home_reply_keyboard,
    language_keyboard,
    mini_app_launch_keyboard,
    privacy_consent_keyboard,
    settings_inline_keyboard,
)
from app.bot.states import OnboardingStates, SettingsStates
from app.config import Settings
from app.db.models import Shop, TelegramUser
from app.i18n import I18nCatalog, catalog
from app.services.onboarding import (
    ShopNameValidationError,
    accept_privacy_notice,
    create_or_rename_shop,
    upsert_user_language,
)

logger = logging.getLogger(__name__)

BTN_RECORD_CREDIT = catalog.all_variants("btn_record_credit")
BTN_RECORD_PAYMENT = catalog.all_variants("btn_record_payment")
BTN_WHO_OWES = catalog.all_variants("btn_who_owes")
BTN_CUSTOMERS_SETTINGS = catalog.all_variants("btn_customers_settings")
BTN_MY_TABS = catalog.all_variants("btn_my_tabs")
BTN_CUSTOMER_LANG = catalog.all_variants("btn_customer_lang")

ALL_MAIN_MENU_BTNS = (
    BTN_RECORD_CREDIT
    | BTN_RECORD_PAYMENT
    | BTN_WHO_OWES
    | BTN_CUSTOMERS_SETTINGS
    | BTN_MY_TABS
    | BTN_CUSTOMER_LANG
)


async def safe_edit_text(
    message: Message | None,
    text: str,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> None:
    if message is None:
        return
    try:
        await message.edit_text(text=text, reply_markup=reply_markup)
    except TelegramBadRequest as exc:
        if "message is not modified" not in str(exc).lower():
            raise


async def safe_clear_markup(message: Message | None) -> None:
    if message is None:
        return
    try:
        await message.edit_reply_markup(reply_markup=None)
    except TelegramBadRequest:
        pass


async def _sync_chat_webapp_menu_button(
    bot: Bot, chat_id: int, public_url: str, t: Callable[..., str]
) -> None:
    clean_url = public_url.strip()
    if not clean_url.startswith("https://"):
        return
    try:
        await bot.set_chat_menu_button(
            chat_id=chat_id,
            menu_button=MenuButtonWebApp(
                text=t("btn_open_mini_app"),
                web_app=WebAppInfo(url=clean_url),
            ),
        )
    except TelegramBadRequest:
        pass


async def cmd_start(
    message: Message,
    bot: Bot,
    command: CommandObject,
    state: FSMContext,
    session: AsyncSession,
    db_user: TelegramUser | None,
    db_shop: Shop | None,
    has_linked_tabs: bool,
    lang: str,
    settings: Settings,
    i18n: I18nCatalog,
    t: Callable[..., str],
) -> None:
    from app.bot.handlers.optin import (
        handle_deep_link_invite,
        send_customer_my_tabs_message,
    )

    await state.clear()
    await _sync_chat_webapp_menu_button(
        bot, message.chat.id, settings.webapp_public_url, t
    )
    app_kb = mini_app_launch_keyboard(t, settings.webapp_public_url)

    # Deep-link customer invite (/start inv_<token>)
    if command.args and command.args.startswith("inv_"):
        token = command.args[4:].strip()
        await handle_deep_link_invite(
            message, token=token, session=session, lang=lang, t=t
        )
        return

    # Deep-link helper / spouse invite (/start stf_<token>)
    if command.args and command.args.startswith("stf_"):
        from app.bot.handlers.helpers import handle_deep_link_helper_invite

        token = command.args[4:].strip()
        await handle_deep_link_helper_invite(
            message, token=token, session=session, lang=lang, t=t
        )
        return

    if (
        db_shop is not None
        and db_user is not None
        and db_user.privacy_accepted_at is not None
    ):
        logger.info("Returning shop owner opened /start (shop_id=%s)", db_shop.id)
        await message.answer(
            t("home_dashboard", shop_name=db_shop.name),
            reply_markup=home_reply_keyboard(t, include_my_tabs=has_linked_tabs),
        )
        if app_kb is not None:
            await message.answer(t("btn_open_mini_app"), reply_markup=app_kb)
        return

    if has_linked_tabs and message.from_user is not None:
        await send_customer_my_tabs_message(
            message, session, message.from_user.id, db_shop, t
        )
        if app_kb is not None:
            await message.answer(t("btn_open_mini_app"), reply_markup=app_kb)
        return

    await state.set_state(OnboardingStates.waiting_language)
    await message.answer(
        t("welcome_choose_lang"),
        reply_markup=language_keyboard(i18n),
    )
    if app_kb is not None:
        await message.answer(t("btn_open_mini_app"), reply_markup=app_kb)


async def cmd_open_app(
    message: Message,
    bot: Bot,
    settings: Settings,
    t: Callable[..., str],
) -> None:
    await _sync_chat_webapp_menu_button(
        bot, message.chat.id, settings.webapp_public_url, t
    )
    app_kb = mini_app_launch_keyboard(t, settings.webapp_public_url)
    if app_kb is not None:
        await message.answer(t("btn_open_mini_app"), reply_markup=app_kb)


async def cmd_new_shop(
    message: Message,
    state: FSMContext,
    db_shop: Shop | None,
    has_linked_tabs: bool,
    i18n: I18nCatalog,
    t: Callable[..., str],
) -> None:
    await state.clear()
    if db_shop is not None:
        await message.answer(
            t("home_dashboard", shop_name=db_shop.name),
            reply_markup=home_reply_keyboard(t, include_my_tabs=has_linked_tabs),
        )
        return

    await state.set_state(OnboardingStates.waiting_language)
    await message.answer(
        t("welcome_choose_lang"),
        reply_markup=language_keyboard(i18n),
    )


async def cb_choose_language(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    db_user: TelegramUser | None,
    db_shop: Shop | None,
    i18n: I18nCatalog,
    t: Callable[..., str],
) -> None:
    if callback.from_user is None or callback.data is None:
        return

    if db_shop is not None:
        await callback.answer(t("cb_already_processed"))
        return

    chosen_lang = callback.data.rsplit(":", 1)[-1]
    current_state = await state.get_state()

    if (
        current_state == OnboardingStates.waiting_privacy_consent.state
        and db_user is not None
        and db_user.language == chosen_lang
    ):
        new_t = i18n.translator(chosen_lang)
        await callback.answer(new_t("cb_already_processed"))
        return

    await upsert_user_language(session, callback.from_user.id, chosen_lang)
    new_t = i18n.translator(chosen_lang)
    await state.set_state(OnboardingStates.waiting_privacy_consent)

    msg = callback.message if isinstance(callback.message, Message) else None
    await safe_edit_text(
        msg,
        text=new_t("privacy_notice"),
        reply_markup=privacy_consent_keyboard(new_t),
    )
    await callback.answer(new_t("cb_language_updated"))


async def cb_accept_privacy(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    db_shop: Shop | None,
    settings: Settings,
    t: Callable[..., str],
) -> None:
    if callback.from_user is None:
        return

    current_state = await state.get_state()
    if (
        db_shop is not None
        or current_state != OnboardingStates.waiting_privacy_consent.state
    ):
        await callback.answer(t("cb_already_processed"))
        return

    await accept_privacy_notice(
        session, callback.from_user.id, settings.privacy_version
    )
    await state.set_state(OnboardingStates.waiting_shop_name)

    msg = callback.message if isinstance(callback.message, Message) else None
    await safe_clear_markup(msg)
    await callback.answer()
    if msg is not None:
        await msg.answer(t("ask_shop_name"))


async def msg_onboarding_shop_name(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    has_linked_tabs: bool,
    settings: Settings,
    t: Callable[..., str],
) -> None:
    if message.from_user is None:
        return

    if message.text is None:
        await message.answer(t("err_shop_name_non_text"))
        return

    try:
        shop, created = await create_or_rename_shop(
            session,
            telegram_id=message.from_user.id,
            raw_name=message.text,
            privacy_version=settings.privacy_version,
        )
    except ShopNameValidationError as exc:
        await message.answer(t(exc.i18n_key))
        return

    await state.clear()
    logger.info("Shop onboarding completed (shop_id=%s, created=%s)", shop.id, created)
    await message.answer(
        t("onboarding_complete", shop_name=shop.name),
        reply_markup=home_reply_keyboard(t, include_my_tabs=has_linked_tabs),
    )
    app_kb = mini_app_launch_keyboard(t, settings.webapp_public_url)
    if app_kb is not None:
        await message.answer(t("btn_open_mini_app"), reply_markup=app_kb)


def render_settings_panel_text(shop: Shop, t: Callable[..., str]) -> str:
    status_key = (
        "summary_status_on" if shop.daily_summary_enabled else "summary_status_off"
    )
    return t("settings_panel", shop_name=shop.name, summary_status=t(status_key))


async def cb_open_settings(
    callback: CallbackQuery,
    state: FSMContext,
    db_shop: Shop | None,
    is_shop_owner: bool,
    settings: Settings,
    t: Callable[..., str],
) -> None:
    await state.clear()
    if db_shop is None:
        await callback.answer(t("cb_already_processed"))
        return

    msg = callback.message if isinstance(callback.message, Message) else None
    if not is_shop_owner:
        await safe_edit_text(
            msg,
            text=t("helper_settings_panel", shop_name=db_shop.name),
            reply_markup=helper_settings_inline_keyboard(
                t, settings.webapp_public_url
            ),
        )
        await callback.answer()
        return

    await safe_edit_text(
        msg,
        text=render_settings_panel_text(db_shop, t),
        reply_markup=settings_inline_keyboard(
            t, db_shop.daily_summary_enabled, settings.webapp_public_url
        ),
    )
    await callback.answer()


async def cb_toggle_language(
    callback: CallbackQuery,
    session: AsyncSession,
    db_shop: Shop | None,
    is_shop_owner: bool,
    has_linked_tabs: bool,
    lang: str,
    settings: Settings,
    i18n: I18nCatalog,
    t: Callable[..., str],
) -> None:
    if callback.from_user is None:
        return
    if db_shop is None:
        await callback.answer(t("cb_already_processed"))
        return

    next_lang = "en" if lang == "am" else "am"
    await upsert_user_language(session, callback.from_user.id, next_lang)
    new_t = i18n.translator(next_lang)

    msg = callback.message if isinstance(callback.message, Message) else None
    if not is_shop_owner:
        await safe_edit_text(
            msg,
            text=new_t("helper_settings_panel", shop_name=db_shop.name),
            reply_markup=helper_settings_inline_keyboard(
                new_t, settings.webapp_public_url
            ),
        )
    else:
        await safe_edit_text(
            msg,
            text=render_settings_panel_text(db_shop, new_t),
            reply_markup=settings_inline_keyboard(
                new_t, db_shop.daily_summary_enabled, settings.webapp_public_url
            ),
        )
    await callback.answer(new_t("cb_language_updated"))
    if msg is not None:
        await msg.answer(
            new_t("home_dashboard", shop_name=db_shop.name),
            reply_markup=home_reply_keyboard(new_t, include_my_tabs=has_linked_tabs),
        )


async def cb_start_rename_shop(
    callback: CallbackQuery,
    state: FSMContext,
    db_shop: Shop | None,
    is_shop_owner: bool,
    t: Callable[..., str],
) -> None:
    if db_shop is None:
        await callback.answer(t("cb_already_processed"))
        return
    if not is_shop_owner:
        await callback.answer(t("err_owner_only_action"), show_alert=True)
        return

    current_state = await state.get_state()
    if current_state == SettingsStates.waiting_new_shop_name.state:
        await callback.answer(t("cb_already_processed"))
        return

    await state.set_state(SettingsStates.waiting_new_shop_name)
    msg = callback.message if isinstance(callback.message, Message) else None
    await callback.answer()
    if msg is not None:
        await msg.answer(
            t("ask_new_shop_name"),
            reply_markup=cancel_inline_keyboard(t, callback_data="st:open"),
        )


async def msg_rename_shop(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    is_shop_owner: bool,
    has_linked_tabs: bool,
    settings: Settings,
    t: Callable[..., str],
) -> None:
    if message.from_user is None:
        return
    if not is_shop_owner:
        await state.clear()
        await message.answer(t("err_owner_only_action"))
        return
    if message.text is None:
        await message.answer(t("err_shop_name_non_text"))
        return

    try:
        shop, _ = await create_or_rename_shop(
            session,
            telegram_id=message.from_user.id,
            raw_name=message.text,
            privacy_version=settings.privacy_version,
        )
    except ShopNameValidationError as exc:
        await message.answer(t(exc.i18n_key))
        return

    await state.clear()
    logger.info("Shop renamed (shop_id=%s)", shop.id)
    await message.answer(
        t("shop_renamed", shop_name=shop.name),
        reply_markup=home_reply_keyboard(t, include_my_tabs=has_linked_tabs),
    )


async def cb_cancel(
    callback: CallbackQuery,
    state: FSMContext,
    t: Callable[..., str],
) -> None:
    await state.clear()
    msg = callback.message if isinstance(callback.message, Message) else None
    await safe_clear_markup(msg)
    await callback.answer(t("cancelled"))


def build_onboarding_router() -> Router:
    router = Router(name="onboarding")
    router.message.register(cmd_start, CommandStart())
    router.message.register(cmd_open_app, Command("app"))
    router.message.register(cmd_new_shop, Command("newshop"))
    router.callback_query.register(
        cb_choose_language, F.data.in_({"ob:lang:am", "ob:lang:en"})
    )
    router.callback_query.register(cb_accept_privacy, F.data == "ob:consent")
    router.message.register(
        msg_onboarding_shop_name, OnboardingStates.waiting_shop_name
    )
    router.callback_query.register(cb_open_settings, F.data == "st:open")
    router.callback_query.register(cb_toggle_language, F.data == "st:toggle_lang")
    router.callback_query.register(cb_start_rename_shop, F.data == "st:rename_shop")
    router.message.register(
        msg_rename_shop,
        SettingsStates.waiting_new_shop_name,
        ~F.text.in_(ALL_MAIN_MENU_BTNS),
    )
    router.callback_query.register(cb_cancel, F.data == "nav:cancel")
    return router
