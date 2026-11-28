import gzip
import json
import re
import subprocess

from aiohttp.test_utils import TestClient, TestServer

from app.config import PROJECT_ROOT, Settings
from app.i18n import catalog
from app.main import create_dispatcher
from app.webapp.auth import build_signed_init_data
from app.webapp.server import STATIC_DIR, create_webapp
from tests.conftest import TEST_TOKEN, BotHarness


async def test_static_assets_light_mode_and_bundle_size_under_budget(
    harness: BotHarness,
) -> None:
    """Test Case 1: Enforces strict Light Mode CSS (color-scheme: light) & stays <25KB gzipped."""
    settings = Settings(bot_token=TEST_TOKEN)
    webapp = create_webapp(harness.session_factory, settings=settings, bot=harness.bot)

    total_bytes = 0
    gzipped_bytes = 0
    async with TestClient(TestServer(webapp)) as client:
        for path, expected_snippet in (
            ("/", "telegram-web-app.js"),
            ("/static/styles.css", "color-scheme: light"),
            ("/static/app.js", "renderCustomerDetailPage"),
            ("/static/calc.js", "evaluateEtbSum"),
            ("/static/icons.js", "svgIcon"),
        ):
            res = await client.get(path)
            assert res.status == 200, f"Failed GET {path}"
            body = await res.read()
            total_bytes += len(body)
            gzipped_bytes += len(gzip.compress(body))
            text = body.decode("utf-8")
            assert expected_snippet in text
            if path == "/static/styles.css":
                # Must never inherit dark Telegram background variables
                assert "--tg-theme-bg-color" not in text

    assert gzipped_bytes < 25 * 1024, f"Gzipped bundle too large: {gzipped_bytes} bytes"
    assert total_bytes < 120 * 1024, f"Raw bundle too large: {total_bytes} bytes"


def test_counter_sum_calculator_santim_precision_and_edge_cases() -> None:
    """Test Case 2: Counter sum calculator handles 0.1+0.2 without float drift & rejects bad inputs."""
    calc_path = (STATIC_DIR / "calc.js").as_uri()
    script = f"""
      import {{ evaluateEtbSum }} from {json.dumps(calc_path)};
      const cases = [
        ["30 + 140.50 + 55", {{ ok: true, santim: 22550, plainAmount: "225.50", isMultiTerm: true }}],
        ["0.1 + 0.2", {{ ok: true, santim: 30, plainAmount: "0.30", isMultiTerm: true }}],
        ["1,250", {{ ok: true, santim: 125000, plainAmount: "1250", isMultiTerm: false }}],
        ["-50", {{ ok: false, errorKey: "err_amount_non_positive" }}],
        ["100 + -20", {{ ok: false, errorKey: "err_amount_non_positive" }}],
        ["0", {{ ok: false, errorKey: "err_amount_non_positive" }}],
        ["12.345", {{ ok: false, errorKey: "err_amount_too_many_decimals" }}],
        ["30+", {{ ok: false, errorKey: "err_amount_invalid" }}],
        ["abc", {{ ok: false, errorKey: "err_amount_invalid" }}],
      ];
      for (const [inp, exp] of cases) {{
        const got = evaluateEtbSum(inp);
        for (const [k, v] of Object.entries(exp)) {{
          if (got[k] !== v) {{
            console.error("Mismatch for", inp, "key", k, "got", got, "expected", exp);
            process.exit(1);
          }}
        }}
      }}
    """
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"calc.js test failed:\n{proc.stderr}"


