import argparse
import asyncio
import logging

import aiohttp
from aiogram import Bot
from sqlalchemy import text

from app.config import Settings, get_settings
from app.db.base import build_engine
from app.i18n import I18nCatalog
from app.logging_setup import setup_logging

logger = logging.getLogger(__name__)


async def run_healthcheck(
    settings: Settings,
    check_telegram: bool = False,
    webapp_health_url: str | None = None,
) -> bool:
    # 1. Verify translation catalog loads and has 1:1 key parity
    I18nCatalog()

    # 2. Verify database connectivity
    engine = build_engine(settings.database_url)
    try:
        async with engine.connect() as conn:
            val = (await conn.execute(text("SELECT 1"))).scalar_one()
            if int(val) != 1:
                return False
    finally:
        await engine.dispose()

    # 3. Optional live Companion Mini App HTTP probe
    if webapp_health_url:
        timeout = aiohttp.ClientTimeout(total=5)
        async with aiohttp.ClientSession(timeout=timeout) as http_session:
            async with http_session.get(webapp_health_url) as resp:
                if resp.status != 200:
                    return False
                payload = await resp.json()
                if not payload.get("ok"):
                    return False

    # 4. Optional live Telegram API token check
    if check_telegram:
        bot = Bot(token=settings.bot_token.strip())
        try:
            me = await bot.get_me()
            if not me.is_bot:
                return False
        finally:
            await bot.session.close()

    return True


def main() -> None:
    parser = argparse.ArgumentParser(description="Run ደብተር Bot healthchecks.")
    parser.add_argument(
        "--check-telegram",
        action="store_true",
        help="Also verify connectivity and token validity with api.telegram.org",
    )
    parser.add_argument(
        "--check-webapp",
        action="store_true",
        help="Also probe the local Companion Mini App /api/health endpoint",
    )
    args = parser.parse_args()

    settings = get_settings()
    setup_logging("WARNING")
    probe_host = (
        "127.0.0.1"
        if settings.webapp_host in ("0.0.0.0", "::")
        else settings.webapp_host
    )
    webapp_url = (
        f"http://{probe_host}:{settings.webapp_port}/api/health"
        if args.check_webapp
        else None
    )
    try:
        ok = asyncio.run(
            run_healthcheck(
                settings,
                check_telegram=args.check_telegram,
                webapp_health_url=webapp_url,
            )
        )
    except Exception as exc:
        logger.error("Healthcheck failed: %s", exc.__class__.__name__)
        raise SystemExit(1)

    if not ok:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
