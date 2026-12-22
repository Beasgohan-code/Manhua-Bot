"""Keep the bot awake on hosts that sleep (Render & friends).

A small Flask health server plus a thread that pings this bot every five
minutes, so the host does not put it to sleep. Started by bot.py when PORT
is set, or on its own with ``python keep_alive.py``.
"""

import logging
import os
import threading
import time

import requests
from flask import Flask

import config

log = logging.getLogger("keepalive")
PORT = config.PORT or int(os.environ.get("PORT", "8080"))

# ── Flask health check ────────────────────────────────────────────────────────

_flask = Flask(__name__)


@_flask.route("/")
def _home():
    return "❍ ᴍᴀɴʜᴜᴀʙᴏᴛ ɪꜱ ʀᴜɴɴɪɴɢ 💕", 200


@_flask.route("/health")
def _health():
    return "OK", 200


def _run_flask() -> None:
    _flask.run(host="0.0.0.0", port=PORT, use_reloader=False)


# ── Keep-Alive ────────────────────────────────────────────────────────────────

def _keep_alive() -> None:
    url = (os.getenv("KEEP_ALIVE_URL") or os.getenv("RENDER_EXTERNAL_URL")
           or f"http://127.0.0.1:{PORT}")
    while True:
        try:
            requests.get(url, timeout=10)
            log.info(f"Keep-alive ping sent → {url}")
        except Exception as e:
            log.warning(f"Keep-alive ping failed: {e}")
        time.sleep(300)


def keep_alive() -> None:
    """Start the Flask health server and the ping thread."""
    threading.Thread(target=_run_flask, daemon=True).start()
    threading.Thread(target=_keep_alive, daemon=True).start()
    log.info(f"Flask health server on port {PORT}")
    log.info("Keep-alive thread started")


if __name__ == "__main__":
    keep_alive()
    threading.Event().wait()
