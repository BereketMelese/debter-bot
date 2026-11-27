import asyncio
from datetime import datetime, timedelta, timezone
import re

from aiohttp.test_utils import TestClient, TestServer
from sqlalchemy import func, select

from app.config import Settings
from app.db.models import LedgerEntry
from app.webapp.auth import build_signed_init_data
from app.webapp.server import create_webapp
from tests.conftest import TEST_TOKEN, BotHarness


def _auth_headers(user_id: int, lang: str = "am", auth_date: int | None = None) -> dict[str, str]:
    init_data = build_signed_init_data(
        bot_token=TEST_TOKEN,
        user_id=user_id,
        first_name=f"User{user_id}",
        language_code=lang,
        auth_date=auth_date,
    )
    return {"X-Telegram-Init-Data": init_data}


async def test_webapp_hmac_auth_tamper_and_expiry_guards(
    harness: BotHarness,
) -> None:
    """Test Case 1: Rejects missing, wrong-token, tampered, or >24h expired initData; sets security headers."""
    settings = Settings(bot_token=TEST_TOKEN)
    webapp = create_webapp(harness.session_factory, settings=settings, bot=harness.bot)

    async with TestClient(TestServer(webapp)) as client:
        # Public health endpoint works without auth
        health = await client.get("/api/health")
        assert health.status == 200

        # 1. Missing header -> 401
        r_missing = await client.get("/api/bootstrap")
        assert r_missing.status == 401

        # 2. Signed with wrong bot token -> 401
        bad_tok_init = build_signed_init_data("111111111:AAWrongSecretToken999999999999", 80001)
        r_bad_tok = await client.get(
            "/api/bootstrap", headers={"X-Telegram-Init-Data": bad_tok_init}
        )
        assert r_bad_tok.status == 401

        # 3. Tampered user_id in query string -> 401
        valid_init = build_signed_init_data(TEST_TOKEN, 80001)
        tampered = valid_init.replace("80001", "80002")
        r_tampered = await client.get(
            "/api/bootstrap", headers={"X-Telegram-Init-Data": tampered}
        )
        assert r_tampered.status == 401

        # 4. Expired auth_date (25 hours ago) -> 401
        old_ts = int((datetime.now(timezone.utc) - timedelta(hours=25)).timestamp())
        r_expired = await client.get(
            "/api/bootstrap", headers=_auth_headers(80001, auth_date=old_ts)
        )
        assert r_expired.status == 401

        # 5. Valid signature -> 200 OK + security & no-store headers
        r_ok = await client.get("/api/bootstrap", headers=_auth_headers(80001))
        assert r_ok.status == 200
        assert r_ok.headers.get("Cache-Control") == "no-store"
        assert r_ok.headers.get("X-Content-Type-Options") == "nosniff"
        data = await r_ok.json()
        assert data["ok"] is True
        assert "am" in data["locales"] and "en" in data["locales"]


async def test_webapp_owner_flow_duplicate_overpayment_undo_and_idempotency(
    harness: BotHarness,
) -> None:
    """Test Case 2: Onboarding, duplicate guard, overpayment 409 modal, idempotency & 5m Undo via API."""
    uid = 80002
    settings = Settings(bot_token=TEST_TOKEN)
    webapp = create_webapp(harness.session_factory, settings=settings, bot=harness.bot)
    hdrs = _auth_headers(uid)

    async with TestClient(TestServer(webapp)) as client:
        # 1. Onboarding
        ob = await client.post(
            "/api/onboarding",
            headers=hdrs,
            json={"language": "am", "accept_privacy": True, "shop_name": "የአበበ ሱቅ"},
        )
        assert ob.status == 200

        # 2. Create customer + duplicate check
        c_res = await client.post(
            "/api/customers",
            headers=hdrs,
            json={"display_name": "እማማ ትዕግስት", "phone": "0911223344"},
        )
        assert c_res.status == 201
        cid = (await c_res.json())["customer"]["id"]

        dup_res = await client.post(
            "/api/customers",
            headers=hdrs,
            json={"display_name": "  እማማ   ትዕግስት "},
        )
        assert dup_res.status == 409
        assert (await dup_res.json())["code"] == "DUPLICATE_NAME"

        # 3. Concurrent double-submit of 450 ETB credit with same idempotency_key -> creates 1 entry!
        payload = {
            "customer_id": cid,
            "entry_type": "credit",
            "amount": "450",
            "note": "ጤፍ",
            "idempotency_key": "idem-credit-1",
        }
        res1, res2 = await asyncio.gather(
            client.post("/api/entries", headers=hdrs, json=payload),
            client.post("/api/entries", headers=hdrs, json=payload),
        )
        assert {res1.status, res2.status} == {200, 201}

        async with harness.session_factory() as session:
            cnt = (
                await session.execute(select(func.count()).select_from(LedgerEntry))
            ).scalar_one()
            assert cnt == 1

        # 4. Negative amount rejected (400)
        bad_amt = await client.post(
            "/api/entries",
            headers=hdrs,
            json={"customer_id": cid, "entry_type": "credit", "amount": "-50"},
        )
        assert bad_amt.status == 400

        # 5. Overpayment 500 ETB on 450 ETB debt -> 409 first, then 201 with confirm_overpayment=True
        ovp_ask = await client.post(
            "/api/entries",
            headers=hdrs,
            json={"customer_id": cid, "entry_type": "payment", "amount": "500"},
        )
        assert ovp_ask.status == 409
        ovp_json = await ovp_ask.json()
        assert ovp_json["code"] == "OVERPAYMENT_CONFIRM_REQUIRED"
        assert ovp_json["surplus_etb"] == "50"

        ovp_ok = await client.post(
            "/api/entries",
            headers=hdrs,
            json={
                "customer_id": cid,
                "entry_type": "payment",
                "amount": "500",
                "confirm_overpayment": True,
            },
        )
        assert ovp_ok.status == 201
        ovp_saved = await ovp_ok.json()
        assert ovp_saved["customer"]["balance_santim"] == -5000
        assert ovp_saved["customer"]["balance_type"] == "credit"
        pay_entry_id = ovp_saved["entry"]["entry_id"]

        # 6. Undo the 500 ETB payment -> restores 450 ETB owed
        undo_res = await client.post(f"/api/entries/{pay_entry_id}/undo", headers=hdrs)
        assert undo_res.status == 200
        assert (await undo_res.json())["customer"]["balance_santim"] == 45000


