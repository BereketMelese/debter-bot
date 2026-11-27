import asyncio
import logging

from sqlalchemy import func, select

from app.db.models import Shop, TelegramUser
from app.i18n import catalog
from app.logging_setup import PrivacyRedactingFilter
from tests.conftest import BotHarness


async def test_amharic_onboarding_happy_path_and_returning_start(
    harness: BotHarness,
) -> None:
    """Test Case 1: Full Amharic onboarding + returning /start goes straight to Home."""
    uid = 10001

    # 1. /start -> shows language selection
    await harness.send_text(uid, "/start")
    assert len(harness.sent_messages()) == 1
    assert "ቋንቋ ይምረጡ" in harness.sent_messages()[-1].text

    # 2. Tap Amharic -> edits into Amharic privacy notice
    await harness.tap(uid, "ob:lang:am")
    assert len(harness.edited_messages()) == 1
    assert "የግላዊነት ማሳሰቢያ" in harness.edited_messages()[-1].text

    # 3. Tap Accept Privacy -> asks for shop name
    await harness.tap(uid, "ob:consent")
    assert harness.sent_messages()[-1].text == catalog.get("am", "ask_shop_name")

    # 4. Enter Amharic shop name
    await harness.send_text(uid, "  የአበበ   ሸቀጣሸቀጥ ሱቅ  ")
    final_msg = harness.sent_messages()[-1]
    assert "«የአበበ ሸቀጣሸቀጥ ሱቅ»" in final_msg.text
    assert final_msg.reply_markup is not None

    # Verify DB records (language, privacy timestamp, collapsed shop name)
    async with harness.session_factory() as session:
        user = await session.get(TelegramUser, uid)
        assert user is not None
        assert user.language == "am"
        assert user.privacy_accepted_at is not None
        assert user.privacy_version == "2026-11-v1"

        shop = (
            await session.execute(select(Shop).where(Shop.owner_telegram_id == uid))
        ).scalar_one()
        assert shop.name == "የአበበ ሸቀጣሸቀጥ ሱቅ"

    # 5. Re-sending /start skips onboarding and lands directly on Home Dashboard
    before_count = len(harness.sent_messages())
    await harness.send_text(uid, "/start")
    assert len(harness.sent_messages()) == before_count + 1
    assert "🏪 የአበበ ሸቀጣሸቀጥ ሱቅ" in harness.sent_messages()[-1].text


async def test_english_onboarding_language_toggle_and_rename(
    harness: BotHarness,
) -> None:
    """Test Case 2: Latin/English onboarding, 1-tap language toggle, and shop rename."""
    uid = 10002

    await harness.send_text(uid, "/start")
    await harness.tap(uid, "ob:lang:en")
    assert "Privacy Notice" in harness.edited_messages()[-1].text

    await harness.tap(uid, "ob:consent")
    await harness.send_text(uid, "Selam Pharmacy & Cosmetics #2")
    assert '"Selam Pharmacy & Cosmetics #2"' in harness.sent_messages()[-1].text

    # Open Customers & Settings via ReplyKeyboard, then tap Settings
    await harness.send_text(uid, catalog.get("en", "btn_customers_settings"))
    assert "Customers (0)" in harness.sent_messages()[-1].text
    await harness.tap(uid, "st:open")
    assert "Shop: Selam Pharmacy & Cosmetics #2" in harness.edited_messages()[-1].text

    # 1-tap switch from English -> Amharic
    await harness.tap(uid, "st:toggle_lang")
    assert "ቋንቋ፦ አማርኛ" in harness.edited_messages()[-1].text

    # Rename shop to mixed Amharic + Latin name
    await harness.tap(uid, "st:rename_shop")
    await harness.send_text(uid, "ሰላም Pharmacy")
    assert "«ሰላም Pharmacy»" in harness.sent_messages()[-1].text

    async with harness.session_factory() as session:
        shop = (
            await session.execute(select(Shop).where(Shop.owner_telegram_id == uid))
        ).scalar_one()
        assert shop.name == "ሰላም Pharmacy"


