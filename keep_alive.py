"""Keep the bot awake on hosts that sleep (Render & friends).

A threaded stdlib HTTP server exposes liveness and readiness checks alongside
the Telegram client in the same process:

- ``/``            landing page (text or small HTML)
- ``/live``/``/ping``  liveness: process is up
- ``/health``/``/ready`` readiness: bot started, heartbeat fresh, components ok
- ``/selftest``    boot self-test snapshot (JSON with ``?format=json``)

The bot calls :func:`beat` while running and :func:`set_ready` after startup.
A watchdog logs stale heartbeats, and an optional best-effort self-ping keeps
sleeping free hosts awake (set ``KEEP_ALIVE_SELF_PING=true`` or provide
``RENDER_EXTERNAL_URL`` / ``KEEP_ALIVE_PING_URL``).
"""

from __future__ import annotations

import html
import ipaddress
import json
import logging
import math
import os
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit, urlunsplit
from urllib.request import Request, urlopen

import config

log = logging.getLogger("keepalive")
PORT = config.PORT or int(os.environ.get("PORT", "8080"))
BOT_NAME = "Manhua Bot"

_started_at = time.monotonic()
_last_heartbeat = _started_at
_ready = False
_components: dict[str, bool] = {}
_selftest_payload: dict[str, Any] | None = None
_watchdog_last_sweep_at: str | None = None
_state_lock = threading.Lock()
_self_ping_thread: threading.Thread | None = None
_self_ping_stop: threading.Event | None = None
_self_ping_state: dict[str, Any] = {
    "enabled": False, "mode": None, "running": False,
    "last_success_at": None, "last_attempt_at": None,
    "consecutive_failures": 0, "last_error": None, "next_attempt_seconds": None,
}
_DEFAULT_HEARTBEAT_TIMEOUT = 120
_DEFAULT_SELF_PING_INTERVAL = 300
_DEFAULT_SELF_PING_TIMEOUT = 10
_DEFAULT_SELF_PING_START_DELAY = 25


def _heartbeat_timeout() -> int:
    try:
        value = int(os.getenv("KEEP_ALIVE_MAX_AGE", str(_DEFAULT_HEARTBEAT_TIMEOUT)))
    except (TypeError, ValueError):
        return _DEFAULT_HEARTBEAT_TIMEOUT
    return value if value > 0 else _DEFAULT_HEARTBEAT_TIMEOUT


def _watchdog_interval() -> int:
    try:
        value = int(os.getenv("KEEP_ALIVE_WATCHDOG_INTERVAL", "30"))
    except (TypeError, ValueError):
        return 30
    return max(1, value)


def _self_ping_interval() -> int:
    raw = os.getenv("KEEP_ALIVE_SELF_PING_INTERVAL") or os.getenv("KEEP_ALIVE_INTERVAL")
    try:
        value = int(raw) if raw else _DEFAULT_SELF_PING_INTERVAL
    except (TypeError, ValueError):
        return _DEFAULT_SELF_PING_INTERVAL
    return max(30, value)


def _self_ping_timeout() -> int:
    try:
        value = int(os.getenv("KEEP_ALIVE_PING_TIMEOUT", str(_DEFAULT_SELF_PING_TIMEOUT)))
    except (TypeError, ValueError):
        return _DEFAULT_SELF_PING_TIMEOUT
    return min(60, max(1, value))


def _self_ping_start_delay() -> float:
    try:
        value = float(os.getenv("KEEP_ALIVE_SELF_PING_START_DELAY", str(_DEFAULT_SELF_PING_START_DELAY)))
    except (TypeError, ValueError):
        return _DEFAULT_SELF_PING_START_DELAY
    if not math.isfinite(value):
        return _DEFAULT_SELF_PING_START_DELAY
    if value < 0:
        return 0.0
    return min(value, 300)


def _self_ping_enabled() -> bool:
    configured = os.getenv("KEEP_ALIVE_SELF_PING")
    if configured is None:
        return bool((os.getenv("RENDER_EXTERNAL_URL") or "").strip()
                    or (os.getenv("KEEP_ALIVE_PING_URL") or "").strip())
    return configured.strip().casefold() in {"1", "true", "yes", "on"}


