import csv
import gzip
import io
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import subprocess

from aiogram.types import BufferedInputFile
from aiohttp.test_utils import TestClient, TestServer
from sqlalchemy import select

from app.config import PROJECT_ROOT, Settings
from app.db.base import build_engine, build_session_factory
from app.db.models import Customer, LedgerEntry
from app.i18n import catalog
from app.main import init_schema
from app.services.customers import create_customer
from app.services.ledger import record_ledger_entry, undo_ledger_entry
from app.services.onboarding import create_or_rename_shop
from app.webapp.auth import build_signed_init_data
from app.webapp.server import STATIC_DIR, create_webapp
from tests.conftest import TEST_TOKEN, BotHarness


def _auth_headers(user_id: int, lang: str = "am") -> dict[str, str]:
    init_data = build_signed_init_data(
        bot_token=TEST_TOKEN,
        user_id=user_id,
        first_name=f"User{user_id}",
        language_code=lang,
    )
    return {"X-Telegram-Init-Data": init_data}


async def test_bot_onboarding_tip_and_1tap_opening_balance_chip(
    harness: BotHarness,
) -> None:
    """Test Case 1: Onboarding shows paper-notebook migration tip & 1-tap Opening Balance chip records note."""
    owner_id = 91001
    await harness.send_text(owner_id, "/start")
    await harness.tap(owner_id, "ob:lang:am")
    await harness.tap(owner_id, "ob:consent")
    await harness.send_text(owner_id, "የአበበ ሱቅ")

    # Verify onboarding completion message contains the paper-notebook migration tip
    welcome_texts = [m.text for m in harness.sent_messages() if m.text]
    assert any("የቀድሞ ደብተር ቀሪ" in txt for txt in welcome_texts)

    # Create a customer and record an Opening Balance credit in 1 tap on the note prompt
    await harness.send_text(owner_id, "➕ ዱቤ መዝግብ")
    await harness.tap(owner_id, "cust:add")
    await harness.send_text(owner_id, "ጫልቱ በቀለ")
    await harness.tap(owner_id, "cust:skip_phone")

    # Find customer id
    async with harness.session_factory() as session:
        cust = (
            await session.execute(
                select(Customer).where(Customer.display_name == "ጫልቱ በቀለ")
            )
        ).scalar_one()
        cid = cust.id

    await harness.tap(owner_id, f"led:credit:{cid}")
    await harness.send_text(owner_id, "2450")

    # Inspect note prompt inline buttons: must contain both Skip Note and Opening Balance chip
    note_prompt_msg = harness.sent_messages()[-1]
    assert note_prompt_msg.reply_markup is not None
    cb_datas = [
        btn.callback_data
        for row in note_prompt_msg.reply_markup.inline_keyboard
        for btn in row
        if btn.callback_data
    ]
    ob_callbacks = [d for d in cb_datas if d.startswith("led:save_ob:")]
    assert len(ob_callbacks) == 1
    assert any(d.startswith("led:save_cr:") for d in cb_datas)

    # Tap the 1-tap Opening Balance chip (and double-tap to verify idempotency)
    await harness.tap(owner_id, ob_callbacks[0])
    await harness.tap(owner_id, ob_callbacks[0])

    async with harness.session_factory() as session:
        entries = list(
            (
                await session.execute(
                    select(LedgerEntry).where(LedgerEntry.customer_id == cid)
                )
            )
            .scalars()
            .all()
        )
        assert len(entries) == 1
        assert entries[0].amount_santim == 2450_00
        assert entries[0].note == "የቀድሞ ደብተር ቀሪ"
        assert entries[0].is_opening_balance is True


