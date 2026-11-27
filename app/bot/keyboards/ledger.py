from typing import Callable

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.bot.keyboards.customers import customer_button_title
from app.db.models import Customer
from app.services.customers import CUSTOMERS_PAGE_SIZE
from app.utils.money import format_etb


def ledger_empty_customers_keyboard(t: Callable[..., str]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=t("btn_add_customer"),
                    callback_data="cust:add",
                )
            ]
        ]
    )


def ledger_customer_picker_keyboard(
    t: Callable[..., str],
    customers: list[Customer],
    entry_type: str,
    page: int,
    total: int,
    page_size: int = CUSTOMERS_PAGE_SIZE,
) -> InlineKeyboardMarkup:
    action_prefix = "led:credit" if entry_type == "credit" else "led:pay"
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                text=customer_button_title(c, t),
                callback_data=f"{action_prefix}:{c.id}",
            )
        ]
        for c in customers
    ]

    nav_row: list[InlineKeyboardButton] = []
    if page > 0:
        nav_row.append(
            InlineKeyboardButton(
                text=t("btn_prev_page"),
                callback_data=f"led:pick:{entry_type}:{page - 1}",
            )
        )
    if (page + 1) * page_size < total:
        nav_row.append(
            InlineKeyboardButton(
                text=t("btn_next_page"),
                callback_data=f"led:pick:{entry_type}:{page + 1}",
            )
        )
    if nav_row:
        rows.append(nav_row)

    rows.append(
        [
            InlineKeyboardButton(
                text=t("btn_add_customer"),
                callback_data="cust:add",
            ),
            InlineKeyboardButton(
                text=t("btn_cancel"),
                callback_data="nav:cancel",
            ),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def ledger_search_picker_keyboard(
    t: Callable[..., str],
    customers: list[Customer],
    entry_type: str,
) -> InlineKeyboardMarkup:
    action_prefix = "led:credit" if entry_type == "credit" else "led:pay"
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                text=customer_button_title(c, t),
                callback_data=f"{action_prefix}:{c.id}",
            )
        ]
        for c in customers
    ]
    rows.append(
        [
            InlineKeyboardButton(
                text=t("btn_cancel"),
                callback_data=f"led:pick:{entry_type}:0",
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def credit_note_keyboard(t: Callable[..., str], nonce: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=t("btn_save_without_note"),
                    callback_data=f"led:save_cr:{nonce}",
                )
            ],
            [
                InlineKeyboardButton(
                    text=t("btn_opening_balance_chip"),
                    callback_data=f"led:save_ob:{nonce}",
                )
            ],
            [
                InlineKeyboardButton(
                    text=t("btn_cancel"),
                    callback_data="nav:cancel",
                )
            ],
        ]
    )


def payment_amount_keyboard(
    t: Callable[..., str], customer: Customer, nonce: str
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if customer.cached_balance_santim > 0:
        owed_str = format_etb(customer.cached_balance_santim)
        rows.append(
            [
                InlineKeyboardButton(
                    text=t("btn_pay_full", amount=owed_str, currency=t("currency_etb")),
                    callback_data=f"led:pay_full:{customer.id}:{nonce}",
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text=t("btn_cancel"),
                callback_data="nav:cancel",
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def confirm_overpayment_keyboard(
    t: Callable[..., str], nonce: str
) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=t("btn_confirm_overpay_yes"),
                    callback_data=f"led:overpay_yes:{nonce}",
                )
            ],
            [
                InlineKeyboardButton(
                    text=t("btn_cancel"),
                    callback_data="nav:cancel",
                )
            ],
        ]
    )


def saved_receipt_keyboard(
    t: Callable[..., str],
    entry_id: int,
    customer_id: int,
    include_undo: bool = True,
) -> InlineKeyboardMarkup:
    top_row: list[InlineKeyboardButton] = []
    if include_undo:
        top_row.append(
            InlineKeyboardButton(
                text=t("btn_undo_entry"),
                callback_data=f"led:undo:{entry_id}",
            )
        )
    top_row.append(
        InlineKeyboardButton(
            text=t("btn_share_receipt"),
            callback_data=f"led:share:{entry_id}",
        )
    )
    return InlineKeyboardMarkup(
        inline_keyboard=[
            top_row,
            [
                InlineKeyboardButton(
                    text=t("btn_open_customer_card"),
                    callback_data=f"cust:open:{customer_id}",
                )
            ],
        ]
    )


def undone_receipt_keyboard(
    t: Callable[..., str], customer_id: int
) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=t("btn_open_customer_card"),
                    callback_data=f"cust:open:{customer_id}",
                )
            ]
        ]
    )
