"""A tiny web server that keeps the bot awake on hosts that sleep.

Start it from the bot with ``keep_alive()`` (runs in a thread, on $PORT), or
run this file on its own: ``python keep_alive.py``. Flask is used when it is
installed; otherwise a small stdlib server answers instead. Set
KEEP_ALIVE_URL to also ping that address every five minutes, for external
cron services.
"""

from __future__ import annotations

import os
import threading
import time
import urllib.request

STARTED = time.monotonic()
app = None

try:
    from flask import Flask

    app = Flask(__name__)

    @app.route("/")
    def home():
        return _page()

    @app.route("/health")
    def health():
        return {"ok": True, "uptime_seconds": int(time.monotonic() - STARTED)}
except Exception:  # Flask not installed: the stdlib server below is used instead
    app = None


def _uptime() -> str:
    seconds = int(time.monotonic() - STARTED)
    parts = []
    for size, unit in ((86400, "d"), (3600, "h"), (60, "m")):
        if seconds >= size:
            parts.append(f"{seconds // size}{unit}")
            seconds %= size
    return " ".join(parts[:2]) or f"{seconds}s"


def _page() -> str:
    return ("<!doctype html><title>Manhua Bot</title>"
            "<h1>Manhua Bot is running</h1>"
            f"<p>Online for {_uptime()}.</p>")


def _run_stdlib(port: int) -> None:
    import json
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.startswith("/health"):
                body = json.dumps(
                    {"ok": True, "uptime_seconds": int(time.monotonic() - STARTED)}).encode()
                kind = "application/json"
            else:
                body = _page().encode()
                kind = "text/html; charset=utf-8"
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()


def server(port: int | None = None) -> None:
    """Serve forever (blocks). The classic keep-alive entry point."""
    chosen = int(port or os.environ.get("PORT") or 8080)
    if app is not None:
        app.run(host="0.0.0.0", port=chosen, threaded=True)
    else:
        _run_stdlib(chosen)


def _ping_loop() -> None:
    url = os.environ.get("KEEP_ALIVE_URL", "").strip()
    if not url:
        return
    while True:
        try:
            urllib.request.urlopen(url, timeout=20).read()
        except Exception:
            pass
        time.sleep(300)


def keep_alive(port: int | None = None) -> None:
    """Start the web server (and the optional ping loop) in background threads."""
    threading.Thread(target=server, args=(port,), daemon=True).start()
    threading.Thread(target=_ping_loop, daemon=True).start()


if __name__ == "__main__":
    server()