async def test_opening_balance_excluded_from_today_credit_and_preserves_historical_date(
    harness: BotHarness,
) -> None:
    """Option B: Opening balance does not inflate today's new credit and preserves historical date."""
    owner_id = 91099
    async with harness.session_factory() as session:
        shop, _ = await create_or_rename_shop(
            session, owner_id, "የሀብታሙ ሱቅ", privacy_version="2026-11-v1"
        )
        c = await create_customer(session, shop.id, "ብሩክ ታደሰ", None)
        cid = c.id

    settings = Settings(bot_token=TEST_TOKEN)
    webapp = create_webapp(harness.session_factory, settings=settings, bot=harness.bot)

    async with TestClient(TestServer(webapp)) as client:
        hdrs = _auth_headers(owner_id, lang="en")
        # 1. Record historical opening balance (1,200 ETB)
        r_ob = await client.post(
            "/api/entries",
            headers=hdrs,
            json={
                "customer_id": cid,
                "entry_type": "credit",
                "amount": "1200",
                "note": "Opening balance",
                "is_opening_balance": True,
                "entry_date": "2026-10-15",
                "idempotency_key": "ob-hist-1",
            },
        )
        assert r_ob.status == 201

        # 2. Record normal new credit today (150 ETB)
        r_cr = await client.post(
            "/api/entries",
            headers=hdrs,
            json={
                "customer_id": cid,
                "entry_type": "credit",
                "amount": "150",
                "note": "Sugar",
                "idempotency_key": "cr-today-1",
            },
        )
        assert r_cr.status == 201

        # 3. Bootstrap summary: total_outstanding is 1,350 ETB, but credit_today is ONLY 150 ETB (1)!
        boot = await (await client.get("/api/bootstrap", headers=hdrs)).json()
        assert boot["summary"]["total_outstanding_etb"] == "1,350"
        assert boot["summary"]["credit_today_etb"] == "150"
        assert boot["summary"]["credit_count"] == 1

        # 4. Customer ledger preserves historical date (Ethiopian Cal for 2026-10-15) and flag
        led = await (
            await client.get(f"/api/customers/{cid}/ledger", headers=hdrs)
        ).json()
        ob_rows = [it for it in led["items"] if it["is_opening_balance"]]
        assert len(ob_rows) == 1
        assert "ጥቅምት 5፣ 2019" in ob_rows[0]["date_label"]


async def test_bot_1tap_csv_export_utf8_bom_formula_injection_and_void_exclusion(
    harness: BotHarness,
) -> None:
    """Test Case 2: Bot Settings 1-tap CSV export sends UTF-8-BOM file, escapes formulas, and omits voided rows."""
    owner_id = 91002
    async with harness.session_factory() as session:
        shop, _ = await create_or_rename_shop(
            session, owner_id, "የሰላም ሸቀጣሸቀጥ", privacy_version="2026-11-v1"
        )
        c1 = await create_customer(session, shop.id, "አበበ ከበደ", "0911223344")
        c2 = await create_customer(session, shop.id, "=SUM(1+1) ጠላፊ", None)

        await record_ledger_entry(
            session,
            shop.id,
            c1.id,
            "credit",
            1500_00,
            "csv-1",
            note="የቀድሞ ደብተር ቀሪ",
        )
        await record_ledger_entry(
            session,
            shop.id,
            c1.id,
            "payment",
            500_00,
            "csv-2",
            note="በካሽ",
        )
        await record_ledger_entry(
            session,
            shop.id,
            c2.id,
            "credit",
            75_50,
            "csv-3",
            note="@cmd|'/C calc'!A0",
        )
        void_entry, _, _ = await record_ledger_entry(
            session,
            shop.id,
            c1.id,
            "credit",
            9999_00,
            "csv-void",
            note="VOIDED_SECRET_ROW",
        )
        await undo_ledger_entry(session, shop.id, void_entry.id)

    # Open Settings in Bot and verify the Export CSV button is present
    await harness.send_text(owner_id, "👥 ደንበኞች / ሴቲንግ")
    await harness.tap(owner_id, "st:open")
    settings_edit = harness.edited_messages()[-1]
    assert settings_edit.reply_markup is not None
    settings_cbs = [
        btn.callback_data
        for row in settings_edit.reply_markup.inline_keyboard
        for btn in row
        if btn.callback_data
    ]
    assert "st:export_csv" in settings_cbs

    # Tap 1-Tap Export CSV
    await harness.tap(owner_id, "st:export_csv")
    docs = harness.sent_documents()
    assert len(docs) == 1
    sent_doc = docs[0]
    assert int(sent_doc.chat_id) == owner_id
    assert isinstance(sent_doc.document, BufferedInputFile)
    assert sent_doc.document.filename.endswith(".csv")

    raw_bytes = sent_doc.document.data
    # Must begin with UTF-8 BOM so Excel on Windows/Android renders Amharic Fidel cleanly
    assert raw_bytes.startswith(b"\xef\xbb\xbf")

    decoded = raw_bytes.decode("utf-8-sig")
    assert "VOIDED_SECRET_ROW" not in decoded
    assert "የሰላም ሸቀጣሸቀጥ" in decoded
    assert "የቀድሞ ደብተር ቀሪ" in decoded

    rows = list(csv.reader(io.StringIO(decoded)))
    flat_cells = [cell for row in rows for cell in row]
    # Formula-injection & phone leading '+' escaping verified
    assert "'+251911223344" in flat_cells
    assert "'=SUM(1+1) ጠላፊ" in flat_cells
    assert "'@cmd|'/C calc'!A0" in flat_cells
    # Remaining balance for c1 is 1,500 - 500 = 1,000 ETB
    assert "1,000" in flat_cells


