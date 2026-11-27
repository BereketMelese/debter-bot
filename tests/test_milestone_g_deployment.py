import asyncio
from datetime import datetime, timedelta, timezone
import gzip
from pathlib import Path
import shutil
import sqlite3
import stat

from alembic import command
from alembic.config import Config
import pytest
from sqlalchemy import select

from app.config import PROJECT_ROOT, Settings
from app.db.base import build_engine, build_session_factory
from app.db.models import BotFSMState, Customer
from app.main import init_schema
from app.ops.backup import (
    create_sqlite_hot_backup,
    prune_stale_fsm_states,
    resolve_sqlite_db_path,
)
from app.ops.healthcheck import run_healthcheck
from app.services.customers import create_customer
from app.services.ledger import record_ledger_entry
from app.services.onboarding import create_or_rename_shop


async def test_online_sqlite_hot_backup_and_restore_integrity(
    tmp_path: Path,
) -> None:
    """Test Case 1: Online WAL hot-backup passes integrity_check, sets 0600 perms, and restores exact santim."""
    db_file = tmp_path / "live_data" / "debter.db"
    backup_dir = tmp_path / "live_data" / "backups"
    engine = build_engine(f"sqlite+aiosqlite:///{db_file}")

    try:
        await init_schema(engine)
        sf = build_session_factory(engine)
        async with sf() as session:
            shop, _ = await create_or_rename_shop(
                session, 70001, "የሰላም ሱቅ", privacy_version="2026-11-v1"
            )
            cust = await create_customer(session, shop.id, "አበበ ከበደ", "0911223344")
            await record_ledger_entry(
                session, shop.id, cust.id, "credit", 450_50, "bk-1", note="ዘይት"
            )
            cid = cust.id

        # Take online backup while AsyncEngine is still open
        gz_backup = create_sqlite_hot_backup(db_file, backup_dir, keep_last=5)
        assert gz_backup.exists()
        assert stat.S_IMODE(gz_backup.stat().st_mode) == 0o600
        assert stat.S_IMODE(backup_dir.stat().st_mode) == 0o700
    finally:
        await engine.dispose()

    # Restore backup to a brand-new path and verify SQLite integrity + exact data
    restored_db = tmp_path / "restored.db"
    with gzip.open(gz_backup, "rb") as f_in, restored_db.open("wb") as f_out:
        shutil.copyfileobj(f_in, f_out)

    conn = sqlite3.connect(str(restored_db))
    try:
        assert conn.execute("PRAGMA integrity_check;").fetchone() == ("ok",)
    finally:
        conn.close()

    restored_engine = build_engine(f"sqlite+aiosqlite:///{restored_db}")
    try:
        rsf = build_session_factory(restored_engine)
        async with rsf() as session:
            c_restored = await session.get(Customer, cid)
            assert c_restored is not None
            assert c_restored.display_name == "አበበ ከበደ"
            assert c_restored.cached_balance_santim == 450_50
    finally:
        await restored_engine.dispose()


async def test_backup_retention_pruning_and_postgres_url_guard(
    tmp_path: Path,
) -> None:
    """Test Case 2: Keeps only newest N backups and guards non-SQLite URLs cleanly."""
    db_file = tmp_path / "data" / "debter.db"
    backup_dir = tmp_path / "data" / "backups"
    engine = build_engine(f"sqlite+aiosqlite:///{db_file}")
    try:
        await init_schema(engine)
    finally:
        await engine.dispose()

    base_time = datetime(2026, 11, 20, 2, 0, tzinfo=timezone.utc)
    created_names: list[str] = []
    for day_offset in range(5):
        out = create_sqlite_hot_backup(
            db_file,
            backup_dir,
            keep_last=3,
            now=base_time + timedelta(days=day_offset),
        )
        created_names.append(out.name)

    remaining = sorted(p.name for p in backup_dir.glob("debter_backup_*.sqlite3.gz"))
    assert remaining == created_names[-3:]

    # Non-file / PostgreSQL URLs reject SQLite file backup with a helpful message
    for non_file_url in (
        "postgresql+asyncpg://user:pass@localhost:5432/debter",
        "sqlite+aiosqlite:///:memory:",
    ):
        with pytest.raises(ValueError, match="Online SQLite backup requires"):
            resolve_sqlite_db_path(non_file_url)


async def test_prune_stale_fsm_states(tmp_path: Path) -> None:
    """Test Case 3: Abandoned FSM states (>7d) are cleaned up while active flows remain intact."""
    db_file = tmp_path / "fsm_prune.db"
    engine = build_engine(f"sqlite+aiosqlite:///{db_file}")
    try:
        await init_schema(engine)
        sf = build_session_factory(engine)
        now = datetime.now(timezone.utc)

        async with sf() as session:
            session.add(
                BotFSMState(
                    storage_key="bot:1:stale",
                    state="CustomerStates:waiting_name",
                    data_json="{}",
                    updated_at=now - timedelta(days=10),
                )
            )
            session.add(
                BotFSMState(
                    storage_key="bot:2:active",
                    state="LedgerStates:waiting_credit_amount",
                    data_json='{"ledger_customer_id": 1}',
                    updated_at=now - timedelta(minutes=3),
                )
            )
            await session.commit()

            deleted = await prune_stale_fsm_states(session, max_age_days=7, now=now)
            assert deleted == 1

            keys = list(
                (await session.execute(select(BotFSMState.storage_key))).scalars().all()
            )
            assert keys == ["bot:2:active"]
    finally:
        await engine.dispose()


async def test_healthcheck_and_data_dir_permissions(tmp_path: Path) -> None:
    """Test Case 4: Data directory gets 0700 permissions and healthcheck verifies DB + i18n."""
    data_dir = tmp_path / "secure_data"
    db_url = f"sqlite+aiosqlite:///{data_dir / 'debter.db'}"
    settings = Settings(bot_token="123456789:AAValidLookingTokenForOfflineCheck123", database_url=db_url)

    ok = await run_healthcheck(settings, check_telegram=False)
    assert ok is True
    assert stat.S_IMODE(data_dir.stat().st_mode) == 0o700


async def test_alembic_upgrade_and_downgrade_roundtrip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test Case 5: Production Alembic migration upgrades to head, downgrades to base, and re-upgrades cleanly."""
    mig_db = tmp_path / "alembic_roundtrip.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{mig_db}")

    cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(PROJECT_ROOT / "migrations"))

    # Run synchronous Alembic CLI commands in a worker thread (since pytest test runs inside an event loop)
    await asyncio.to_thread(command.upgrade, cfg, "head")
    await asyncio.to_thread(command.downgrade, cfg, "base")
    await asyncio.to_thread(command.upgrade, cfg, "head")

    conn = sqlite3.connect(str(mig_db))
    try:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table';"
            ).fetchall()
        }
        assert {
            "telegram_users",
            "shops",
            "customers",
            "ledger_entries",
            "bot_fsm_states",
            "alembic_version",
        }.issubset(tables)
    finally:
        conn.close()
