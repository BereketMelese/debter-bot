#!/usr/bin/env python3
"""
One-command local phone tester for ደብተር Bot + Telegram Mini App:
1. Automatically stops any stale local `python -m app.main` holding port 8080 / polling
2. Starts a free Cloudflare HTTPS tunnel (`cloudflared tunnel --url http://127.0.0.1:<port>`)
3. Extracts the live https://*.trycloudflare.com URL automatically
4. Launches `python -m app.main` with WEBAPP_PUBLIC_URL set to that tunnel URL
5. Cleans up both processes cleanly on Ctrl+C
"""
from pathlib import Path
import os
import re
import shutil
import signal
import socket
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


def _is_port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _stop_stale_local_bot_processes() -> None:
    """Terminate any earlier `python -m app.main` process from this repo so ports & polling don't collide."""
    my_pid = os.getpid()
    proc = subprocess.run(
        ["pgrep", "-f", "python.*-m app\\.main"],
        capture_output=True,
        text=True,
        check=False,
    )
    pids = [
        int(line.strip())
        for line in proc.stdout.splitlines()
        if line.strip().isdigit() and int(line.strip()) != my_pid
    ]
    if not pids:
        return

    print(f"⚠️ Stopping earlier running `app.main` instance(s) {pids} so they don't steal updates or port 8080...")
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass

    for _ in range(25):
        still_alive = []
        for pid in pids:
            try:
                os.kill(pid, 0)
                still_alive.append(pid)
            except ProcessLookupError:
                pass
        if not still_alive:
            break
        time.sleep(0.2)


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
    _stop_stale_local_bot_processes()

    if _is_port_in_use(settings.webapp_port):
        print(
            f"ERROR: Port {settings.webapp_port} is still occupied by another program. "
            f"Free port {settings.webapp_port} or change WEBAPP_PORT in .env.",
            file=sys.stderr,
        )
        raise SystemExit(1)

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
