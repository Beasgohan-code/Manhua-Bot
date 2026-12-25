"""System statistics for the /sys dashboard: disk, memory, CPU, process, network."""

from __future__ import annotations

import os
import platform
import socket
import time
from typing import Any

import config

_PROC_START = time.monotonic()
_net_last: tuple[float, int, int] | None = None
_net_speed: tuple[float, float] = (0.0, 0.0)


def human_bytes(value: float, binary: bool = False) -> str:
    """Bytes in a short human form (GB/TB, or GiB when binary=True)."""
    value = float(value or 0)
    step = 1024.0 if binary else 1000.0
    units = ("B", "KB", "MB", "GB", "TB", "PB")
    for unit in units:
        if abs(value) < step or unit == units[-1]:
            return f"{value:.2f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= step
    return f"{value:.2f} PB"


def human_speed(value: float) -> str:
    return human_bytes(max(0.0, value)) + "/s"


def human_duration(seconds: float) -> str:
    seconds = int(max(0, seconds))
    days, seconds = divmod(seconds, 86400)
    hours, seconds = divmod(seconds, 3600)
    minutes, seconds = divmod(seconds, 60)
    parts = []
    if days:
        parts.append(f"{days}d")
    if hours or days:
        parts.append(f"{hours}h")
    if minutes or hours or days:
        parts.append(f"{minutes}m")
    parts.append(f"{seconds}s")
    return " ".join(parts)


def _process_start() -> float:
    try:
        import psutil
        return psutil.Process().create_time()
    except Exception:
        return time.time() - _PROC_START


def _net_rates(now: float | None = None) -> tuple[float, float, int, int]:
    """(upload B/s, download B/s, total sent, total recv) using a cached sample."""
    global _net_last, _net_speed
    try:
        import psutil
        net = psutil.net_io_counters()
    except Exception:
        return 0.0, 0.0, 0, 0
    now = now or time.monotonic()
    sent, recv = int(net.bytes_sent), int(net.bytes_recv)
    if _net_last is not None:
        dt = now - _net_last[0]
        if dt >= 0.2:
            up = max(0.0, (sent - _net_last[1]) / dt)
            down = max(0.0, (recv - _net_last[2]) / dt)
            _net_speed = (up, down)
    _net_last = (now, sent, recv)
    return _net_speed[0], _net_speed[1], sent, recv


def _os_name() -> tuple[str, str]:
    system = platform.system() or "Unknown"
    try:
        if system == "Linux":
            data = {}
            with open("/etc/os-release", encoding="utf-8") as fh:
                for line in fh:
                    if "=" in line:
                        key, _, value = line.strip().partition("=")
                        data[key] = value.strip('"')
            pretty = data.get("PRETTY_NAME") or data.get("NAME") or ""
            version = platform.release()
            if pretty:
                return f"{pretty} ({system})", f"{version}"
    except OSError:
        pass
    return f"{system} {platform.release()}".strip(), platform.version() or platform.release()


def collect() -> dict[str, Any]:
    """All numbers for the /sys page. Never raises: missing parts become None."""
    info: dict[str, Any] = {
        "disk": None, "memory": None, "cpu": None, "process": None, "network": None,
        "system": None, "limit_mb": config.MEMORY_LIMIT,
    }
    now = time.monotonic()
    try:
        from . import memguard as _memguard
        info["memguard_peak_share"] = _memguard.stats().get("peak_share") or 0.0
    except Exception:
        info["memguard_peak_share"] = 0.0
    try:
        import psutil
    except Exception:
        return info

    try:
        disk = psutil.disk_usage(config.DATA_DIR if config.DATA_DIR.exists() else "/")
        info["disk"] = {
            "total": disk.total, "used": disk.used, "free": disk.free,
            "percent": round(disk.percent, 1),
        }
    except Exception:
        pass

    try:
        mem = psutil.virtual_memory()
        info["memory"] = {
            "total": mem.total, "used": mem.used, "free": mem.available,
            "percent": round(mem.percent, 1),
            "cache": getattr(mem, "cached", 0) or 0,
            "buffers": getattr(mem, "buffers", 0) or 0,
        }
    except Exception:
        pass

    try:
        cpu_percent = psutil.cpu_percent(interval=None)
        cores = psutil.cpu_count(logical=True) or 1
        physical = psutil.cpu_count(logical=False) or cores
        freq = None
        try:
            freq = psutil.cpu_freq()
        except Exception:
            pass
        load = None
        try:
            load = os.getloadavg()
        except (AttributeError, OSError):
            pass
        info["cpu"] = {
            "cores": cores, "physical": physical, "percent": round(float(cpu_percent), 1),
            "load": load, "mhz": round(freq.current, 0) if freq and freq.current else None,
        }
    except Exception:
        pass

    try:
        proc = psutil.Process()
        with proc.oneshot():
            rss = proc.memory_info().rss
            vms = proc.memory_info().vms
            proc_cpu = proc.cpu_percent(interval=None)
            threads = proc.num_threads()
            try:
                files = proc.num_fds() if hasattr(proc, "num_fds") else None
            except Exception:
                files = None
        try:  # ffmpeg/aria2 children count against the same host limit
            child_rss = sum(c.memory_info().rss for c in proc.children(recursive=True))
        except Exception:
            child_rss = 0
        info["process"] = {
            "pid": proc.pid, "rss": rss, "vms": vms, "cpu": round(float(proc_cpu), 1),
            "child_rss": child_rss, "used_rss": rss + child_rss,
            "threads": threads, "files": files,
            "share_pct": round(100.0 * (rss + child_rss) / (config.MEMORY_LIMIT * 1024 * 1024), 1)
            if config.MEMORY_LIMIT else 0.0,
            "uptime": max(0.0, time.time() - proc.create_time()),
        }
    except Exception:
        pass

    try:
        up_speed, down_speed, sent, recv = _net_rates(now)
        info["network"] = {
            "up_speed": up_speed, "down_speed": down_speed, "sent": sent, "recv": recv,
            "total": sent + recv,
        }
    except Exception:
        pass

    os_name, os_version = _os_name()
    try:
        import importlib.metadata as md
        wzgram_version = md.version("wzgram")
    except Exception:
        try:
            import wzgram
            wzgram_version = getattr(wzgram, "__version__", "?")
        except Exception:
            wzgram_version = "?"
    try:
        boot = psutil.boot_time()
        system_uptime = max(0.0, time.time() - boot)
    except Exception:
        system_uptime = None
    info["system"] = {
        "os": os_name, "os_version": os_version, "python": platform.python_version(),
        "wzgram": wzgram_version, "hostname": socket.gethostname(),
        "uptime": system_uptime,
    }
    return info


