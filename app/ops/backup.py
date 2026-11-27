import argparse
from datetime import datetime, timedelta, timezone
import gzip
import logging
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile

from sqlalchemy import delete
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import PROJECT_ROOT, get_settings
from app.db.models import BotFSMState
from app.logging_setup import setup_logging

logger = logging.getLogger(__name__)

DEFAULT_RETENTION_COUNT = 14
STALE_FSM_DAYS = 7


def resolve_sqlite_db_path(database_url: str) -> Path:
    url = make_url(database_url)
    if url.get_backend_name() != "sqlite" or not url.database or url.database == ":memory:":
        raise ValueError(
            "Online SQLite backup requires a file-backed sqlite DATABASE_URL "
            "(for PostgreSQL, use pg_dump)."
        )
    return Path(url.database).resolve()


def create_sqlite_hot_backup(
    source_db_path: Path,
    backup_dir: Path,
    keep_last: int = DEFAULT_RETENTION_COUNT,
    now: datetime | None = None,
) -> Path:
    """Take an atomic online SQLite backup, verify integrity, gzip it, and prune old backups."""
    if not source_db_path.exists():
        raise FileNotFoundError(f"Database file not found: {source_db_path}")

    backup_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(backup_dir, 0o700)
    except OSError:
        pass

    ts = (now or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%SZ")
    final_gz_path = backup_dir / f"debter_backup_{ts}.sqlite3.gz"

    with tempfile.TemporaryDirectory(dir=backup_dir) as tmp_dir:
        raw_snapshot_path = Path(tmp_dir) / "snapshot.sqlite3"

        src_conn = sqlite3.connect(str(source_db_path), timeout=30.0)
        dst_conn = sqlite3.connect(str(raw_snapshot_path))
        try:
            with dst_conn:
                src_conn.backup(dst_conn, pages=250, sleep=0.05)
        finally:
            dst_conn.close()
            src_conn.close()

        # Verify snapshot integrity before compressing & rotating
        check_conn = sqlite3.connect(str(raw_snapshot_path))
        try:
            row = check_conn.execute("PRAGMA integrity_check;").fetchone()
            if not row or row[0] != "ok":
                raise RuntimeError(f"Backup integrity_check failed: {row}")
        finally:
            check_conn.close()

        with raw_snapshot_path.open("rb") as f_in, gzip.open(
            final_gz_path, "wb", compresslevel=6
        ) as f_out:
            shutil.copyfileobj(f_in, f_out)

    try:
        os.chmod(final_gz_path, 0o600)
    except OSError:
        pass

    prune_old_backups(backup_dir, keep_last=keep_last)
    logger.info(
        "Created verified SQLite hot backup: %s (keep_last=%s)",
        final_gz_path.name,
        keep_last,
    )
    return final_gz_path


def prune_old_backups(backup_dir: Path, keep_last: int) -> list[Path]:
    if keep_last < 1 or not backup_dir.exists():
        return []
    backups = sorted(
        backup_dir.glob("debter_backup_*.sqlite3.gz"),
        key=lambda p: p.name,
        reverse=True,
    )
    removed: list[Path] = []
    for stale in backups[keep_last:]:
        stale.unlink(missing_ok=True)
        removed.append(stale)
    return removed


async def prune_stale_fsm_states(
    session: AsyncSession,
    max_age_days: int = STALE_FSM_DAYS,
    now: datetime | None = None,
) -> int:
    """Delete abandoned FSM step records older than max_age_days."""
    ref_now = now or datetime.now(timezone.utc)
    cutoff = ref_now - timedelta(days=max_age_days)
    stmt = delete(BotFSMState).where(BotFSMState.updated_at < cutoff)
    result = await session.execute(stmt)
    await session.commit()
    return int(result.rowcount or 0)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Create a verified, compressed online backup of the ደብተር Bot SQLite DB."
    )
    parser.add_argument(
        "--backup-dir",
        type=Path,
        default=PROJECT_ROOT / "data" / "backups",
        help="Directory to store compressed backups (default: ./data/backups)",
    )
    parser.add_argument(
        "--keep",
        type=int,
        default=DEFAULT_RETENTION_COUNT,
        help=f"Number of recent backups to retain (default: {DEFAULT_RETENTION_COUNT})",
    )
    args = parser.parse_args()

    settings = get_settings()
    setup_logging(settings.log_level)
    src_path = resolve_sqlite_db_path(settings.database_url)
    create_sqlite_hot_backup(
        source_db_path=src_path,
        backup_dir=args.backup_dir,
        keep_last=args.keep,
    )


if __name__ == "__main__":
    main()
