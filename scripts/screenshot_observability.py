#!/usr/bin/env python3
"""Capture evidence screenshots of Grafana, Alertmanager and the alert chat.

Runs from inside the `synthetic` container (it has Playwright + Chromium and
sits on the private network):
  docker cp scripts/screenshot_observability.py edxso-synthetic-1:/tmp/shot.py
  docker exec -e GRAFANA_PASSWORD=... -e SHOT_PREFIX=alert-firing \
      edxso-synthetic-1 python /tmp/shot.py
  docker cp edxso-synthetic-1:/tmp/shots/. docs/evidence/

Saves dashboard.png, alertmanager.png and alert-chat.png under /tmp/shots.
"""

from __future__ import annotations

import os
import socket
import sys
import urllib.parse

from playwright.sync_api import sync_playwright


def _ip_url(url: str) -> str:
    """Resolve a Docker service hostname to an IPv4 URL for Chromium."""
    parsed = urllib.parse.urlsplit(url)
    host = parsed.hostname or ""
    try:
        socket.inet_aton(host)
        return url
    except OSError:
        ip = socket.gethostbyname(host)
        netloc = f"{ip}:{parsed.port}" if parsed.port else ip
        return urllib.parse.urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment))


GRAFANA = _ip_url(os.environ.get("GRAFANA_URL", "http://grafana:3000"))
ALERTMANAGER = _ip_url(os.environ.get("ALERTMANAGER_URL", "http://alertmanager:9093"))
ALERT_CHAT = _ip_url(os.environ.get("ALERT_CHAT_URL", "http://alert-sink:9000"))
USER = os.environ.get("GRAFANA_USER", "admin")
PASSWORD = os.environ.get("GRAFANA_PASSWORD", "")
OUT = os.environ.get("SHOT_DIR", "/tmp/shots")
WAIT_RANGE = os.environ.get("DASHBOARD_RANGE", "now-15m")


def main() -> int:
    if not PASSWORD:
        print("GRAFANA_PASSWORD is required", file=sys.stderr)
        return 2
    os.makedirs(OUT, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=["--no-sandbox", "--disable-dev-shm-usage", "--no-proxy-server"],
        )
        context = browser.new_context(
            viewport={"width": 1600, "height": 1000}, ignore_https_errors=True
        )
        page = context.new_page()

        # --- Grafana login + dashboard ---------------------------------------
        page.goto(GRAFANA + "/login", wait_until="domcontentloaded", timeout=30000)
        page.fill('input[name="user"]', USER)
        page.fill('input[name="password"]', PASSWORD)
        page.click('button[type="submit"]')
        page.wait_for_url("**/*", timeout=30000)
        page.wait_for_timeout(1500)
        page.goto(
            f"{GRAFANA}/d/edxso-overview?orgId=1&from={WAIT_RANGE}&to=now&refresh=5s&kiosk",
            wait_until="domcontentloaded",
            timeout=30000,
        )
        # Wait until the provisioned dashboard's panels have actually rendered.
        page.wait_for_selector("text=Live workers", timeout=45000)
        page.wait_for_selector("text=Oldest queued job", timeout=45000)
        page.wait_for_timeout(6000)
        page.screenshot(path=os.path.join(OUT, "dashboard.png"), full_page=True)
        print("saved dashboard.png", flush=True)

        # --- Alertmanager ----------------------------------------------------
        page.goto(ALERTMANAGER + "/#/alerts", wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(3000)
        page.screenshot(path=os.path.join(OUT, "alertmanager.png"), full_page=True)
        print("saved alertmanager.png", flush=True)

        # --- Alert chat webhook sink ----------------------------------------
        page.goto(ALERT_CHAT + "/", wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(1000)
        page.screenshot(path=os.path.join(OUT, "alert-chat.png"), full_page=True)
        print("saved alert-chat.png", flush=True)

        browser.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