def _self_ping_target(port: int) -> tuple[str, str]:
    override = (os.getenv("KEEP_ALIVE_PING_URL") or "").strip()
    render_url = (os.getenv("RENDER_EXTERNAL_URL") or "").strip()
    public_base = override or render_url
    mode = "public" if public_base else "local"
    base = public_base or f"http://127.0.0.1:{port}"
    if any(ord(char) <= 32 or ord(char) == 127 for char in base):
        raise ValueError("self-ping URL must not contain whitespace or control characters")
    try:
        parsed = urlsplit(base)
        hostname = parsed.hostname
        _ = parsed.port
    except ValueError as exc:
        raise ValueError("self-ping URL has an invalid host or port") from exc
    if parsed.scheme.casefold() not in {"http", "https"} or not hostname:
        raise ValueError("self-ping URL must be an absolute HTTP(S) URL with a host")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("self-ping URL must not contain embedded credentials")
    if hostname.casefold().rstrip(".") == "localhost":
        mode = "local"
    else:
        try:
            address = ipaddress.ip_address(hostname)
            if address.is_private or address.is_loopback or address.is_link_local or address.is_unspecified:
                mode = "local"
        except ValueError:
            pass
    path = parsed.path.rstrip("/")
    if not path.endswith(("/live", "/ping")):
        path = f"{path}/live" if path else "/live"
    return urlunsplit((parsed.scheme, parsed.netloc, path, "", "")), mode


def _self_ping_snapshot() -> dict[str, Any]:
    with _state_lock:
        snapshot = dict(_self_ping_state)
        thread = _self_ping_thread
        snapshot["running"] = bool(thread and thread.is_alive())
        return snapshot


def _self_ping_loop(stop_event: threading.Event, target: str, timeout: int) -> None:
    request = Request(target, headers={"User-Agent": "ManhuaBot-KeepAlive/1.0"})
    stop_event.wait(_self_ping_start_delay())
    while not stop_event.is_set():
        with _state_lock:
            _self_ping_state["last_attempt_at"] = datetime.now(timezone.utc).isoformat()
        try:
            with urlopen(request, timeout=timeout) as response:
                if not 200 <= response.status < 400:
                    raise RuntimeError(f"HTTP_{response.status}")
            with _state_lock:
                previous = _self_ping_state["consecutive_failures"]
                _self_ping_state.update(last_success_at=datetime.now(timezone.utc).isoformat(),
                                        consecutive_failures=0, last_error=None)
            if previous:
                log.info("keep-alive self-ping recovered after %s failure(s)", previous)
            delay = _self_ping_interval()
        except Exception as exc:
            detail = str(getattr(exc, "code", "") or type(exc).__name__)
            with _state_lock:
                _self_ping_state["consecutive_failures"] += 1
                failures = _self_ping_state["consecutive_failures"]
                _self_ping_state["last_error"] = f"HTTP_{detail}" if detail.isdigit() else type(exc).__name__
            delay = min(_self_ping_interval(), 30 * 2 ** min(failures - 1, 10))
            log.warning("keep-alive self-ping failed (%s: %s); retrying in %ss",
                        type(exc).__name__, detail, delay)
        with _state_lock:
            _self_ping_state["next_attempt_seconds"] = delay
        stop_event.wait(delay)


class _HealthServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def beat(components: dict[str, bool] | None = None) -> None:
    """Record event-loop responsiveness and the latest critical component states."""
    global _last_heartbeat, _components
    with _state_lock:
        _last_heartbeat = time.monotonic()
        if components is not None:
            _components = {str(name): bool(healthy) for name, healthy in components.items()}


def set_selftest(payload: dict[str, Any]) -> None:
    """Record boot-time self-test values for /selftest."""
    global _selftest_payload
    with _state_lock:
        _selftest_payload = dict(payload)


def _selftest_snapshot() -> dict[str, Any]:
    with _state_lock:
        payload = _selftest_payload
    if not payload:
        return {"ok": False, "status": "selftest not recorded yet"}
    return {"ok": True, "uptime_seconds": round(time.monotonic() - _started_at, 1), **payload}


def _selftest_verdict(snapshot: dict[str, Any]) -> tuple[str, str]:
    if not snapshot.get("ok"):
        return ("warning", "AWAITING BOOT SELF-TEST")
    failing = [key for key in ("sites_loaded", "engines_loaded", "db_ready") if snapshot.get(key) in (False, 0)]
    if failing:
        return ("warning", "DEGRADED — " + ", ".join(failing))
    return ("ok", "HEALTHY")


