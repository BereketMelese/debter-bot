import asyncio
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.db.models import Customer, Shop
from app.i18n import catalog
from app.services.customers import create_customer
from app.services.ledger import record_ledger_entry, undo_ledger_entry
from tests.conftest import BotHarness


async def _onboard(harness: BotHarness, uid: int, name: str, lang: str = "am") -> int:
    await harness.send_text(uid, "/start")
    await harness.tap(uid, f"ob:lang:{lang}")
    await harness.tap(uid, "ob:consent")
    await harness.send_text(uid, name)
    async with harness.session_factory() as session:
        shop = (
            await session.execute(select(Shop).where(Shop.owner_telegram_id == uid))
        ).scalar_one()
        return shop.id


def _button_texts(kb: object) -> list[str]:
    assert kb is not None and hasattr(kb, "inline_keyboard")
    return [btn.text for row in kb.inline_keyboard for btn in row]


async def test_who_owes_me_sort_by_amount_and_oldest_debt(
    harness: BotHarness,
) -> None:
    """Test Case 1: 'Who owes me' sorts by highest amount by default and toggles to oldest FIFO debt."""
    uid = 40001
    shop_id = await _onboard(harness, uid, "የአበበ ሱቅ", lang="am")

    now = datetime.now(timezone.utc)
    async with harness.session_factory() as session:
        c_abebe = await create_customer(session, shop_id, "አበበ")
        c_birhanu = await create_customer(session, shop_id, "ብርሃኑ")
        c_chala = await create_customer(session, shop_id, "ጫላ")

        # Abebe: 200 ETB from 15 days ago
        await record_ledger_entry(
            session,
            shop_id,
            c_abebe.id,
            "credit",
            200_00,
            "d-abebe",
            created_at=now - timedelta(days=15),
        )
        # Birhanu: 900 ETB from today
        await record_ledger_entry(
            session,
            shop_id,
            c_birhanu.id,
            "credit",
            900_00,
            "d-birhanu",
            created_at=now,
        )
        # Chala: 500 ETB from 3 days ago
        await record_ledger_entry(
            session,
            shop_id,
            c_chala.id,
            "credit",
            500_00,
            "d-chala",
            created_at=now - timedelta(days=3),
        )

    # Tap 1: Open "Who owes me" -> default sort is Highest Amount (900 -> 500 -> 200), total = 1,600 ብር
    await harness.send_text(uid, catalog.get("am", "btn_who_owes"))
    owes_msg = harness.sent_messages()[-1]
    assert "3 ደንበኞች" in owes_msg.text
    assert "1,600 ብር" in owes_msg.text

    amt_btns = [b for b in _button_texts(owes_msg.reply_markup) if b.startswith("👤")]
    assert len(amt_btns) == 3
    assert "ብርሃኑ" in amt_btns[0] and "900 ብር" in amt_btns[0]
    assert "ጫላ" in amt_btns[1] and "500 ብር" in amt_btns[1]
    assert "አበበ" in amt_btns[2] and "200 ብር" in amt_btns[2]

    # Tap 2: Toggle sort to Oldest Debt (15 days -> 3 days -> today)
    await harness.tap(uid, "owes:list:age:0")
    age_msg = harness.edited_messages()[-1]
    age_btns = [b for b in _button_texts(age_msg.reply_markup) if b.startswith("👤")]
    assert "አበበ" in age_btns[0] and "15 ቀን" in age_btns[0]
    assert "ጫላ" in age_btns[1] and "3 ቀን" in age_btns[1]
    assert "ብርሃኑ" in age_btns[2] and "ዛሬ" in age_btns[2]


