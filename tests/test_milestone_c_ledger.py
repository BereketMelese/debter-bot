import asyncio
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import func, select

from app.db.models import Customer, LedgerEntry
from app.i18n import catalog
from app.services.ledger import record_ledger_entry
from app.utils.ethiopian_cal import gregorian_to_ethiopian
from tests.conftest import BotHarness


async def _setup_shop_with_customer(
    harness: BotHarness,
    owner_id: int,
    shop_name: str = "የሰላም ሸቀጣሸቀጥ & Co",
    customer_name: str = "አበበ ከበደ",
    lang: str = "am",
) -> int:
    await harness.send_text(owner_id, "/start")
    await harness.tap(owner_id, f"ob:lang:{lang}")
    await harness.tap(owner_id, "ob:consent")
    await harness.send_text(owner_id, shop_name)

    await harness.send_text(owner_id, catalog.get(lang, "btn_customers_settings"))
    await harness.tap(owner_id, "cust:add")
    await harness.send_text(owner_id, customer_name)
    await harness.tap(owner_id, "cust:skip_phone")

    async with harness.session_factory() as session:
        cust = (
            await session.execute(
                select(Customer).where(Customer.display_name == customer_name)
            )
        ).scalar_one()
        return cust.id


def _extract_callback(kb: object, prefix: str) -> str:
    assert kb is not None and hasattr(kb, "inline_keyboard")
    for row in kb.inline_keyboard:
        for btn in row:
            if btn.callback_data and btn.callback_data.startswith(prefix):
                return str(btn.callback_data)
    raise AssertionError(f"No button starting with '{prefix}' found in keyboard")


async def test_credit_fast_inline_note_guided_3tap_and_share_text(
    harness: BotHarness,
) -> None:
    """Test Case 1: Credit with inline Amharic note, guided 3-tap without note, santim math & share text."""
    uid = 30001
    cid = await _setup_shop_with_customer(harness, uid, lang="am")

    # Flow A (2 taps + 1 text): Record Credit -> Pick Customer -> "150 ዳቦ እና ስኳር"
    await harness.send_text(uid, catalog.get("am", "btn_record_credit"))
    await harness.tap(uid, f"led:credit:{cid}")
    await harness.send_text(uid, "150 ዳቦ እና ስኳር")

    receipt1 = harness.sent_messages()[-1]
    assert "150 ብር" in receipt1.text
    assert "ዳቦ እና ስኳር" in receipt1.text
    assert "አዲስ ዕዳ፦ 150 ብር" in receipt1.text

    # Flow B (3 taps): Record Credit -> Pick Customer -> "250.50 ብር" -> Tap "Save Without Note"
    await harness.send_text(uid, catalog.get("am", "btn_record_credit"))
    await harness.tap(uid, f"led:credit:{cid}")
    await harness.send_text(uid, "250.50 ብር")

    note_prompt = harness.sent_messages()[-1]
    save_cb = _extract_callback(note_prompt.reply_markup, "led:save_cr:")
    await harness.tap(uid, save_cb)

    receipt2 = harness.edited_messages()[-1]
    assert "250.50 ብር" in receipt2.text
    assert "አዲስ ዕዳ፦ 400.50 ብር" in receipt2.text

    # Test Share Receipt button for unlinked customer (HTML-escaped shop name '&')
    share_cb = _extract_callback(receipt2.reply_markup, "led:share:")
    await harness.tap(uid, share_cb)
    share_msg = harness.sent_messages()[-1]
    assert "<code>" in share_msg.text
    assert "የሰላም ሸቀጣሸቀጥ &amp; Co" in share_msg.text
    assert "400.50 ብር" in share_msg.text

    async with harness.session_factory() as session:
        cust = await session.get(Customer, cid)
        assert cust is not None
        assert cust.cached_balance_santim == 40050

    # Verify Ethiopian calendar leap-year Pagume 6 & standard date accuracy
    assert gregorian_to_ethiopian(date(2023, 9, 11)) == (2015, 13, 6)
    assert gregorian_to_ethiopian(date(2026, 11, 27)) == (2019, 3, 18)


