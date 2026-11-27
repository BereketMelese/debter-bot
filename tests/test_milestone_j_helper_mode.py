from datetime import datetime, timedelta, timezone
import re
import subprocess

from aiohttp.test_utils import TestClient, TestServer
from sqlalchemy import select

from app.config import Settings
from app.db.models import Customer, LedgerEntry, Shop
from app.services.helpers import (
    HelperDomainError,
    accept_helper_invite,
    generate_helper_invite_token,
    resolve_helper_invite_token,
)
from app.services.onboarding import create_or_rename_shop
from app.webapp.auth import build_signed_init_data
from app.webapp.server import STATIC_DIR, create_webapp
from tests.conftest import TEST_TOKEN, BotHarness


def _auth_headers(
    user_id: int, first_name: str = "HelperUser", lang: str = "am"
) -> dict[str, str]:
    init_data = build_signed_init_data(
        bot_token=TEST_TOKEN,
        user_id=user_id,
        first_name=first_name,
        language_code=lang,
    )
    return {"X-Telegram-Init-Data": init_data}


async def test_bot_helper_invite_accept_record_credit_payment_and_owner_attribution(
    harness: BotHarness,
) -> None:
    """Test Case 1: Owner invites spouse via QR/link; spouse adds customer & records entries with attribution."""
    owner_id = 92001
    spouse_id = 92002
    outsider_id = 92003

    async with harness.session_factory() as session:
        await create_or_rename_shop(
            session, owner_id, "የአበበ እና ቤዛ ሱቅ", privacy_version="2026-11-v1"
        )

    # Owner opens Settings -> Helpers -> Invite Helper
    await harness.send_text(owner_id, "👥 ደንበኞች / ሴቲንግ")
    await harness.tap(owner_id, "st:open")
    await harness.tap(owner_id, "stf:menu")
    await harness.tap(owner_id, "stf:invite")

    photos = harness.sent_photos()
    assert len(photos) == 1
    caption = photos[0].caption or ""
    m = re.search(r"start=stf_([A-Za-z0-9_-]+)", caption)
    assert m is not None
    token = m.group(1)

    # Spouse opens /start stf_<token> and accepts
    await harness.send_text(spouse_id, f"/start stf_{token}")
    await harness.tap(spouse_id, f"stf:accept:{token}")

    # Single-use token is consumed: outsider trying same link is rejected
    await harness.send_text(outsider_id, f"/start stf_{token}")
    assert "ጊዜው አልፎበታል" in (harness.sent_messages()[-1].text or "")

    # Spouse adds a walk-in customer and records credit + partial payment
    await harness.send_text(spouse_id, "➕ ዱቤ መዝግብ")
    await harness.tap(spouse_id, "cust:add")
    await harness.send_text(spouse_id, "ትዕግስት ኃይሉ")
    await harness.tap(spouse_id, "cust:skip_phone")

    # Verify spouse's customer card keyboard hides Edit and Delete buttons
    spouse_card_edit = harness.edited_messages()[-1]
    assert spouse_card_edit.reply_markup is not None
    spouse_card_cbs = [
        btn.callback_data
        for row in spouse_card_edit.reply_markup.inline_keyboard
        for btn in row
        if btn.callback_data
    ]
    assert not any(cb.startswith("cust:edit:") for cb in spouse_card_cbs)
    assert not any(cb.startswith("cust:del_ask:") for cb in spouse_card_cbs)

    async with harness.session_factory() as session:
        cust = (
            await session.execute(
                select(Customer).where(Customer.display_name == "ትዕግስት ኃይሉ")
            )
        ).scalar_one()
        cid = cust.id

    # Spouse records 350 ETB inline credit
    await harness.tap(spouse_id, f"led:credit:{cid}")
    await harness.send_text(spouse_id, "350 ስኳር")

    # Spouse's receipt keyboard must NOT offer Undo
    receipt_msg = harness.sent_messages()[-1]
    assert receipt_msg.reply_markup is not None
    receipt_cbs = [
        btn.callback_data
        for row in receipt_msg.reply_markup.inline_keyboard
        for btn in row
        if btn.callback_data
    ]
    assert not any(cb.startswith("led:undo:") for cb in receipt_cbs)

    # Spouse records 150 ETB payment
    await harness.send_text(spouse_id, "💵 ክፍያ መዝግብ")
    await harness.tap(spouse_id, f"led:pay:{cid}")
    await harness.send_text(spouse_id, "150")

    # Owner opens customer ledger and sees exact 200 ETB balance + helper attribution tag
    await harness.tap(owner_id, f"cust:open:{cid}")
    owner_ledger_view = harness.edited_messages()[-1].text or ""
    assert "200" in owner_ledger_view
    assert "👤 በTester" in owner_ledger_view