def _selftest_html(snapshot: dict[str, Any]) -> str:
    level, label = _selftest_verdict(snapshot)
    rows = "".join(
        f"<tr><th>{html.escape(str(key))}</th><td>{html.escape(str(value))}</td></tr>"
        for key, value in snapshot.items() if key != "ok")
    return ("<!doctype html><html><head><meta charset='utf-8'><title>Manhua Bot · Boot self-test</title>"
            "<style>body{font-family:system-ui,sans-serif;background:#101218;color:#e8e8ef;padding:24px}"
            "table{border-collapse:collapse;width:100%;max-width:760px}th,td{padding:8px;border-bottom:1px solid #2a2d38;text-align:left}"
            "th{color:#9aa3b2;font-weight:500}</style></head><body>"
            f"<h1>⚙️ {html.escape(BOT_NAME)} · Boot self-test</h1><h2>{html.escape(label)}</h2>"
            f"<table>{rows}</table></body></html>")


def _runtime_resources() -> dict[str, int | float] | None:
    try:
        import psutil
        memory = psutil.virtual_memory()
        disk = psutil.disk_usage("/")
        rss_bytes = psutil.Process(os.getpid()).memory_info().rss
        return {
            "cpu_percent": round(float(psutil.cpu_percent(interval=None)), 1),
            "cpu_cores": int(psutil.cpu_count(logical=True) or 1),
            "mem_percent": round(float(memory.percent), 1),
            "rss_mb": round(int(rss_bytes) / 1048576, 1),
            "disk_free_gb": round(int(disk.free) / 1073741824, 2),
        }
    except Exception as exc:
        log.debug("resource snapshot unavailable: %s", type(exc).__name__)
        return None


LANDING_HTML = """<!doctype html><html><head><meta charset="utf-8"><title>{{BOT}} · Status</title>
<style>body{font-family:system-ui,sans-serif;background:#101218;color:#e8e8ef;display:grid;place-items:center;height:100vh;margin:0}
.card{background:#1a1d26;border:1px solid #2a2d38;border-radius:16px;padding:28px 36px;text-align:center}
.badge{display:inline-block;padding:4px 12px;border-radius:999px;background:#123d2a;color:#4ade80;font-size:13px;margin-bottom:12px}</style>
</head><body><div class="card"><div class="badge">HTTP online</div>
<h1>{{BOT}} is running ✨</h1><p>The process is responding. Check /health for readiness JSON.</p></div></body></html>"""


def _landing_html() -> str:
    return LANDING_HTML.replace("{{BOT}}", html.escape(BOT_NAME, quote=True))


def set_ready(ready: bool = True) -> None:
    """Mark the bot ready after startup, or not-ready during shutdown."""
    global _ready, _last_heartbeat
    with _state_lock:
        _ready = bool(ready)
        if ready:
            _last_heartbeat = time.monotonic()


def _health_snapshot() -> tuple[int, dict[str, Any]]:
    now = time.monotonic()
    with _state_lock:
        ready = _ready
        heartbeat_age = max(0.0, now - _last_heartbeat)
        components = dict(_components)
        watchdog_last_sweep_at = _watchdog_last_sweep_at
    timeout = _heartbeat_timeout()
    fresh = heartbeat_age < timeout
    unhealthy = sorted(name for name, healthy in components.items() if not healthy)
    ok = ready and fresh and not unhealthy
    if not ready:
        status = "starting"
    elif not fresh:
        status = "stale"
    elif unhealthy:
        status = "degraded"
    else:
        status = "ok"
    return (200 if ok else 503), {
        "ok": ok, "bot": BOT_NAME, "ready": ready, "status": status,
        "uptime_seconds": max(0, int(now - _started_at)),
        "heartbeat_age_seconds": round(heartbeat_age, 3),
        "heartbeat_timeout_seconds": timeout,
        "components": components, "unhealthy_components": unhealthy,
        "resources": _runtime_resources(),
        "watchdog": {"last_sweep_at": watchdog_last_sweep_at, "interval_seconds": _watchdog_interval()},
        "keepalive": _self_ping_snapshot(),
        "checked_at": datetime.now(timezone.utc).isoformat(),
    }


def health_snapshot() -> dict[str, Any]:
    status, payload = _health_snapshot()
    return {"http_status": status, **payload}


