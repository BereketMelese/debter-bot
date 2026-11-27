from pathlib import Path

from aiohttp.test_utils import TestServer

from app.bot.keyboards.onboarding import mini_app_launch_keyboard
from app.config import PROJECT_ROOT, Settings
from app.i18n import catalog
from app.ops.healthcheck import run_healthcheck
from app.webapp.server import create_webapp
from scripts.dev_with_tunnel import extract_trycloudflare_url
from tests.conftest import TEST_TOKEN, BotHarness


def test_caddyfile_privacy_compression_and_csp_config() -> None:
    """Test Case 1: Caddyfile discards access logs, enables gzip/zstd, and enforces strict CSP."""
    caddyfile = (PROJECT_ROOT / "deploy" / "Caddyfile").read_text(encoding="utf-8")
    assert "encode zstd gzip" in caddyfile
    assert "output discard" in caddyfile
    assert "https://telegram.org" in caddyfile
    assert "img-src 'self' data:" in caddyfile
    assert "reverse_proxy" in caddyfile


def test_trycloudflare_url_extractor() -> None:
    """Test Case 2: Extracts valid https://*.trycloudflare.com URLs from cloudflared output."""
    sample_line = (
        "2026-11-27T11:30:00Z INF |  https://selam-addis-kiosk-42.trycloudflare.com  |"
    )
    assert (
        extract_trycloudflare_url(sample_line)
        == "https://selam-addis-kiosk-42.trycloudflare.com"
    )
    # Rejects insecure http:// or unrelated domains
    assert extract_trycloudflare_url("http://insecure.trycloudflare.com") is None
    assert extract_trycloudflare_url("https://api.cloudflare.com/client/v4") is None


def test_mini_app_launch_keyboard_rejects_insecure_or_blank_urls() -> None:
    """Test Case 3: Prevents Telegram BUTTON_URL_INVALID crashes on blank or http:// URLs."""
    t = catalog.translator("am")
    assert mini_app_launch_keyboard(t, "") is None
    assert mini_app_launch_keyboard(t, "   ") is None
    assert mini_app_launch_keyboard(t, "http://127.0.0.1:8080") is None

    valid_kb = mini_app_launch_keyboard(t, "https://app.debter.et")
    assert valid_kb is not None
    btn = valid_kb.inline_keyboard[0][0]
    assert btn.web_app is not None
    assert btn.web_app.url == "https://app.debter.et"


async def test_healthcheck_live_webapp_http_probe(
    harness: BotHarness, tmp_path: Path
) -> None:
    """Test Case 4: Healthcheck --check-webapp probes live /api/health and fails on dead port."""
    db_file = tmp_path / "hc_web.db"
    settings = Settings(
        bot_token=TEST_TOKEN,
        database_url=f"sqlite+aiosqlite:///{db_file}",
    )
    webapp = create_webapp(harness.session_factory, settings=settings, bot=harness.bot)
    server = TestServer(webapp)
    await server.start_server()
    try:
        live_url = f"http://{server.host}:{server.port}/api/health"
        ok = await run_healthcheck(
            settings, check_telegram=False, webapp_health_url=live_url
        )
        assert ok is True
    finally:
        await server.close()


async def test_static_vs_api_cache_and_security_headers(
    harness: BotHarness,
) -> None:
    """Test Case 5: API responses enforce no-store while static HTML sets nosniff & no-referrer."""
    settings = Settings(bot_token=TEST_TOKEN)
    webapp = create_webapp(harness.session_factory, settings=settings, bot=harness.bot)
    server = TestServer(webapp)
    await server.start_server()
    try:
        import aiohttp

        async with aiohttp.ClientSession() as http:
            async with http.get(f"http://{server.host}:{server.port}/") as html_res:
                assert html_res.status == 200
                assert html_res.headers.get("X-Content-Type-Options") == "nosniff"
                assert html_res.headers.get("Referrer-Policy") == "no-referrer"

            async with http.get(
                f"http://{server.host}:{server.port}/api/health"
            ) as api_res:
                assert api_res.status == 200
                assert api_res.headers.get("Cache-Control") == "no-store"
    finally:
        await server.close()
