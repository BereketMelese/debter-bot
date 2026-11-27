import asyncio
from collections import OrderedDict
import logging
from pathlib import Path
from typing import Awaitable, Callable

from aiohttp import web
from aiogram import Bot
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.i18n import I18nCatalog, catalog
from app.webapp.auth import WebAppAuthError, verify_telegram_init_data
from app.webapp.keys import BOT_KEY, I18N_KEY, SESSION_FACTORY_KEY, SETTINGS_KEY
from app.webapp.routes import register_api_routes

logger = logging.getLogger(__name__)
STATIC_DIR = Path(__file__).resolve().parent / "static"
_MAX_WEB_LOCKS = 2048


def create_webapp(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    bot: Bot | None = None,
    i18n_catalog: I18nCatalog = catalog,
) -> web.Application:
    user_locks: OrderedDict[int, asyncio.Lock] = OrderedDict()

    def _get_user_lock(uid: int) -> asyncio.Lock:
        lock = user_locks.get(uid)
        if lock is not None:
            user_locks.move_to_end(uid)
            return lock
        lock = asyncio.Lock()
        user_locks[uid] = lock
        while len(user_locks) > _MAX_WEB_LOCKS:
            oldest_id, oldest_lock = next(iter(user_locks.items()))
            if oldest_lock.locked():
                break
            user_locks.pop(oldest_id, None)
        return lock

    @web.middleware
    async def security_and_auth_middleware(
        request: web.Request,
        handler: Callable[[web.Request], Awaitable[web.StreamResponse]],
    ) -> web.StreamResponse:
        is_api = request.path.startswith("/api/")
        is_public_api = request.path == "/api/health"

        if is_api and not is_public_api:
            raw_init = request.headers.get("X-Telegram-Init-Data", "")
            try:
                auth_user = verify_telegram_init_data(
                    raw_init_data=raw_init,
                    bot_token=settings.bot_token,
                    max_age_seconds=settings.webapp_init_data_ttl_seconds,
                )
            except WebAppAuthError as exc:
                return web.json_response(
                    {"ok": False, "code": "UNAUTHORIZED", "message": str(exc)},
                    status=401,
                )

            request["auth_user"] = auth_user
            lock = _get_user_lock(auth_user.telegram_id)
            async with lock:
                async with session_factory() as session:
                    request["session"] = session
                    resp = await handler(request)
        else:
            resp = await handler(request)

        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"
        if is_api:
            resp.headers["Cache-Control"] = "no-store"
        return resp

    app = web.Application(
        middlewares=[security_and_auth_middleware],
        client_max_size=64 * 1024,  # 64 KB max body guard
    )
    app[SETTINGS_KEY] = settings
    app[SESSION_FACTORY_KEY] = session_factory
    app[BOT_KEY] = bot
    app[I18N_KEY] = i18n_catalog

    register_api_routes(app)

    async def serve_index(_request: web.Request) -> web.StreamResponse:
        index_file = STATIC_DIR / "index.html"
        return web.FileResponse(index_file)

    app.router.add_get("/", serve_index)
    if STATIC_DIR.exists():
        app.router.add_static("/static", STATIC_DIR, show_index=False)

    return app


async def start_webapp_server(
    app: web.Application, host: str, port: int
) -> web.AppRunner:
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, host=host, port=port)
    await site.start()
    logger.info("Companion Mini App HTTP server listening on http://%s:%s", host, port)
    return runner
