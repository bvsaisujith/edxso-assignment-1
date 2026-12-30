#!/usr/bin/env python3
"""Browser synthetic check for the Generate button.

Every SYNTHETIC_INTERVAL_SECONDS it opens the site with Playwright Chromium,
logs in (or registers once) as the synthetic test account, makes sure the
wallet has credits, clicks "Generate video", and checks that the job is accepted.
Results are pushed to Pushgateway:
  synthetic_generate_success              1 = pass, 0 = fail
  synthetic_last_run_timestamp_seconds    when the last check ran
  synthetic_run_duration_seconds          how long the check took
"""

from __future__ import annotations

import ipaddress
import json
import os
import signal
import socket
import sys
import threading
import time
import urllib.parse
import urllib.request

import psycopg
from playwright.sync_api import sync_playwright

URL = os.environ.get("SYNTHETIC_URL", "http://web").rstrip("/")


def resolve_base(url: str) -> str:
    """Turn a service hostname into an IPv4 URL for Chromium.

    Chromium's network stack inside this container refuses single-label
    Docker hostnames (``web``) even though the system resolver resolves them,
    so resolve with the system resolver (Docker DNS) and navigate to the IP.
    The page only uses relative /api paths, so same-origin requests keep
    working. Resolution happens on every check, so a recreated web container
    with a new IP is picked up automatically.
    """
    parsed = urllib.parse.urlsplit(url)
    host = parsed.hostname or ""
    try:
        ipaddress.ip_address(host)
        return url
    except ValueError:
        pass
    port = parsed.port or 80
    infos = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)
    ip = infos[0][4][0]
    netloc = f"{ip}:{port}" if parsed.port else ip
    return urllib.parse.urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment))
EMAIL = os.environ.get("SYNTHETIC_EMAIL", "synthetic@example.com")
PASSWORD = os.environ.get("SYNTHETIC_PASSWORD", "change-me-synthetic-password")
INTERVAL = int(os.environ.get("SYNTHETIC_INTERVAL_SECONDS", "60"))
PUSHGATEWAY_URL = os.environ.get("PUSHGATEWAY_URL", "http://pushgateway:9091").rstrip("/")
DATABASE_URL = os.environ.get("DATABASE_URL", "")
HEARTBEAT_FILE = "/tmp/synthetic_heartbeat"
TOP_UP_AMOUNT = 100


def log(message: str, **fields) -> None:
    print(json.dumps({"logger": "synthetic", "message": message, **fields}), flush=True)


def push_metrics(success: bool, duration: float, timestamp: float) -> None:
    body = (
        "# TYPE synthetic_generate_success gauge\n"
        f"synthetic_generate_success {1 if success else 0}\n"
        "# TYPE synthetic_last_run_timestamp_seconds gauge\n"
        f"synthetic_last_run_timestamp_seconds {timestamp:.3f}\n"
        "# TYPE synthetic_run_duration_seconds gauge\n"
        f"synthetic_run_duration_seconds {duration:.3f}\n"
    )
    request = urllib.request.Request(
        f"{PUSHGATEWAY_URL}/metrics/job/synthetic_generate",
        data=body.encode("utf-8"),
        method="POST",
        headers={"Content-Type": "text/plain"},
    )
    with urllib.request.urlopen(request, timeout=5) as response:
        response.read()


def top_up_wallet(email: str, add: int = TOP_UP_AMOUNT) -> None:
    """Give the synthetic account credits so the 60s loop can keep clicking."""
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL is not configured for synthetic top-up")
    with psycopg.connect(DATABASE_URL, connect_timeout=3) as conn:
        with conn.transaction():
            cur = conn.execute(
                "UPDATE wallets SET balance = reserved + %s, updated_at = now() "
                "WHERE user_id = (SELECT id FROM users WHERE email = %s)",
                (add, email),
            )
            if cur.rowcount != 1:
                raise RuntimeError("synthetic account wallet not found")


def _visible(page, selector: str) -> bool:
    return page.locator(selector).is_visible()


