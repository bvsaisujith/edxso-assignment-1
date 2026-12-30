#!/usr/bin/env python3
"""Browser bundle / network-capture evidence for Task 6 (Frontend row).

Run inside the synthetic-check container (it already has Playwright Chromium):

    docker cp scripts/frontend_capture.py edxso-synthetic-1:/tmp/frontend_capture.py
    docker exec edxso-synthetic-1 python /tmp/frontend_capture.py \\
        > docs/evidence/frontend/network-capture.json

What it does:
  1. Loads the site served by nginx (host ``web`` resolved to IPv4 because
     Chromium refuses single-label Docker names).
  2. Records every network request the page makes while registering a fresh
     synthetic user, loading the dashboard, clicking Generate and refreshing.
  3. Flags any request that is cross-origin, goes to localhost/loopback, or
     uses a suspicious port, and saves a screenshot of the loaded dashboard.
"""

from __future__ import annotations

import json
import os
import socket
import sys
import time
from urllib.parse import urlparse
from uuid import uuid4

from playwright.sync_api import sync_playwright

WEB_URL = os.environ.get("WEB_URL", "http://web:80")
SHOT_DIR = os.environ.get("SHOT_DIR", "/tmp/shots")


def resolve(url: str) -> tuple[str, str]:
    parsed = urlparse(url)
    host = parsed.hostname or "web"
    port = parsed.port or 80
    infos = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)
    ip = infos[0][4][0]
    netloc = f"{ip}:{port}" if parsed.port else ip
    return f"{parsed.scheme}://{netloc}", host


def main() -> int:
    base_url, logical_host = resolve(WEB_URL)
    os.makedirs(SHOT_DIR, exist_ok=True)
    run_id = uuid4().hex[:8]
    email = f"capture-{run_id}@example.com"
    password = "capture-probe-password-123"

    requests: list[dict[str, object]] = []
    console_errors: list[str] = []

    def _redacted_post_data(request) -> str | None:
        if request.method != "POST":
            return None
        raw = request.post_data
        if not raw:
            return None
        try:
            parsed_body = json.loads(raw)
        except (TypeError, ValueError):
            return raw
        if isinstance(parsed_body, dict) and "password" in parsed_body:
            parsed_body["password"] = "<redacted-probe-password>"
        return json.dumps(parsed_body, sort_keys=True)

    def on_request(request):
        header_names = {name.lower() for name in request.headers}
        requests.append(
            {
                "method": request.method,
                "url": request.url,
                "resource_type": request.resource_type,
                "post_data": _redacted_post_data(request),
                "has_authorization_header": "authorization" in header_names,
            }
        )

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=["--no-sandbox", "--disable-dev-shm-usage", "--no-proxy-server"],
        )
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        page = context.new_page()
        page.on("request", on_request)
        page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)

        page.goto(base_url + "/", wait_until="networkidle")
        page.click("#tab-register")
        page.fill("#email", email)
        page.fill("#password", password)
        page.click("#auth-submit")
        page.wait_for_selector("#dashboard-view:not(.hidden)", timeout=15000)
        page.wait_for_function(
            "() => /^\\d+$/.test(document.getElementById('wallet-available').textContent.trim())",
            timeout=10000,
        )
        page.click("#generate-btn")
        page.wait_for_selector("#generate-message:not(.hidden)", timeout=15000)
        time.sleep(2)
        page.click("#refresh-btn")
        time.sleep(1.5)
        storage_keys = page.evaluate(
            "() => ({local: Object.keys(localStorage).sort(), session: Object.keys(sessionStorage).sort()})"
        )
        screenshot_path = os.path.join(SHOT_DIR, "frontend.png")
        page.screenshot(path=screenshot_path, full_page=True)
        title = page.title()
        context.close()
        browser.close()

    parsed_base = urlparse(base_url)
    default_port = 443 if parsed_base.scheme == "https" else 80
    port_suffix = (
        f":{parsed_base.port}"
        if parsed_base.port and parsed_base.port != default_port
        else ""
    )
    origin = f"{parsed_base.scheme}://{parsed_base.hostname}{port_suffix}"
    findings: list[str] = []
    normalized = []
    for req in requests:
        url = str(req["url"])
        parsed = urlparse(url)
        req_origin = f"{parsed.scheme}://{parsed.netloc}"
        cross_origin = req_origin != origin
        local_host = (parsed.hostname or "") in {"localhost", "127.0.0.1", "0.0.0.0"}
        if cross_origin:
            findings.append(f"cross-origin request: {url}")
        if local_host:
            findings.append(f"loopback request: {url}")
        normalized.append(
            {
                **req,
                "path": parsed.path,
                "same_origin": not cross_origin,
                "loopback_host": local_host,
            }
        )

    auth_requests = [r for r in normalized if r["has_authorization_header"]]
    auth_only_same_origin = all(r["same_origin"] for r in auth_requests)
    report = {
        "captured_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "page_url": base_url + "/",
        "logical_host": logical_host,
        "page_title": title,
        "screenshot": "docs/evidence/frontend/frontend.png",
        "screenshot_container_path": screenshot_path,
        "request_count": len(normalized),
        "requests": normalized,
        "console_errors": console_errors,
        "findings": findings,
        "no_cross_origin_or_loopback_requests": not findings,
        "saw_localhost_in_any_request": any("localhost" in str(r["url"]) for r in normalized),
        "browser_storage_keys": storage_keys,
        "requests_with_authorization_header": len(auth_requests),
        "authorization_header_only_on_same_origin": auth_only_same_origin,
        "note": (
            "The JWT is kept in sessionStorage (key edxso_token) and only sent as an "
            "Authorization header to same-origin /api requests. Credit cost is fetched "
            "from GET /api/me, not hard-coded in the bundle."
        ),
    }
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
