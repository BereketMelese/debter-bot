import html
import logging
from typing import Callable

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    Message,
    ReplyKeyboardRemove,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.handlers.onboarding import (
    _sync_chat_webapp_menu_button,
    safe_clear_markup,
    safe_edit_text,
)
from app.bot.keyboards.onboarding import (
    customer_only_reply_keyboard,
    helper_leave_confirm_keyboard,
    helper_optin_keyboard,
    helpers_manage_keyboard,
    home_reply_keyboard,
    mini_app_launch_keyboard,
)
from app.config import Settings
from app.db.models import Shop, ShopHelper, TelegramUser
from app.i18n import DEFAULT_LANG, I18nCatalog
from app.services.helpers import (
    HelperDomainError,
    accept_helper_invite,
    generate_helper_invite_token,
    leave_shop_as_helper,
    list_shop_helpers,
    remove_shop_helper_by_owner,
    resolve_helper_invite_token,
)
from app.services.onboarding import upsert_user_language
from app.utils.ethiopian_cal import format_date_for_lang
from app.utils.qr import generate_qr_png_bytes

logger = logging.getLogger(__name__)


def _render_helpers_panel_text(
    shop: Shop, helpers: list[ShopHelper], lang: str, t: Callable[..., str]
) -> str:
    header = t("helpers_panel_header", shop_name=shop.name, count=len(helpers))
    if not helpers:
        return f"{header}\n\n{t('helpers_empty')}"
    lines = [
        f"• 👤 {h.display_name} ({format_date_for_lang(h.added_at, lang)})"
        for h in helpers
    ]
    return f"{header}\n\n" + "\n".join(lines)


async def handle_deep_link_helper_invite(
    message: Message,
    token: str,
    session: AsyncSession,
    lang: str,
    t: Callable[..., str],
) -> None:
    if message.from_user is None:
        return
    try:
        shop = await resolve_helper_invite_token(
            session, token=token, viewer_telegram_id=message.from_user.id
        )
    except HelperDomainError as exc:
        await message.answer(t(exc.i18n_key))
        return

    await message.answer(
        t("helper_optin_prompt", shop_name=shop.name),
        reply_markup=helper_optin_keyboard(t, token, current_lang=lang),
    )


async def cb_helper_optin_switch_lang(
    callback: CallbackQuery,
    session: AsyncSession,
    i18n: I18nCatalog,
    t: Callable[..., str],
) -> None:
    if callback.from_user is None or callback.data is None:
        return

    # Format: stf:lang:{next_lang}:{token}
    parts = callback.data.split(":", 3)
    if len(parts) != 4:
        await callback.answer(t("cb_already_processed"))
        return

    next_lang, token = parts[2], parts[3]
    await upsert_user_language(session, callback.from_user.id, next_lang)
    new_t = i18n.translator(next_lang)

    try:
        shop = await resolve_helper_invite_token(
            session, token=token, viewer_telegram_id=callback.from_user.id
        )
    except HelperDomainError as exc:
        await callback.answer(new_t(exc.i18n_key), show_alert=True)
        return

    msg = callback.message if isinstance(callback.message, Message) else None
    await safe_edit_text(
        msg,
        text=new_t("helper_optin_prompt", shop_name=shop.name),
        reply_markup=helper_optin_keyboard(new_t, token, current_lang=next_lang),
    )
    await callback.answer(new_t("cb_language_updated"))


async def cb_helper_optin_accept(
    callback: CallbackQuery,
    bot: Bot,
    session: AsyncSession,
    has_linked_tabs: bool,
    settings: Settings,
    i18n: I18nCatalog,
    t: Callable[..., str],
) -> None:
    if callback.from_user is None or callback.data is None:
        return

    token = callback.data.split(":", 2)[-1]
    full_name = " ".join(
        p
        for p in (callback.from_user.first_name, callback.from_user.last_name)
        if p
    ).strip()
    try:
        helper, shop = await accept_helper_invite(
            session,
            token=token,
            helper_telegram_id=callback.from_user.id,
            raw_display_name=full_name or callback.from_user.username,
            privacy_version=settings.privacy_version,
        )
    except HelperDomainError as exc:
        await callback.answer(t(exc.i18n_key), show_alert=True)
        return

    logger.info(
        "Shop helper joined via deep link (shop_id=%s, helper_id=%s)",
        shop.id,
        helper.id,
    )
    msg = callback.message if isinstance(callback.message, Message) else None
    await safe_clear_markup(msg)
    await callback.answer()

    await _sync_chat_webapp_menu_button(
        bot, callback.from_user.id, settings.webapp_public_url, t
    )
    if msg is not None:
        await msg.answer(
            t("helper_joined_welcome", shop_name=shop.name),
            reply_markup=home_reply_keyboard(t, include_my_tabs=has_linked_tabs),
        )
        app_kb = mini_app_launch_keyboard(t, settings.webapp_public_url)
        if app_kb is not None:
            await msg.answer(t("btn_open_mini_app"), reply_markup=app_kb)

    # Notify shop owner in their own language
    owner_user = await session.get(TelegramUser, shop.owner_telegram_id)
    owner_lang = owner_user.language if owner_user is not None else DEFAULT_LANG
    owner_t = i18n.translator(owner_lang)
    try:
        await bot.send_message(
            chat_id=shop.owner_telegram_id,
            text=owner_t(
                "owner_notified_helper_joined",
                name=helper.display_name,
                shop_name=shop.name,
            ),
        )
    except (TelegramBadRequest, TelegramForbiddenError):
        pass


