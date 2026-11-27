from typing import Callable

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.bot.keyboards.customers import format_balance_parts
from app.services.optin import CustomerTabItem


def customer_optin_keyboard(
    t: Callable[..., str], token: str, current_lang: str
) -> InlineKeyboardMarkup:
    next_lang = "en" if current_lang == "am" else "am"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=t("btn_customer_optin_accept"),
                    callback_data=f"opt:accept:{token}",
                )
            ],
            [
                InlineKeyboardButton(
                    text=t("btn_switch_lang"),
                    callback_data=f"opt:lang:{next_lang}:{token}",
                ),
                InlineKeyboardButton(
                    text=t("btn_cancel"),
                    callback_data="nav:cancel",
                ),
            ],
        ]
    )


def linked_manage_keyboard(
    t: Callable[..., str], customer_id: int
) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=t("btn_regenerate_invite"),
                    callback_data=f"opt:regen:{customer_id}",
                )
            ],
            [
                InlineKeyboardButton(
                    text=t("btn_owner_unlink"),
                    callback_data=f"opt:own_unlink:{customer_id}",
                )
            ],
            [
                InlineKeyboardButton(
                    text=t("btn_open_customer_card"),
                    callback_data=f"cust:open:{customer_id}",
                )
            ],
        ]
    )


def customer_entry_confirm_keyboard(
    t: Callable[..., str], entry_id: int
) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=t("btn_entry_correct"),
                    callback_data=f"opt:cf:{entry_id}",
                ),
                InlineKeyboardButton(
                    text=t("btn_entry_wrong"),
                    callback_data=f"opt:dp:{entry_id}",
                ),
            ]
        ]
    )


def owner_dispute_alert_keyboard(
    t: Callable[..., str], entry_id: int, customer_id: int
) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=t("btn_void_disputed_entry"),
                    callback_data=f"opt:void_dp:{entry_id}",
                )
            ],
            [
                InlineKeyboardButton(
                    text=t("btn_open_customer_card"),
                    callback_data=f"cust:open:{customer_id}",
                )
            ],
        ]
    )


def my_tabs_list_keyboard(
    t: Callable[..., str], tabs: list[CustomerTabItem]
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for item in tabs:
        bal_label, bal_amount = format_balance_parts(
            item.customer.cached_balance_santim, t
        )
        rows.append(
            [
                InlineKeyboardButton(
                    text=t(
                        "btn_my_tab_shop_row",
                        shop_name=item.shop.name,
                        balance_label=bal_label,
                        balance_amount=bal_amount,
                        currency=t("currency_etb"),
                    ),
                    callback_data=f"opt:tab:{item.customer.id}:0",
                )
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def customer_tab_detail_keyboard(
    t: Callable[..., str],
    customer_id: int,
    page: int,
    total_entries: int,
    page_size: int,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []

    nav_row: list[InlineKeyboardButton] = []
    if page > 0:
        nav_row.append(
            InlineKeyboardButton(
                text=t("btn_prev_page"),
                callback_data=f"opt:tab:{customer_id}:{page - 1}",
            )
        )
    if (page + 1) * page_size < total_entries:
        nav_row.append(
            InlineKeyboardButton(
                text=t("btn_next_page"),
                callback_data=f"opt:tab:{customer_id}:{page + 1}",
            )
        )
    if nav_row:
        rows.append(nav_row)

    rows.append(
        [
            InlineKeyboardButton(
                text=t("btn_unlink_self"),
                callback_data=f"opt:unlink_ask:{customer_id}",
            )
        ]
    )
    rows.append(
        [
            InlineKeyboardButton(
                text=t("btn_back_my_tabs"),
                callback_data="opt:tabs",
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def confirm_self_unlink_keyboard(
    t: Callable[..., str], customer_id: int
) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=t("btn_confirm_unlink_yes"),
                    callback_data=f"opt:unlink_yes:{customer_id}",
                )
            ],
            [
                InlineKeyboardButton(
                    text=t("btn_cancel"),
                    callback_data=f"opt:tab:{customer_id}:0",
                )
            ],
        ]
    )