def _bar(percent: float, size: int = 10) -> str:
    share = max(0.0, min(1.0, (percent or 0) / 100))
    full = round(share * size)
    return "▰" * full + "▱" * (size - full)


def render(info: dict[str, Any], *, ping_ms: int | None = None, sites: int = 0, engines: int = 0,
           running: int = 0, queued: int = 0, users: int = 0) -> list[tuple[str, list[tuple[str, str]]]]:
    """Sections of (label, value) rows ready for ui.kv."""
    sections: list[tuple[str, list[tuple[str, str]]]] = []

    disk = info.get("disk")
    if disk:
        sections.append(("💾 Disk Storage", [
            ("Total", human_bytes(disk["total"])),
            ("Used", f"{human_bytes(disk['used'])} ({disk['percent']:.1f}%) {_bar(disk['percent'])}"),
            ("Free", human_bytes(disk["free"])),
        ]))

    mem = info.get("memory")
    if mem:
        sections.append(("🧠 RAM (Memory)", [
            ("Total", human_bytes(mem["total"])),
            ("Used", f"{human_bytes(mem['used'])} ({mem['percent']:.1f}%) {_bar(mem['percent'])}"),
            ("Cache", human_bytes(mem["cache"]) if mem["cache"] else None),
            ("Buffers", human_bytes(mem["buffers"]) if mem["buffers"] else None),
            ("Free", human_bytes(mem["free"])),
        ]))

    cpu = info.get("cpu")
    if cpu:
        rows = [("Cores", f"{cpu['cores']} logical · {cpu['physical']} physical"),
                ("Usage", f"{cpu['percent']:.1f}% {_bar(cpu['percent'])}")]
        if cpu.get("load"):
            rows.append(("Load avg", " · ".join(f"{x:.2f}" for x in cpu["load"])))
        if cpu.get("mhz"):
            rows.append(("Frequency", f"{cpu['mhz']:.0f} MHz"))
        sections.append(("⚡ CPU", rows))

    proc = info.get("process")
    if proc:
        limit = info.get("limit_mb") or 0
        rss_row = human_bytes(proc["rss"])
        used_rss = proc.get("used_rss") or proc["rss"]
        if limit:
            rss_row += f" ({used_rss / (limit * 1024 * 1024) * 100:.0f}% of {limit} MB limit, incl. tools)"
        rows = [
            ("PID", str(proc["pid"])),
            ("CPU", f"{proc['cpu']:.1f}%"),
            ("RAM (RSS)", rss_row),
            ("RAM (VMS)", human_bytes(proc["vms"])),
            ("Threads", str(proc["threads"])),
            ("Open files", str(proc["files"]) if proc.get("files") is not None else None),
            ("Process uptime", human_duration(proc["uptime"])),
        ]
        if proc.get("child_rss"):
            rows.insert(3, ("Download tools (children)", human_bytes(proc["child_rss"])))
            rows.insert(4, ("RAM total (bot + tools)", human_bytes(used_rss)))
        if info.get("memguard_peak_share"):
            rows.append(("Peak RAM since boot", f"{info['memguard_peak_share'] * 100:.0f}% of limit"))
        sections.append(("🔌 Bot Process", rows))

    net = info.get("network")
    if net:
        sections.append(("🌐 Network", [
            ("Upload speed", human_speed(net["up_speed"])),
            ("Download speed", human_speed(net["down_speed"])),
            ("Total I/O", f"↑ {human_bytes(net['sent'])} · ↓ {human_bytes(net['recv'])} "
                          f"({human_bytes(net['total'])})"),
        ]))

    sysinfo = info.get("system")
    if sysinfo:
        sections.append(("📟 System Info", [
            ("OS", sysinfo["os"]),
            ("OS Version", sysinfo["os_version"]),
            ("Python", sysinfo["python"]),
            ("Wzgram", sysinfo["wzgram"]),
            ("Host", sysinfo["hostname"]),
            ("System uptime", human_duration(sysinfo["uptime"]) if sysinfo.get("uptime") else None),
        ]))

    sections.append(("⏱️ Performance", [
        ("Current ping", f"{ping_ms} ms" if ping_ms is not None else "—"),
        ("Sites", f"{sites} sites · {engines} engines"),
        ("Queue", f"{running} running · {queued} waiting"),
        ("Users", str(users)),
    ]))
    return sections
