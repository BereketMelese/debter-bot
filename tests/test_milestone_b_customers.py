import asyncio
import pytest
from sqlalchemy import func, select

from app.db.models import Customer, LedgerEntry
from app.i18n import catalog
from app.utils.money import MoneyParseError, format_etb, parse_etb_to_santim
from tests.conftest import BotHarness


async def _onboard_owner(
    harness: BotHarness, user_id: int, shop_name: str = "የአበበ ሱቅ", lang: str = "am"
) -> None:
    await harness.send_text(user_id, "/start")
    await harness.tap(user_id, f"ob:lang:{lang}")
    await harness.tap(user_id, "ob:consent")
    await harness.send_text(user_id, shop_name)


async def test_add_customers_amharic_nickname_and_latin_with_phone(
    harness: BotHarness,
) -> None:
    """Test Case 1: 3-tap nickname-only Amharic customer + Latin customer with normalized phone."""
    uid = 20001
    await _onboard_owner(harness, uid, "የሰላም ሱቅ", lang="am")

    # Tap 1: Customers & Settings -> Tap 2: Add Customer -> Type Amharic nickname -> Tap 3: Skip Phone
    await harness.send_text(uid, catalog.get("am", "btn_customers_settings"))
    await harness.tap(uid, "cust:add")
    await harness.send_text(uid, "  እማማ   ትዕግስት  ")
    assert "እማማ ትዕግስት" in harness.sent_messages()[-1].text

    await harness.tap(uid, "cust:skip_phone")
    card_edit = harness.edited_messages()[-1].text
    assert "እማማ ትዕግስት" in card_edit
    assert catalog.get("am", "phone_none") in card_edit
    assert "0 ብር" in card_edit

    # Add a second customer in Latin script with a Safaricom Ethiopia 07 phone number
    await harness.tap(uid, "cust:list:0")
    await harness.tap(uid, "cust:add")
    await harness.send_text(uid, "Dani Bole")
    await harness.send_text(uid, "0712 345-678")
    assert "+251712345678" in harness.sent_messages()[-1].text

    async with harness.session_factory() as session:
        rows = list(
            (await session.execute(select(Customer).order_by(Customer.id.asc())))
            .scalars()
            .all()
        )
        assert len(rows) == 2
        assert rows[0].display_name == "እማማ ትዕግስት"
        assert rows[0].phone is None
        assert rows[0].cached_balance_santim == 0
        assert rows[1].display_name == "Dani Bole"
        assert rows[1].phone == "+251712345678"


async def test_duplicate_customer_names_amharic_and_casefold_latin(
    harness: BotHarness,
) -> None:
    """Test Case 2: Duplicate customer warning (open existing, rename inline, or force add)."""
    uid = 20002
    await _onboard_owner(harness, uid, "Bole Mini Market", lang="am")

    # Create initial customer "አበበ ከበደ"
    await harness.send_text(uid, catalog.get("am", "btn_customers_settings"))
    await harness.tap(uid, "cust:add")
    await harness.send_text(uid, "አበበ ከበደ")
    await harness.tap(uid, "cust:skip_phone")

    # Create initial Latin customer "Marta Tadesse"
    await harness.tap(uid, "cust:list:0")
    await harness.tap(uid, "cust:add")
    await harness.send_text(uid, "Marta Tadesse")
    await harness.tap(uid, "cust:skip_phone")

    # Path A: Enter duplicate "  አበበ   ከበደ " -> warning -> type distinct nickname directly
    await harness.tap(uid, "cust:list:0")
    await harness.tap(uid, "cust:add")
    await harness.send_text(uid, "  አበበ   ከበደ ")
    assert "ቀድሞ ተመዝግቧል" in harness.sent_messages()[-1].text

    await harness.send_text(uid, "አበበ ከበደ (ቦሌ)")
    await harness.tap(uid, "cust:skip_phone")
    assert "አበበ ከበደ (ቦሌ)" in harness.edited_messages()[-1].text

    # Path B: Case-insensitive duplicate "marta tadesse" -> warning -> tap "Add as New Anyway"
    await harness.tap(uid, "cust:list:0")
    await harness.tap(uid, "cust:add")
    await harness.send_text(uid, "marta tadesse")
    assert "Marta Tadesse" in harness.sent_messages()[-1].text
    await harness.tap(uid, "cust:dup_proceed")
    await harness.send_text(uid, "0911223344")
    assert "+251911223344" in harness.sent_messages()[-1].text

    async with harness.session_factory() as session:
        count = (
            await session.execute(select(func.count()).select_from(Customer))
        ).scalar_one()
        assert count == 4