def _liveness_snapshot() -> dict[str, Any]:
    now = time.monotonic()
    with _state_lock:
        heartbeat_age = max(0.0, now - _last_heartbeat)
        components = dict(_components)
    return {
        "ok": True, "bot": BOT_NAME, "status": "live",
        "uptime_seconds": max(0, int(now - _started_at)),
        "heartbeat_age_seconds": round(heartbeat_age, 3),
        "components": components, "keepalive": _self_ping_snapshot(),
    }


def _watchdog_loop(stop_event: threading.Event) -> None:
    global _watchdog_last_sweep_at
    stale = False
    unhealthy_components: set[str] = set()
    while not stop_event.wait(_watchdog_interval()):
        with _state_lock:
            _watchdog_last_sweep_at = datetime.now(timezone.utc).isoformat()
        _, snapshot = _health_snapshot()
        is_stale = snapshot["status"] == "stale"
        if is_stale and not stale:
            log.warning("heartbeat is stale (%.3fs old; threshold %ss)",
                        snapshot["heartbeat_age_seconds"], snapshot["heartbeat_timeout_seconds"])
        elif stale and not is_stale and snapshot["ready"]:
            log.info("heartbeat recovered (age %.3fs)", snapshot["heartbeat_age_seconds"])
        stale = is_stale
        current_unhealthy = set(snapshot["unhealthy_components"])
        for name in sorted(current_unhealthy - unhealthy_components):
            log.warning("critical component is unhealthy: %s", name)
        for name in sorted(unhealthy_components - current_unhealthy):
            log.info("critical component recovered: %s", name)
        unhealthy_components = current_unhealthy


def _webapp_respond(handler: BaseHTTPRequestHandler, include_body: bool = True) -> None:
    """Delegate /app and /api/* to manhua.webapp (the Mini App + dashboard API)."""
    try:
        from manhua import webapp
    except Exception:
        handler.send_error(503)
        return
    try:
        length = int(handler.headers.get("Content-Length") or 0)
    except ValueError:
        length = 0
    body = handler.rfile.read(length) if length > 0 and handler.command == "POST" else b""
    headers = {key.lower(): value for key, value in handler.headers.items()}
    status, content_type, payload = webapp.handle(handler.command, handler.path, headers, body)
    handler.send_response(status)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Content-Length", str(len(payload)))
    handler.send_header("Cache-Control", "no-store, max-age=0")
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.end_headers()
    if include_body:
        try:
            handler.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            log.debug("webapp client disconnected")


class _Handler(BaseHTTPRequestHandler):
    server_version = "ManhuaHealth/1.1"

    def _respond(self, include_body: bool = True) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/app" or path.startswith("/api/") or path in ("/app.webmanifest", "/app-icon.png"):
            return _webapp_respond(self, include_body)
        if path not in ("/", "/health", "/ready", "/live", "/ping", "/selftest"):
            self.send_error(404)
            return
        if path in ("/live", "/ping"):
            status, payload = 200, _liveness_snapshot()
        elif path == "/":
            status, payload = 200, None
        elif path == "/selftest":
            status, payload = 200, _selftest_snapshot()
        else:
            status, payload = _health_snapshot()
        if path == "/":
            if "text/html" in (self.headers.get("Accept") or "").casefold():
                body, content_type = _landing_html().encode("utf-8"), "text/html; charset=utf-8"
            else:
                body, content_type = b"Manhua Bot is running\n", "text/plain; charset=utf-8"
        elif path == "/selftest":
            query = parse_qs(urlsplit(self.path).query)
            if (query.get("format") or [""])[0].lower() == "json":
                body, content_type = json.dumps(payload, separators=(",", ":")).encode("utf-8"), "application/json; charset=utf-8"
            else:
                body, content_type = _selftest_html(payload).encode("utf-8"), "text/html; charset=utf-8"
        else:
            body, content_type = json.dumps(payload, separators=(",", ":")).encode("utf-8"), "application/json; charset=utf-8"
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store, max-age=0")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if include_body:
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                log.debug("health client disconnected before response completed")

    def do_GET(self) -> None:  # noqa: N802
        self._respond()

    def do_HEAD(self) -> None:  # noqa: N802
        self._respond(include_body=False)

    def do_POST(self) -> None:  # noqa: N802
        self._respond()

    def log_message(self, format: str, *args: Any) -> None:
        log.debug("health HTTP %s - %s", self.address_string(), format % args)


