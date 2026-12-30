#!/usr/bin/env python3
"""Tiny chat-style webhook receiver for Alertmanager notifications.

POST /alerts  receives Alertmanager webhook payloads and stores them.
GET  /        renders a "chat" page with the latest alerts (for evidence).
GET  /alerts  returns the stored alerts as JSON.
"""

from __future__ import annotations

import html
import json
import os
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("PORT", "9000"))
DATA_DIR = os.environ.get("DATA_DIR", "/data")
DATA_FILE = os.path.join(DATA_DIR, "alerts.json")
MAX_ALERTS = 300

_lock = threading.Lock()
_alerts: list[dict] = []


def _load() -> None:
    try:
        with open(DATA_FILE, encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, list):
            _alerts.extend(data[-MAX_ALERTS:])
    except FileNotFoundError:
        pass
    except Exception:
        pass


def _persist() -> None:
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        tmp = DATA_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(_alerts[-MAX_ALERTS:], fh)
        os.replace(tmp, DATA_FILE)
    except Exception:
        pass  # persistence is best-effort


def _add_payload(payload: dict) -> None:
    received_at = datetime.now(timezone.utc).isoformat()
    group_key = payload.get("groupKey", "")
    alerts = payload.get("alerts") or []
    with _lock:
        for alert in alerts:
            _alerts.append(
                {
                    "received_at": received_at,
                    "status": alert.get("status", payload.get("status", "unknown")),
                    "labels": alert.get("labels", {}),
                    "annotations": alert.get("annotations", {}),
                    "startsAt": alert.get("startsAt"),
                    "endsAt": alert.get("endsAt"),
                    "generatorURL": alert.get("generatorURL"),
                    "groupKey": group_key,
                }
            )
        del _alerts[:-MAX_ALERTS]
        _persist()


def _render_html() -> bytes:
    with _lock:
        alerts = list(reversed(_alerts))
    rows = []
    for alert in alerts:
        labels = alert.get("labels", {})
        annotations = alert.get("annotations", {})
        status = str(alert.get("status", "unknown"))
        badge_class = "firing" if status == "firing" else "resolved"
        name = html.escape(str(labels.get("alertname", "Alert")))
        severity = html.escape(str(labels.get("severity", "")))
        summary = html.escape(str(annotations.get("summary", "")))
        description = html.escape(str(annotations.get("description", "")))
        received = html.escape(str(alert.get("received_at", "")))
        starts = html.escape(str(alert.get("startsAt", "")))
        label_text = html.escape(
            " ".join(f"{k}={v}" for k, v in sorted(labels.items()) if k not in ("alertname",))
        )
        rows.append(
            f"""
            <article class="alert {badge_class}">
              <header>
                <span class="badge {badge_class}">{html.escape(status.upper())}</span>
                <strong>{name}</strong>
                <span class="severity">{severity}</span>
                <time>{received}</time>
              </header>
              <p class="summary">{summary}</p>
              <p class="description">{description}</p>
              <p class="meta">started: {starts} · labels: {label_text}</p>
            </article>
            """
        )
    body = "\n".join(rows) or '<p class="empty">No alerts received yet.</p>'
    page = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta http-equiv="refresh" content="10">
  <title>EDXSO Alert Chat</title>
  <style>
    body {{ font-family: "Segoe UI", system-ui, sans-serif; background: #f5f6fa; color: #172033; margin: 0; }}
    header.top {{ background: #101a33; color: #fff; padding: 14px 24px; display: flex; justify-content: space-between; align-items: center; }}
    header.top h1 {{ font-size: 1.05rem; margin: 0; }}
    header.top span {{ color: #c8d2ee; font-size: .85rem; }}
    main {{ max-width: 900px; margin: 0 auto; padding: 22px 18px 50px; }}
    .empty {{ color: #64708a; }}
    .alert {{ background: #fff; border: 1px solid #dde2ee; border-left: 5px solid #117a4b; border-radius: 10px; padding: 14px 16px; margin-bottom: 12px; box-shadow: 0 1px 2px rgba(16,26,51,.05); }}
    .alert.firing {{ border-left-color: #b3261e; }}
    .alert header {{ display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }}
    .alert time {{ margin-left: auto; color: #64708a; font-size: .8rem; }}
    .badge {{ font-size: .72rem; font-weight: 700; padding: 2px 8px; border-radius: 999px; text-transform: uppercase; }}
    .badge.firing {{ background: #fde8e6; color: #b3261e; }}
    .badge.resolved {{ background: #e2f6ec; color: #117a4b; }}
    .severity {{ font-size: .78rem; color: #64708a; text-transform: uppercase; }}
    .summary {{ font-weight: 600; margin: 10px 0 4px; }}
    .description {{ margin: 0 0 8px; }}
    .meta {{ margin: 0; color: #64708a; font-size: .8rem; word-break: break-word; }}
  </style>
</head>
<body>
  <header class="top"><h1>EDXSO Alert Chat</h1><span>Alertmanager → webhook · auto-refresh 10s</span></header>
  <main>{body}</main>
</body>
</html>
"""
    return page.encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    server_version = "EdxsoAlertSink/1.0"

    def log_message(self, fmt: str, *args) -> None:  # keep logs quiet and structured-ish
        print(f'{{"level":"INFO","logger":"alert-sink","message":"{fmt % args}"}}', flush=True)

    def _send(self, code: int, body: bytes, content_type: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        if self.path in ("/", "/index.html"):
            self._send(200, _render_html(), "text/html; charset=utf-8")
        elif self.path == "/healthz":
            self._send(200, b'{"status":"ok"}', "application/json")
        elif self.path == "/alerts":
            with _lock:
                body = json.dumps(_alerts, default=str).encode("utf-8")
            self._send(200, body, "application/json")
        else:
            self._send(404, b'{"detail":"not found"}', "application/json")

    def do_POST(self) -> None:  # noqa: N802
        if self.path != "/alerts":
            self._send(404, b'{"detail":"not found"}', "application/json")
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 1_000_000:
                raise ValueError("invalid content length")
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("payload must be an object")
        except Exception as exc:
            self._send(400, json.dumps({"detail": str(exc)}).encode(), "application/json")
            return
        _add_payload(payload)
        for alert in payload.get("alerts", []):
            labels = alert.get("labels", {})
            print(
                json.dumps(
                    {
                        "level": "INFO",
                        "logger": "alert-sink",
                        "message": "alert received",
                        "status": alert.get("status"),
                        "alertname": labels.get("alertname"),
                        "severity": labels.get("severity"),
                        "summary": (alert.get("annotations") or {}).get("summary"),
                    }
                ),
                flush=True,
            )
        self._send(200, b'{"received":true}', "application/json")


def main() -> None:
    _load()
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print(f'{{"level":"INFO","logger":"alert-sink","message":"listening on :{PORT}"}}', flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
