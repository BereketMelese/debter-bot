from aiohttp import web
from aiogram import Bot
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.i18n import I18nCatalog

SETTINGS_KEY = web.AppKey("settings", Settings)
SESSION_FACTORY_KEY = web.AppKey(
    "session_factory", async_sessionmaker[AsyncSession]
)
BOT_KEY = web.AppKey("bot", Bot | None)
I18N_KEY = web.AppKey("i18n", I18nCatalog)
