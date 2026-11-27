from typing import Callable

from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    WebAppInfo,
)

from app.i18n import I18nCatalog


def language_keyboard(i18n: I18nCatalog) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=i18n.get("am", "btn_lang_am"),
                    callback_data="ob:lang:am",
                ),
                InlineKeyboardButton(
                    text=i18n.get("en", "btn_lang_en"),
                    callback_data="ob:lang:en",
                ),
            ]
        ]
    )


def privacy_consent_keyboard(t: Callable[..., str]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=t("btn_accept_privacy"),
                    callback_data="ob:consent",
                )
            ]
        ]
    )


def home_reply_keyboard(
    t: Callable[..., str], include_my_tabs: bool = False
) -> ReplyKeyboardMarkup:
    rows: list[list[KeyboardButton]] = [
        [
            KeyboardButton(text=t("btn_record_credit")),
            KeyboardButton(text=t("btn_record_payment")),
        ],
        [
            KeyboardButton(text=t("btn_who_owes")),
            KeyboardButton(text=t("btn_customers_settings")),
        ],
    ]
    if include_my_tabs:
        rows.append([KeyboardButton(text=t("btn_my_tabs"))])
    return ReplyKeyboardMarkup(
        keyboard=rows,
        resize_keyboard=True,
        is_persistent=True,
    )


def customer_only_reply_keyboard(t: Callable[..., str]) -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [
                KeyboardButton(text=t("btn_my_tabs")),
                KeyboardButton(text=t("btn_customer_lang")),
            ]
        ],
        resize_keyboard=True,
        is_persistent=True,
    )


def settings_inline_keyboard(
    t: Callable[..., str],
    daily_summary_enabled: bool = True,
    public_https_url: str = "",
) -> InlineKeyboardMarkup:
    toggle_summary_text = (
        t("btn_toggle_summary_off")
        if daily_summary_enabled
        else t("btn_toggle_summary_on")
    )
    rows: list[list[InlineKeyboardButton]] = []
    clean_url = public_https_url.strip()
    if clean_url.startswith("https://"):
        rows.append(
            [
                InlineKeyboardButton(
                    text=t("btn_open_mini_app"),
                    web_app=WebAppInfo(url=clean_url),
                )
            ]
        )
    rows.extend(
        [
            [
                InlineKeyboardButton(
                    text=t("btn_export_csv"),
                    callback_data="st:export_csv",
                )
            ],
            [
                InlineKeyboardButton(
                    text=toggle_summary_text,
                    callback_data="st:toggle_summary",
                )
            ],
            [
                InlineKeyboardButton(
                    text=t("btn_switch_lang"),
                    callback_data="st:toggle_lang",
                )
            ],
            [
                InlineKeyboardButton(
                    text=t("btn_rename_shop"),
                    callback_data="st:rename_shop",
                )
            ],
            [
                InlineKeyboardButton(
                    text=t("btn_back_customers"),
                    callback_data="cust:list:0",
                )
            ],
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def cancel_inline_keyboard(
    t: Callable[..., str], callback_data: str = "nav:cancel"
) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=t("btn_cancel"),
                    callback_data=callback_data,
                )
            ]
        ]
    )


def mini_app_launch_keyboard(
    t: Callable[..., str], public_https_url: str
) -> InlineKeyboardMarkup | None:
    url = public_https_url.strip()
    if not url.startswith("https://"):
        return None
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=t("btn_open_mini_app"),
                    web_app=WebAppInfo(url=url),
                )
            ]
        ]
    )
