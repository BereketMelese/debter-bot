import asyncio
from datetime import datetime, timedelta, timezone
import re

from sqlalchemy import select

from app.db.models import Customer, LedgerEntry, Shop, TelegramUser
from app.i18n import catalog
from app.services.customers import create_customer
from app.services.ledger import record_ledger_entry
from app.utils.qr import generate_qr_png_bytes
from tests.conftest import BotHarness


async def _onboard_owner(
    harness: BotHarness, uid: int, shop_name: str, lang: str = "am"
) -> int:
    await harness.send_text(uid, "/start")
    await harness.tap(uid, f"ob:lang:{lang}")
    await harness.tap(uid, "ob:consent")
    await harness.send_text(uid, shop_name)
    async with harness.session_factory() as session:
        shop = (
            await session.execute(select(Shop).where(Shop.owner_telegram_id == uid))
        ).scalar_one()
        return shop.id


def _extract_token_from_caption(caption: str) -> str:
    match = re.search(r"\?start=inv_([A-Za-z0-9_-]+)", caption)
    assert match is not None, f"Deep link token missing from caption: {caption}"
    return match.group(1)


async def test_qr_deeplink_optin_and_correct_confirmation_flow(
    harness: BotHarness,
) -> None:
    """Test Case 1: Owner generates QR/deep link -> customer opts in -> confirms new credit 'Correct ✅'."""
    owner_id = 50001
    cust_tg_id = 50002
    shop_id = await _onboard_owner(harness, owner_id, "የሰላም ሱቅ", lang="am")

    async with harness.session_factory() as session:
        cust = await create_customer(session, shop_id, "አበበ")
        cid = cust.id

    # Verify pure in-memory PNG QR generator produces valid PNG bytes
    png = generate_qr_png_bytes("https://t.me/debter_test_bot?start=inv_test")
    assert png.startswith(b"\x89PNG\r\n\x1a\n")

    # Owner taps QR / Link on customer card
    await harness.tap(owner_id, f"opt:invite:{cid}")
    assert len(harness.sent_photos()) == 1
    caption = harness.sent_photos()[-1].caption or ""
    token = _extract_token_from_caption(caption)

    # Customer opens deep link (/start inv_<token>) -> sees Amharic privacy notice -> taps Accept
    await harness.send_text(cust_tg_id, f"/start inv_{token}")
    optin_msg = [m for m in harness.sent_messages() if int(m.chat_id) == cust_tg_id][-1]
    assert "የሰላም ሱቅ" in optin_msg.text
    assert "የግላዊነት ማሳሰቢያ" in optin_msg.text

    await harness.tap(cust_tg_id, f"opt:accept:{token}")

    # Verify customer privacy consent & single-use token consumption, plus owner notification
    async with harness.session_factory() as session:
        tg_u = await session.get(TelegramUser, cust_tg_id)
        assert tg_u is not None and tg_u.privacy_accepted_at is not None
        refreshed = await session.get(Customer, cid)
        assert refreshed is not None
        assert refreshed.linked_telegram_id == cust_tg_id
        assert refreshed.invite_token is None

    owner_msgs = [m.text for m in harness.sent_messages() if int(m.chat_id) == owner_id]
    assert any("ተያይዟል" in txt for txt in owner_msgs)

    # Owner records 200 ETB credit -> Customer gets live confirmation prompt with ✅ / ❌ buttons
    await harness.send_text(owner_id, catalog.get("am", "btn_record_credit"))
    await harness.tap(owner_id, f"led:credit:{cid}")
    await harness.send_text(owner_id, "200 ስኳር")

    cust_notif = [m for m in harness.sent_messages() if int(m.chat_id) == cust_tg_id][-1]
    assert "200 ብር" in cust_notif.text
    assert "ስኳር" in cust_notif.text

    async with harness.session_factory() as session:
        entry = (
            await session.execute(
                select(LedgerEntry).where(LedgerEntry.customer_id == cid)
            )
        ).scalar_one()
        assert entry.confirmation_status == "pending"
        entry_id = entry.id

    # Customer taps 'ትክክል ✅'
    await harness.tap(cust_tg_id, f"opt:cf:{entry_id}")
    async with harness.session_factory() as session:
        entry = await session.get(LedgerEntry, entry_id)
        assert entry is not None and entry.confirmation_status == "confirmed"

    # Owner opens customer ledger -> sees ✅ badge on the confirmed entry
    await harness.tap(owner_id, f"cust:open:{cid}")
    assert "✅" in harness.edited_messages()[-1].text


