from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    bot_token: str = "000000000:TEST_TOKEN_DO_NOT_USE_IN_PROD"
    database_url: str = f"sqlite+aiosqlite:///{PROJECT_ROOT / 'data' / 'debter.db'}"
    privacy_version: str = "2026-11-v1"
    log_level: str = "INFO"

    # Companion Telegram Mini App HTTP server settings
    webapp_enabled: bool = True
    webapp_host: str = "127.0.0.1"
    webapp_port: int = 8080
    webapp_public_url: str = ""
    webapp_init_data_ttl_seconds: int = 86400

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


def get_settings() -> Settings:
    return Settings()
