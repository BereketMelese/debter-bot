#!/usr/bin/env python3
"""
One-command local phone tester for ደብተር Bot + Telegram Mini App:
1. Starts a free Cloudflare HTTPS tunnel (`cloudflared tunnel --url http://127.0.0.1:<port>`)
2. Extracts the live https://*.trycloudflare.com URL automatically
3. Launches `python -m app.main` with WEBAPP_PUBLIC_URL set to that tunnel URL
4. Cleans up both processes cleanly on Ctrl+C
"""
from pathlib import Path
import os
import re
import shutil
import signal
import subprocess
import sys
import time

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.config import get_settings  # noqa: E402

_TRYCLOUDFLARE_RE = re.compile(r"(https://[a-z0-9-]+\.trycloudflare\.com)\b", re.IGNORECASE)


def extract_trycloudflare_url(text: str) -> str | None:
    match = _TRYCLOUDFLARE_RE.search(text)
    return match.group(1) if match else None


def main() -> None:
    cloudflared_bin = shutil.which("cloudflared")
    if cloudflared_bin is None:
        print(
            "ERROR: 'cloudflared' was not found on PATH.\n"
            "Install cloudflared or use `ssh -R 80:127.0.0.1:8080 nokey@localhost.run` "
            "and set WEBAPP_PUBLIC_URL=https://... in .env.",
            file=sys.stderr,
        )
        raise SystemExit(1)

    settings = get_settings()
    local_url = f"http://127.0.0.1:{settings.webapp_port}"
    print(f"🚀 Starting Cloudflare HTTPS Quick Tunnel -> {local_url} ...")

    tunnel_proc = subprocess.Popen(
        [cloudflared_bin, "tunnel", "--no-autoupdate", "--url", local_url],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )

    public_https_url: str | None = None
    bot_proc: subprocess.Popen[bytes] | None = None

    try:
        deadline = time.monotonic() + 30.0
        assert tunnel_proc.stdout is not None
        while time.monotonic() < deadline:
            line = tunnel_proc.stdout.readline()
            if not line:
                if tunnel_proc.poll() is not None:
                    break
                time.sleep(0.1)
                continue
            found = extract_trycloudflare_url(line)
            if found:
                public_https_url = found
                break

        if not public_https_url:
            print(
                "ERROR: Timed out waiting for https://*.trycloudflare.com tunnel URL.",
                file=sys.stderr,
            )
            raise SystemExit(1)

        print(f"✅ Live Mini App HTTPS URL: {public_https_url}")
        print("📱 Starting ደብተር Bot + Mini App server (press Ctrl+C to stop both)...")

        env = os.environ.copy()
        env["WEBAPP_ENABLED"] = "true"
        env["WEBAPP_PUBLIC_URL"] = public_https_url

        bot_proc = subprocess.Popen(
            [sys.executable, "-m", "app.main"],
            cwd=str(PROJECT_ROOT),
            env=env,
        )
        exit_code = bot_proc.wait()
        raise SystemExit(exit_code)
    except KeyboardInterrupt:
        print("\n🛑 Stopping ደብተር Bot and HTTPS tunnel...")
    finally:
        if bot_proc is not None and bot_proc.poll() is None:
            bot_proc.send_signal(signal.SIGINT)
            try:
                bot_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                bot_proc.kill()
        if tunnel_proc.poll() is None:
            tunnel_proc.terminate()
            try:
                tunnel_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                tunnel_proc.kill()


if __name__ == "__main__":
    main()
