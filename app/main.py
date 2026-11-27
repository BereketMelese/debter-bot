import asyncio
import logging

from aiohttp import web
from aiogram import Bot, Dispatcher
from aiogram.exceptions import TelegramBadRequest, TelegramUnauthorizedError
from aiogram.types import MenuButtonDefault, MenuButtonWebApp, WebAppInfo
from aiogram.utils.token import TokenValidationError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.bot.handlers.customers import build_customers_router
from app.bot.handlers.helpers import build_helpers_router
from app.bot.handlers.ledger import build_ledger_router
from app.bot.handlers.lists import build_lists_router
from app.bot.handlers.onboarding import build_onboarding_router
from app.bot.handlers.optin import build_optin_router
from app.bot.handlers.summary import (
    build_summary_router,
    daily_summary_scheduler_loop,
)
from app.bot.middlewares.context import DbAndI18nMiddleware, PerUserLockMiddleware
from app.config import Settings, get_settings
from app.db.base import Base, build_engine, build_session_factory
from app.db.fsm_storage import SQLAlchemyFSMStorage
from app.i18n import I18nCatalog, catalog
from app.logging_setup import setup_logging
from app.ops.backup import prune_stale_fsm_states
from app.webapp.server import create_webapp, start_webapp_server

logger = logging.getLogger(__name__)


def create_dispatcher(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    i18n_catalog: I18nCatalog = catalog,
) -> Dispatcher:
    storage = SQLAlchemyFSMStorage(session_factory)
    dp = Dispatcher(storage=storage, settings=settings)

    lock_mw = PerUserLockMiddleware()
    db_i18n_mw = DbAndI18nMiddleware(session_factory, i18n_catalog)

    # Outer middlewares run before FSM filter evaluation so `t`, `db_user`, `db_shop`
    # and per-user serialization apply consistently across every update.
    dp.message.outer_middleware(lock_mw)
    dp.callback_query.outer_middleware(lock_mw)
    dp.message.outer_middleware(db_i18n_mw)
    dp.callback_query.outer_middleware(db_i18n_mw)

    dp.include_router(build_onboarding_router())
    dp.include_router(build_helpers_router())
    dp.include_router(build_customers_router())
    dp.include_router(build_ledger_router())
    dp.include_router(build_lists_router())
    dp.include_router(build_optin_router())
    dp.include_router(build_summary_router())
    return dp


async def init_schema(engine: AsyncEngine) -> None:
    """Ensure tables exist (for local dev / tests; production uses `alembic upgrade head`)."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def run_bot() -> None:
    settings = get_settings()
    setup_logging(settings.log_level)

    if (
        "REPLACE_WITH" in settings.bot_token
        or "TEST_TOKEN" in settings.bot_token
        or not settings.bot_token.strip()
    ):
        logger.error(
            "BOT_TOKEN is still set to the placeholder in .env! "
            "Open .env and set BOT_TOKEN=<token from @BotFather>, then re-run."
        )
        raise SystemExit(1)

    engine = build_engine(settings.database_url)
    await init_schema(engine)
    session_factory = build_session_factory(engine)

    async with session_factory() as maint_session:
        await prune_stale_fsm_states(maint_session)

    try:
        bot = Bot(token=settings.bot_token.strip())
    except TokenValidationError:
        logger.error(
            "BOT_TOKEN in .env does not look like a valid Telegram token "
            "(expected format: 1234567890:ABCdef...). Check @BotFather."
        )
        await engine.dispose()
        raise SystemExit(1)

    dp = create_dispatcher(session_factory=session_factory, settings=settings)

    web_runner: web.AppRunner | None = None
    if settings.webapp_enabled:
        webapp = create_webapp(
            session_factory=session_factory,
            settings=settings,
            bot=bot,
        )
        web_runner = await start_webapp_server(
            webapp, host=settings.webapp_host, port=settings.webapp_port
        )

    logger.info("Starting ደብተር Bot in long-polling mode...")
    scheduler_task = asyncio.create_task(
        daily_summary_scheduler_loop(bot, session_factory)
    )
    try:
        pub_url = settings.webapp_public_url.strip()
        try:
            if pub_url.startswith("https://"):
                await bot.set_chat_menu_button(
                    menu_button=MenuButtonWebApp(
                        text=catalog.get("am", "btn_open_mini_app"),
                        web_app=WebAppInfo(url=pub_url),
                    )
                )
            else:
                await bot.set_chat_menu_button(menu_button=MenuButtonDefault())
        except TelegramBadRequest:
            logger.warning("Could not update Telegram chat menu button")

        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    except TelegramUnauthorizedError:
        logger.error(
            "Telegram rejected BOT_TOKEN (401 Unauthorized). "
            "Verify your token with @BotFather (/token) and update .env."
        )
        raise SystemExit(1)
    finally:
        scheduler_task.cancel()
        try:
            await scheduler_task
        except asyncio.CancelledError:
            pass
        if web_runner is not None:
            await web_runner.cleanup()
        await bot.session.close()
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(run_bot())