def start_server(host: str | None = None, port: int | None = None) -> _HealthServer:
    """Bind the health server (Render supplies ``PORT``; local default is 8080)."""
    global _ready, _last_heartbeat, _components, _self_ping_thread, _self_ping_stop, _self_ping_state
    global _watchdog_last_sweep_at
    host = host or os.getenv("KEEP_ALIVE_HOST", "0.0.0.0")
    configured_port = os.getenv("KEEP_ALIVE_PORT") or os.getenv("PORT", str(PORT))
    try:
        port = int(port if port is not None else configured_port)
    except (TypeError, ValueError) as exc:
        raise ValueError("KEEP_ALIVE_PORT/PORT must be an integer") from exc
    if not 0 <= port <= 65535:
        raise ValueError("health server port must be between 0 and 65535")
    with _state_lock:
        _ready = False
        _last_heartbeat = time.monotonic()
        _components = {}
        _watchdog_last_sweep_at = None
        _self_ping_thread = None
        _self_ping_stop = None
        _self_ping_state = {
            "enabled": False, "mode": None, "running": False,
            "last_success_at": None, "last_attempt_at": None,
            "consecutive_failures": 0, "last_error": None, "next_attempt_seconds": None,
        }
    server = _HealthServer((host, port), _Handler)
    thread = threading.Thread(target=server.serve_forever, name="manhua-health", daemon=True)
    server._health_thread = thread
    thread.start()
    watchdog_stop = threading.Event()
    watchdog_thread = threading.Thread(target=_watchdog_loop, args=(watchdog_stop,),
                                       name="manhua-health-watchdog", daemon=True)
    server._watchdog_stop = watchdog_stop
    server._watchdog_thread = watchdog_thread
    watchdog_thread.start()
    ping_stop = ping_thread = None
    if _self_ping_enabled():
        try:
            target, ping_mode = _self_ping_target(server.server_address[1])
        except ValueError as exc:
            log.warning("self-ping disabled: %s", exc)
        else:
            ping_stop = threading.Event()
            ping_thread = threading.Thread(target=_self_ping_loop,
                                           args=(ping_stop, target, _self_ping_timeout()),
                                           name="manhua-public-self-ping", daemon=True)
            with _state_lock:
                _self_ping_thread = ping_thread
                _self_ping_stop = ping_stop
                _self_ping_state["enabled"] = True
                _self_ping_state["mode"] = ping_mode
            ping_thread.start()
            target_host = urlsplit(target).hostname or "configured-host"
            if ping_mode == "local":
                log.warning("Self-ping is local only; set KEEP_ALIVE_PING_URL to this service's public URL")
            log.info("public self-ping enabled (mode=%s, host=%s, interval=%ss)",
                     ping_mode, target_host, _self_ping_interval())
    else:
        log.info("self-ping disabled (set KEEP_ALIVE_SELF_PING=true to enable)")
    server._self_ping_stop = ping_stop
    server._self_ping_thread = ping_thread
    log.info("health endpoints listening on %s:%s", host, server.server_address[1])
    return server


def stop_server(server: _HealthServer | None) -> None:
    """Stop a server returned by :func:`start_server`, safely on repeated calls."""
    if server is None:
        return
    set_ready(False)
    ping_stop = getattr(server, "_self_ping_stop", None)
    if ping_stop is not None:
        ping_stop.set()
    ping_thread = getattr(server, "_self_ping_thread", None)
    if ping_thread is not None and ping_thread.is_alive():
        ping_thread.join(timeout=_self_ping_timeout() + 2)
    watchdog_stop = getattr(server, "_watchdog_stop", None)
    if watchdog_stop is not None:
        watchdog_stop.set()
    watchdog_thread = getattr(server, "_watchdog_thread", None)
    if watchdog_thread is not None and watchdog_thread.is_alive():
        watchdog_thread.join(timeout=2)
    thread = getattr(server, "_health_thread", None)
    if thread is not None and thread.is_alive():
        server.shutdown()
        thread.join(timeout=5)
    server.server_close()


def keep_alive() -> None:
    """Start the health server (called by bot.py when PORT is set)."""
    start_server()


__all__ = ["beat", "health_snapshot", "keep_alive", "set_ready", "set_selftest", "start_server", "stop_server"]

if __name__ == "__main__":
    keep_alive()
    threading.Event().wait()