async def test_who_owes_excludes_zero_and_overpaid_surplus_customers(
    harness: BotHarness,
) -> None:
    """Test Case 2: Zero-balance and overpaid (customer credit) accounts are excluded from 'Who owes me'."""
    uid = 40002
    shop_id = await _onboard(harness, uid, "Selam Kiosk", lang="en")

    async with harness.session_factory() as session:
        c_zero = await create_customer(session, shop_id, "Zero Settled")
        c_surplus = await create_customer(session, shop_id, "Advance Surplus")
        c_debtor = await create_customer(session, shop_id, "Active Debtor")

        # Settled customer: +100, -100 -> 0
        await record_ledger_entry(session, shop_id, c_zero.id, "credit", 100_00, "z1")
        await record_ledger_entry(session, shop_id, c_zero.id, "payment", 100_00, "z2")

        # Overpaid customer: +100, -150 -> -50 ETB (Customer Credit)
        await record_ledger_entry(
            session, shop_id, c_surplus.id, "credit", 100_00, "s1"
        )
        await record_ledger_entry(
            session, shop_id, c_surplus.id, "payment", 150_00, "s2"
        )

        # Active debtor: +320.50 ETB
        await record_ledger_entry(
            session, shop_id, c_debtor.id, "credit", 320_50, "a1"
        )
        debtor_id = c_debtor.id

    await harness.send_text(uid, catalog.get("en", "btn_who_owes"))
    msg = harness.sent_messages()[-1]
    assert "Who Owes Me (1 customers)" in msg.text
    assert "Total Owed: 320.50 ETB" in msg.text
    btns = _button_texts(msg.reply_markup)
    assert any("Active Debtor" in b for b in btns)
    assert not any("Zero Settled" in b for b in btns)
    assert not any("Advance Surplus" in b for b in btns)

    # Settle the last debtor -> 'Who owes me' transitions cleanly to empty state
    async with harness.session_factory() as session:
        await record_ledger_entry(
            session, shop_id, debtor_id, "payment", 320_50, "a2"
        )

    await harness.send_text(uid, catalog.get("en", "btn_who_owes"))
    assert harness.sent_messages()[-1].text == catalog.get("en", "who_owes_empty")


async def test_customer_ledger_running_balance_pagination_and_void_exclusion(
    harness: BotHarness,
) -> None:
    """Test Case 3: Full customer history paginates (>6 entries) and computes exact running balances."""
    uid = 40003
    shop_id = await _onboard(harness, uid, "የእናት ሱቅ", lang="am")

    base_t = datetime.now(timezone.utc) - timedelta(minutes=2)
    async with harness.session_factory() as session:
        cust = await create_customer(session, shop_id, "እማማ ዘውዴ")
        cid = cust.id

        # Create 7 entries + 1 voided middle entry to verify running balance skips voided rows
        # 1: +100 (run 100)
        await record_ledger_entry(
            session, shop_id, cid, "credit", 100_00, "h1", note="ስኳር", created_at=base_t
        )
        # Voided mistake: +999 (must NOT appear or skew subsequent running balances!)
        mistake, _ = (
            await record_ledger_entry(
                session,
                shop_id,
                cid,
                "credit",
                999_00,
                "h_void",
                created_at=base_t + timedelta(seconds=5),
            )
        )[:2]
        await undo_ledger_entry(session, shop_id, mistake.id, now=base_t + timedelta(seconds=10))

        # 2: -150 -> overpaid surplus 50 (run -50 => የደንበኛ ቀሪ፦ 50 ብር)
        await record_ledger_entry(
            session,
            shop_id,
            cid,
            "payment",
            150_00,
            "h2",
            created_at=base_t + timedelta(seconds=15),
        )
        # 3..7: five +40 ETB credits -> run -10, +30, +70, +110, +150
        for idx in range(3, 8):
            await record_ledger_entry(
                session,
                shop_id,
                cid,
                "credit",
                40_00,
                f"h{idx}",
                note=f"ዳቦ #{idx}",
                created_at=base_t + timedelta(seconds=15 + idx),
            )

    # Open customer ledger (Page 1/2 shows 6 newest entries; latest running balance = 150 ብር)
    await harness.tap(uid, f"cust:open:{cid}")
    p0_msg = harness.edited_messages()[-1]
    assert "የሂሳብ ታሪክ (ገጽ 1/2)" in p0_msg.text
    assert "የአሁን ዕዳ፦ 150 ብር" in p0_msg.text
    assert "ድምር ዱቤ፦ 300 ብር | የተከፈለ፦ 150 ብር" in p0_msg.text
    assert "999" not in p0_msg.text
    assert "የደንበኛ ቀሪ፦ 50 ብር" in p0_msg.text  # Entry #2 surplus visible on page 1!

    # Navigate to Page 2/2 -> shows earliest entry #1 (+100 ስኳር, ዕዳ፦ 100 ብር)
    await harness.tap(uid, f"cust:hist:{cid}:1")
    p1_msg = harness.edited_messages()[-1]
    assert "የሂሳብ ታሪክ (ገጽ 2/2)" in p1_msg.text
    assert "ስኳር" in p1_msg.text
    assert "↳ ዕዳ፦ 100 ብር" in p1_msg.text