async def cb_open_helpers_menu(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    db_shop: Shop | None,
    is_shop_owner: bool,
    lang: str,
    t: Callable[..., str],
) -> None:
    await state.clear()
    if db_shop is None:
        await callback.answer(t("cb_already_processed"))
        return
    if not is_shop_owner:
        await callback.answer(t("err_owner_only_action"), show_alert=True)
        return

    helpers = await list_shop_helpers(session, db_shop.id)
    msg = callback.message if isinstance(callback.message, Message) else None
    await safe_edit_text(
        msg,
        text=_render_helpers_panel_text(db_shop, helpers, lang, t),
        reply_markup=helpers_manage_keyboard(t, helpers),
    )
    await callback.answer()


async def cb_generate_helper_invite(
    callback: CallbackQuery,
    bot: Bot,
    session: AsyncSession,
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

    try:
        token = await generate_helper_invite_token(session, db_shop.id)
    except HelperDomainError as exc:
        await callback.answer(t(exc.i18n_key), show_alert=True)
        return

    me = await bot.get_me()
    bot_username = me.username or "debter_bot"
    deep_link = f"https://t.me/{bot_username}?start=stf_{token}"
    snippet = t(
        "helper_invite_forward_snippet",
        shop_name=db_shop.name,
        deep_link=deep_link,
    )
    caption = t(
        "helper_invite_qr_caption",
        shop_name=html.escape(db_shop.name),
        invite_text=f"<code>{html.escape(snippet)}</code>",
    )
    png_bytes = generate_qr_png_bytes(deep_link)
    photo = BufferedInputFile(png_bytes, filename=f"helper_invite_{db_shop.id}.png")

    await callback.answer()
    msg = callback.message if isinstance(callback.message, Message) else None
    if msg is not None:
        await msg.answer_photo(photo=photo, caption=caption, parse_mode="HTML")


async def cb_remove_helper(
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
        await callback.answer(t("cb_already_processed"))
        return

    removed = await remove_shop_helper_by_owner(session, db_shop.id, int(raw_id))
    if removed is None:
        await callback.answer(t("cb_already_processed"))
        return

    logger.info(
        "Shop helper removed by owner (shop_id=%s, helper_id=%s)",
        db_shop.id,
        removed.id,
    )
    helpers = await list_shop_helpers(session, db_shop.id)
    msg = callback.message if isinstance(callback.message, Message) else None
    await safe_edit_text(
        msg,
        text=_render_helpers_panel_text(db_shop, helpers, lang, t),
        reply_markup=helpers_manage_keyboard(t, helpers),
    )
    await callback.answer(t("cb_helper_removed_toast", name=removed.display_name))

    helper_user = await session.get(TelegramUser, removed.telegram_id)
    h_lang = helper_user.language if helper_user is not None else DEFAULT_LANG
    h_t = i18n.translator(h_lang)
    try:
        await bot.send_message(
            chat_id=removed.telegram_id,
            text=h_t("helper_removed_notif", shop_name=db_shop.name),
            reply_markup=ReplyKeyboardRemove(),
        )
    except (TelegramBadRequest, TelegramForbiddenError):
        pass


async def cb_helper_leave_ask(
    callback: CallbackQuery,
    db_shop: Shop | None,
    shop_role: str | None,
    t: Callable[..., str],
) -> None:
    if db_shop is None or shop_role != "helper":
        await callback.answer(t("cb_already_processed"))
        return

    msg = callback.message if isinstance(callback.message, Message) else None
    await safe_edit_text(
        msg,
        text=t("helper_leave_confirm_prompt", shop_name=db_shop.name),
        reply_markup=helper_leave_confirm_keyboard(t),
    )
    await callback.answer()


async def cb_helper_leave_confirm(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
    session: AsyncSession,
    has_linked_tabs: bool,
    i18n: I18nCatalog,
    t: Callable[..., str],
) -> None:
    if callback.from_user is None:
        return
    await state.clear()

    left = await leave_shop_as_helper(session, callback.from_user.id)
    if left is None:
        await callback.answer(t("cb_already_processed"))
        return

    helper, shop = left
    logger.info(
        "Shop helper voluntarily left shop (shop_id=%s, helper_id=%s)",
        shop.id,
        helper.id,
    )
    msg = callback.message if isinstance(callback.message, Message) else None
    await safe_clear_markup(msg)
    await callback.answer()

    if msg is not None:
        reply_kb = (
            customer_only_reply_keyboard(t)
            if has_linked_tabs
            else ReplyKeyboardRemove()
        )
        await msg.answer(
            t("helper_left_done", shop_name=shop.name),
            reply_markup=reply_kb,
        )

    owner_user = await session.get(TelegramUser, shop.owner_telegram_id)
    owner_lang = owner_user.language if owner_user is not None else DEFAULT_LANG
    owner_t = i18n.translator(owner_lang)
    try:
        await bot.send_message(
            chat_id=shop.owner_telegram_id,
            text=owner_t(
                "owner_notified_helper_left",
                name=helper.display_name,
                shop_name=shop.name,
            ),
        )
    except (TelegramBadRequest, TelegramForbiddenError):
        pass


def build_helpers_router() -> Router:
    router = Router(name="helpers")
    router.callback_query.register(
        cb_helper_optin_switch_lang, F.data.startswith("stf:lang:")
    )
    router.callback_query.register(
        cb_helper_optin_accept, F.data.startswith("stf:accept:")
    )
    router.callback_query.register(cb_open_helpers_menu, F.data == "stf:menu")
    router.callback_query.register(cb_generate_helper_invite, F.data == "stf:invite")
    router.callback_query.register(cb_remove_helper, F.data.startswith("stf:rm:"))
    router.callback_query.register(cb_helper_leave_ask, F.data == "stf:leave_ask")
    router.callback_query.register(cb_helper_leave_confirm, F.data == "stf:leave_yes")
    return router
