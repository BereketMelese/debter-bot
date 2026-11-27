# ደብተር Bot (Debter Bot) — MVP

Telegram digital credit book for neighbourhood shops, kiosks, pharmacies, and boutiques in Ethiopia.

## Quickstart (Local Development)

1. **Create environment & install dependencies**:
   ```bash
   python3 -m venv .venv
   .venv/bin/pip install -e ".[dev]"
   ```
2. **Configure environment**:
   ```bash
   cp .env.example .env
   # Edit .env and paste your BOT_TOKEN from @BotFather
   ```
3. **Run database migrations**:
   ```bash
   .venv/bin/alembic upgrade head
   ```
4. **Start the bot**:
   ```bash
   .venv/bin/python -m app.main
   ```
5. **Run automated tests**:
   ```bash
   .venv/bin/pytest -v
   ```