async def test_bot_helper_strictly_blocked_from_delete_edit_undo_void_and_owner_settings(
    harness: BotHarness,
) -> None:
    """Test Case 2: Forged/replayed destructive callbacks by helper are all blocked; self/owner guards work."""
    owner_id = 92011
    helper_id = 92012
    other_owner_id = 92013

    async with harness.session_factory() as session:
        shop, _ = await create_or_rename_shop(
            session, owner_id, "Megenagna Kiosk", privacy_version="2026-11-v1"
        )
        await create_or_rename_shop(
            session, other_owner_id, "Other Shop", privacy_version="2026-11-v1"
        )
        token = await generate_helper_invite_token(session, shop.id)

        # Owner cannot link to own shop; another shop owner cannot join as helper
        for bad_uid, expected_err in (
            (owner_id, "err_cannot_link_own_shop"),
            (other_owner_id, "err_helper_already_owns_shop"),
        ):
            try:
                await resolve_helper_invite_token(session, token, bad_uid)
                raise AssertionError("Expected HelperDomainError")
            except HelperDomainError as exc:
                assert exc.i18n_key == expected_err

        await accept_helper_invite(
            session, token, helper_id, "Beza Spouse", privacy_version="2026-11-v1"
        )

    # Owner creates a customer and records 500 ETB credit
    await harness.send_text(owner_id, "➕ ዱቤ መዝግብ")
    await harness.tap(owner_id, "cust:add")
    await harness.send_text(owner_id, "Dawit Kebede")
    await harness.tap(owner_id, "cust:skip_phone")

    async with harness.session_factory() as session:
        cust = (
            await session.execute(
                select(Customer).where(Customer.display_name == "Dawit Kebede")
            )
        ).scalar_one()
        cid = cust.id

    await harness.tap(owner_id, f"led:credit:{cid}")
    await harness.send_text(owner_id, "500 bread")

    async with harness.session_factory() as session:
        entry = (
            await session.execute(
                select(LedgerEntry).where(LedgerEntry.customer_id == cid)
            )
        ).scalar_one()
        eid = entry.id

    # Helper attempts every restricted callback directly
    forbidden_callbacks = [
        f"cust:del_ask:{cid}",
        f"cust:del_yes:{cid}",
        f"cust:edit:{cid}",
        f"cust:edit_name:{cid}",
        f"cust:edit_phone:{cid}",
        f"cust:clear_phone:{cid}",
        f"led:undo:{eid}",
        f"opt:void_dp:{eid}",
        "st:export_csv",
        "st:rename_shop",
        "st:toggle_summary",
        "stf:menu",
        "stf:invite",
    ]
    before_ans = len(harness.callback_answers())
    for cb_data in forbidden_callbacks:
        await harness.tap(helper_id, cb_data)

    recent_answers = harness.callback_answers()[before_ans:]
    assert len(recent_answers) == len(forbidden_callbacks)
    assert all("ባለቤት ብቻ" in (a.text or "") for a in recent_answers)

    # Verify customer & 500 ETB entry remain completely intact
    async with harness.session_factory() as session:
        c_check = await session.get(Customer, cid)
        e_check = await session.get(LedgerEntry, eid)
        assert c_check is not None and c_check.cached_balance_santim == 500_00
        assert e_check is not None and e_check.is_voided is False

    # Helper can voluntarily leave from Settings -> Leave Helper Role
    await harness.tap(helper_id, "st:open")
    await harness.tap(helper_id, "stf:leave_ask")
    await harness.tap(helper_id, "stf:leave_yes")
    assert any("ወጥቷል" in (m.text or "") for m in harness.sent_messages())


async def test_bot_owner_revokes_helper_access_immediately(
    harness: BotHarness,
) -> None:
    """Test Case 3: Owner removing a helper immediately revokes their counter access."""
    owner_id = 92021
    helper_id = 92022

    async with harness.session_factory() as session:
        shop, _ = await create_or_rename_shop(
            session, owner_id, "Bole Pharmacy", privacy_version="2026-11-v1"
        )
        tok = await generate_helper_invite_token(session, shop.id)
        helper, _ = await accept_helper_invite(
            session, tok, helper_id, "Samrawit", privacy_version="2026-11-v1"
        )
        hid = helper.id

    # Owner removes helper in 1 tap
    await harness.tap(owner_id, "stf:menu")
    await harness.tap(owner_id, f"stf:rm:{hid}")

    # Helper receives removal notice and pressing Record Credit now routes to fresh onboarding instead of shop
    assert any("አቋርጠዋል" in (m.text or "") for m in harness.sent_messages())
    await harness.send_text(helper_id, "➕ ዱቤ መዝግብ")
    assert "ቋንቋ ይምረጡ" in (harness.sent_messages()[-1].text or "")


