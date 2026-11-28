import base64
from datetime import date, datetime, time, timezone
import logging
import secrets
from typing import Any

from aiohttp import web
from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.types import BufferedInputFile, ReplyKeyboardRemove
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.handlers.optin import (
    notify_linked_customer_on_entry,
    notify_linked_customer_on_undo,
)
from app.bot.keyboards.customers import format_balance_parts
from app.bot.keyboards.optin import owner_dispute_alert_keyboard
from app.config import Settings
from app.db.models import Customer, Shop, TelegramUser, utcnow
from app.i18n import DEFAULT_LANG, I18nCatalog
from app.services.customers import (
    CustomerValidationError,
    create_customer,
    delete_customer,
    find_duplicate_customer,
    get_shop_customer,
    update_customer_name,
    update_customer_phone,
    validate_customer_name,
)
from app.services.export import generate_shop_ledger_csv_bytes
from app.services.helpers import (
    HelperDomainError,
    generate_helper_invite_token,
    leave_shop_as_helper,
    list_shop_helpers,
    remove_shop_helper_by_owner,
)
from app.services.ledger import (
    UNDO_WINDOW_SECONDS,
    LedgerDomainError,
    record_ledger_entry,
    undo_ledger_entry,
)
from app.services.lists import (
    CustomerLedgerPage,
    ShopHistoryRow,
    compute_days_since_eat,
    get_customer_ledger_page,
    get_dashboard_insights,
    get_shop_history_page,
    get_who_owes_me_page,
)
from app.services.onboarding import (
    ShopNameValidationError,
    accept_privacy_notice,
    create_or_rename_shop,
    get_user_and_shop,
    get_user_shop_and_role,
    upsert_user_language,
)
from app.services.optin import (
    OptInDomainError,
    generate_customer_invite_token,
    get_linked_tab_for_user,
    list_linked_tabs_for_user,
    mark_entry_confirmed_or_disputed,
    unlink_customer_by_owner,
    unlink_customer_self,
    void_disputed_entry_by_owner,
)
from app.services.summary import (
    ReminderDomainError,
    check_customer_remindable,
    compute_daily_summary,
    mark_customer_reminded,
    toggle_shop_daily_summary,
)
from app.utils.ethiopian_cal import EAT_TZ, format_date_for_lang, format_time_eat, to_eat
from app.utils.money import (
    MoneyParseError,
    format_etb,
    parse_etb_to_santim,
    sanitize_note,
)
from app.utils.qr import generate_qr_png_bytes
from app.webapp.auth import AuthenticatedWebUser
from app.webapp.keys import BOT_KEY, I18N_KEY, SETTINGS_KEY

logger = logging.getLogger(__name__)


def _balance_kind(santim: int) -> str:
    if santim > 0:
        return "owed"
    if santim < 0:
        return "credit"
    return "zero"


def _serialize_customer(c: Customer, now: datetime | None = None) -> dict[str, Any]:
    return {
        "id": c.id,
        "display_name": c.display_name,
        "phone": c.phone,
        "is_linked": c.linked_telegram_id is not None,
        "balance_santim": c.cached_balance_santim,
        "balance_etb": format_etb(abs(c.cached_balance_santim)),
        "balance_type": _balance_kind(c.cached_balance_santim),
        "days_overdue": (
            compute_days_since_eat(c.oldest_unpaid_at, now=now)
            if c.cached_balance_santim > 0
            else 0
        ),
    }


def _serialize_history_row(row: ShopHistoryRow, lang: str) -> dict[str, Any]:
    return {
        "entry_id": row.entry_id,
        "customer_id": row.customer_id,
        "customer_name": row.customer_name,
        "entry_type": row.entry_type,
        "amount_santim": row.amount_santim,
        "amount_etb": format_etb(row.amount_santim),
        "balance_after_santim": row.balance_after_santim,
        "balance_after_etb": format_etb(abs(row.balance_after_santim)),
        "balance_after_type": _balance_kind(row.balance_after_santim),
        "note": row.note,
        "recorded_by_name": row.recorded_by_name,
        "is_opening_balance": row.is_opening_balance,
        "confirmation_status": row.confirmation_status,
        "date_label": format_date_for_lang(row.created_at, lang),
        "time_label": format_time_eat(row.created_at),
    }


def _serialize_ledger_page(
    ledger_page: CustomerLedgerPage, lang: str, include_owner_actions: bool
) -> dict[str, Any]:
    now_utc = datetime.now(timezone.utc)
    items_out: list[dict[str, Any]] = []
    for item in ledger_page.items:
        created_utc = (
            item.created_at.replace(tzinfo=timezone.utc)
            if item.created_at.tzinfo is None
            else item.created_at.astimezone(timezone.utc)
        )
        age_sec = (now_utc - created_utc).total_seconds()
        items_out.append(
            {
                "entry_id": item.entry_id,
                "entry_type": item.entry_type,
                "amount_santim": item.amount_santim,
                "amount_etb": format_etb(item.amount_santim),
                "running_balance_santim": item.running_balance_santim,
                "running_balance_etb": format_etb(abs(item.running_balance_santim)),
                "running_balance_type": _balance_kind(item.running_balance_santim),
                "note": item.note,
                "recorded_by_name": item.recorded_by_name,
                "is_opening_balance": item.is_opening_balance,
                "confirmation_status": item.confirmation_status,
                "date_label": format_date_for_lang(item.created_at, lang),
                "time_label": format_time_eat(item.created_at),
                "can_undo": include_owner_actions and (0 <= age_sec <= UNDO_WINDOW_SECONDS),
                "can_void_dispute": include_owner_actions
                and item.confirmation_status == "disputed",
            }
        )

    total_pages = max(
        1,
        (ledger_page.total_entries + ledger_page.page_size - 1)
        // ledger_page.page_size,
    )
    return {
        "customer": _serialize_customer(ledger_page.customer),
        "total_credit_etb": format_etb(ledger_page.total_credit_santim),
        "total_paid_etb": format_etb(ledger_page.total_paid_santim),
        "credit_entries_count": ledger_page.credit_entries_count,
        "payment_entries_count": ledger_page.payment_entries_count,
        "total_entries": ledger_page.total_entries,
        "page": ledger_page.page,
        "total_pages": total_pages,
        "items": items_out,
    }


