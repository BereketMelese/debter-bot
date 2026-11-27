# ደብተር Bot — Production Deployment & Privacy Runbook

## 1. Hosting Decision (Proclamation No. 1321/2024)

| Hosting Choice | Recommended Providers | Trade-offs & Notes |
|---|---|---|
| **Option A: Local Ethiopian Linux VPS (Strictest Data Localisation)** | **Ethio telecom Telecloud**, **Wingu.africa** (Addis Ababa Tier III DC), **Raxio Ethiopia**, or local Linux VPS hosts (**Yegara / HahuCloud**) | Keeps SQLite/PostgreSQL primary storage and encrypted backups physically inside Ethiopia (~1,500–4,500 ETB/mo). Because international links to `api.telegram.org` occasionally blip, **keep Long Polling enabled** (default)—it auto-reconnects with zero dropped Telegram updates and requires **zero open inbound web ports**. |
| **Option B: Budget Overseas VPS** | **Hetzner** (Germany/Finland) or **AWS** (Cape Town / Bahrain) | Cheapest (~4–6 USD/mo) and ultra-low latency to Telegram servers, **but** stores personal data outside Ethiopia. Use only if your lawyer confirms explicit user consent + registration under Proclamation No. 1321/2024 covers cross-border storage for your MVP. |

> **Lawyer Checklist:**
> 1. Review the Amharic & English consent notices in `locales/am.json` and `locales/en.json` (`privacy_notice` and `customer_optin_prompt`), especially regarding message transit through Telegram's cloud servers.
> 2. Confirm data-controller registration and 72-hour breach-notification procedures under Proclamation No. 1321/2024.
> 3. Confirm retention policy when a customer self-unlinks while still owing a shop balance.

---

## 2. Server Baseline Hardening (Ubuntu 24.04 LTS, 1 vCPU / 1 GB RAM)

```bash
# 1. Keep only SSH open inbound (Long Polling needs NO inbound HTTP/HTTPS ports!)
sudo ufw default deny incoming
sudo ufw default allow outgoing
sudo ufw allow OpenSSH
sudo ufw enable

# 2. Set server timezone to East Africa Time
sudo timedatectl set-timezone Africa/Addis_Ababa

# 3. Create dedicated unprivileged user & directory
sudo useradd --system --create-home --shell /usr/sbin/nologin debter
sudo mkdir -p /opt/debter-bot/data/backups
```

---

## 3. Option 1: Bare-Metal `systemd` Deployment (Recommended for 1 GB RAM VPS)

```bash
# Copy code to /opt/debter-bot, then set up Python environment:
cd /opt/debter-bot
sudo -u debter python3 -m venv .venv
sudo -u debter .venv/bin/pip install --upgrade pip
sudo -u debter .venv/bin/pip install .

# Create and lock down .env (readable ONLY by debter user)
sudo cp .env.example .env
sudo chown debter:debter .env
sudo chmod 600 .env
sudo nano .env   # Set real BOT_TOKEN

# Verify DB, translations, and Telegram token before starting
sudo -u debter .venv/bin/alembic upgrade head
sudo -u debter .venv/bin/python -m app.ops.healthcheck --check-telegram

# Install & enable systemd bot service + 02:00 EAT daily encrypted backup timer
sudo chmod +x /opt/debter-bot/deploy/backup-encrypted.sh
sudo cp /opt/debter-bot/deploy/debter-bot.service /etc/systemd/system/
sudo cp /opt/debter-bot/deploy/debter-backup.service /etc/systemd/system/
sudo cp /opt/debter-bot/deploy/debter-backup.timer /etc/systemd/system/
sudo chown -R debter:debter /opt/debter-bot/data
sudo chmod 700 /opt/debter-bot/data

sudo systemctl daemon-reload
sudo systemctl enable --now debter-bot.service
sudo systemctl enable --now debter-backup.timer

# Check live status & PII-scrubbed logs
sudo systemctl status debter-bot
sudo journalctl -u debter-bot -f
```

---

## 4. Option 2: Docker Compose Deployment

```bash
cd /opt/debter-bot
cp .env.example .env
chmod 600 .env
nano .env   # Set real BOT_TOKEN

docker compose up -d --build
docker compose logs -f
```

---

## 5. Backups, Encryption at Rest & Tested Restore

Never copy `debter.db` with `cp` while the bot is running. Always use the built-in online backup module (`sqlite3.backup()` + `PRAGMA integrity_check`):

```bash
# Run an immediate verified hot backup (safe while bot is live)
.venv/bin/python -m app.ops.backup --backup-dir ./data/backups --keep 14
```