async def test_webapp_csv_export_post_to_telegram_chat_get_download_and_auth_guard(
    harness: BotHarness,
) -> None:
    """Test Case 3: Mini App POST /api/export-csv sends file to Telegram chat, GET downloads, non-owners get 403."""
    owner_id = 91003
    outsider_id = 91004
    async with harness.session_factory() as session:
        shop, _ = await create_or_rename_shop(
            session, owner_id, "Megenagna Mart", privacy_version="2026-11-v1"
        )
        c = await create_customer(session, shop.id, "Dawit Tadesse", "0712345678")
        await record_ledger_entry(
            session, shop.id, c.id, "credit", 320_00, "wa-csv-1", note="Opening balance"
        )

    settings = Settings(bot_token=TEST_TOKEN)
    webapp = create_webapp(harness.session_factory, settings=settings, bot=harness.bot)

    async with TestClient(TestServer(webapp)) as client:
        # Non-owner / un-onboarded user gets 403
        r_forbidden = await client.post(
            "/api/export-csv", headers=_auth_headers(outsider_id, lang="en")
        )
        assert r_forbidden.status == 403

        # Authenticated shop owner triggers 1-tap Telegram chat delivery
        r_post = await client.post(
            "/api/export-csv", headers=_auth_headers(owner_id, lang="en")
        )
        assert r_post.status == 200
        payload = await r_post.json()
        assert payload["ok"] is True
        assert payload["delivery"] == "telegram_chat"
        assert payload["filename"].endswith(".csv")
        assert len(harness.sent_documents()) == 1
        assert int(harness.sent_documents()[0].chat_id) == owner_id

        # Direct GET download fallback returns UTF-8-BOM CSV with attachment header
        r_get = await client.get(
            "/api/export-csv", headers=_auth_headers(owner_id, lang="en")
        )
        assert r_get.status == 200
        assert "text/csv" in r_get.headers.get("Content-Type", "")
        assert "attachment;" in r_get.headers.get("Content-Disposition", "")
        body = await r_get.read()
        assert body.startswith(b"\xef\xbb\xbf")
        assert "Dawit Tadesse" in body.decode("utf-8-sig")


