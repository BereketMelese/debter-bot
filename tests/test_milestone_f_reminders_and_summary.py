import asyncio
from datetime import datetime, timezone
import re

from sqlalchemy import select

from app.bot.handlers.summary import run_daily_summary_tick
from app.db.models import Customer, Shop
from app.i18n import catalog
from app.services.customers import create_customer
from app.services.ledger import record_ledger_entry, undo_ledger_entry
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


async def _link_customer(
    harness: BotHarness, owner_id: int, cid: int, cust_tg_id: int
) -> None:
    await harness.tap(owner_id, f"opt:invite:{cid}")
    caption = harness.sent_photos()[-1].caption or ""
    tok = re.search(r"\?start=inv_([A-Za-z0-9_-]+)", caption).group(1)  # type: ignore[union-attr]
    await harness.send_text(cust_tg_id, f"/start inv_{tok}")
    await harness.tap(cust_tg_id, f"opt:accept:{tok}")


async def test_one_tap_linked_reminder_cooldown_and_double_tap(
    harness: BotHarness,
) -> None:
    """Test Case 1: 1-tap reminder reaches linked customer once; 12h cooldown blocks duplicate push."""
    owner_id = 60001
    cust_tg = 60002
    shop_id = await _onboard_owner(harness, owner_id, "የሰላም ሱቅ", lang="am")

    async with harness.session_factory() as session:
        cust = await create_customer(session, shop_id, "አበበ")
        cid = cust.id
        await record_ledger_entry(
            session,
            shop_id,
            cid,
            "credit",
            450_00,
            "rem-1",
            created_at=datetime(2026, 11, 15, 9, 0, tzinfo=timezone.utc),
        )

    await _link_customer(harness, owner_id, cid, cust_tg)

    cust_msgs_before = len([m for m in harness.sent_messages() if int(m.chat_id) == cust_tg])

    # Concurrent double-tap on '🔔 አስታውስ' -> customer receives ONLY 1 push message!
    r1 = harness.make_callback_update(owner_id, f"rem:send:{cid}", message_id=101)
    r2 = harness.make_callback_update(owner_id, f"rem:send:{cid}", message_id=101)
    await asyncio.gather(
        harness.dp.feed_update(harness.bot, r1),
        harness.dp.feed_update(harness.bot, r2),
    )

    cust_msgs = [m for m in harness.sent_messages() if int(m.chat_id) == cust_tg][
        cust_msgs_before:
    ]
    assert len(cust_msgs) == 1
    assert "450 ብር" in cust_msgs[0].text
    assert "የሰላም ሱቅ" in cust_msgs[0].text

    # Second tap during 12h cooldown gives owner manual copyable fallback text instead of spamming
    owner_last = [m for m in harness.sent_messages() if int(m.chat_id) == owner_id][-1]
    assert "12 ሰዓታት" in owner_last.text
    assert "<code>" in owner_last.text