async def test_drilldown_from_who_owes_preserves_sort_on_back(
    harness: BotHarness,
) -> None:
    """Test Case 4: Opening a debtor from 'Who owes me' (age sort) returns back to age-sorted list."""
    uid = 40004
    shop_id = await _onboard(harness, uid, "Piassa Pharmacy", lang="en")

    async with harness.session_factory() as session:
        cust = await create_customer(session, shop_id, "Hanna M")
        cid = cust.id
        await record_ledger_entry(
            session, shop_id, cid, "credit", 275_00, "p1", note="Medicine"
        )

    await harness.send_text(uid, catalog.get("en", "btn_who_owes"))
    await harness.tap(uid, "owes:list:age:0")
    await harness.tap(uid, f"owes:cust:{cid}:age:0:0")

    ledger_view = harness.edited_messages()[-1]
    assert "Hanna M" in ledger_view.text
    assert "Medicine" in ledger_view.text
    btns = _button_texts(ledger_view.reply_markup)
    assert catalog.get("en", "btn_back_who_owes") in btns

    # Tap Back -> returns to age-sorted Who Owes Me view
    await harness.tap(uid, "owes:list:age:0")
    back_view = harness.edited_messages()[-1]
    assert "Sorted by: Oldest Unpaid Debt" in back_view.text


async def test_double_tapped_list_buttons_and_cross_shop_history_isolation(
    harness: BotHarness,
) -> None:
    """Test Case 5: Double-tapping sort/page buttons is safe; Shop B cannot read Shop A's ledger."""
    owner_a = 40005
    owner_b = 40006
    shop_a = await _onboard(harness, owner_a, "Shop A", lang="am")
    await _onboard(harness, owner_b, "Shop B", lang="am")

    async with harness.session_factory() as session:
        cust_a = await create_customer(session, shop_a, "ሚስጥራዊ ደንበኛ")
        cid_a = cust_a.id
        await record_ledger_entry(session, shop_a, cid_a, "credit", 500_00, "sec1")

    await harness.send_text(owner_a, catalog.get("am", "btn_who_owes"))

    # Concurrent double-tap on sort toggle
    t1 = harness.make_callback_update(owner_a, "owes:list:age:0", message_id=95)
    t2 = harness.make_callback_update(owner_a, "owes:list:age:0", message_id=95)
    await asyncio.gather(
        harness.dp.feed_update(harness.bot, t1),
        harness.dp.feed_update(harness.bot, t2),
    )

    # Owner B attempts crafted callbacks targeting Shop A's customer ID
    await harness.tap(owner_b, f"cust:hist:{cid_a}:0")
    assert harness.callback_answers()[-1].text == catalog.get("am", "err_customer_not_found")

    await harness.tap(owner_b, f"owes:cust:{cid_a}:amount:0:0")
    assert harness.callback_answers()[-1].text == catalog.get("am", "err_customer_not_found")

    # Verify Shop A's customer name never appeared in any message edited/sent to Owner B
    b_texts = [
        m.text
        for m in harness.sent_messages() + harness.edited_messages()
        if int(m.chat_id) == owner_b
    ]
    assert not any("ሚስጥራዊ ደንበኛ" in txt for txt in b_texts)
