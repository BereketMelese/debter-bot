#!/usr/bin/env bash
set -euo pipefail

APP_DIR="${APP_DIR:-/opt/debter-bot}"
PYTHON_BIN="${PYTHON_BIN:-${APP_DIR}/.venv/bin/python}"
BACKUP_DIR="${BACKUP_DIR:-${APP_DIR}/data/backups}"
KEEP_COUNT="${KEEP_COUNT:-14}"
PASSPHRASE_FILE="${BACKUP_PASSPHRASE_FILE:-}"

# Optional off-server disaster-recovery sync targets
OFFSITE_RCLONE_DEST="${OFFSITE_RCLONE_DEST:-}"
OFFSITE_SCP_DEST="${OFFSITE_SCP_DEST:-}"
OFFSITE_SSH_KEY="${OFFSITE_SSH_KEY:-}"
OFFSITE_RETENTION_DAYS="${OFFSITE_RETENTION_DAYS:-30}"
ALLOW_UNENCRYPTED_OFFSITE="${ALLOW_UNENCRYPTED_OFFSITE:-false}"

RCLONE_BIN="${RCLONE_BIN:-rclone}"
RSYNC_BIN="${RSYNC_BIN:-rsync}"
SCP_BIN="${SCP_BIN:-scp}"

cd "${APP_DIR}"
"${PYTHON_BIN}" -m app.ops.backup --backup-dir "${BACKUP_DIR}" --keep "${KEEP_COUNT}"

latest_gz="$(ls -1t "${BACKUP_DIR}"/debter_backup_*.sqlite3.gz 2>/dev/null | head -n 1 || true)"
if [[ -z "${latest_gz}" ]]; then
    echo "ERROR: No hot-backup archive found in ${BACKUP_DIR}" >&2
    exit 1
fi

sync_file="${latest_gz}"
is_encrypted="false"

# AES-256 GPG encryption at rest when BACKUP_PASSPHRASE_FILE is configured
if [[ -n "${PASSPHRASE_FILE}" ]]; then
    if [[ ! -f "${PASSPHRASE_FILE}" ]]; then
        echo "ERROR: BACKUP_PASSPHRASE_FILE does not exist: ${PASSPHRASE_FILE}" >&2
        exit 1
    fi

    gpg --batch --yes --pinentry-mode loopback \
        --symmetric --cipher-algo AES256 \
        --passphrase-file "${PASSPHRASE_FILE}" \
        --output "${latest_gz}.gpg" "${latest_gz}"
    chmod 600 "${latest_gz}.gpg"
    rm -f "${latest_gz}"

    sync_file="${latest_gz}.gpg"
    is_encrypted="true"

    # Prune old local .gpg archives beyond KEEP_COUNT
    ls -1t "${BACKUP_DIR}"/debter_backup_*.sqlite3.gz.gpg 2>/dev/null \
        | tail -n +"$((KEEP_COUNT + 1))" \
        | xargs -r rm -f
fi

# Optional off-server sync (rclone object storage or rsync/scp secondary host)
if [[ -n "${OFFSITE_RCLONE_DEST}" || -n "${OFFSITE_SCP_DEST}" ]]; then
    if [[ "${is_encrypted}" != "true" && "${ALLOW_UNENCRYPTED_OFFSITE}" != "true" ]]; then
        echo "ERROR: Refusing to upload unencrypted backup off-server (Proclamation No. 1321/2024)." >&2
        echo "Configure BACKUP_PASSPHRASE_FILE so only AES-256 .gpg archives leave this host." >&2
        exit 1
    fi

    if [[ -n "${OFFSITE_RCLONE_DEST}" ]]; then
        "${RCLONE_BIN}" copy "${sync_file}" "${OFFSITE_RCLONE_DEST}"
        if [[ -n "${OFFSITE_RETENTION_DAYS}" && "${OFFSITE_RETENTION_DAYS}" =~ ^[0-9]+$ && "${OFFSITE_RETENTION_DAYS}" -gt 0 ]]; then
            "${RCLONE_BIN}" delete --min-age "${OFFSITE_RETENTION_DAYS}d" "${OFFSITE_RCLONE_DEST}" || true
        fi
    fi

    if [[ -n "${OFFSITE_SCP_DEST}" ]]; then
        if command -v "${RSYNC_BIN}" >/dev/null 2>&1; then
            if [[ -n "${OFFSITE_SSH_KEY}" ]]; then
                "${RSYNC_BIN}" -az -e "ssh -i ${OFFSITE_SSH_KEY} -o BatchMode=yes" "${sync_file}" "${OFFSITE_SCP_DEST}"
            else
                "${RSYNC_BIN}" -az "${sync_file}" "${OFFSITE_SCP_DEST}"
            fi
        else
            if [[ -n "${OFFSITE_SSH_KEY}" ]]; then
                "${SCP_BIN}" -B -i "${OFFSITE_SSH_KEY}" "${sync_file}" "${OFFSITE_SCP_DEST}"
            else
                "${SCP_BIN}" -B "${sync_file}" "${OFFSITE_SCP_DEST}"
            fi
        fi
    fi
fi
