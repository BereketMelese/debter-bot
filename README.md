# ደብተር Bot (Debter Bot) — MVP

Telegram digital credit book for neighbourhood shops, kiosks, pharmacies, and boutiques in Ethiopia.

## Features
1. **Shop Owner Onboarding**: `/start`, Amharic-first / English toggle, Proclamation No. 1321/2024 privacy consent, shop setup.
2. **Customers**: Add by name/nickname + optional normalized Ethiopian/E.164 phone, duplicate-name warning, instant search, edit, and permanent cascading delete.
3. **Credit & Payment Entries**: Exact integer **santim** storage (`1 ETB = 100 santim`), fast inline notes (`"150 ዳቦ"`), 3-tap full payment (`💯 ሙሉ ክፍያ`), overpayment customer-credit confirmation, 5-minute Undo, and unlinked copyable receipts.
4. **Customer Ledger & "Who Owes Me"**: Chronological running balances, Ethiopian Calendar dates in Amharic (`ኅዳር 18፣ 2019`), and debtors sorted by highest amount or FIFO oldest unpaid debt.
5. **Customer Opt-In & Confirmations**: In-memory PNG QR code + single-use deep links, customer consent, live `ትክክል ✅` / `ስህተት ❌` dispute alerts, owner dispute-void, multi-shop `🧾 የእኔ ዱቤ`, and self-unlink.
6. **Reminders & Daily Summary**: 1-tap polite reminders (with 12h anti-spam cooldown + unlinked copyable fallback) and 8:30 PM EAT (`ምሽቱ 2:30`) daily summary on active days.
7. **Companion Light-Mode Telegram Mini App**: Shared backend & SQLite WAL DB with Dashboard KPIs, searchable History table, itemized Customer Profile table, and `+` counter calculator.
8. **Paper-Notebook Migration & 1-Tap Excel/CSV Backup**: 1-tap Opening Balance chip (`📒 የቀድሞ ደብተር ቀሪ`), 1-tap UTF-8-BOM `.csv` export sent straight to Telegram chat (`📥 ደብተሬን በፋይል ላክልኝ`), and nightly AES-256 `.gpg` off-server backup sync (`rclone` / `rsync`).
9. **Helper / Spouse Mode (Add-Only Counter Staff)**: Single-use 24h QR / deep-link (`stf_<token>`) so a spouse or clerk can add customers and record credit/payments from their own Telegram (with `👤` staff attribution), while strictly blocked from deleting/editing customers, voiding/undoing entries, or changing shop settings.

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
3. **Run database migrations & healthcheck**:
   ```bash
   .venv/bin/alembic upgrade head
   .venv/bin/python -m app.ops.healthcheck
   ```
4. **Start the bot (+ local Mini App server on `127.0.0.1:8080`)**:
   ```bash
   .venv/bin/python -m app.main
   ```
5. **Test BOTH Bot & Mini App live on your phone in 1 command** (spins up a free `cloudflared` HTTPS tunnel and auto-registers the `📱 ደብተር ክፈት (App)` button in Telegram):
   ```bash
   .venv/bin/python scripts/dev_with_tunnel.py
   ```
6. **Run automated tests**:
   ```bash
   .venv/bin/pytest -v
   ```

See [DEPLOYMENT.md](./DEPLOYMENT.md) for `systemd`, Docker Compose, encrypted online SQLite backups, and Ethiopian VPS hosting instructions.