def test_frontend_js_syntax_no_eval_and_all_i18n_keys_exist() -> None:
    """Test Case 3: Verify app.js has valid ES syntax, zero eval(), and every t('...') key exists in locales."""
    app_js_path = STATIC_DIR / "app.js"
    proc = subprocess.run(
        ["node", "--check", str(app_js_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"JS syntax error in app.js:\n{proc.stderr}"

    source = app_js_path.read_text(encoding="utf-8")
    assert "eval(" not in source
    assert "new Function" not in source

    exported = catalog.export_all()
    am_keys = set(exported["am"].keys())
    referenced_keys = set(re.findall(r'\bt\(\s*"([a-z0-9_]+)"', source))
    assert referenced_keys, "Expected t('...') lookups in app.js"
    missing = referenced_keys - am_keys
    assert not missing, f"app.js references missing translation keys: {sorted(missing)}"


async def test_dashboard_insights_shop_history_table_and_customer_item_filters(
    harness: BotHarness,
) -> None:
    """Test Case 4: Verifies enriched dashboard insights, /api/history item-note search, and customer item filters."""
    owner_id = 85001
    settings = Settings(bot_token=TEST_TOKEN)
    webapp = create_webapp(harness.session_factory, settings=settings, bot=harness.bot)
    hdrs = {"X-Telegram-Init-Data": build_signed_init_data(TEST_TOKEN, owner_id)}

    async with TestClient(TestServer(webapp)) as client:
        await client.post(
            "/api/onboarding",
            headers=hdrs,
            json={"language": "am", "accept_privacy": True, "shop_name": "የአበበ ሱቅ"},
        )
        cid = (
            await (
                await client.post(
                    "/api/customers", headers=hdrs, json={"display_name": "ጫላ"}
                )
            ).json()
        )["customer"]["id"]

        await client.post(
            "/api/entries",
            headers=hdrs,
            json={
                "customer_id": cid,
                "entry_type": "credit",
                "amount": "180",
                "note": "2 ኪሎ ስኳር",
            },
        )
        await client.post(
            "/api/entries",
            headers=hdrs,
            json={
                "customer_id": cid,
                "entry_type": "credit",
                "amount": "60",
                "note": "ዳቦ እና ሻይ",
            },
        )
        await client.post(
            "/api/entries",
            headers=hdrs,
            json={"customer_id": cid, "entry_type": "payment", "amount": "100"},
        )

        # 1. Enriched Dashboard insights
        boot = await (await client.get("/api/bootstrap", headers=hdrs)).json()
        ins = boot["insights"]
        assert ins["total_customers"] == 1
        assert len(ins["top_debtors"]) == 1
        assert len(ins["recent_entries"]) == 3
        assert ins["recent_entries"][0]["time_label"]

        # 2. Shop-wide History search by item note ("ስኳር")
        hist_sugar = await (
            await client.get("/api/history?type=all&q=ስኳር", headers=hdrs)
        ).json()
        assert hist_sugar["total_entries"] == 1
        assert hist_sugar["items"][0]["note"] == "2 ኪሎ ስኳር"
        assert hist_sugar["filtered_credit_etb"] == "180"

        # 3. Customer itemized ledger filtered to 'credit' (what they took) vs 'payment'
        cust_taken = await (
            await client.get(f"/api/customers/{cid}/ledger?filter=credit", headers=hdrs)
        ).json()
        assert cust_taken["credit_entries_count"] == 2
        assert cust_taken["payment_entries_count"] == 1
        assert len(cust_taken["items"]) == 2
        assert cust_taken["total_credit_etb"] == "240"
        assert cust_taken["total_paid_etb"] == "100"


async def test_bot_shows_open_mini_app_button_and_customer_my_tabs(
    harness: BotHarness,
) -> None:
    """Test Case 5: WebApp launch button on /start + Customer My-Tabs confirm & self-unlink."""
    owner_id = 85002
    cust_id = 85003
    https_settings = Settings(
        bot_token=TEST_TOKEN,
        webapp_public_url="https://debter-demo.trycloudflare.com",
    )
    dp_https = create_dispatcher(
        session_factory=harness.session_factory, settings=https_settings
    )
    webapp = create_webapp(
        harness.session_factory, settings=https_settings, bot=harness.bot
    )

    await dp_https.feed_update(
        harness.bot, harness.make_text_update(owner_id, "/start")
    )
    last_btn = harness.sent_messages()[-1].reply_markup.inline_keyboard[0][0]
    assert last_btn.web_app is not None
    assert last_btn.web_app.url == "https://debter-demo.trycloudflare.com"

    owner_hdr = {"X-Telegram-Init-Data": build_signed_init_data(TEST_TOKEN, owner_id)}
    cust_hdr = {"X-Telegram-Init-Data": build_signed_init_data(TEST_TOKEN, cust_id)}

    async with TestClient(TestServer(webapp)) as client:
        await client.post(
            "/api/onboarding",
            headers=owner_hdr,
            json={"language": "am", "accept_privacy": True, "shop_name": "ፒያሳ ሱቅ"},
        )
        cid = (
            await (
                await client.post(
                    "/api/customers", headers=owner_hdr, json={"display_name": "ሰላም"}
                )
            ).json()
        )["customer"]["id"]

        inv = await (
            await client.post(f"/api/customers/{cid}/invite", headers=owner_hdr)
        ).json()
        tok = re.search(r"\?start=inv_([A-Za-z0-9_-]+)", inv["deep_link"]).group(1)  # type: ignore[union-attr]
        await harness.send_text(cust_id, f"/start inv_{tok}")
        await harness.tap(cust_id, f"opt:accept:{tok}")

        e_saved = await (
            await client.post(
                "/api/entries",
                headers=owner_hdr,
                json={"customer_id": cid, "entry_type": "credit", "amount": "180"},
            )
        ).json()
        eid = e_saved["entry"]["entry_id"]

        cf = await client.post(
            f"/api/my-tabs/entries/{eid}/respond",
            headers=cust_hdr,
            json={"decision": "confirmed"},
        )
        assert cf.status == 200
        unl = await client.post(f"/api/my-tabs/{cid}/unlink", headers=cust_hdr)
        assert unl.status == 200