async def test_live_cross_channel_sync_between_mini_app_and_telegram_bot(
    harness: BotHarness,
) -> None:
    """Test Case 3: Entries saved in Mini App notify linked customer in Bot; Mini App disputes alert Owner in Bot."""
    owner_id = 80003
    cust_tg = 80004
    settings = Settings(bot_token=TEST_TOKEN, webapp_public_url="https://app.debter.et")
    webapp = create_webapp(harness.session_factory, settings=settings, bot=harness.bot)

    async with TestClient(TestServer(webapp)) as client:
        await client.post(
            "/api/onboarding",
            headers=_auth_headers(owner_id),
            json={"language": "am", "accept_privacy": True, "shop_name": "የሰላም ሱቅ"},
        )
        c_res = await client.post(
            "/api/customers",
            headers=_auth_headers(owner_id),
            json={"display_name": "ዳዊት"},
        )
        cid = (await c_res.json())["customer"]["id"]

        # Owner generates QR/link inside Mini App -> Customer links inside Telegram Chat Bot!
        inv_res = await client.post(
            f"/api/customers/{cid}/invite", headers=_auth_headers(owner_id)
        )
        inv_json = await inv_res.json()
        assert inv_json["qr_data_url"].startswith("data:image/png;base64,")
        tok = re.search(r"\?start=inv_([A-Za-z0-9_-]+)", inv_json["deep_link"]).group(1)  # type: ignore[union-attr]

        await harness.send_text(cust_tg, f"/start inv_{tok}")
        await harness.tap(cust_tg, f"opt:accept:{tok}")

        # Owner records 250.50 ETB credit in Mini App -> Linked customer gets Telegram chat notification!
        e_res = await client.post(
            "/api/entries",
            headers=_auth_headers(owner_id),
            json={
                "customer_id": cid,
                "entry_type": "credit",
                "amount": "250.50",
                "note": "ስኳር",
            },
        )
        e_json = await e_res.json()
        assert e_json["notif_status"] == "notified"
        entry_id = e_json["entry"]["entry_id"]

        cust_bot_msgs = [m for m in harness.sent_messages() if int(m.chat_id) == cust_tg]
        assert any("250.50 ብር" in m.text and "ስኳር" in m.text for m in cust_bot_msgs)

        # Customer opens Mini App 'My Tabs' and flags entry as 'disputed' -> Owner gets Telegram chat alert!
        disp_res = await client.post(
            f"/api/my-tabs/entries/{entry_id}/respond",
            headers=_auth_headers(cust_tg),
            json={"decision": "disputed"},
        )
        assert disp_res.status == 200

        owner_bot_msgs = [m for m in harness.sent_messages() if int(m.chat_id) == owner_id]
        assert any("ቅሬታ" in m.text and "250.50 ብር" in m.text for m in owner_bot_msgs)

        # Owner voids disputed entry from Mini App -> Customer gets Telegram chat resolution message!
        void_res = await client.post(
            f"/api/entries/{entry_id}/void-dispute",
            headers=_auth_headers(owner_id),
        )
        assert void_res.status == 200
        assert (await void_res.json())["customer"]["balance_santim"] == 0