async def test_validation_menu_escape_and_santim_money_helpers(
    harness: BotHarness,
) -> None:
    """Test Case 3: Invalid names/phones, main-menu escape mid-flow, and integer santim edge cases."""
    uid = 20003
    await _onboard_owner(harness, uid, "Kiosk 3", lang="am")

    await harness.send_text(uid, catalog.get("am", "btn_customers_settings"))
    await harness.tap(uid, "cust:add")

    # Invalid names: photo, 1 char, >60 chars
    await harness.send_photo(uid)
    assert harness.sent_messages()[-1].text == catalog.get(
        "am", "err_customer_name_non_text"
    )
    await harness.send_text(uid, "ሀ")
    assert harness.sent_messages()[-1].text == catalog.get(
        "am", "err_customer_name_short"
    )
    await harness.send_text(uid, "Ab" * 31)
    assert harness.sent_messages()[-1].text == catalog.get(
        "am", "err_customer_name_long"
    )

    # Valid name -> test invalid phone formats (letters, too short, negative, bad +25109...)
    await harness.send_text(uid, "ከበደ")
    for bad_phone in ("abc", "09123", "-251911223344", "+2510911223344"):
        await harness.send_text(uid, bad_phone)
        assert harness.sent_messages()[-1].text == catalog.get(
            "am", "err_customer_phone_invalid"
        )

    # Tapping a main ReplyKeyboard button mid-flow must NOT save the button label as data!
    await harness.tap(uid, "cust:list:0")
    await harness.tap(uid, "cust:add")
    await harness.send_text(uid, catalog.get("am", "btn_record_credit"))
    assert harness.sent_messages()[-1].text == catalog.get("am", "ledger_no_customers")

    async with harness.session_factory() as session:
        total = (
            await session.execute(select(func.count()).select_from(Customer))
        ).scalar_one()
        assert total == 0

    # Verify integer santim money utility (negative, zero, >2 decimals, exact conversion)
    assert parse_etb_to_santim("450") == 45000
    assert parse_etb_to_santim("1,250.50") == 125050
    assert format_etb(45000) == "450"
    assert format_etb(125050) == "1,250.50"
    for invalid_amt in ("-10", "0", "15.999", "not-a-number"):
        with pytest.raises(MoneyParseError):
            parse_etb_to_santim(invalid_amt)