async def test_partial_payment_3tap_full_payment_and_fifo_oldest_debt(
    harness: BotHarness,
) -> None:
    """Test Case 2: Partial payment advances FIFO oldest_unpaid_at; 3-tap Full Payment clears debt."""
    uid = 30002
    cid = await _setup_shop_with_customer(harness, uid, customer_name="Dani T", lang="en")

    t_day1 = datetime(2026, 11, 1, 8, 0, tzinfo=timezone.utc)
    t_day5 = datetime(2026, 11, 5, 8, 0, tzinfo=timezone.utc)

    async with harness.session_factory() as session:
        cust = await session.get(Customer, cid)
        assert cust is not None
        shop_id = cust.shop_id
        await record_ledger_entry(
            session,
            shop_id=shop_id,
            customer_id=cid,
            entry_type="credit",
            amount_santim=100_00,
            idempotency_key="seed-d1",
            created_at=t_day1,
        )
        await record_ledger_entry(
            session,
            shop_id=shop_id,
            customer_id=cid,
            entry_type="credit",
            amount_santim=200_00,
            idempotency_key="seed-d5",
            created_at=t_day5,
        )

    async with harness.session_factory() as session:
        cust = await session.get(Customer, cid)
        assert cust is not None
        assert cust.cached_balance_santim == 300_00
        assert cust.oldest_unpaid_at is not None
        assert cust.oldest_unpaid_at.replace(tzinfo=timezone.utc) == t_day1

    # Partial payment of 150 ETB clears Day 1 (100 ETB) + 50 ETB of Day 5 -> oldest unpaid becomes Day 5!
    await harness.send_text(uid, catalog.get("en", "btn_record_payment"))
    await harness.tap(uid, f"led:pay:{cid}")
    await harness.send_text(uid, "150 cash")
    assert "New Owed: 150 ETB" in harness.sent_messages()[-1].text

    async with harness.session_factory() as session:
        cust = await session.get(Customer, cid)
        assert cust is not None
        assert cust.cached_balance_santim == 150_00
        assert cust.oldest_unpaid_at is not None
        assert cust.oldest_unpaid_at.replace(tzinfo=timezone.utc) == t_day5

    # Now 3-tap zero-typing Full Payment (Tap 1: Record Payment -> Tap 2: Customer -> Tap 3: Full Payment)
    await harness.send_text(uid, catalog.get("en", "btn_record_payment"))
    await harness.tap(uid, f"led:pay:{cid}")
    pay_prompt = harness.edited_messages()[-1]
    full_cb = _extract_callback(pay_prompt.reply_markup, f"led:pay_full:{cid}:")
    await harness.tap(uid, full_cb)

    assert "New Owed: 0 ETB" in harness.edited_messages()[-1].text
    async with harness.session_factory() as session:
        cust = await session.get(Customer, cid)
        assert cust is not None
        assert cust.cached_balance_santim == 0
        assert cust.oldest_unpaid_at is None


async def test_overpayment_confirmation_and_surplus_credit_deduction(
    harness: BotHarness,
) -> None:
    """Test Case 3: Paying 500 ETB on a 450 ETB debt prompts confirmation and tracks 50 ETB customer credit."""
    uid = 30003
    cid = await _setup_shop_with_customer(harness, uid, lang="am")

    # Borrow 450 ETB
    await harness.send_text(uid, catalog.get("am", "btn_record_credit"))
    await harness.tap(uid, f"led:credit:{cid}")
    await harness.send_text(uid, "450 ዱቄት")

    # Customer hands over a 500 ETB note
    await harness.send_text(uid, catalog.get("am", "btn_record_payment"))
    await harness.tap(uid, f"led:pay:{cid}")
    await harness.send_text(uid, "500")

    confirm_msg = harness.sent_messages()[-1]
    assert "ትርፍ ክፍያ ማረጋገጫ" in confirm_msg.text
    assert "50 ብር" in confirm_msg.text

    # Confirm 1-tap overpayment
    ovp_cb = _extract_callback(confirm_msg.reply_markup, "led:overpay_yes:")
    await harness.tap(uid, ovp_cb)

    saved_msg = harness.edited_messages()[-1]
    assert "የደንበኛ ቀሪ፦ 50 ብር" in saved_msg.text

    # Next day customer takes 30 ETB bread -> remaining Customer Credit is 20 ETB (-2000 santim)
    await harness.send_text(uid, catalog.get("am", "btn_record_credit"))
    await harness.tap(uid, f"led:credit:{cid}")
    await harness.send_text(uid, "30 ዳቦ")
    assert "የደንበኛ ቀሪ፦ 20 ብር" in harness.sent_messages()[-1].text

    async with harness.session_factory() as session:
        cust = await session.get(Customer, cid)
        assert cust is not None
        assert cust.cached_balance_santim == -2000