async def test_shop_name_validation_edge_cases(harness: BotHarness) -> None:
    """Test Case 3: Rejects non-text, single-char, whitespace, and >60-char shop names."""
    uid = 10003

    await harness.send_text(uid, "/start")
    await harness.tap(uid, "ob:lang:am")
    await harness.tap(uid, "ob:consent")

    # Non-text message (photo)
    await harness.send_photo(uid)
    assert harness.sent_messages()[-1].text == catalog.get("am", "err_shop_name_non_text")

    # Whitespace / invisible control chars only
    await harness.send_text(uid, "   \x00\t  ")
    assert harness.sent_messages()[-1].text == catalog.get("am", "err_shop_name_short")

    # Single Fidel character (too short)
    await harness.send_text(uid, "ሀ")
    assert harness.sent_messages()[-1].text == catalog.get("am", "err_shop_name_short")

    # Over 60 characters
    await harness.send_text(uid, "ሀ" * 61)
    assert harness.sent_messages()[-1].text == catalog.get("am", "err_shop_name_long")

    # Valid name with embedded control character gets sanitized cleanly
    await harness.send_text(uid, "እናት\x00 ዳቦ ቤት")
    assert "«እናት ዳቦ ቤት»" in harness.sent_messages()[-1].text


async def test_double_tapped_buttons_concurrent_and_stale(harness: BotHarness) -> None:
    """Test Case 4: Rapid double-tap on language and consent buttons is idempotent."""
    uid = 10004

    await harness.send_text(uid, "/start")

    # Concurrent double-tap on Amharic language button
    u1 = harness.make_callback_update(uid, "ob:lang:am", message_id=77)
    u2 = harness.make_callback_update(uid, "ob:lang:am", message_id=77)
    await asyncio.gather(
        harness.dp.feed_update(harness.bot, u1),
        harness.dp.feed_update(harness.bot, u2),
    )

    answers = [a.text for a in harness.callback_answers()]
    assert catalog.get("am", "cb_language_updated") in answers
    assert catalog.get("am", "cb_already_processed") in answers

    # Concurrent double-tap on Privacy Consent button -> must send `ask_shop_name` ONCE
    sent_before = len(harness.sent_messages())
    c1 = harness.make_callback_update(uid, "ob:consent", message_id=77)
    c2 = harness.make_callback_update(uid, "ob:consent", message_id=77)
    await asyncio.gather(
        harness.dp.feed_update(harness.bot, c1),
        harness.dp.feed_update(harness.bot, c2),
    )
    sent_after = harness.sent_messages()[sent_before:]
    assert len(sent_after) == 1
    assert sent_after[0].text == catalog.get("am", "ask_shop_name")

    # Complete onboarding, then tap stale old consent/language buttons from chat history
    await harness.send_text(uid, "Bole Kiosk")
    await harness.tap(uid, "ob:lang:en", message_id=77)
    await harness.tap(uid, "ob:consent", message_id=77)

    async with harness.session_factory() as session:
        shop_count = (
            await session.execute(select(func.count()).select_from(Shop))
        ).scalar_one()
        assert shop_count == 1
        user = await session.get(TelegramUser, uid)
        assert user is not None and user.language == "am"


def test_pii_redacting_log_filter() -> None:
    """Test Case 5: Ethiopian phone numbers, bot tokens, and text dumps never leak to logs."""
    filt = PrivacyRedactingFilter()
    record = logging.LogRecord(
        name="app.test",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg="Failed handling update phone='+251911223344' raw 0912345678 / 0799887766 text='አበበ 500 ብር' token 123456789:AAH_secret_bot_token_value_1234567890",
        args=(),
        exc_info=None,
    )
    assert filt.filter(record) is True
    assert "+251911223344" not in record.msg
    assert "0912345678" not in record.msg
    assert "0799887766" not in record.msg
    assert "አበበ 500 ብር" not in record.msg
    assert "AAH_secret_bot_token" not in record.msg
    assert "[REDACTED_PHONE]" in record.msg
    assert "[REDACTED_TOKEN]" in record.msg
