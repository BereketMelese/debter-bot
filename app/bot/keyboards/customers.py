from typing import Callable

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo

from app.db.models import Customer
from app.services.customers import CUSTOMERS_PAGE_SIZE
from app.services.lists import LEDGER_HISTORY_PAGE_SIZE
from app.utils.money import format_etb


def format_balance_parts(
    cached_balance_santim: int, t: Callable[..., str]
) -> tuple[str, str]:
    """Return (localized_label, formatted_amount) for customer balance."""
    if cached_balance_santim < 0:
        return t("label_credit_surplus"), format_etb(abs(cached_balance_santim))
    return t("label_owed"), format_etb(cached_balance_santim)


def customer_button_title(customer: Customer, t: Callable[..., str]) -> str:
    label, amount = format_balance_parts(customer.cached_balance_santim, t)
    if customer.cached_balance_santim == 0:
        return f"👤 {customer.display_name} — 0 {t('currency_etb')}"
    return f"👤 {customer.display_name} — {label} {amount} {t('currency_etb')}"


def customers_hub_keyboard(
    t: Callable[..., str],
    customers: list[Customer],
    page: int,
    total: int,
    page_size: int = CUSTOMERS_PAGE_SIZE,
    public_https_url: str = "",
) -> InlineKeyboardMarkup:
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
    rows.append(
        [
            InlineKeyboardButton(
                text=t("btn_add_customer"),
                callback_data="cust:add",
            )
        ]
    )

    for c in customers:
        rows.append(
            [
                InlineKeyboardButton(
                    text=customer_button_title(c, t),
                    callback_data=f"cust:open:{c.id}",
                )
            ]
        )

    nav_row: list[InlineKeyboardButton] = []
    if page > 0:
        nav_row.append(
            InlineKeyboardButton(
                text=t("btn_prev_page"),
                callback_data=f"cust:list:{page - 1}",
            )
        )
    if (page + 1) * page_size < total:
        nav_row.append(
            InlineKeyboardButton(
                text=t("btn_next_page"),
                callback_data=f"cust:list:{page + 1}",
            )
        )
    if nav_row:
        rows.append(nav_row)

    rows.append(
        [
            InlineKeyboardButton(
                text=t("btn_todays_summary"),
                callback_data="sum:today",
            ),
            InlineKeyboardButton(
                text=t("btn_open_settings"),
                callback_data="st:open",
            ),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def search_results_keyboard(
    t: Callable[..., str], customers: list[Customer]
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                text=customer_button_title(c, t),
                callback_data=f"cust:open:{c.id}",
            )
        ]
        for c in customers
    ]
    rows.append(
        [
            InlineKeyboardButton(
                text=t("btn_add_customer"),
                callback_data="cust:add",
            ),
            InlineKeyboardButton(
                text=t("btn_back_customers"),
                callback_data="cust:list:0",
            ),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def duplicate_name_keyboard(
    t: Callable[..., str], existing_customer_id: int
) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=t("btn_dup_open_existing"),
                    callback_data=f"cust:open:{existing_customer_id}",
                )
            ],
            [
                InlineKeyboardButton(
                    text=t("btn_dup_save_anyway"),
                    callback_data="cust:dup_proceed",
                )
            ],
            [
                InlineKeyboardButton(
                    text=t("btn_cancel"),
                    callback_data="cust:list:0",
                )
            ],
        ]
    )


def skip_phone_keyboard(t: Callable[..., str]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=t("btn_skip_phone"),
                    callback_data="cust:skip_phone",
                )
            ],
            [
                InlineKeyboardButton(
                    text=t("btn_cancel"),
                    callback_data="cust:list:0",
                )
            ],
        ]
    )


def customer_card_keyboard(
    t: Callable[..., str],
    customer_id: int,
    is_linked: bool = False,
    owes_money: bool = False,
    hist_page: int = 0,
    total_entries: int = 0,
    page_size: int = LEDGER_HISTORY_PAGE_SIZE,
    hist_cb_prefix: str | None = None,
    back_cb: str = "cust:list:0",
    back_label_key: str = "btn_back_customers",
    is_shop_owner: bool = True,
) -> InlineKeyboardMarkup:
    prefix = hist_cb_prefix or f"cust:hist:{customer_id}"
    comm_row: list[InlineKeyboardButton] = []
    if owes_money:
        comm_row.append(
            InlineKeyboardButton(
                text=t("btn_cust_remind"),
                callback_data=f"rem:send:{customer_id}",
            )
        )
    if is_shop_owner or not is_linked:
        link_btn_text = (
            t("btn_cust_linked_manage") if is_linked else t("btn_cust_link_qr")
        )
        comm_row.append(
            InlineKeyboardButton(
                text=link_btn_text,
                callback_data=f"opt:invite:{customer_id}",
            )
        )
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                text=t("btn_cust_credit"),
                callback_data=f"led:credit:{customer_id}",
            ),
            InlineKeyboardButton(
                text=t("btn_cust_payment"),
                callback_data=f"led:pay:{customer_id}",
            ),
        ],
    ]
    if comm_row:
        rows.append(comm_row)

    nav_row: list[InlineKeyboardButton] = []
    if hist_page > 0:
        nav_row.append(
            InlineKeyboardButton(
                text=t("btn_prev_page"),
                callback_data=f"{prefix}:{hist_page - 1}",
            )
        )
    if (hist_page + 1) * page_size < total_entries:
        nav_row.append(
            InlineKeyboardButton(
                text=t("btn_next_page"),
                callback_data=f"{prefix}:{hist_page + 1}",
            )
        )
    if nav_row:
        rows.append(nav_row)

    if is_shop_owner:
        rows.append(
            [
                InlineKeyboardButton(
                    text=t("btn_cust_edit"),
                    callback_data=f"cust:edit:{customer_id}",
                ),
                InlineKeyboardButton(
                    text=t("btn_cust_delete"),
                    callback_data=f"cust:del_ask:{customer_id}",
                ),
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text=t(back_label_key),
                callback_data=back_cb,
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def edit_customer_menu_keyboard(
    t: Callable[..., str], customer_id: int
) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=t("btn_edit_cust_name"),
                    callback_data=f"cust:edit_name:{customer_id}",
                )
            ],
            [
                InlineKeyboardButton(
                    text=t("btn_edit_cust_phone"),
                    callback_data=f"cust:edit_phone:{customer_id}",
                )
            ],
            [
                InlineKeyboardButton(
                    text=t("btn_cancel"),
                    callback_data=f"cust:open:{customer_id}",
                )
            ],
        ]
    )


def edit_phone_keyboard(
    t: Callable[..., str], customer_id: int, has_phone: bool
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if has_phone:
        rows.append(
            [
                InlineKeyboardButton(
                    text=t("btn_clear_phone"),
                    callback_data=f"cust:clear_phone:{customer_id}",
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text=t("btn_cancel"),
                callback_data=f"cust:open:{customer_id}",
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def confirm_delete_keyboard(
    t: Callable[..., str], customer_id: int
) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=t("btn_confirm_delete_yes"),
                    callback_data=f"cust:del_yes:{customer_id}",
                )
            ],
            [
                InlineKeyboardButton(
                    text=t("btn_cancel"),
                    callback_data=f"cust:open:{customer_id}",
                )
            ],
        ]
    )