To enable **AES-256 GPG encryption** on backups automatically:
1. Store a strong passphrase in `/opt/debter-bot/.backup_passphrase` (`chmod 600`, owned by `debter`).
2. Add `BACKUP_PASSPHRASE_FILE=/opt/debter-bot/.backup_passphrase` to `/opt/debter-bot/.env`.

### Off-Server Disaster Recovery Sync (`rclone` or `rsync`/`scp`)
If the VPS disk fails, local backups on the same disk are lost too. `deploy/backup-encrypted.sh` automatically copies each nightly `.sqlite3.gz.gpg` archive to a second location when configured in `/opt/debter-bot/.env` (**safety guard**: the script refuses to upload unencrypted backups off-server unless `BACKUP_PASSPHRASE_FILE` is active):
- **Object Storage (`rclone`)**: install & configure `rclone` for `debter`, then set `OFFSITE_RCLONE_DEST=offsite-s3:debter-backups` (and `OFFSITE_RETENTION_DAYS=30` to prune remote `.gpg` archives older than 30 days).
- **Second Linux Host (`rsync` / `scp`)**: generate a dedicated SSH key (`/opt/debter-bot/.backup_ssh_ed25519`, `chmod 600`), authorize it on the backup host, and set `OFFSITE_SCP_DEST=backupuser@backup-host:/var/backups/debter/` and `OFFSITE_SSH_KEY=/opt/debter-bot/.backup_ssh_ed25519`.

### How to Restore from Backup
```bash
sudo systemctl stop debter-bot

# If encrypted (.sqlite3.gz.gpg):
gpg --decrypt /opt/debter-bot/data/backups/debter_backup_YYYYMMDDTHHMMSSZ.sqlite3.gz.gpg \
  | gunzip > /opt/debter-bot/data/debter.db

# Or if unencrypted (.sqlite3.gz):
gunzip -c /opt/debter-bot/data/backups/debter_backup_YYYYMMDDTHHMMSSZ.sqlite3.gz \
  > /opt/debter-bot/data/debter.db

sudo rm -f /opt/debter-bot/data/debter.db-wal /opt/debter-bot/data/debter.db-shm
sudo chown debter:debter /opt/debter-bot/data/debter.db
sudo chmod 600 /opt/debter-bot/data/debter.db
sudo systemctl start debter-bot
```

---

## 6. Safe Zero-Data-Loss Upgrades

```bash
cd /opt/debter-bot
sudo -u debter .venv/bin/python -m app.ops.backup
sudo -u debter git pull
sudo -u debter .venv/bin/pip install .
sudo systemctl restart debter-bot   # ExecStartPre runs `alembic upgrade head` automatically
```

---

## 7. Scaling Path: Switching from SQLite to PostgreSQL Later

Because all queries use `SQLAlchemy 2.0 (async)` and `Alembic`:
1. Install driver: `.venv/bin/pip install asyncpg`
2. Update `.env`:
   `DATABASE_URL=postgresql+asyncpg://debter_user:strong_password@127.0.0.1:5432/debter`
3. Run `.venv/bin/alembic upgrade head` and restart `debter-bot`.

---

## 8. Companion Telegram Mini App over HTTPS

Telegram requires a valid **`https://`** URL to open Mini Apps on mobile devices.

### A. Instant Local Phone Testing (No Domain Needed)
Since `cloudflared` is installed on your machine, run:
```bash
.venv/bin/python scripts/dev_with_tunnel.py
```
This opens a temporary `https://....trycloudflare.com` tunnel to `127.0.0.1:8080` and automatically attaches the **`📱 ደብተር ክፈት (App)`** Menu Button to your bot until you press `Ctrl+C`.

### B. Production VPS HTTPS with Caddy
1. Point an `A` DNS record (e.g., `app.yourdomain.et`) to your VPS IP and open ports `80` & `443`:
   ```bash
   sudo ufw allow 80,443/tcp
   ```
2. Set `WEBAPP_PUBLIC_URL=https://app.yourdomain.et` in `/opt/debter-bot/.env` and restart `debter-bot`.
3. **With `systemd`**: install Caddy (`sudo apt install -y caddy`), copy `deploy/Caddyfile` to `/etc/caddy/Caddyfile` (setting `MINIAPP_DOMAIN=app.yourdomain.et`), and run `sudo systemctl reload caddy`. Caddy handles Let's Encrypt TLS automatically while discarding raw HTTP access logs.
4. **With Docker Compose**: set `MINIAPP_DOMAIN=app.yourdomain.et` and `WEBAPP_PUBLIC_URL=https://app.yourdomain.et` in `.env`, then run:
   ```bash
   docker compose --profile tls up -d --build
   ```