async def test_webapp_who_owes_and_reminder_delivery_modes(
    harness: BotHarness,
) -> None:
    """Test Case 4: Who Owes Me sorting + 1-tap reminder cooldown & unlinked copy fallback via API."""
    owner_id = 80005
    cust_tg = 80006
    settings = Settings(bot_token=TEST_TOKEN)
    webapp = create_webapp(harness.session_factory, settings=settings, bot=harness.bot)
    hdrs = _auth_headers(owner_id, lang="en")

    async with TestClient(TestServer(webapp)) as client:
        await client.post(
            "/api/onboarding",
            headers=hdrs,
            json={"language": "en", "accept_privacy": True, "shop_name": "Bole Kiosk"},
        )
        c1 = (
            await (
                await client.post(
                    "/api/customers", headers=hdrs, json={"display_name": "Linked Hanna"}
                )
            ).json()
        )["customer"]["id"]
        c2 = (
            await (
                await client.post(
                    "/api/customers", headers=hdrs, json={"display_name": "Unlinked Chala"}
                )
            ).json()
        )["customer"]["id"]

        # Link Hanna via Bot
        inv = await (await client.post(f"/api/customers/{c1}/invite", headers=hdrs)).json()
        tok = re.search(r"\?start=inv_([A-Za-z0-9_-]+)", inv["deep_link"]).group(1)  # type: ignore[union-attr]
        await harness.send_text(cust_tg, f"/start inv_{tok}")
        await harness.tap(cust_tg, f"opt:accept:{tok}")

        await client.post(
            "/api/entries",
            headers=hdrs,
            json={"customer_id": c1, "entry_type": "credit", "amount": "300"},
        )
        await client.post(
            "/api/entries",
            headers=hdrs,
            json={"customer_id": c2, "entry_type": "credit", "amount": "700"},
        )

        # Who Owes Me via API
        owes = await (await client.get("/api/who-owes?sort=amount", headers=hdrs)).json()
        assert owes["total_owed_etb"] == "1,000"
        assert owes["items"][0]["display_name"] == "Unlinked Chala"

        # Remind linked customer -> sent_telegram first, then cooldown_manual on immediate repeat
        r_first = await (await client.post(f"/api/customers/{c1}/remind", headers=hdrs)).json()
        assert r_first["delivery"] == "sent_telegram"

        r_second = await (await client.post(f"/api/customers/{c1}/remind", headers=hdrs)).json()
        assert r_second["delivery"] == "cooldown_manual"
        assert "300 ETB" in r_second["copy_text"]

        # Remind unlinked customer -> manual_unlinked with copy_text
        r_unlinked = await (await client.post(f"/api/customers/{c2}/remind", headers=hdrs)).json()
        assert r_unlinked["delivery"] == "manual_unlinked"
        assert "700 ETB" in r_unlinked["copy_text"]


async def test_webapp_cross_shop_isolation(harness: BotHarness) -> None:
    """Test Case 5: Authenticated Owner B cannot read, edit, charge, or delete Owner A's customer."""
    owner_a = 80007
    owner_b = 80008
    settings = Settings(bot_token=TEST_TOKEN)
    webapp = create_webapp(harness.session_factory, settings=settings, bot=harness.bot)

    async with TestClient(TestServer(webapp)) as client:
        await client.post(
            "/api/onboarding",
            headers=_auth_headers(owner_a),
            json={"language": "am", "accept_privacy": True, "shop_name": "Shop A"},
        )
        await client.post(
            "/api/onboarding",
            headers=_auth_headers(owner_b),
            json={"language": "am", "accept_privacy": True, "shop_name": "Shop B"},
        )

        c_a = (
            await (
                await client.post(
                    "/api/customers",
                    headers=_auth_headers(owner_a),
                    json={"display_name": "Private Customer A"},
                )
            ).json()
        )["customer"]["id"]

        b_hdrs = _auth_headers(owner_b)
        assert (await client.get(f"/api/customers/{c_a}/ledger", headers=b_hdrs)).status == 404
        assert (
            await client.patch(
                f"/api/customers/{c_a}", headers=b_hdrs, json={"display_name": "Hacked"}
            )
        ).status == 404
        assert (
            await client.post(
                "/api/entries",
                headers=b_hdrs,
                json={"customer_id": c_a, "entry_type": "credit", "amount": "100"},
            )
        ).status == 404
        assert (await client.delete(f"/api/customers/{c_a}", headers=b_hdrs)).status == 404
