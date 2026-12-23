"""Pluggable download engines for anime mode.

Each engine is detected at runtime (binary or Python module). The downloader tries
them in a sensible order and reports which ones are available.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable

log = logging.getLogger("engines")

Progress = Callable[[dict], None]


def _report(progress: Progress | None, **payload) -> None:
    if not progress:
        return
    try:
        progress(payload)
    except Exception:
        pass


def _size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _header_args(headers: dict[str, str], prefix: str = "--header=") -> list[str]:
    return [f"{prefix}{k}: {v}" for k, v in (headers or {}).items()]


def _watch_file(out: Path, total: int, stop: threading.Event, engine: str, progress: Progress | None) -> threading.Thread:
    def loop() -> None:
        last_size, last_t = _size(out), time.monotonic()
        while not stop.wait(1.0):
            size, now = _size(out), time.monotonic()
            dt = max(0.001, now - last_t)
            speed = max(0.0, (size - last_size) / dt)
            last_size, last_t = size, now
            pct = (size / total * 100) if total else 0.0
            eta = ((total - size) / speed) if total and speed > 0 else 0
            _report(progress, engine=engine, done=size, total=total, pct=pct, speed=speed, eta=eta)

    thread = threading.Thread(target=loop, daemon=True)
    thread.start()
    return thread


def _run_cli(cmd: list[str], out: Path, engine: str, timeout: int = 1800,
             progress: Progress | None = None, total: int = 0) -> Path | None:
    """Run an external downloader command and watch the output file for progress."""
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as exc:
        log.debug("%s spawn failed: %r", engine, exc)
        return None
    stop = threading.Event()
    watcher = _watch_file(out, total, stop, engine, progress)
    try:
        proc.wait(timeout=timeout)
    except Exception:
        proc.kill()
    finally:
        stop.set()
    if out.exists() and _size(out) > 1024:
        _report(progress, engine=engine, done=_size(out), total=_size(out), pct=100.0, speed=0, eta=0)
        return out
    return None


def _find_output(folder: Path, before: set[Path]) -> Path | None:
    try:
        files = [p for p in folder.iterdir() if p.is_file() and p not in before
                 and p.suffix.lower() not in (".part", ".ytdl", ".jpg", ".png", ".webp", ".m3u8", ".tmp")]
    except OSError:
        return None
    return max(files, key=_size) if files else None


def _content_length(url: str, headers: dict[str, str]) -> int:
    try:
        import requests
        reply = requests.head(url, headers=headers or {}, timeout=10, allow_redirects=True)
        return int(reply.headers.get("Content-Length") or 0)
    except Exception:
        return 0


# ------------------------------------------------------------------ engine implementations
def run_ytdlp(url: str, folder: Path, quality: str, headers: dict[str, str], progress=None,
              opts: dict | None = None) -> Path | None:
    import yt_dlp

    folder.mkdir(parents=True, exist_ok=True)

    def hook(data: dict) -> None:
        if data.get("status") == "downloading":
            done = data.get("downloaded_bytes") or 0
            total = data.get("total_bytes") or data.get("total_bytes_estimate") or 0
            pct = (done / total * 100) if total else 0.0
            _report(progress, engine="yt-dlp", done=done, total=total, pct=pct,
                    speed=data.get("speed") or 0, eta=data.get("eta") or 0)

    options = dict(opts or {})
    options["progress_hooks"] = [hook]
    with yt_dlp.YoutubeDL(options) as ydl:
        info = ydl.extract_info(url, download=True)
        if info and info.get("entries"):
            info = info["entries"][0]
        path = Path(ydl.prepare_filename(info or {}))
    if path.exists() and _size(path) > 1024:
        _report(progress, engine="yt-dlp", done=_size(path), total=_size(path), pct=100.0, speed=0, eta=0)
        return path
    return None


def run_streamlink(url: str, folder: Path, quality: str, headers: dict[str, str], progress=None) -> Path | None:
    exe = shutil.which("streamlink")
    if not exe:
        return None
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / "video.mp4"
    height = quality if str(quality).lower() not in ("best", "max", "auto") else "best"
    cmd = [exe, "--http-header", *[f"{k}={v}" for k, v in (headers or {}).items()],
           "-o", str(out), "--force", url, str(height)]
    if str(height).isdigit():
        cmd[-1] = f"{height}p"
    return _run_cli(cmd, out, "streamlink", progress=progress, total=_content_length(url, headers))


def run_ffmpeg(url: str, folder: Path, quality: str, headers: dict[str, str], progress=None) -> Path | None:
    exe = shutil.which("ffmpeg")
    if not exe:
        return None
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / "video.mp4"
    cmd = [exe, "-y", "-loglevel", "error", "-i", url, "-c", "copy", str(out)]
    if headers:
        cmd[cmd.index("-i"):cmd.index("-i")] = ["-headers", "".join(f"{k}: {v}\r\n" for k, v in headers.items())]
    return _run_cli(cmd, out, "ffmpeg", progress=progress)


def run_aria2(url: str, folder: Path, quality: str, headers: dict[str, str], progress=None) -> Path | None:
    exe = shutil.which("aria2c")
    if not exe:
        return None
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / "video.mp4"
    cmd = [exe, "-x", "8", "-s", "8", "-k", "1M", "--console-log-level=warn",
           "--allow-overwrite=true", "--auto-file-renaming=false", "-o", out.name, "-d", str(folder),
           *_header_args(headers), url]
    return _run_cli(cmd, out, "aria2", progress=progress, total=_content_length(url, headers))


def run_youget(url: str, folder: Path, quality: str, headers: dict[str, str], progress=None) -> Path | None:
    exe = shutil.which("you-get")
    if not exe:
        return None
    folder.mkdir(parents=True, exist_ok=True)
    before = set(folder.iterdir())
    cmd = [exe, "-o", str(folder), url]
    if _run_cli(cmd, folder / "video.mp4", "you-get", progress=progress, timeout=1800):
        return _find_output(folder, before)
    return _find_output(folder, before)


def run_gallerydl(url: str, folder: Path, quality: str, headers: dict[str, str], progress=None) -> Path | None:
    exe = shutil.which("gallery-dl")
    if not exe:
        return None
    folder.mkdir(parents=True, exist_ok=True)
    before = set(folder.iterdir())
    cmd = [exe, "-d", str(folder), url]
    try:
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1200)
    except Exception:
        pass
    return _find_output(folder, before)


def run_lux(url: str, folder: Path, quality: str, headers: dict[str, str], progress=None) -> Path | None:
    exe = shutil.which("lux")
    if not exe:
        return None
    folder.mkdir(parents=True, exist_ok=True)
    before = set(folder.iterdir())
    cmd = [exe, "-o", str(folder), url]
    try:
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1200)
    except Exception:
        pass
    return _find_output(folder, before)


def run_nm3u8dl(url: str, folder: Path, quality: str, headers: dict[str, str], progress=None) -> Path | None:
    exe = shutil.which("N_m3u8DL-RE") or shutil.which("nm3u8dl-re")
    if not exe:
        return None
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / "video.mp4"
    cmd = [exe, url, "--save-dir", str(folder), "--save-name", "video", "--auto-select"]
    return _run_cli(cmd, out, "N_m3u8DL-RE", progress=progress)


def run_wget2(url: str, folder: Path, quality: str, headers: dict[str, str], progress=None) -> Path | None:
    exe = shutil.which("wget2")
    if not exe:
        return None
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / "video.mp4"
    cmd = [exe, "-q", "-O", str(out), *_header_args(headers), url]
    return _run_cli(cmd, out, "wget2", progress=progress, total=_content_length(url, headers))


def run_wget(url: str, folder: Path, quality: str, headers: dict[str, str], progress=None) -> Path | None:
    exe = shutil.which("wget")
    if not exe:
        return None
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / "video.mp4"
    cmd = [exe, "-q", "-O", str(out), *_header_args(headers), url]
    return _run_cli(cmd, out, "wget", progress=progress, total=_content_length(url, headers))


def run_curl(url: str, folder: Path, quality: str, headers: dict[str, str], progress=None) -> Path | None:
    exe = shutil.which("curl")
    if not exe:
        return None
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / "video.mp4"
    cmd = [exe, "-L", "-s", "-o", str(out), *_header_args(headers, "-H"), url]
    return _run_cli(cmd, out, "curl", progress=progress, total=_content_length(url, headers))


def run_axel(url: str, folder: Path, quality: str, headers: dict[str, str], progress=None) -> Path | None:
    exe = shutil.which("axel")
    if not exe:
        return None
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / "video.mp4"
    cmd = [exe, "-n", "8", "-o", str(out), *_header_args(headers, "-H"), url]
    return _run_cli(cmd, out, "axel", progress=progress, total=_content_length(url, headers))


def run_http(url: str, folder: Path, quality: str, headers: dict[str, str], progress=None) -> Path | None:
    import requests

    folder.mkdir(parents=True, exist_ok=True)
    out = folder / "video.mp4"
    try:
        with requests.get(url, headers=headers or {}, stream=True, timeout=30) as reply:
            if reply.status_code != 200:
                return None
            total = int(reply.headers.get("Content-Length") or 0)
            done, start = 0, time.monotonic()
            with open(out, "wb") as fh:
                for chunk in reply.iter_content(chunk_size=256 * 1024):
                    if not chunk:
                        continue
                    fh.write(chunk)
                    done += len(chunk)
                    elapsed = max(0.001, time.monotonic() - start)
                    speed = done / elapsed
                    pct = (done / total * 100) if total else 0.0
                    eta = ((total - done) / speed) if total and speed > 0 else 0
                    _report(progress, engine="http", done=done, total=total, pct=pct, speed=speed, eta=eta)
        if out.exists() and _size(out) > 1024:
            return out
    except Exception as exc:
        log.debug("http engine failed: %r", exc)
    return None


# ------------------------------------------------------------------ registry
def _has_py(module: str) -> bool:
    try:
        __import__(module)
        return True
    except Exception:
        return False


ENGINES: list[tuple[str, str, object, bool]] = [
    # (key, label, runner, is_media_downloader)
    ("yt-dlp", "yt-dlp", run_ytdlp, True),
    ("streamlink", "Streamlink", run_streamlink, True),
    ("ffmpeg", "FFmpeg", run_ffmpeg, True),
    ("aria2", "aria2c", run_aria2, True),
    ("N_m3u8DL-RE", "N_m3u8DL-RE", run_nm3u8dl, True),
    ("you-get", "you-get", run_youget, True),
    ("lux", "Lux", run_lux, True),
    ("gallery-dl", "gallery-dl", run_gallerydl, False),
    ("wget2", "Wget2", run_wget2, True),
    ("wget", "wget", run_wget, True),
    ("curl", "cURL", run_curl, True),
    ("axel", "Axel", run_axel, True),
    ("http", "HTTP (Python)", run_http, True),
]


def installed(key: str) -> bool:
    if key == "yt-dlp":
        return _has_py("yt_dlp")
    if key == "streamlink":
        return shutil.which("streamlink") is not None or _has_py("streamlink")
    if key == "you-get":
        return shutil.which("you-get") is not None or _has_py("you_get")
    if key == "gallery-dl":
        return shutil.which("gallery-dl") is not None or _has_py("gallery_dl")
    if key == "http":
        return True
    if key == "N_m3u8DL-RE":
        return shutil.which("N_m3u8DL-RE") is not None or shutil.which("nm3u8dl-re") is not None
    return shutil.which(key) is not None


def available() -> list[tuple[str, str]]:
    return [(key, label) for key, label, _runner, _media in ENGINES if installed(key)]


def status_rows() -> list[tuple[str, str]]:
    return [(label, "✅ installed" if installed(key) else "❌ missing")
            for key, label, _runner, _media in ENGINES]