async def test_wrong_dispute_flags_entry_notifies_owner_and_allows_dispute_void(
    harness: BotHarness,
) -> None:
    """Test Case 2: 'Wrong ❌' flags ⚠️ keeping balance intact; owner can void disputed entry even past 5m."""
    owner_id = 50003
    cust_tg_id = 50004
    shop_id = await _onboard_owner(harness, owner_id, "Bole Pharmacy", lang="en")

    async with harness.session_factory() as session:
        cust = await create_customer(session, shop_id, "Hanna")
        cid = cust.id

    await harness.tap(owner_id, f"opt:invite:{cid}")
    token = _extract_token_from_caption(harness.sent_photos()[-1].caption or "")
    await harness.send_text(cust_tg_id, f"/start inv_{token}")
    await harness.tap(cust_tg_id, f"opt:lang:en:{token}")  # Customer switches to English!
    await harness.tap(cust_tg_id, f"opt:accept:{token}")

    # Seed an entry created 2 hours ago (well past normal 5-minute Undo window)
    two_hours_ago = datetime.now(timezone.utc) - timedelta(hours=2)
    async with harness.session_factory() as session:
        entry, _, _ = await record_ledger_entry(
            session,
            shop_id=shop_id,
            customer_id=cid,
            entry_type="credit",
            amount_santim=350_00,
            idempotency_key="disp-1",
            note="Antibiotics",
            created_at=two_hours_ago,
        )
        entry_id = entry.id

    # Customer taps 'Wrong ❌' -> balance stays 350 ETB, status='disputed', owner receives alert
    await harness.tap(cust_tg_id, f"opt:dp:{entry_id}")

    async with harness.session_factory() as session:
        e_db = await session.get(LedgerEntry, entry_id)
        c_db = await session.get(Customer, cid)
        assert e_db is not None and e_db.confirmation_status == "disputed"
        assert c_db is not None and c_db.cached_balance_santim == 350_00

    owner_alert = [m for m in harness.sent_messages() if int(m.chat_id) == owner_id][-1]
    assert "Customer Dispute" in owner_alert.text
    assert "350 ETB" in owner_alert.text

    # Verify ⚠️ badge appears in owner's ledger view while balance remains 350 ETB
    await harness.tap(owner_id, f"cust:open:{cid}")
    assert "⚠️" in harness.edited_messages()[-1].text

    # Owner resolves dispute by tapping '🗑 Void This Entry' -> balance becomes 0 & customer notified
    await harness.tap(owner_id, f"opt:void_dp:{entry_id}")
    async with harness.session_factory() as session:
        e_db = await session.get(LedgerEntry, entry_id)
        c_db = await session.get(Customer, cid)
        assert e_db is not None and e_db.is_voided is True
        assert e_db.void_reason == "dispute_void"
        assert c_db is not None and c_db.cached_balance_santim == 0

    cust_void_msg = [m for m in harness.sent_messages() if int(m.chat_id) == cust_tg_id][-1]
    assert "voided the disputed 350 ETB" in cust_void_msg.text


