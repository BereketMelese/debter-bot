import argparse
import asyncio
import logging

from aiogram import Bot
from sqlalchemy import text

from app.config import Settings, get_settings
from app.db.base import build_engine
from app.i18n import I18nCatalog
from app.logging_setup import setup_logging

logger = logging.getLogger(__name__)


async def run_healthcheck(
    settings: Settings, check_telegram: bool = False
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

    # 3. Optional live Telegram API token check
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
    args = parser.parse_args()

    settings = get_settings()
    setup_logging("WARNING")
    try:
        ok = asyncio.run(
            run_healthcheck(settings, check_telegram=args.check_telegram)
        )
    except Exception as exc:
        logger.error("Healthcheck failed: %s", exc.__class__.__name__)
        raise SystemExit(1)

    if not ok:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