async def test_unlinked_reminder_blocked_bot_fallback_and_zero_balance_guard(
    harness: BotHarness,
) -> None:
    """Test Case 2: Unlinked & blocked customers output copyable text; 0/surplus balance blocks reminders."""
    owner_id = 60003
    blocked_cust_tg = 60004
    shop_id = await _onboard_owner(harness, owner_id, "Selam & Sons", lang="am")

    async with harness.session_factory() as session:
        c_unlinked = await create_customer(session, shop_id, "ጫላ")
        c_settled = await create_customer(session, shop_id, "ሀና")
        c_surplus = await create_customer(session, shop_id, "ዳዊት")
        c_blocked = await create_customer(session, shop_id, "ብርሃኑ")

        await record_ledger_entry(session, shop_id, c_unlinked.id, "credit", 300_00, "u1")
        # Surplus customer (-50 ETB credit)
        await record_ledger_entry(session, shop_id, c_surplus.id, "payment", 50_00, "s1")
        await record_ledger_entry(session, shop_id, c_blocked.id, "credit", 220_00, "b1")

        unlinked_id = c_unlinked.id
        settled_id = c_settled.id
        surplus_id = c_surplus.id
        blocked_id = c_blocked.id

    # 1. Unlinked customer -> outputs HTML-escaped copyable reminder text
    await harness.tap(owner_id, f"rem:send:{unlinked_id}")
    msg_unlinked = [m for m in harness.sent_messages() if int(m.chat_id) == owner_id][-1]
    assert "<code>" in msg_unlinked.text
    assert "Selam &amp; Sons" in msg_unlinked.text
    assert "300 ብር" in msg_unlinked.text

    # 2. Settled (0 ETB) and Overpaid (-50 ETB) customers cannot be reminded
    await harness.tap(owner_id, f"rem:send:{settled_id}")
    assert harness.callback_answers()[-1].text == catalog.get("am", "err_remind_nothing_owed")

    await harness.tap(owner_id, f"rem:send:{surplus_id}")
    assert harness.callback_answers()[-1].text == catalog.get("am", "err_remind_nothing_owed")

    # 3. Linked customer blocks the bot -> auto-unlinks & outputs manual copyable reminder
    await _link_customer(harness, owner_id, blocked_id, blocked_cust_tg)
    harness.api.blocked_user_ids.add(blocked_cust_tg)
    await harness.tap(owner_id, f"rem:send:{blocked_id}")

    msg_blocked = [m for m in harness.sent_messages() if int(m.chat_id) == owner_id][-1]
    assert "<code>" in msg_blocked.text
    assert "220 ብር" in msg_blocked.text
    async with harness.session_factory() as session:
        refreshed = await session.get(Customer, blocked_id)
        assert refreshed is not None and refreshed.linked_telegram_id is None


async def test_daily_summary_eat_day_boundaries_voids_and_surplus(
    harness: BotHarness,
) -> None:
    """Test Case 3: Daily summary aggregates EAT today's non-voided entries & accurate total owed."""
    owner_id = 60005
    shop_id = await _onboard_owner(harness, owner_id, "የአበበ ሱቅ", lang="am")

    # Today in EAT = 2026-11-27 (00:00 EAT == 2026-11-26 21:00 UTC)
    yesterday_2355_eat = datetime(2026, 11, 26, 20, 55, tzinfo=timezone.utc)
    today_1000_eat = datetime(2026, 11, 27, 7, 0, tzinfo=timezone.utc)

    async with harness.session_factory() as session:
        c1 = await create_customer(session, shop_id, "ደንበኛ 1")
        c2 = await create_customer(session, shop_id, "ደንበኛ 2")

        # Yesterday: +1,000 ETB (counts in total_outstanding, NOT in credit_today!)
        await record_ledger_entry(
            session, shop_id, c1.id, "credit", 1000_00, "y1", created_at=yesterday_2355_eat
        )
        # Today on c1: +300 credit, +150.50 credit, -200 payment, plus +999 undone mistake
        await record_ledger_entry(
            session, shop_id, c1.id, "credit", 300_00, "t1", created_at=today_1000_eat
        )
        await record_ledger_entry(
            session, shop_id, c1.id, "credit", 150_50, "t2", created_at=today_1000_eat
        )
        mistake, _, _ = await record_ledger_entry(
            session, shop_id, c1.id, "credit", 999_00, "t_void", created_at=today_1000_eat
        )
        await undo_ledger_entry(session, shop_id, mistake.id, now=today_1000_eat)
        await record_ledger_entry(
            session, shop_id, c1.id, "payment", 200_00, "t3", created_at=today_1000_eat
        )

        # Today on c2: +50 credit, -100 overpayment -> c2 has -50 surplus (must not reduce total_outstanding)
        await record_ledger_entry(
            session, shop_id, c2.id, "credit", 50_00, "t4", created_at=today_1000_eat
        )
        await record_ledger_entry(
            session, shop_id, c2.id, "payment", 100_00, "t5", created_at=today_1000_eat
        )

    # Check via scheduled tick at 20:30 EAT on 2026-11-27 (17:30 UTC)
    sent = await run_daily_summary_tick(
        harness.bot,
        harness.session_factory,
        now=datetime(2026, 11, 27, 17, 30, tzinfo=timezone.utc),
    )
    assert sent == 1

    summary_text = [m for m in harness.sent_messages() if int(m.chat_id) == owner_id][-1].text
    assert "ኅዳር 18፣ 2019" in summary_text
    assert "500.50 ብር (3)" in summary_text  # 300 + 150.50 + 50 today
    assert "300 ብር (2)" in summary_text     # 200 + 100 today
    assert "1,250.50 ብር (1 ደንበኞች)" in summary_text  # c1 owes 1,250.50; c2 has surplus