async def test_multishop_customer_dual_role_owner_and_self_unlink(
    harness: BotHarness,
) -> None:
    """Test Case 3: One user links to 2 shops, opens their own shop (/newshop), and self-unlinks from Shop 1."""
    owner1 = 50005
    owner2 = 50006
    dual_user = 50007

    shop1_id = await _onboard_owner(harness, owner1, "ሱቅ አንድ", lang="am")
    shop2_id = await _onboard_owner(harness, owner2, "ሱቅ ሁለት", lang="am")

    async with harness.session_factory() as session:
        c1 = await create_customer(session, shop1_id, "ዳዊት")
        c2 = await create_customer(session, shop2_id, "ዳዊት")
        await record_ledger_entry(session, shop1_id, c1.id, "credit", 120_00, "m1")
        await record_ledger_entry(session, shop2_id, c2.id, "credit", 80_00, "m2")
        c1_id, c2_id = c1.id, c2.id

    # Link dual_user to Shop 1 and Shop 2
    await harness.tap(owner1, f"opt:invite:{c1_id}")
    tok1 = _extract_token_from_caption(harness.sent_photos()[-1].caption or "")
    await harness.send_text(dual_user, f"/start inv_{tok1}")
    await harness.tap(dual_user, f"opt:accept:{tok1}")

    await harness.tap(owner2, f"opt:invite:{c2_id}")
    tok2 = _extract_token_from_caption(harness.sent_photos()[-1].caption or "")
    await harness.send_text(dual_user, f"/start inv_{tok2}")
    await harness.tap(dual_user, f"opt:accept:{tok2}")

    # Customer sends /start -> lands on 'የእኔ ዱቤ (2 ሱቆች)' instead of forced shop onboarding
    await harness.send_text(dual_user, "/start")
    assert "2 ሱቆች" in [m for m in harness.sent_messages() if int(m.chat_id) == dual_user][-1].text

    # Customer also opens their own shop via /newshop!
    await harness.send_text(dual_user, "/newshop")
    await harness.tap(dual_user, "ob:lang:am")
    await harness.tap(dual_user, "ob:consent")
    await harness.send_text(dual_user, "የዳዊት ዳቦ ቤት")

    # Self-unlink from Shop 1 -> Shop 1's private 120 ETB ledger stays intact, Owner 1 is notified
    await harness.tap(dual_user, f"opt:tab:{c1_id}:0")
    await harness.tap(dual_user, f"opt:unlink_ask:{c1_id}")
    await harness.tap(dual_user, f"opt:unlink_yes:{c1_id}")

    async with harness.session_factory() as session:
        c1_db = await session.get(Customer, c1_id)
        c2_db = await session.get(Customer, c2_id)
        assert c1_db is not None and c1_db.linked_telegram_id is None
        assert c1_db.cached_balance_santim == 120_00  # Shop's private ledger preserved!
        assert c2_db is not None and c2_db.linked_telegram_id == dual_user