async def test_negative_invalid_amounts_and_double_tapped_save_buttons(
    harness: BotHarness,
) -> None:
    """Test Case 4: Negative/zero/3-decimal amounts rejected; double-tapping Save/Overpay records once."""
    uid = 30004
    cid = await _setup_shop_with_customer(harness, uid, lang="am")

    await harness.send_text(uid, catalog.get("am", "btn_record_credit"))
    await harness.tap(uid, f"led:credit:{cid}")

    # Negative, zero, 3 decimals, non-numeric, and >120-char note
    await harness.send_text(uid, "-150")
    assert harness.sent_messages()[-1].text == catalog.get("am", "err_amount_non_positive")

    await harness.send_text(uid, "0")
    assert harness.sent_messages()[-1].text == catalog.get("am", "err_amount_non_positive")

    await harness.send_text(uid, "25.125")
    assert harness.sent_messages()[-1].text == catalog.get(
        "am", "err_amount_too_many_decimals"
    )

    await harness.send_text(uid, "መቶ ብር")
    assert harness.sent_messages()[-1].text == catalog.get("am", "err_amount_invalid")

    await harness.send_text(uid, "100 " + ("ሀ" * 121))
    assert harness.sent_messages()[-1].text == catalog.get("am", "err_note_too_long")

    # Valid guided amount -> concurrent double-tap on "Save Without Note"
    await harness.send_text(uid, "200")
    save_cb = _extract_callback(harness.sent_messages()[-1].reply_markup, "led:save_cr:")
    u1 = harness.make_callback_update(uid, save_cb, message_id=91)
    u2 = harness.make_callback_update(uid, save_cb, message_id=91)
    await asyncio.gather(
        harness.dp.feed_update(harness.bot, u1),
        harness.dp.feed_update(harness.bot, u2),
    )

    # Concurrent double-tap on Overpayment confirm
    await harness.send_text(uid, catalog.get("am", "btn_record_payment"))
    await harness.tap(uid, f"led:pay:{cid}")
    await harness.send_text(uid, "250")
    ovp_cb = _extract_callback(
        harness.sent_messages()[-1].reply_markup, "led:overpay_yes:"
    )
    o1 = harness.make_callback_update(uid, ovp_cb, message_id=92)
    o2 = harness.make_callback_update(uid, ovp_cb, message_id=92)
    await asyncio.gather(
        harness.dp.feed_update(harness.bot, o1),
        harness.dp.feed_update(harness.bot, o2),
    )

    async with harness.session_factory() as session:
        entry_count = (
            await session.execute(select(func.count()).select_from(LedgerEntry))
        ).scalar_one()
        assert entry_count == 2
        cust = await session.get(Customer, cid)
        assert cust is not None and cust.cached_balance_santim == -5000


async def test_five_minute_undo_window_and_expired_undo(
    harness: BotHarness,
) -> None:
    """Test Case 5: Undo within 5 min voids & restores balance; Undo after 5 min is refused."""
    uid = 30005
    cid = await _setup_shop_with_customer(harness, uid, lang="am")

    # Seed an older entry created 6 minutes ago (outside 5-minute undo window)
    six_min_ago = datetime.now(timezone.utc) - timedelta(minutes=6)
    async with harness.session_factory() as session:
        cust = await session.get(Customer, cid)
        assert cust is not None
        old_entry, _, _ = await record_ledger_entry(
            session,
            shop_id=cust.shop_id,
            customer_id=cid,
            entry_type="credit",
            amount_santim=300_00,
            idempotency_key="old-entry",
            created_at=six_min_ago,
        )
        old_entry_id = old_entry.id

    # Record a fresh 120 ETB credit right now -> balance becomes 420 ETB
    await harness.send_text(uid, catalog.get("am", "btn_record_credit"))
    await harness.tap(uid, f"led:credit:{cid}")
    await harness.send_text(uid, "120 ዘይት")
    fresh_receipt = harness.sent_messages()[-1]
    assert "420 ብር" in fresh_receipt.text
    undo_cb = _extract_callback(fresh_receipt.reply_markup, "led:undo:")

    # Undo the fresh entry within 5 minutes -> succeeds and restores balance to 300 ETB!
    await harness.tap(uid, undo_cb)
    assert "300 ብር" in harness.edited_messages()[-1].text

    # Double-tapping Undo on the already-voided entry -> harmless cb_already_processed
    await harness.tap(uid, undo_cb)
    assert harness.callback_answers()[-1].text == catalog.get("am", "cb_already_processed")

    # Attempting to Undo the 6-minute-old entry -> refused with err_undo_expired!
    await harness.tap(uid, f"led:undo:{old_entry_id}")
    assert harness.callback_answers()[-1].text == catalog.get("am", "err_undo_expired")

    async with harness.session_factory() as session:
        cust = await session.get(Customer, cid)
        assert cust is not None
        assert cust.cached_balance_santim == 300_00
