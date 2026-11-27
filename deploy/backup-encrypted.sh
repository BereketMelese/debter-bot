#!/usr/bin/env bash
set -euo pipefail

APP_DIR="${APP_DIR:-/opt/debter-bot}"
BACKUP_DIR="${BACKUP_DIR:-${APP_DIR}/data/backups}"
KEEP_COUNT="${KEEP_COUNT:-14}"
PASSPHRASE_FILE="${BACKUP_PASSPHRASE_FILE:-}"

cd "${APP_DIR}"
"${APP_DIR}/.venv/bin/python" -m app.ops.backup --backup-dir "${BACKUP_DIR}" --keep "${KEEP_COUNT}"

# Optional AES-256 encryption at rest when BACKUP_PASSPHRASE_FILE is configured
if [[ -n "${PASSPHRASE_FILE}" && -f "${PASSPHRASE_FILE}" ]]; then
    latest_gz="$(ls -1t "${BACKUP_DIR}"/debter_backup_*.sqlite3.gz 2>/dev/null | head -n 1 || true)"
    if [[ -n "${latest_gz}" ]]; then
        gpg --batch --yes --symmetric --cipher-algo AES256 \
            --passphrase-file "${PASSPHRASE_FILE}" \
            --output "${latest_gz}.gpg" "${latest_gz}"
        chmod 600 "${latest_gz}.gpg"
        rm -f "${latest_gz}"

        # Prune old .gpg archives beyond KEEP_COUNT
        ls -1t "${BACKUP_DIR}"/debter_backup_*.sqlite3.gz.gpg 2>/dev/null \
            | tail -n +"$((KEEP_COUNT + 1))" \
            | xargs -r rm -f
    fi
fi