def ensure_logged_in(page, base: str) -> None:
    page.goto(base + "/", wait_until="domcontentloaded", timeout=20000)
    page.wait_for_selector("#auth-view:not(.hidden), #dashboard-view:not(.hidden)", timeout=15000)
    if _visible(page, "#dashboard-view"):
        return

    # Try login first (the account normally already exists).
    page.fill("#email", EMAIL)
    page.fill("#password", PASSWORD)
    page.click("#auth-submit")
    page.wait_for_selector("#dashboard-view:not(.hidden), #auth-error:not(.hidden)", timeout=15000)
    if _visible(page, "#dashboard-view"):
        return

    login_error = page.locator("#auth-error").inner_text().strip()
    # The API itself is unreachable (e.g. frontend built with a localhost URL):
    # registering would fail the same way, so report the real failure now.
    if login_error.startswith("Network error"):
        raise RuntimeError(f"frontend could not reach the API: {login_error}")

    # First run: create the synthetic account through the UI.
    page.click("#tab-register")
    page.fill("#email", EMAIL)
    page.fill("#password", PASSWORD)
    page.click("#auth-submit")
    page.wait_for_selector("#dashboard-view:not(.hidden), #auth-error:not(.hidden)", timeout=15000)
    if _visible(page, "#dashboard-view"):
        return
    register_error = page.locator("#auth-error").inner_text().strip()
    raise RuntimeError(f"login failed ({login_error}); register failed ({register_error})")


def check_once(browser) -> None:
    base = resolve_base(URL)
    context = browser.new_context(ignore_https_errors=True)
    page = context.new_page()
    page.set_default_timeout(15000)
    try:
        ensure_logged_in(page, base)

        available = int(page.locator("#wallet-available").inner_text().strip())
        cost = int(page.locator("#job-cost").inner_text().strip())
        if available < cost:
            top_up_wallet(EMAIL)
            log("synthetic wallet topped up", available=available, cost=cost)
            page.reload(wait_until="domcontentloaded")
            page.wait_for_selector("#dashboard-view:not(.hidden)", timeout=15000)
            available = int(page.locator("#wallet-available").inner_text().strip())
            if available < cost:
                raise RuntimeError(f"wallet still short after top-up: {available} < {cost}")

        if not page.locator("#generate-btn").is_enabled():
            raise RuntimeError("Generate button is disabled")

        page.click("#generate-btn")
        page.wait_for_function(
            """() => {
                const m = document.getElementById('generate-message');
                if (!m || m.classList.contains('hidden')) return false;
                const t = m.textContent || '';
                return t.includes('Job accepted') || t.includes('Replayed existing job')
                       || (m.classList.contains('error') && t.trim().length > 0);
            }""",
            timeout=20000,
        )
        message = page.locator("#generate-message").inner_text().strip()
        has_error = "error" in (page.locator("#generate-message").get_attribute("class") or "")
        if has_error or not ("Job accepted" in message or "Replayed existing job" in message):
            raise RuntimeError(f"Generate failed in the browser: {message}")
    finally:
        context.close()


def main() -> int:
    log("synthetic starting", url=URL, interval_seconds=INTERVAL, email=EMAIL)
    stop = threading.Event()

    def _stop(_signum, _frame):
        stop.set()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    with sync_playwright() as playwright:
        # --no-proxy-server: never route internal traffic through an ambient
        # proxy (Docker Desktop / host proxy auto-detection caused refused
        # connections to http://web inside the container).
        browser = playwright.chromium.launch(
            headless=True,
            args=["--no-sandbox", "--disable-dev-shm-usage", "--no-proxy-server"],
        )
        try:
            while not stop.is_set():
                started = time.monotonic()
                success = False
                error = None
                try:
                    check_once(browser)
                    success = True
                except Exception as exc:  # noqa: BLE001
                    error = f"{type(exc).__name__}: {exc}"
                duration = time.monotonic() - started
                timestamp = time.time()

                try:
                    push_metrics(success, duration, timestamp)
                except Exception as exc:  # noqa: BLE001
                    log("pushgateway push failed", error=str(exc))
                try:
                    with open(HEARTBEAT_FILE, "w", encoding="utf-8") as fh:
                        fh.write(str(timestamp))
                except Exception:
                    pass
                log(
                    "synthetic check",
                    success=success,
                    duration_seconds=round(duration, 2),
                    error=error,
                )
                stop.wait(INTERVAL)
        finally:
            browser.close()
    log("synthetic stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
