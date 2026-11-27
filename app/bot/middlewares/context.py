import asyncio
from collections import OrderedDict
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.i18n import DEFAULT_LANG, I18nCatalog
from app.services.onboarding import get_user_shop_and_role
from app.services.optin import count_linked_shops_for_user

MAX_LOCK_CACHE_SIZE = 2048


class PerUserLockMiddleware(BaseMiddleware):
    """Serialize updates per Telegram user so rapid double-taps never race."""

    def __init__(self) -> None:
        self._locks: OrderedDict[int, asyncio.Lock] = OrderedDict()

    def _get_lock(self, user_id: int) -> asyncio.Lock:
        lock = self._locks.get(user_id)
        if lock is not None:
            self._locks.move_to_end(user_id)
            return lock
        lock = asyncio.Lock()
        self._locks[user_id] = lock
        while len(self._locks) > MAX_LOCK_CACHE_SIZE:
            # Evict oldest unlocked entry
            oldest_uid, oldest_lock = next(iter(self._locks.items()))
            if oldest_lock.locked():
                break
            self._locks.pop(oldest_uid, None)
        return lock

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        tg_user = getattr(event, "from_user", None)
        if tg_user is None:
            return await handler(event, data)

        lock = self._get_lock(tg_user.id)
        async with lock:
            return await handler(event, data)


class DbAndI18nMiddleware(BaseMiddleware):
    """Inject DB session, TelegramUser, Shop, and localized translator `t`."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        i18n_catalog: I18nCatalog,
    ) -> None:
        self._session_factory = session_factory
        self._catalog = i18n_catalog

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        tg_user = None
        if isinstance(event, (Message, CallbackQuery)):
            tg_user = event.from_user
        else:
            tg_user = getattr(event, "from_user", None)

        async with self._session_factory() as session:
            db_user = None
            db_shop = None
            shop_role: str | None = None
            has_linked_tabs = False
            if tg_user is not None:
                db_user, db_shop, shop_role = await get_user_shop_and_role(
                    session, tg_user.id
                )
                has_linked_tabs = (
                    await count_linked_shops_for_user(session, tg_user.id)
                ) > 0

            lang = db_user.language if db_user is not None else DEFAULT_LANG
            data["session"] = session
            data["db_user"] = db_user
            data["db_shop"] = db_shop
            data["shop_role"] = shop_role
            data["is_shop_owner"] = shop_role == "owner"
            data["has_linked_tabs"] = has_linked_tabs
            data["lang"] = lang
            data["i18n"] = self._catalog
            data["t"] = self._catalog.translator(lang)

            return await handler(event, data)