async def test_webapp_helper_rbac_invite_record_and_403_destructive_guards(
    harness: BotHarness,
) -> None:
    """Test Case 4: Mini App enforces helper add-only permissions (201 on add/record, 403 on delete/void/admin)."""
    owner_id = 92031
    helper_id = 92032

    async with harness.session_factory() as session:
        await create_or_rename_shop(
            session, owner_id, "Piassa Boutique", privacy_version="2026-11-v1"
        )

    settings = Settings(bot_token=TEST_TOKEN)
    webapp = create_webapp(harness.session_factory, settings=settings, bot=harness.bot)

    async with TestClient(TestServer(webapp)) as client:
        # 1. Owner generates helper invite QR/link via Mini App API
        r_inv = await client.post(
            "/api/helpers/invite", headers=_auth_headers(owner_id, "Owner")
        )
        assert r_inv.status == 200
        inv_data = await r_inv.json()
        assert inv_data["qr_data_url"].startswith("data:image/png;base64,")
        m = re.search(r"start=stf_([A-Za-z0-9_-]+)", inv_data["deep_link"])
        assert m is not None
        token = m.group(1)

        async with harness.session_factory() as session:
            helper_obj, _ = await accept_helper_invite(
                session, token, helper_id, "Solomon Helper", privacy_version="2026-11-v1"
            )
            hid = helper_obj.id

        # 2. Helper bootstrap returns shop_role == 'helper'
        r_boot = await client.get(
            "/api/bootstrap", headers=_auth_headers(helper_id, "Solomon")
        )
        assert r_boot.status == 200
        boot = await r_boot.json()
        assert boot["shop_role"] == "helper"
        assert boot["shop"]["name"] == "Piassa Boutique"

        # 3. Helper CAN create customer and record credit
        r_cust = await client.post(
            "/api/customers",
            headers=_auth_headers(helper_id),
            json={"display_name": "Meron Alemu", "phone": "0911998877"},
        )
        assert r_cust.status == 201
        cid = (await r_cust.json())["customer"]["id"]

        r_entry = await client.post(
            "/api/entries",
            headers=_auth_headers(helper_id),
            json={
                "customer_id": cid,
                "entry_type": "credit",
                "amount": "420",
                "note": "Dress",
                "idempotency_key": "hlp-1",
            },
        )
        assert r_entry.status == 201
        eid = (await r_entry.json())["entry"]["entry_id"]

        # 4. Helper ledger view hides undo/void flags while Owner sees recorded_by_name + can_undo
        r_hlp_led = await client.get(
            f"/api/customers/{cid}/ledger", headers=_auth_headers(helper_id)
        )
        hlp_led = await r_hlp_led.json()
        assert hlp_led["items"][0]["can_undo"] is False
        assert hlp_led["items"][0]["recorded_by_name"] == "Solomon Helper"

        r_own_led = await client.get(
            f"/api/customers/{cid}/ledger", headers=_auth_headers(owner_id)
        )
        own_led = await r_own_led.json()
        assert own_led["items"][0]["can_undo"] is True
        assert own_led["items"][0]["recorded_by_name"] == "Solomon Helper"

        # 5. Helper gets 403 on ALL destructive or owner-admin endpoints
        for method, path, body in (
            ("PATCH", f"/api/customers/{cid}", {"display_name": "Hacked"}),
            ("DELETE", f"/api/customers/{cid}", None),
            ("POST", f"/api/customers/{cid}/unlink", {}),
            ("POST", f"/api/entries/{eid}/undo", {}),
            ("POST", f"/api/entries/{eid}/void-dispute", {}),
            ("POST", "/api/export-csv", {}),
            ("GET", "/api/export-csv", None),
            ("POST", "/api/settings", {"shop_name": "Hijacked"}),
            ("POST", "/api/settings", {"toggle_daily_summary": True}),
            ("POST", "/api/helpers/invite", {}),
        ):
            resp = await client.request(
                method,
                path,
                headers=_auth_headers(helper_id),
                json=body if body is not None else None,
            )
            assert resp.status == 403, f"Expected 403 for {method} {path}, got {resp.status}"
            err_json = await resp.json()
            assert err_json["error_key"] == "err_owner_only_action"

        # Helper CAN still toggle their own personal language
        r_lang = await client.post(
            "/api/settings",
            headers=_auth_headers(helper_id),
            json={"language": "en"},
        )
        assert r_lang.status == 200

        # 6. Owner revokes helper via DELETE /api/helpers/{hid} -> immediate revocation
        r_rm = await client.delete(
            f"/api/helpers/{hid}", headers=_auth_headers(owner_id)
        )
        assert r_rm.status == 200

        r_after_rm = await client.post(
            "/api/entries",
            headers=_auth_headers(helper_id),
            json={
                "customer_id": cid,
                "entry_type": "payment",
                "amount": "100",
            },
        )
        assert r_after_rm.status == 403


async def test_helper_invite_expiry_and_js_syntax(harness: BotHarness) -> None:
    """Test Case 5: Helper invite expires after 24h & updated app.js passes syntax check."""
    owner_id = 92041
    helper_id = 92042

    async with harness.session_factory() as session:
        shop, _ = await create_or_rename_shop(
            session, owner_id, "Kazanchis Groceries", privacy_version="2026-11-v1"
        )
        tok = await generate_helper_invite_token(session, shop.id)
        db_shop = await session.get(Shop, shop.id)
        assert db_shop is not None
        db_shop.helper_invite_created_at = datetime.now(timezone.utc) - timedelta(
            hours=25
        )
        await session.commit()

        try:
            await resolve_helper_invite_token(session, tok, helper_id)
            raise AssertionError("Expected expired helper invite to fail")
        except HelperDomainError as exc:
            assert exc.i18n_key == "err_helper_invite_invalid"

    proc = subprocess.run(
        ["node", "--check", str(STATIC_DIR / "app.js")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