async def test_scheduled_summary_timing_zero_activity_skip_and_idempotency(
    harness: BotHarness,
) -> None:
    """Test Case 4: Scheduler waits until 20:30 EAT, skips 0-activity shops, and never double-sends."""
    active_owner = 60006
    idle_owner = 60007
    active_shop_id = await _onboard_owner(harness, active_owner, "Active Shop", lang="en")
    await _onboard_owner(harness, idle_owner, "Idle Shop", lang="en")

    today_noon_eat = datetime(2026, 11, 27, 9, 0, tzinfo=timezone.utc)
    async with harness.session_factory() as session:
        cust = await create_customer(session, active_shop_id, "Meron")
        await record_ledger_entry(
            session, active_shop_id, cust.id, "credit", 180_00, "act-1", created_at=today_noon_eat
        )

    # 1. At 20:29 EAT (17:29 UTC) -> not due yet!
    sent_early = await run_daily_summary_tick(
        harness.bot,
        harness.session_factory,
        now=datetime(2026, 11, 27, 17, 29, tzinfo=timezone.utc),
    )
    assert sent_early == 0

    # 2. At 20:30 EAT (17:30 UTC) -> Active Shop gets summary, Idle Shop is skipped!
    idle_before = len([m for m in harness.sent_messages() if int(m.chat_id) == idle_owner])
    sent_due = await run_daily_summary_tick(
        harness.bot,
        harness.session_factory,
        now=datetime(2026, 11, 27, 17, 30, tzinfo=timezone.utc),
    )
    assert sent_due == 1
    idle_after = len([m for m in harness.sent_messages() if int(m.chat_id) == idle_owner])
    assert idle_after == idle_before

    # 3. Re-tick at 20:35 EAT -> idempotent (0 sent)
    sent_again = await run_daily_summary_tick(
        harness.bot,
        harness.session_factory,
        now=datetime(2026, 11, 27, 17, 35, tzinfo=timezone.utc),
    )
    assert sent_again == 0


async def test_toggle_auto_summary_off_and_manual_summary_view(
    harness: BotHarness,
) -> None:
    """Test Case 5: Turning off Daily Summary in Settings stops 20:30 push while manual view works."""
    owner_id = 60008
    shop_id = await _onboard_owner(harness, owner_id, "Piassa Boutique", lang="en")

    today_eat = datetime(2026, 11, 27, 10, 0, tzinfo=timezone.utc)
    async with harness.session_factory() as session:
        cust = await create_customer(session, shop_id, "Lensa")
        await record_ledger_entry(
            session, shop_id, cust.id, "credit", 600_00, "tog-1", created_at=today_eat
        )

    # Open Settings and turn OFF auto-summary
    await harness.send_text(owner_id, catalog.get("en", "btn_customers_settings"))
    await harness.tap(owner_id, "st:open")
    await harness.tap(owner_id, "st:toggle_summary")
    assert "Off 🔕" in harness.edited_messages()[-1].text

    # Scheduled tick at 20:30 EAT sends 0 messages because shop opted out
    sent = await run_daily_summary_tick(
        harness.bot,
        harness.session_factory,
        now=datetime(2026, 11, 27, 17, 30, tzinfo=timezone.utc),
    )
    assert sent == 0

    # Manual '📊 Today's Summary' button still works anytime on demand!
    await harness.tap(owner_id, "sum:today")
    manual_card = harness.edited_messages()[-1].text
    assert "Credit Given Today: 600 ETB (1)" in manual_card
    assert "Total Outstanding: 600 ETB (1 customers)" in manual_card