async def test_double_tapped_skip_phone_and_delete_buttons(
    harness: BotHarness,
) -> None:
    """Test Case 4: Rapid double-tap on 'Skip Phone' and 'Confirm Delete' never duplicates or crashes."""
    uid = 20004
    await _onboard_owner(harness, uid, "Mercato Boutique", lang="am")

    await harness.send_text(uid, catalog.get("am", "btn_customers_settings"))
    await harness.tap(uid, "cust:add")
    await harness.send_text(uid, "ሀና ግርማ")

    # Concurrent double-tap on Skip Phone
    s1 = harness.make_callback_update(uid, "cust:skip_phone", message_id=88)
    s2 = harness.make_callback_update(uid, "cust:skip_phone", message_id=88)
    await asyncio.gather(
        harness.dp.feed_update(harness.bot, s1),
        harness.dp.feed_update(harness.bot, s2),
    )

    async with harness.session_factory() as session:
        customers = list((await session.execute(select(Customer))).scalars().all())
        assert len(customers) == 1
        cid = customers[0].id

    # Concurrent double-tap on Confirm Delete
    await harness.tap(uid, f"cust:del_ask:{cid}")
    d1 = harness.make_callback_update(uid, f"cust:del_yes:{cid}", message_id=89)
    d2 = harness.make_callback_update(uid, f"cust:del_yes:{cid}", message_id=89)
    await asyncio.gather(
        harness.dp.feed_update(harness.bot, d1),
        harness.dp.feed_update(harness.bot, d2),
    )

    cb_texts = [a.text for a in harness.callback_answers() if a.text]
    assert catalog.get("am", "err_customer_not_found") in cb_texts

    async with harness.session_factory() as session:
        remaining = (
            await session.execute(select(func.count()).select_from(Customer))
        ).scalar_one()
        assert remaining == 0


async def test_delete_cascade_cross_shop_isolation_and_search_pagination(
    harness: BotHarness,
) -> None:
    """Test Case 5: Deleting customer erases ledger entries; Shop B cannot access Shop A's customer."""
    owner_a = 20005
    owner_b = 20006
    await _onboard_owner(harness, owner_a, "Shop A", lang="en")
    await _onboard_owner(harness, owner_b, "Shop B", lang="en")

    # Owner A creates 10 customers to exercise pagination (>8) and search
    await harness.send_text(owner_a, catalog.get("en", "btn_customers_settings"))
    for idx in range(10):
        await harness.tap(owner_a, "cust:add")
        await harness.send_text(owner_a, f"Customer {idx:02d}")
        await harness.tap(owner_a, "cust:skip_phone")
        await harness.tap(owner_a, "cust:list:0")

    # Page 0 -> Page 1 pagination
    await harness.tap(owner_a, "cust:list:1")
    page1_kb = harness.edited_messages()[-1].reply_markup
    assert page1_kb is not None
    flat_texts = [btn.text for row in page1_kb.inline_keyboard for btn in row]
    assert any("Customer 08" in t for t in flat_texts)
    assert any("Customer 09" in t for t in flat_texts)

    # Instant search while in browsing_customers (including SQL wildcard % safety)
    await harness.send_text(owner_a, "customer 05")
    assert 'Search results for "customer 05" (1)' in harness.sent_messages()[-1].text
    await harness.send_text(owner_a, "100%")
    assert 'No customers matched "100%"' in harness.sent_messages()[-1].text

    # Attach a ledger entry to Customer 00, verify Shop B cannot access/delete it, then Shop A deletes it
    async with harness.session_factory() as session:
        target = (
            await session.execute(
                select(Customer).where(Customer.display_name == "Customer 00")
            )
        ).scalar_one()
        target_id = target.id
        entry = LedgerEntry(
            shop_id=target.shop_id,
            customer_id=target_id,
            entry_type="credit",
            amount_santim=25000,
            balance_after_santim=25000,
            idempotency_key="seed-entry-1",
        )
        session.add(entry)
        await session.commit()

    # Shop B attempts unauthorized open & delete on Shop A's customer_id
    await harness.tap(owner_b, f"cust:open:{target_id}")
    await harness.tap(owner_b, f"cust:del_yes:{target_id}")

    async with harness.session_factory() as session:
        assert await session.get(Customer, target_id) is not None

    # Shop A deletes Customer 00 -> cascades to LedgerEntry
    await harness.tap(owner_a, f"cust:del_ask:{target_id}")
    await harness.tap(owner_a, f"cust:del_yes:{target_id}")

    async with harness.session_factory() as session:
        assert await session.get(Customer, target_id) is None
        entry_count = (
            await session.execute(
                select(func.count())
                .select_from(LedgerEntry)
                .where(LedgerEntry.customer_id == target_id)
            )
        ).scalar_one()
        assert entry_count == 0