async def test_security_self_link_expired_single_use_and_double_taps(
    harness: BotHarness,
) -> None:
    """Test Case 4: Blocks self-linking, expired/reused tokens, stranger tampering, and double-taps."""
    owner_id = 50008
    cust_id_tg = 50009
    stranger_tg = 50010
    shop_id = await _onboard_owner(harness, owner_id, "Mercato Shop", lang="am")

    async with harness.session_factory() as session:
        cust = await create_customer(session, shop_id, "ጫላ")
        cid = cust.id

    await harness.tap(owner_id, f"opt:invite:{cid}")
    token = _extract_token_from_caption(harness.sent_photos()[-1].caption or "")

    # 1. Owner cannot link themselves to their own shop
    await harness.send_text(owner_id, f"/start inv_{token}")
    assert harness.sent_messages()[-1].text == catalog.get("am", "err_cannot_link_own_shop")

    # 2. Expired token (>7 days) is rejected
    async with harness.session_factory() as session:
        c_db = await session.get(Customer, cid)
        assert c_db is not None
        c_db.invite_token_created_at = datetime.now(timezone.utc) - timedelta(days=8)
        await session.commit()

    await harness.send_text(cust_id_tg, f"/start inv_{token}")
    assert harness.sent_messages()[-1].text == catalog.get("am", "err_invite_invalid")

    # 3. Fresh token + concurrent double-tap on Accept -> links once & single-use token consumed
    await harness.tap(owner_id, f"opt:invite:{cid}")
    fresh_tok = _extract_token_from_caption(harness.sent_photos()[-1].caption or "")
    await harness.send_text(cust_id_tg, f"/start inv_{fresh_tok}")

    owner_msgs_before = len([m for m in harness.sent_messages() if int(m.chat_id) == owner_id])
    a1 = harness.make_callback_update(cust_id_tg, f"opt:accept:{fresh_tok}", message_id=98)
    a2 = harness.make_callback_update(cust_id_tg, f"opt:accept:{fresh_tok}", message_id=98)
    await asyncio.gather(
        harness.dp.feed_update(harness.bot, a1),
        harness.dp.feed_update(harness.bot, a2),
    )
    owner_msgs_after = len([m for m in harness.sent_messages() if int(m.chat_id) == owner_id])
    assert owner_msgs_after - owner_msgs_before == 1

    # Stranger cannot reuse the consumed token or tamper with customer's entry confirmation
    await harness.send_text(stranger_tg, f"/start inv_{fresh_tok}")
    assert [m for m in harness.sent_messages() if int(m.chat_id) == stranger_tg][-1].text == catalog.get(
        "am", "err_invite_invalid"
    )

    async with harness.session_factory() as session:
        entry, _, _ = await record_ledger_entry(
            session, shop_id, cid, "credit", 90_00, "sec-e1"
        )
        eid = entry.id

    await harness.tap(stranger_tg, f"opt:dp:{eid}")
    assert harness.callback_answers()[-1].text == catalog.get(
        "am", "err_not_authorized_entry"
    )


async def test_graceful_fallback_when_customer_blocks_bot_and_undo_sync(
    harness: BotHarness,
) -> None:
    """Test Case 5: Owner Undo notifies linked customer; if customer blocks bot, degrades gracefully."""
    owner_id = 50011
    cust_tg = 50012
    shop_id = await _onboard_owner(harness, owner_id, "Arada Kiosk", lang="am")

    async with harness.session_factory() as session:
        cust = await create_customer(session, shop_id, "ሰላም")
        cid = cust.id

    await harness.tap(owner_id, f"opt:invite:{cid}")
    token = _extract_token_from_caption(harness.sent_photos()[-1].caption or "")
    await harness.send_text(cust_tg, f"/start inv_{token}")
    await harness.tap(cust_tg, f"opt:accept:{token}")

    # Owner records credit then taps Undo -> Customer receives undo notification
    await harness.send_text(owner_id, catalog.get("am", "btn_record_credit"))
    await harness.tap(owner_id, f"led:credit:{cid}")
    await harness.send_text(owner_id, "75 ዳቦ")
    owner_receipt = [m for m in harness.sent_messages() if int(m.chat_id) == owner_id][-1]
    undo_cb = next(
        btn.callback_data
        for row in owner_receipt.reply_markup.inline_keyboard
        for btn in row
        if btn.callback_data and btn.callback_data.startswith("led:undo:")
    )
    await harness.tap(owner_id, undo_cb)
    cust_undo_msg = [m for m in harness.sent_messages() if int(m.chat_id) == cust_tg][-1]
    assert "Undo" in cust_undo_msg.text

    # Customer blocks the bot -> next credit auto-unlinks customer & informs owner to share manually
    harness.api.blocked_user_ids.add(cust_tg)
    await harness.send_text(owner_id, catalog.get("am", "btn_record_credit"))
    await harness.tap(owner_id, f"led:credit:{cid}")
    await harness.send_text(owner_id, "110 ዘይት")

    fallback_receipt = [m for m in harness.sent_messages() if int(m.chat_id) == owner_id][-1]
    assert catalog.get("am", "owner_receipt_blocked_fallback").strip() in fallback_receipt.text

    async with harness.session_factory() as session:
        c_db = await session.get(Customer, cid)
        assert c_db is not None and c_db.linked_telegram_id is None
        assert c_db.cached_balance_santim == 110_00