def _json_error(
    status: int,
    i18n: I18nCatalog,
    lang: str,
    error_key: str,
    extra: dict[str, Any] | None = None,
) -> web.Response:
    try:
        msg = i18n.get(lang, error_key)
    except KeyError:
        msg = error_key
    payload: dict[str, Any] = {"ok": False, "error_key": error_key, "message": msg}
    if extra:
        payload.update(extra)
    return web.json_response(payload, status=status)


async def _parse_json_body(request: web.Request) -> dict[str, Any]:
    try:
        data = await request.json()
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def register_api_routes(app: web.Application) -> None:
    routes = web.RouteTableDef()

    @routes.get("/api/health")
    async def api_health(_request: web.Request) -> web.Response:
        return web.json_response({"ok": True})

    @routes.get("/api/bootstrap")
    async def api_bootstrap(request: web.Request) -> web.Response:
        session: AsyncSession = request["session"]
        auth_user: AuthenticatedWebUser = request["auth_user"]
        i18n: I18nCatalog = request.app[I18N_KEY]

        db_user, db_shop, shop_role = await get_user_shop_and_role(
            session, auth_user.telegram_id
        )
        lang = (
            db_user.language
            if db_user is not None
            else ("en" if auth_user.language_code == "en" else DEFAULT_LANG)
        )

        shop_payload = None
        summary_payload = None
        insights_payload = None
        customers_payload: list[dict[str, Any]] = []
        helpers_payload: list[dict[str, Any]] = []

        if db_shop is not None:
            shop_payload = {
                "id": db_shop.id,
                "name": db_shop.name,
                "daily_summary_enabled": db_shop.daily_summary_enabled,
            }
            if shop_role == "owner":
                helpers_payload = [
                    {
                        "id": h.id,
                        "display_name": h.display_name,
                        "added_date": format_date_for_lang(h.added_at, lang),
                    }
                    for h in await list_shop_helpers(session, db_shop.id)
                ]
            stats = await compute_daily_summary(session, db_shop.id)
            summary_payload = {
                "date_label": format_date_for_lang(stats.reference_dt, lang),
                "credit_today_santim": stats.credit_today_santim,
                "credit_today_etb": format_etb(stats.credit_today_santim),
                "credit_count": stats.credit_count,
                "payments_today_santim": stats.payments_today_santim,
                "payments_today_etb": format_etb(stats.payments_today_santim),
                "payment_count": stats.payment_count,
                "total_outstanding_santim": stats.total_outstanding_santim,
                "total_outstanding_etb": format_etb(stats.total_outstanding_santim),
                "debtors_count": stats.debtors_count,
            }
            now_utc = datetime.now(timezone.utc)
            ins = await get_dashboard_insights(session, db_shop.id, now=now_utc)
            insights_payload = {
                "total_customers": ins.total_customers,
                "linked_customers_count": ins.linked_customers_count,
                "customer_credit_count": ins.customer_credit_count,
                "customer_credit_total_etb": format_etb(
                    ins.customer_credit_total_santim
                ),
                "disputed_entries_count": ins.disputed_entries_count,
                "overdue_7d_count": ins.overdue_7d_count,
                "overdue_7d_etb": format_etb(ins.overdue_7d_santim),
                "top_debtors": [
                    {
                        **_serialize_customer(d.customer, now=now_utc),
                        "days_overdue": d.days_overdue,
                    }
                    for d in ins.top_debtors
                ],
                "recent_entries": [
                    _serialize_history_row(r, lang) for r in ins.recent_entries
                ],
            }
            cust_stmt = (
                select(Customer)
                .where(Customer.shop_id == db_shop.id)
                .order_by(Customer.updated_at.desc(), Customer.id.desc())
                .limit(300)
            )
            cust_rows = list((await session.execute(cust_stmt)).scalars().all())
            customers_payload = [_serialize_customer(c, now=now_utc) for c in cust_rows]

        tabs = await list_linked_tabs_for_user(session, auth_user.telegram_id)
        tabs_payload = [
            {
                "customer_id": t_item.customer.id,
                "shop_id": t_item.shop.id,
                "shop_name": t_item.shop.name,
                "customer_name": t_item.customer.display_name,
                "balance_santim": t_item.customer.cached_balance_santim,
                "balance_etb": format_etb(abs(t_item.customer.cached_balance_santim)),
                "balance_type": _balance_kind(t_item.customer.cached_balance_santim),
            }
            for t_item in tabs
        ]

        return web.json_response(
            {
                "ok": True,
                "user": {
                    "telegram_id": auth_user.telegram_id,
                    "first_name": auth_user.first_name,
                    "language": lang,
                    "privacy_accepted": bool(
                        db_user is not None and db_user.privacy_accepted_at is not None
                    ),
                },
                "locales": i18n.export_all(),
                "shop": shop_payload,
                "shop_role": shop_role,
                "helpers": helpers_payload,
                "summary": summary_payload,
                "insights": insights_payload,
                "customers": customers_payload,
                "linked_tabs": tabs_payload,
            }
        )

    @routes.post("/api/onboarding")
    async def api_onboarding(request: web.Request) -> web.Response:
        session: AsyncSession = request["session"]
        auth_user: AuthenticatedWebUser = request["auth_user"]
        settings: Settings = request.app[SETTINGS_KEY]
        i18n: I18nCatalog = request.app[I18N_KEY]

        body = await _parse_json_body(request)
        lang = str(body.get("language") or DEFAULT_LANG)
        if lang not in ("am", "en"):
            lang = DEFAULT_LANG

        if not body.get("accept_privacy"):
            return _json_error(400, i18n, lang, "privacy_notice")

        raw_name = str(body.get("shop_name") or "")
        await upsert_user_language(session, auth_user.telegram_id, lang)
        await accept_privacy_notice(
            session, auth_user.telegram_id, settings.privacy_version
        )
        try:
            shop, _ = await create_or_rename_shop(
                session,
                telegram_id=auth_user.telegram_id,
                raw_name=raw_name,
                privacy_version=settings.privacy_version,
            )
        except ShopNameValidationError as exc:
            return _json_error(400, i18n, lang, exc.i18n_key)

        return web.json_response(
            {
                "ok": True,
                "shop": {
                    "id": shop.id,
                    "name": shop.name,
                    "daily_summary_enabled": shop.daily_summary_enabled,
                },
            }
        )

    @routes.post("/api/settings")
    async def api_update_settings(request: web.Request) -> web.Response:
        session: AsyncSession = request["session"]
        auth_user: AuthenticatedWebUser = request["auth_user"]
        settings: Settings = request.app[SETTINGS_KEY]
        i18n: I18nCatalog = request.app[I18N_KEY]

        db_user, db_shop, shop_role = await get_user_shop_and_role(
            session, auth_user.telegram_id
        )
        lang = db_user.language if db_user is not None else DEFAULT_LANG
        body = await _parse_json_body(request)

        if "language" in body and body["language"] in ("am", "en"):
            lang = str(body["language"])
            await upsert_user_language(session, auth_user.telegram_id, lang)

        if "shop_name" in body and db_shop is not None:
            if shop_role != "owner":
                return _json_error(403, i18n, lang, "err_owner_only_action")
            try:
                db_shop, _ = await create_or_rename_shop(
                    session,
                    telegram_id=auth_user.telegram_id,
                    raw_name=str(body["shop_name"]),
                    privacy_version=settings.privacy_version,
                )
            except ShopNameValidationError as exc:
                return _json_error(400, i18n, lang, exc.i18n_key)

        if body.get("toggle_daily_summary") and db_shop is not None:
            if shop_role != "owner":
                return _json_error(403, i18n, lang, "err_owner_only_action")
            db_shop = await toggle_shop_daily_summary(session, db_shop.id)

        return web.json_response(
            {
                "ok": True,
                "language": lang,
                "shop": (
                    {
                        "id": db_shop.id,
                        "name": db_shop.name,
                        "daily_summary_enabled": db_shop.daily_summary_enabled,
                    }
                    if db_shop is not None
                    else None
                ),
            }
        )

    @routes.post("/api/customers")
    async def api_create_customer(request: web.Request) -> web.Response:
        session: AsyncSession = request["session"]
        auth_user: AuthenticatedWebUser = request["auth_user"]
        i18n: I18nCatalog = request.app[I18N_KEY]

        db_user, db_shop = await get_user_and_shop(session, auth_user.telegram_id)
        lang = db_user.language if db_user is not None else DEFAULT_LANG
        if db_shop is None:
            return _json_error(403, i18n, lang, "err_customer_not_found")

        body = await _parse_json_body(request)
        raw_name = str(body.get("display_name") or "")
        raw_phone = body.get("phone")
        phone_val = (
            str(raw_phone).strip()
            if isinstance(raw_phone, str) and raw_phone.strip()
            else None
        )

        try:
            clean_display, norm_name = validate_customer_name(raw_name)
        except CustomerValidationError as exc:
            return _json_error(400, i18n, lang, exc.i18n_key)

        if not body.get("force_duplicate"):
            dup = await find_duplicate_customer(session, db_shop.id, norm_name)
            if dup is not None:
                return _json_error(
                    409,
                    i18n,
                    lang,
                    "dup_customer_warning",
                    extra={
                        "code": "DUPLICATE_NAME",
                        "existing_customer": _serialize_customer(dup),
                        "message": i18n.get(
                            lang, "dup_customer_warning", existing_name=dup.display_name
                        ),
                    },
                )

        try:
            customer = await create_customer(
                session,
                shop_id=db_shop.id,
                display_name=clean_display,
                phone=phone_val,
            )
        except CustomerValidationError as exc:
            return _json_error(400, i18n, lang, exc.i18n_key)

        return web.json_response(
            {"ok": True, "customer": _serialize_customer(customer)}, status=201
        )

    @routes.patch("/api/customers/{customer_id:\\d+}")
    async def api_update_customer(request: web.Request) -> web.Response:
        session: AsyncSession = request["session"]
        auth_user: AuthenticatedWebUser = request["auth_user"]
        i18n: I18nCatalog = request.app[I18N_KEY]

        db_user, db_shop, shop_role = await get_user_shop_and_role(
            session, auth_user.telegram_id
        )
        lang = db_user.language if db_user is not None else DEFAULT_LANG
        if db_shop is None:
            return _json_error(403, i18n, lang, "err_customer_not_found")
        if shop_role != "owner":
            return _json_error(403, i18n, lang, "err_owner_only_action")

        cid = int(request.match_info["customer_id"])
        body = await _parse_json_body(request)
        customer = await get_shop_customer(session, db_shop.id, cid)
        if customer is None:
            return _json_error(404, i18n, lang, "err_customer_not_found")

        try:
            if "display_name" in body:
                customer = await update_customer_name(
                    session, db_shop.id, cid, str(body["display_name"])
                )
            if "phone" in body and customer is not None:
                raw_p = body["phone"]
                p_val = (
                    str(raw_p).strip()
                    if isinstance(raw_p, str) and str(raw_p).strip()
                    else None
                )
                customer = await update_customer_phone(
                    session, db_shop.id, cid, p_val
                )
        except CustomerValidationError as exc:
            return _json_error(400, i18n, lang, exc.i18n_key)

        if customer is None:
            return _json_error(404, i18n, lang, "err_customer_not_found")
        return web.json_response({"ok": True, "customer": _serialize_customer(customer)})

    @routes.delete("/api/customers/{customer_id:\\d+}")
    async def api_delete_customer(request: web.Request) -> web.Response:
        session: AsyncSession = request["session"]
        auth_user: AuthenticatedWebUser = request["auth_user"]
        i18n: I18nCatalog = request.app[I18N_KEY]

        db_user, db_shop, shop_role = await get_user_shop_and_role(
            session, auth_user.telegram_id
        )
        lang = db_user.language if db_user is not None else DEFAULT_LANG
        if db_shop is None:
            return _json_error(403, i18n, lang, "err_customer_not_found")
        if shop_role != "owner":
            return _json_error(403, i18n, lang, "err_owner_only_action")

        cid = int(request.match_info["customer_id"])
        deleted_name = await delete_customer(session, db_shop.id, cid)
        if deleted_name is None:
            return _json_error(404, i18n, lang, "err_customer_not_found")
        return web.json_response({"ok": True, "deleted_name": deleted_name})

    @routes.get("/api/customers/{customer_id:\\d+}/ledger")
    async def api_customer_ledger(request: web.Request) -> web.Response:
        session: AsyncSession = request["session"]
        auth_user: AuthenticatedWebUser = request["auth_user"]
        i18n: I18nCatalog = request.app[I18N_KEY]

        db_user, db_shop, shop_role = await get_user_shop_and_role(
            session, auth_user.telegram_id
        )
        lang = db_user.language if db_user is not None else DEFAULT_LANG
        if db_shop is None:
            return _json_error(403, i18n, lang, "err_customer_not_found")

        cid = int(request.match_info["customer_id"])
        raw_page = request.query.get("page", "0")
        page = int(raw_page) if raw_page.isdigit() else 0
        entry_filter = request.query.get("filter", "all")
        if entry_filter not in ("all", "credit", "payment"):
            entry_filter = "all"

        ledger_page = await get_customer_ledger_page(
            session,
            db_shop.id,
            cid,
            page=page,
            page_size=100,
            entry_filter=entry_filter,
        )
        if ledger_page is None:
            return _json_error(404, i18n, lang, "err_customer_not_found")

        data = _serialize_ledger_page(
            ledger_page, lang, include_owner_actions=(shop_role == "owner")
        )
        data["ok"] = True
        data["filter"] = entry_filter
        return web.json_response(data)

    @routes.get("/api/history")
    async def api_shop_history(request: web.Request) -> web.Response:
        session: AsyncSession = request["session"]
        auth_user: AuthenticatedWebUser = request["auth_user"]
        i18n: I18nCatalog = request.app[I18N_KEY]

        db_user, db_shop = await get_user_and_shop(session, auth_user.telegram_id)
        lang = db_user.language if db_user is not None else DEFAULT_LANG
        if db_shop is None:
            return _json_error(403, i18n, lang, "err_customer_not_found")

        filter_type = request.query.get("type", "all")
        if filter_type not in ("all", "credit", "payment", "disputed"):
            filter_type = "all"
        q = request.query.get("q", "")
        raw_page = request.query.get("page", "0")
        page = int(raw_page) if raw_page.isdigit() else 0

        hist = await get_shop_history_page(
            session,
            db_shop.id,
            filter_type=filter_type,
            search_query=q,
            page=page,
            page_size=40,
        )
        total_pages = max(
            1, (hist.total_entries + hist.page_size - 1) // hist.page_size
        )
        return web.json_response(
            {
                "ok": True,
                "filter_type": filter_type,
                "query": q,
                "total_entries": hist.total_entries,
                "filtered_credit_etb": format_etb(hist.filtered_credit_santim),
                "filtered_paid_etb": format_etb(hist.filtered_paid_santim),
                "page": hist.page,
                "total_pages": total_pages,
                "items": [_serialize_history_row(r, lang) for r in hist.items],
            }
        )

    @routes.get("/api/who-owes")
    async def api_who_owes(request: web.Request) -> web.Response:
        session: AsyncSession = request["session"]
        auth_user: AuthenticatedWebUser = request["auth_user"]
        i18n: I18nCatalog = request.app[I18N_KEY]

        db_user, db_shop = await get_user_and_shop(session, auth_user.telegram_id)
        lang = db_user.language if db_user is not None else DEFAULT_LANG
        if db_shop is None:
            return _json_error(403, i18n, lang, "err_customer_not_found")

        sort_by = request.query.get("sort", "amount")
        raw_page = request.query.get("page", "0")
        page = int(raw_page) if raw_page.isdigit() else 0

        owes_page = await get_who_owes_me_page(
            session, db_shop.id, sort_by=sort_by, page=page, page_size=50
        )
        return web.json_response(
            {
                "ok": True,
                "sort_by": owes_page.sort_by,
                "total_debtors": owes_page.total_debtors,
                "total_owed_santim": owes_page.total_owed_santim,
                "total_owed_etb": format_etb(owes_page.total_owed_santim),
                "items": [
                    {
                        **_serialize_customer(item.customer),
                        "days_overdue": item.days_overdue,
                    }
                    for item in owes_page.items
                ],
            }
        )

    @routes.post("/api/entries")
    async def api_record_entry(request: web.Request) -> web.Response:
        session: AsyncSession = request["session"]
        auth_user: AuthenticatedWebUser = request["auth_user"]
        i18n: I18nCatalog = request.app[I18N_KEY]
        bot: Bot | None = request.app.get(BOT_KEY)

        db_user, db_shop = await get_user_and_shop(session, auth_user.telegram_id)
        lang = db_user.language if db_user is not None else DEFAULT_LANG
        if db_shop is None:
            return _json_error(403, i18n, lang, "err_customer_not_found")

        body = await _parse_json_body(request)
        raw_cid = body.get("customer_id")
        if not isinstance(raw_cid, int):
            return _json_error(400, i18n, lang, "err_customer_not_found")

        entry_type = str(body.get("entry_type") or "")
        if entry_type not in ("credit", "payment"):
            return _json_error(400, i18n, lang, "err_amount_invalid")

        try:
            amount_santim = parse_etb_to_santim(str(body.get("amount") or ""))
            clean_note = sanitize_note(
                str(body["note"]) if body.get("note") is not None else None
            )
        except MoneyParseError as exc:
            return _json_error(400, i18n, lang, exc.i18n_key)

        customer = await get_shop_customer(session, db_shop.id, raw_cid)
        if customer is None:
            return _json_error(404, i18n, lang, "err_customer_not_found")

        if entry_type == "payment":
            current_owed = max(0, customer.cached_balance_santim)
            if amount_santim > current_owed and not body.get("confirm_overpayment"):
                resulting_surplus = abs(customer.cached_balance_santim - amount_santim)
                return _json_error(
                    409,
                    i18n,
                    lang,
                    "confirm_overpayment",
                    extra={
                        "code": "OVERPAYMENT_CONFIRM_REQUIRED",
                        "owed_etb": format_etb(current_owed),
                        "paid_etb": format_etb(amount_santim),
                        "surplus_etb": format_etb(resulting_surplus),
                    },
                )

        is_opening_bal = bool(body.get("is_opening_balance")) and entry_type == "credit"
        custom_created_at: datetime | None = None
        raw_entry_date = body.get("entry_date")
        if is_opening_bal and isinstance(raw_entry_date, str) and raw_entry_date.strip():
            try:
                parsed_d = date.fromisoformat(raw_entry_date.strip())
                today_eat = to_eat(utcnow()).date()
                if parsed_d > today_eat:
                    return _json_error(400, i18n, lang, "err_amount_invalid")
                if parsed_d < today_eat:
                    custom_created_at = datetime.combine(
                        parsed_d, time(12, 0), tzinfo=EAT_TZ
                    ).astimezone(timezone.utc)
            except ValueError:
                return _json_error(400, i18n, lang, "err_amount_invalid")

        client_idem = str(body.get("idempotency_key") or secrets.token_hex(8))[:48]
        idem_key = f"web:{db_shop.id}:{raw_cid}:{client_idem}"

        try:
            entry, updated_customer, created = await record_ledger_entry(
                session,
                shop_id=db_shop.id,
                customer_id=raw_cid,
                entry_type=entry_type,
                amount_santim=amount_santim,
                idempotency_key=idem_key,
                note=clean_note,
                created_at=custom_created_at,
                recorded_by_telegram_id=auth_user.telegram_id,
                is_opening_balance=is_opening_bal,
            )
        except LedgerDomainError as exc:
            return _json_error(400, i18n, lang, exc.i18n_key)

        notif_status = ""
        if created and bot is not None:
            notif_status = await notify_linked_customer_on_entry(
                bot, session, db_shop, entry, updated_customer, i18n
            )

        t = i18n.translator(lang)
        bal_label, bal_amount = format_balance_parts(
            updated_customer.cached_balance_santim, t
        )
        note_part = t("share_note_part", note=entry.note) if entry.note else ""
        share_key = (
            "share_credit_body"
            if entry.entry_type == "credit"
            else "share_payment_body"
        )
        share_text = t(
            share_key,
            name=updated_customer.display_name,
            shop_name=db_shop.name,
            date=format_date_for_lang(entry.created_at, lang),
            amount=format_etb(entry.amount_santim),
            note_part=note_part,
            balance_label=bal_label,
            balance_amount=bal_amount,
        )

        return web.json_response(
            {
                "ok": True,
                "created": created,
                "notif_status": notif_status,
                "share_text": share_text,
                "entry": {
                    "entry_id": entry.id,
                    "entry_type": entry.entry_type,
                    "amount_santim": entry.amount_santim,
                    "amount_etb": format_etb(entry.amount_santim),
                    "note": entry.note,
                },
                "customer": _serialize_customer(updated_customer),
            },
            status=201 if created else 200,
        )

    @routes.post("/api/entries/{entry_id:\\d+}/undo")
    async def api_undo_entry(request: web.Request) -> web.Response:
        session: AsyncSession = request["session"]
        auth_user: AuthenticatedWebUser = request["auth_user"]
        i18n: I18nCatalog = request.app[I18N_KEY]
        bot: Bot | None = request.app.get(BOT_KEY)

        db_user, db_shop, shop_role = await get_user_shop_and_role(
            session, auth_user.telegram_id
        )
        lang = db_user.language if db_user is not None else DEFAULT_LANG
        if db_shop is None:
            return _json_error(403, i18n, lang, "err_entry_not_found")
        if shop_role != "owner":
            return _json_error(403, i18n, lang, "err_owner_only_action")

        entry_id = int(request.match_info["entry_id"])
        try:
            entry, customer = await undo_ledger_entry(session, db_shop.id, entry_id)
        except LedgerDomainError as exc:
            return _json_error(400, i18n, lang, exc.i18n_key)

        if bot is not None:
            await notify_linked_customer_on_undo(
                bot, session, db_shop, entry, customer, i18n
            )

        return web.json_response(
            {"ok": True, "customer": _serialize_customer(customer)}
        )

    @routes.post("/api/entries/{entry_id:\\d+}/void-dispute")
    async def api_void_disputed_entry(request: web.Request) -> web.Response:
        session: AsyncSession = request["session"]
        auth_user: AuthenticatedWebUser = request["auth_user"]
        i18n: I18nCatalog = request.app[I18N_KEY]
        bot: Bot | None = request.app.get(BOT_KEY)

        db_user, db_shop, shop_role = await get_user_shop_and_role(
            session, auth_user.telegram_id
        )
        lang = db_user.language if db_user is not None else DEFAULT_LANG
        if db_shop is None:
            return _json_error(403, i18n, lang, "err_entry_not_found")
        if shop_role != "owner":
            return _json_error(403, i18n, lang, "err_owner_only_action")

        entry_id = int(request.match_info["entry_id"])
        try:
            entry, customer = await void_disputed_entry_by_owner(
                session, db_shop.id, entry_id
            )
        except OptInDomainError as exc:
            return _json_error(400, i18n, lang, exc.i18n_key)

        if bot is not None and customer.linked_telegram_id is not None:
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

        return web.json_response(
            {"ok": True, "customer": _serialize_customer(customer)}
        )

    @routes.post("/api/customers/{customer_id:\\d+}/invite")
    async def api_customer_invite(request: web.Request) -> web.Response:
        session: AsyncSession = request["session"]
        auth_user: AuthenticatedWebUser = request["auth_user"]
        i18n: I18nCatalog = request.app[I18N_KEY]
        bot: Bot | None = request.app.get(BOT_KEY)

        db_user, db_shop = await get_user_and_shop(session, auth_user.telegram_id)
        lang = db_user.language if db_user is not None else DEFAULT_LANG
        if db_shop is None:
            return _json_error(403, i18n, lang, "err_customer_not_found")

        cid = int(request.match_info["customer_id"])
        customer = await get_shop_customer(session, db_shop.id, cid)
        if customer is None:
            return _json_error(404, i18n, lang, "err_customer_not_found")

        token = await generate_customer_invite_token(session, db_shop.id, cid)
        bot_username = "debter_bot"
        if bot is not None:
            try:
                me = await bot.get_me()
                if me.username:
                    bot_username = me.username
            except Exception:
                pass

        deep_link = f"https://t.me/{bot_username}?start=inv_{token}"
        png_bytes = generate_qr_png_bytes(deep_link)
        qr_data_url = "data:image/png;base64," + base64.b64encode(png_bytes).decode(
            "ascii"
        )
        t = i18n.translator(lang)
        forward_text = t(
            "invite_forward_snippet",
            name=customer.display_name,
            shop_name=db_shop.name,
            deep_link=deep_link,
        )
        return web.json_response(
            {
                "ok": True,
                "deep_link": deep_link,
                "qr_data_url": qr_data_url,
                "forward_text": forward_text,
            }
        )

    @routes.post("/api/customers/{customer_id:\\d+}/unlink")
    async def api_owner_unlink_customer(request: web.Request) -> web.Response:
        session: AsyncSession = request["session"]
        auth_user: AuthenticatedWebUser = request["auth_user"]
        i18n: I18nCatalog = request.app[I18N_KEY]

        db_user, db_shop, shop_role = await get_user_shop_and_role(
            session, auth_user.telegram_id
        )
        lang = db_user.language if db_user is not None else DEFAULT_LANG
        if db_shop is None:
            return _json_error(403, i18n, lang, "err_customer_not_found")
        if shop_role != "owner":
            return _json_error(403, i18n, lang, "err_owner_only_action")

        cid = int(request.match_info["customer_id"])
        res = await unlink_customer_by_owner(session, db_shop.id, cid)
        if res is None:
            return _json_error(404, i18n, lang, "err_customer_not_found")
        customer, _ = res
        return web.json_response(
            {"ok": True, "customer": _serialize_customer(customer)}
        )

    @routes.post("/api/customers/{customer_id:\\d+}/remind")
    async def api_remind_customer(request: web.Request) -> web.Response:
        session: AsyncSession = request["session"]
        auth_user: AuthenticatedWebUser = request["auth_user"]
        i18n: I18nCatalog = request.app[I18N_KEY]
        bot: Bot | None = request.app.get(BOT_KEY)

        db_user, db_shop = await get_user_and_shop(session, auth_user.telegram_id)
        lang = db_user.language if db_user is not None else DEFAULT_LANG
        if db_shop is None:
            return _json_error(403, i18n, lang, "err_customer_not_found")

        cid = int(request.match_info["customer_id"])
        customer = await get_shop_customer(session, db_shop.id, cid)
        if customer is None:
            return _json_error(404, i18n, lang, "err_customer_not_found")

        try:
            can_push_now = check_customer_remindable(customer)
        except ReminderDomainError as exc:
            return _json_error(400, i18n, lang, exc.i18n_key)

        t = i18n.translator(lang)
        oldest_dt = customer.oldest_unpaid_at or utcnow()
        copy_text = t(
            "share_reminder_body",
            name=customer.display_name,
            shop_name=db_shop.name,
            amount=format_etb(customer.cached_balance_santim),
            oldest_date=format_date_for_lang(oldest_dt, lang),
        )

        if customer.linked_telegram_id is None or bot is None:
            return web.json_response(
                {"ok": True, "delivery": "manual_unlinked", "copy_text": copy_text}
            )

        if not can_push_now:
            return web.json_response(
                {"ok": True, "delivery": "cooldown_manual", "copy_text": copy_text}
            )

        cust_tg_id = customer.linked_telegram_id
        tg_user = await session.get(TelegramUser, cust_tg_id)
        cust_lang = tg_user.language if tg_user is not None else DEFAULT_LANG
        cust_t = i18n.translator(cust_lang)
        reminder_text = cust_t(
            "customer_polite_reminder_msg",
            name=customer.display_name,
            shop_name=db_shop.name,
            amount=format_etb(customer.cached_balance_santim),
            currency=cust_t("currency_etb"),
            oldest_date=format_date_for_lang(oldest_dt, cust_lang),
        )

        try:
            await bot.send_message(chat_id=cust_tg_id, text=reminder_text)
        except TelegramForbiddenError:
            customer.linked_telegram_id = None
            customer.linked_at = None
            await session.commit()
            return web.json_response(
                {"ok": True, "delivery": "blocked_manual", "copy_text": copy_text}
            )

        await mark_customer_reminded(session, db_shop.id, cid)
        return web.json_response(
            {
                "ok": True,
                "delivery": "sent_telegram",
                "message": t("owner_reminder_sent_toast", name=customer.display_name),
            }
        )

    @routes.post("/api/export-csv")
    async def api_export_csv_to_chat(request: web.Request) -> web.Response:
        session: AsyncSession = request["session"]
        auth_user: AuthenticatedWebUser = request["auth_user"]
        i18n: I18nCatalog = request.app[I18N_KEY]
        bot: Bot | None = request.app.get(BOT_KEY)

        db_user, db_shop, shop_role = await get_user_shop_and_role(
            session, auth_user.telegram_id
        )
        lang = db_user.language if db_user is not None else DEFAULT_LANG
        if db_shop is None or shop_role != "owner":
            return _json_error(403, i18n, lang, "err_owner_only_action")

        t = i18n.translator(lang)
        now_dt = utcnow()
        filename, csv_bytes = await generate_shop_ledger_csv_bytes(
            session, db_shop, lang=lang, t=t, now=now_dt
        )

        if bot is not None:
            await bot.send_document(
                chat_id=auth_user.telegram_id,
                document=BufferedInputFile(csv_bytes, filename=filename),
                caption=t(
                    "export_csv_caption",
                    shop_name=db_shop.name,
                    date=format_date_for_lang(now_dt, lang),
                ),
            )
            return web.json_response(
                {
                    "ok": True,
                    "delivery": "telegram_chat",
                    "filename": filename,
                    "message": t("cb_export_sent_toast"),
                }
            )

        return web.json_response(
            {
                "ok": True,
                "delivery": "inline_base64",
                "filename": filename,
                "csv_base64": base64.b64encode(csv_bytes).decode("ascii"),
                "message": t("cb_export_sent_toast"),
            }
        )

    @routes.get("/api/export-csv")
    async def api_download_csv(request: web.Request) -> web.Response:
        session: AsyncSession = request["session"]
        auth_user: AuthenticatedWebUser = request["auth_user"]
        i18n: I18nCatalog = request.app[I18N_KEY]

        db_user, db_shop, shop_role = await get_user_shop_and_role(
            session, auth_user.telegram_id
        )
        lang = db_user.language if db_user is not None else DEFAULT_LANG
        if db_shop is None or shop_role != "owner":
            return _json_error(403, i18n, lang, "err_owner_only_action")

        t = i18n.translator(lang)
        filename, csv_bytes = await generate_shop_ledger_csv_bytes(
            session, db_shop, lang=lang, t=t
        )
        return web.Response(
            body=csv_bytes,
            content_type="text/csv",
            charset="utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "Cache-Control": "no-store",
            },
        )

    @routes.post("/api/helpers/invite")
    async def api_invite_helper(request: web.Request) -> web.Response:
        session: AsyncSession = request["session"]
        auth_user: AuthenticatedWebUser = request["auth_user"]
        i18n: I18nCatalog = request.app[I18N_KEY]
        bot: Bot | None = request.app.get(BOT_KEY)

        db_user, db_shop, shop_role = await get_user_shop_and_role(
            session, auth_user.telegram_id
        )
        lang = db_user.language if db_user is not None else DEFAULT_LANG
        if db_shop is None or shop_role != "owner":
            return _json_error(403, i18n, lang, "err_owner_only_action")

        try:
            token = await generate_helper_invite_token(session, db_shop.id)
        except HelperDomainError as exc:
            return _json_error(400, i18n, lang, exc.i18n_key)

        bot_username = "debter_bot"
        if bot is not None:
            try:
                me = await bot.get_me()
                if me.username:
                    bot_username = me.username
            except Exception:
                pass

        deep_link = f"https://t.me/{bot_username}?start=stf_{token}"
        png_bytes = generate_qr_png_bytes(deep_link)
        qr_data_url = "data:image/png;base64," + base64.b64encode(png_bytes).decode(
            "ascii"
        )
        t = i18n.translator(lang)
        forward_text = t(
            "helper_invite_forward_snippet",
            shop_name=db_shop.name,
            deep_link=deep_link,
        )
        return web.json_response(
            {
                "ok": True,
                "deep_link": deep_link,
                "qr_data_url": qr_data_url,
                "forward_text": forward_text,
            }
        )

    @routes.delete("/api/helpers/{helper_id:\\d+}")
    async def api_remove_helper(request: web.Request) -> web.Response:
        session: AsyncSession = request["session"]
        auth_user: AuthenticatedWebUser = request["auth_user"]
        i18n: I18nCatalog = request.app[I18N_KEY]
        bot: Bot | None = request.app.get(BOT_KEY)

        db_user, db_shop, shop_role = await get_user_shop_and_role(
            session, auth_user.telegram_id
        )
        lang = db_user.language if db_user is not None else DEFAULT_LANG
        if db_shop is None or shop_role != "owner":
            return _json_error(403, i18n, lang, "err_owner_only_action")

        hid = int(request.match_info["helper_id"])
        removed = await remove_shop_helper_by_owner(session, db_shop.id, hid)
        if removed is None:
            return _json_error(404, i18n, lang, "cb_already_processed")

        if bot is not None:
            h_user = await session.get(TelegramUser, removed.telegram_id)
            h_lang = h_user.language if h_user is not None else DEFAULT_LANG
            h_t = i18n.translator(h_lang)
            try:
                await bot.send_message(
                    chat_id=removed.telegram_id,
                    text=h_t("helper_removed_notif", shop_name=db_shop.name),
                    reply_markup=ReplyKeyboardRemove(),
                )
            except (TelegramBadRequest, TelegramForbiddenError):
                pass

        t = i18n.translator(lang)
        return web.json_response(
            {
                "ok": True,
                "message": t("cb_helper_removed_toast", name=removed.display_name),
            }
        )

    @routes.post("/api/helpers/leave")
    async def api_helper_leave(request: web.Request) -> web.Response:
        session: AsyncSession = request["session"]
        auth_user: AuthenticatedWebUser = request["auth_user"]
        i18n: I18nCatalog = request.app[I18N_KEY]
        bot: Bot | None = request.app.get(BOT_KEY)

        db_user, _, shop_role = await get_user_shop_and_role(
            session, auth_user.telegram_id
        )
        lang = db_user.language if db_user is not None else DEFAULT_LANG
        if shop_role != "helper":
            return _json_error(400, i18n, lang, "cb_already_processed")

        left = await leave_shop_as_helper(session, auth_user.telegram_id)
        if left is None:
            return _json_error(400, i18n, lang, "cb_already_processed")

        helper, shop = left
        if bot is not None:
            owner_user = await session.get(TelegramUser, shop.owner_telegram_id)
            owner_lang = (
                owner_user.language if owner_user is not None else DEFAULT_LANG
            )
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

        t = i18n.translator(lang)
        return web.json_response(
            {
                "ok": True,
                "message": t("helper_left_done", shop_name=shop.name),
            }
        )

    @routes.get("/api/my-tabs/{customer_id:\\d+}")
    async def api_customer_tab_detail(request: web.Request) -> web.Response:
        session: AsyncSession = request["session"]
        auth_user: AuthenticatedWebUser = request["auth_user"]
        i18n: I18nCatalog = request.app[I18N_KEY]

        db_user, _ = await get_user_and_shop(session, auth_user.telegram_id)
        lang = db_user.language if db_user is not None else DEFAULT_LANG

        cid = int(request.match_info["customer_id"])
        tab = await get_linked_tab_for_user(session, auth_user.telegram_id, cid)
        if tab is None:
            return _json_error(404, i18n, lang, "err_customer_not_found")

        raw_page = request.query.get("page", "0")
        page = int(raw_page) if raw_page.isdigit() else 0
        ledger_page = await get_customer_ledger_page(
            session, tab.shop.id, tab.customer.id, page=page, page_size=20
        )
        if ledger_page is None:
            return _json_error(404, i18n, lang, "err_customer_not_found")

        payload = _serialize_ledger_page(
            ledger_page, lang, include_owner_actions=False
        )
        payload["ok"] = True
        payload["shop_name"] = tab.shop.name
        return web.json_response(payload)

    @routes.post("/api/my-tabs/entries/{entry_id:\\d+}/respond")
    async def api_customer_respond_entry(request: web.Request) -> web.Response:
        session: AsyncSession = request["session"]
        auth_user: AuthenticatedWebUser = request["auth_user"]
        i18n: I18nCatalog = request.app[I18N_KEY]
        bot: Bot | None = request.app.get(BOT_KEY)

        db_user, _ = await get_user_and_shop(session, auth_user.telegram_id)
        lang = db_user.language if db_user is not None else DEFAULT_LANG

        entry_id = int(request.match_info["entry_id"])
        body = await _parse_json_body(request)
        decision = str(body.get("decision") or "")
        if decision not in ("confirmed", "disputed"):
            return _json_error(400, i18n, lang, "err_entry_not_found")

        try:
            entry, customer, shop = await mark_entry_confirmed_or_disputed(
                session,
                customer_telegram_id=auth_user.telegram_id,
                entry_id=entry_id,
                decision=decision,
            )
        except OptInDomainError as exc:
            return _json_error(400, i18n, lang, exc.i18n_key)

        if decision == "disputed" and bot is not None:
            owner_user = await session.get(TelegramUser, shop.owner_telegram_id)
            owner_lang = (
                owner_user.language if owner_user is not None else DEFAULT_LANG
            )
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

        return web.json_response(
            {"ok": True, "confirmation_status": entry.confirmation_status}
        )

    @routes.post("/api/my-tabs/{customer_id:\\d+}/unlink")
    async def api_customer_self_unlink(request: web.Request) -> web.Response:
        session: AsyncSession = request["session"]
        auth_user: AuthenticatedWebUser = request["auth_user"]
        i18n: I18nCatalog = request.app[I18N_KEY]
        bot: Bot | None = request.app.get(BOT_KEY)

        db_user, _ = await get_user_and_shop(session, auth_user.telegram_id)
        lang = db_user.language if db_user is not None else DEFAULT_LANG

        cid = int(request.match_info["customer_id"])
        unlinked = await unlink_customer_self(session, auth_user.telegram_id, cid)
        if unlinked is None:
            return _json_error(404, i18n, lang, "err_customer_not_found")

        if bot is not None:
            owner_user = await session.get(
                TelegramUser, unlinked.shop.owner_telegram_id
            )
            owner_lang = (
                owner_user.language if owner_user is not None else DEFAULT_LANG
            )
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

        return web.json_response({"ok": True, "shop_name": unlinked.shop.name})

    app.add_routes(routes)
