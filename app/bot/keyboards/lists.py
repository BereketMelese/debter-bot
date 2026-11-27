from typing import Callable

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.services.lists import WhoOwesPage
from app.utils.money import format_etb


def format_age_badge(days: int, t: Callable[..., str]) -> str:
    if days <= 0:
        return t("age_today")
    if days == 1:
        return t("age_yesterday")
    return t("age_days", days=days)


def who_owes_keyboard(
    t: Callable[..., str], page_data: WhoOwesPage
) -> InlineKeyboardMarkup | None:
    if page_data.total_debtors == 0:
        return None

    rows: list[list[InlineKeyboardButton]] = []

    # 1-tap sort toggle between Highest Amount and Oldest Unpaid Debt
    if page_data.sort_by == "amount":
        rows.append(
            [
                InlineKeyboardButton(
                    text=t("btn_sort_by_age"),
                    callback_data="owes:list:age:0",
                )
            ]
        )
    else:
        rows.append(
            [
                InlineKeyboardButton(
                    text=t("btn_sort_by_amount"),
                    callback_data="owes:list:amount:0",
                )
            ]
        )

    for item in page_data.items:
        age_str = format_age_badge(item.days_overdue, t)
        btn_label = t(
            "btn_debtor_row",
            name=item.customer.display_name,
            amount=format_etb(item.owed_santim),
            currency=t("currency_etb"),
            age=age_str,
        )
        rows.append(
            [
                InlineKeyboardButton(
                    text=btn_label,
                    callback_data=f"owes:cust:{item.customer.id}:{page_data.sort_by}:{page_data.page}:0",
                )
            ]
        )

    nav_row: list[InlineKeyboardButton] = []
    if page_data.page > 0:
        nav_row.append(
            InlineKeyboardButton(
                text=t("btn_prev_page"),
                callback_data=f"owes:list:{page_data.sort_by}:{page_data.page - 1}",
            )
        )
    if (page_data.page + 1) * page_data.page_size < page_data.total_debtors:
        nav_row.append(
            InlineKeyboardButton(
                text=t("btn_next_page"),
                callback_data=f"owes:list:{page_data.sort_by}:{page_data.page + 1}",
            )
        )
    if nav_row:
        rows.append(nav_row)

    return InlineKeyboardMarkup(inline_keyboard=rows)