def test_webapp_opening_balance_chip_and_settings_export_ui_wiring() -> None:
    """Test Case 4: Mini App JS syntax, new Opening Balance chip & CSV button actions, and locale parity."""
    app_js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    for expected in (
        'data-action="fill-opening-balance"',
        't("btn_opening_balance_chip")',
        't("note_opening_balance")',
        't("wa_onboarding_tip")',
        'data-action="export-csv"',
        't("btn_export_csv")',
        '"/api/export-csv"',
    ):
        assert expected in app_js, f"Missing {expected} in app.js"

    proc = subprocess.run(
        ["node", "--check", str(STATIC_DIR / "app.js")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr

    # Confirm 1:1 Amharic / English key parity in catalog
    exported = catalog.export_all()
    assert set(exported["am"].keys()) == set(exported["en"].keys())


async def test_offsite_encrypted_backup_script_blocks_unencrypted_and_syncs_gpg(
    tmp_path: Path,
) -> None:
    """Test Case 5: backup-encrypted.sh blocks unencrypted offsite sync, encrypts .gpg, syncs & decrypts cleanly."""
    data_dir = tmp_path / "data"
    backup_dir = data_dir / "backups"
    db_file = data_dir / "debter.db"
    offsite_scp_dir = tmp_path / "offsite_scp_target"
    offsite_scp_dir.mkdir(parents=True)
    offsite_rclone_dir = tmp_path / "offsite_rclone_target"
    offsite_rclone_dir.mkdir(parents=True)

    engine = build_engine(f"sqlite+aiosqlite:///{db_file}")
    try:
        await init_schema(engine)
        sf = build_session_factory(engine)
        async with sf() as session:
            shop, _ = await create_or_rename_shop(
                session, 91005, "የብርሃን ሱቅ", privacy_version="2026-11-v1"
            )
            c = await create_customer(session, shop.id, "ሐና ግርማ", "0922334455")
            await record_ledger_entry(
                session, shop.id, c.id, "credit", 880_00, "offsite-1", note="የቀድሞ ደብተር ቀሪ"
            )
    finally:
        await engine.dispose()

    script_path = PROJECT_ROOT / "deploy" / "backup-encrypted.sh"
    python_bin = PROJECT_ROOT / ".venv" / "bin" / "python"

    base_env = os.environ.copy()
    base_env.update(
        {
            "APP_DIR": str(PROJECT_ROOT),
            "PYTHON_BIN": str(python_bin),
            "DATABASE_URL": f"sqlite+aiosqlite:///{db_file}",
            "BACKUP_DIR": str(backup_dir),
            "KEEP_COUNT": "3",
        }
    )

    # 1. Safety guard: setting OFFSITE_SCP_DEST without BACKUP_PASSPHRASE_FILE MUST fail
    unenc_env = {
        **base_env,
        "BACKUP_PASSPHRASE_FILE": "",
        "OFFSITE_SCP_DEST": f"{offsite_scp_dir}/",
    }
    res_blocked = subprocess.run(
        ["bash", str(script_path)],
        env=unenc_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_blocked.returncode != 0
    assert "Refusing to upload unencrypted backup off-server" in res_blocked.stderr
    assert list(offsite_scp_dir.glob("*")) == []

    # Clean up unencrypted local archive from the blocked run before testing full encrypted pipeline
    for f in backup_dir.glob("*"):
        f.unlink()

    # 2. Configure chmod-600 passphrase file + mock rclone binary + local rsync/scp target
    pass_file = tmp_path / ".backup_passphrase"
    pass_file.write_text("SuperStrongEthiopianShopPassphrase!2026\n", encoding="utf-8")
    pass_file.chmod(0o600)

    rclone_log = tmp_path / "rclone_calls.log"
    mock_rclone = tmp_path / "mock_rclone.sh"
    mock_rclone.write_text(
        f'#!/usr/bin/env bash\n'
        f'echo "$@" >> "{rclone_log}"\n'
        f'if [[ "$1" == "copy" ]]; then cp "$2" "$3/"; fi\n',
        encoding="utf-8",
    )
    mock_rclone.chmod(0o755)

    enc_env = {
        **base_env,
        "BACKUP_PASSPHRASE_FILE": str(pass_file),
        "OFFSITE_RCLONE_DEST": str(offsite_rclone_dir),
        "OFFSITE_RETENTION_DAYS": "30",
        "OFFSITE_SCP_DEST": f"{offsite_scp_dir}/",
        "RCLONE_BIN": str(mock_rclone),
    }
    res_ok = subprocess.run(
        ["bash", str(script_path)],
        env=enc_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_ok.returncode == 0, f"Encrypted backup failed:\n{res_ok.stderr}"

    # Plain .sqlite3.gz must be shredded locally; only .gpg with 0600 permissions remains
    assert list(backup_dir.glob("*.sqlite3.gz")) == []
    local_gpgs = list(backup_dir.glob("*.sqlite3.gz.gpg"))
    assert len(local_gpgs) == 1
    assert stat.S_IMODE(local_gpgs[0].stat().st_mode) == 0o600

    # Both rclone target and scp/rsync target received the encrypted .gpg file
    rclone_gpgs = list(offsite_rclone_dir.glob("*.sqlite3.gz.gpg"))
    scp_gpgs = list(offsite_scp_dir.glob("*.sqlite3.gz.gpg"))
    assert len(rclone_gpgs) == 1
    assert len(scp_gpgs) == 1
    rclone_calls = rclone_log.read_text(encoding="utf-8")
    assert "copy " in rclone_calls
    assert "delete --min-age 30d" in rclone_calls

    # Decrypt the off-server .gpg backup and verify SQLite integrity + exact santim balance
    decrypted_gz = tmp_path / "restored_from_offsite.sqlite3.gz"
    dec_res = subprocess.run(
        [
            "gpg",
            "--batch",
            "--yes",
            "--pinentry-mode",
            "loopback",
            "--passphrase-file",
            str(pass_file),
            "--output",
            str(decrypted_gz),
            "--decrypt",
            str(rclone_gpgs[0]),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert dec_res.returncode == 0, f"GPG decrypt failed:\n{dec_res.stderr}"

    restored_db = tmp_path / "restored_from_offsite.db"
    with gzip.open(decrypted_gz, "rb") as f_in, restored_db.open("wb") as f_out:
        shutil.copyfileobj(f_in, f_out)

    conn = sqlite3.connect(str(restored_db))
    try:
        assert conn.execute("PRAGMA integrity_check;").fetchone() == ("ok",)
        row = conn.execute(
            "SELECT display_name, cached_balance_santim FROM customers;"
        ).fetchone()
        assert row == ("ሐና ግርማ", 880_00)
    finally:
        conn.close()
