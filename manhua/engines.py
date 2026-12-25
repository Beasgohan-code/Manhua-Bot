"""Pluggable download engines for anime mode.

Each engine is detected at runtime (binary or Python module). The downloader tries
them in a sensible order and reports which ones are available.

Engines: a built-in pure-Python parallel HLS engine, yt-dlp, Streamlink, FFmpeg,
stream-downloader (Rust HLS), N_m3u8DL-RE, aria2c, you-get, Lux, gallery-dl, Wget2,
wget, cURL, Axel and a resumable plain HTTP fallback (parallel ranges for big files). Desktop managers (Motrix, uGet, Persepolis, pyLoad, JDownloader)
are GUI/server apps that cannot run headless inside the bot container — and the
popular ones are aria2 front-ends anyway, which the aria2 engine here covers.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import signal
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable

import config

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


def _looks_like_error_page(path: Path) -> bool:
    """True when a 'downloaded' file is really an HTML/text/PDF error page.

    Plenty of CDNs answer a blocked or expired link with HTTP 200 and an HTML
    body; without this check that becomes a corrupt 'video.mp4' sent to users.
    """
    try:
        with open(path, "rb") as fh:
            head = fh.read(512)
    except OSError:
        return True
    stripped = head.lstrip(b"\xef\xbb\xbf \t\r\n")
    if stripped.startswith(b"<") or stripped.startswith(b"%PDF"):
        return True
    # tiny plain-text bodies ("404 Not Found", "Access denied", ...)
    return bool(re.match(rb"(?i)(404|403|401|500|502|503|access denied|not found|forbidden|error)\b",
                         stripped))


def _valid(path: Path) -> bool:
    return path.exists() and _size(path) > 1024 and not _looks_like_error_page(path)


def _discard(path: Path) -> None:
    """Remove a failed output plus its resume sidecar files."""
    for candidate in (path, Path(str(path) + ".aria2"), Path(str(path) + ".part"),
                      Path(str(path) + ".ytdl"), Path(str(path) + ".st")):
        try:
            candidate.unlink(missing_ok=True)
        except OSError:
            pass


def _ffprobe_json(path: Path) -> dict | None:
    """Raw ffprobe JSON for a file, or None when ffprobe is missing/fails."""
    exe = shutil.which("ffprobe")
    if not exe:
        return None
    try:
        proc = subprocess.run([exe, "-v", "error", "-show_entries",
                               "stream=codec_type:format=duration", "-of", "json", str(path)],
                              capture_output=True, timeout=30)
        if proc.returncode != 0:
            return None
        return json.loads(proc.stdout.decode("utf-8", "ignore") or "{}")
    except Exception:
        return None


def probe_media(path: Path) -> dict | None:
    """{'video': bool, 'duration': seconds|None} from ffprobe, else None.

    None means "unknown" (no ffprobe / unparseable file) and callers must
    accept the file — only positive evidence of a broken download counts:
    no video stream at all, or a duration under two seconds.
    """
    data = _ffprobe_json(Path(path))
    if not data:
        return None
    streams = data.get("streams") or []
    if not streams:
        return None
    duration = None
    candidates = [(data.get("format") or {}).get("duration")]
    candidates += [s.get("duration") for s in streams]
    for cand in candidates:
        try:
            duration = float(cand)
            break
        except (TypeError, ValueError):
            continue
    return {"video": any(s.get("codec_type") == "video" for s in streams),
            "duration": duration}


def _kill_group(proc: subprocess.Popen) -> None:
    """Terminate a whole process group (engines spawn children, e.g. ffmpeg)."""
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
    try:
        proc.wait(timeout=5)
        return
    except Exception:
        pass
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except Exception:
        pass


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
             progress: Progress | None = None, total: int = 0, keep_partial: bool = False) -> Path | None:
    """Run an external downloader command and watch the output file for progress.

    On timeout the whole process group is killed. A result only counts when it
    is a plausible media file (error pages are discarded); resumable engines
    may keep their partial file so a later retry of the same episode resumes.
    """
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                start_new_session=True)
    except Exception as exc:
        log.debug("%s spawn failed: %r", engine, exc)
        return None
    stop = threading.Event()
    watcher = _watch_file(out, total, stop, engine, progress)
    try:
        proc.wait(timeout=timeout)
    except Exception:
        _kill_group(proc)
    finally:
        stop.set()
        watcher.join(timeout=2)
    if _valid(out):
        _report(progress, engine=engine, done=_size(out), total=_size(out), pct=100.0, speed=0, eta=0)
        return out
    if not keep_partial or _looks_like_error_page(out):
        _discard(out)
    return None


def _run_quiet(cmd: list[str], timeout: int) -> None:
    """Run a fire-and-forget CLI (gallery-dl, lux) with a hard process-group stop."""
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                start_new_session=True)
    except Exception:
        return
    try:
        proc.wait(timeout=timeout)
    except Exception:
        _kill_group(proc)


def _find_output(folder: Path, before: set[Path]) -> Path | None:
    try:
        files = [p for p in folder.iterdir() if p.is_file() and p not in before
                 and p.suffix.lower() not in (".part", ".ytdl", ".jpg", ".png", ".webp", ".m3u8", ".tmp", ".aria2")]
    except OSError:
        return None
    valid = [p for p in files if _valid(p)]
    return max(valid, key=_size) if valid else None


def _content_length(url: str, headers: dict[str, str]) -> int:
    try:
        import requests
        reply = requests.head(url, headers=headers or {}, timeout=10, allow_redirects=True)
        return int(reply.headers.get("Content-Length") or 0)
    except Exception:
        return 0


# ------------------------------------------------------------------ engine implementations
def _impersonation_available() -> bool:
    """Browser impersonation needs curl_cffi (TLS/JA3 fingerprint); we ship it,
    but the retry is only attempted when it can actually work."""
    try:
        import curl_cffi  # noqa: F401
        return True
    except Exception:
        return False


def _impersonate_param():
    """yt-dlp impersonation target for the Python API: an ImpersonateTarget
    for any client (what --impersonate "" / generic:impersonate produce).
    Passing a bare True/str here crashes YoutubeDL init on modern yt-dlp."""
    try:
        from yt_dlp.networking.impersonate import ImpersonateTarget
        return ImpersonateTarget()
    except Exception:
        return True


def needs_impersonation(exc: BaseException) -> bool:
    """True when a yt-dlp failure is a Cloudflare-style anti-bot wall that
    browser impersonation can get past — yt-dlp's own error text names
    exactly this remedy ('try again with generic:impersonate')."""
    text = f"{type(exc).__name__} {exc}".lower()
    return "cloudflare" in text or "anti-bot" in text or "impersonate" in text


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

    def attempt(impersonate: bool) -> Path:
        options = dict(opts or {})
        options.setdefault("continuedl", True)      # resume .part files on retry
        options.setdefault("retries", 5)
        options.setdefault("fragment_retries", 5)
        options.setdefault("socket_timeout", 30)
        options.setdefault("concurrent_fragment_downloads", config.heavy_fragments(config.MEMORY_LIMIT))
        if "merge_output_format" not in options and shutil.which("ffmpeg"):
            options["merge_output_format"] = "mp4"  # sent files are MP4/MKV only
        if impersonate:
            options["impersonate"] = _impersonate_param()
        options["progress_hooks"] = [hook]
        with yt_dlp.YoutubeDL(options) as ydl:
            info = ydl.extract_info(url, download=True)
            if info and info.get("entries"):
                info = info["entries"][0]
            return Path(ydl.prepare_filename(info or {}))

    try:
        path = attempt(False)
    except Exception as exc:
        if (opts or {}).get("impersonate") or not needs_impersonation(exc) \
                or not _impersonation_available():
            raise
        log.info("yt-dlp hit an anti-bot wall for %s; retrying with browser impersonation", url)
        path = attempt(True)
    if _valid(path):
        _report(progress, engine="yt-dlp", done=_size(path), total=_size(path), pct=100.0, speed=0, eta=0)
        return path
    if path.exists() and _looks_like_error_page(path):
        _discard(path)
    return None


def run_streamlink(url: str, folder: Path, quality: str, headers: dict[str, str], progress=None) -> Path | None:
    exe = shutil.which("streamlink")
    if not exe:
        return None
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / "video.mp4"
    height = quality if str(quality).lower() not in ("best", "max", "auto") else "best"
    cmd = [exe, "--retry-streams", "3", "--http-header", *[f"{k}={v}" for k, v in (headers or {}).items()],
           "-o", str(out), "--force", url, str(height)]
    if str(height).isdigit():
        cmd[-1] = f"{height}p"
    return _run_cli(cmd, out, "streamlink", progress=progress, total=_content_length(url, headers))


def _hls_variant_url(url: str, headers: dict[str, str], quality: str) -> str:
    """Pick the variant of an HLS master playlist closest to the requested
    quality (ffmpeg alone grabs the first — usually the lowest — variant).
    Any failure returns the original URL."""
    if ".m3u8" not in url.lower():
        return url
    try:
        import requests
        reply = requests.get(url, headers=headers or {}, timeout=15)
        if reply.status_code != 200:
            return url
        text = reply.text
    except Exception:
        return url
    variants: list[tuple[int, int, str]] = []
    pending: tuple[int, int] | None = None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("#EXT-X-STREAM-INF:"):
            res = re.search(r"RESOLUTION=(\d+)x(\d+)", line)
            bw = re.search(r"BANDWIDTH=(\d+)", line)
            pending = (int(res.group(2)) if res else 0, int(bw.group(1)) if bw else 0)
        elif line and not line.startswith("#") and pending is not None:
            variants.append((pending[0], pending[1], line))
            pending = None
    if not variants:
        return url
    q = str(quality or "").strip().lower()
    target = 0
    if q not in ("best", "max", "auto", ""):
        digits = re.sub(r"\D", "", q)
        target = int(digits) if digits else 0
    if target:
        above = sorted(v for v in variants if v[0] >= target)
        pick = above[0] if above else max(variants, key=lambda v: (v[0], v[1]))
    else:
        pick = max(variants, key=lambda v: (v[0], v[1]))
    from urllib.parse import urljoin
    return urljoin(url, pick[2])


def _parse_master_variants(text: str) -> list[tuple[int, int, str]]:
    """(height, bandwidth, uri) per variant in an HLS master playlist."""
    variants: list[tuple[int, int, str]] = []
    pending: tuple[int, int] | None = None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("#EXT-X-STREAM-INF:"):
            res = re.search(r"RESOLUTION=(\d+)x(\d+)", line)
            bw = re.search(r"BANDWIDTH=(\d+)", line)
            pending = (int(res.group(2)) if res else 0, int(bw.group(1)) if bw else 0)
        elif line and not line.startswith("#") and pending is not None:
            variants.append((pending[0], pending[1], line))
            pending = None
    return variants


def _pick_variant(variants: list[tuple[int, int, str]], quality: str) -> tuple[int, int, str]:
    """Variant closest to the requested height (smallest at/above it, else the
    highest available; 'best' takes the highest)."""
    q = str(quality or "").strip().lower()
    target = 0
    if q not in ("best", "max", "auto", ""):
        digits = re.sub(r"\D", "", q)
        target = int(digits) if digits else 0
    if target:
        above = [v for v in variants if v[0] >= target]
        if above:
            return min(above, key=lambda v: (v[0], v[1]))
    return max(variants, key=lambda v: (v[0], v[1]))


def _parse_media_playlist(text: str, base_url: str):
    """(init_url|None, [(segment_url, key|None, media_sequence), ...])"""
    from urllib.parse import urljoin
    segments: list[tuple[str, dict | None, int]] = []
    init_url = None
    key: dict | None = None
    seq = 0
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("#EXT-X-MEDIA-SEQUENCE:"):
            try:
                seq = int(line.split(":", 1)[1])
            except ValueError:
                pass
        elif line.startswith("#EXT-X-MAP:"):
            m = re.search(r'URI="([^"]+)"', line)
            if m:
                init_url = urljoin(base_url, m.group(1))
        elif line.startswith("#EXT-X-KEY:"):
            if "METHOD=NONE" in line:
                key = None
            else:
                km = re.search(r'URI="([^"]+)"', line)
                ivm = re.search(r"IV=0x([0-9a-fA-F]+)", line)
                method = re.search(r"METHOD=([^,]+)", line)
                key = {"uri": urljoin(base_url, km.group(1)) if km else "",
                       "iv": bytes.fromhex(ivm.group(1)) if ivm else None,
                       "method": method.group(1).strip() if method else ""}
        elif not line.startswith("#"):
            segments.append((urljoin(base_url, line), key, seq))
            seq += 1
    return init_url, segments


def _hls_decrypt(data: bytes, key_bytes: bytes, iv: bytes) -> bytes | None:
    """AES-CBC decrypt one segment and strip PKCS7 padding (None on failure)."""
    try:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        dec = Cipher(algorithms.AES(key_bytes), modes.CBC(iv)).decryptor()
        out = dec.update(data) + dec.finalize()
    except Exception:
        return None
    if out:
        pad = out[-1]
        if 1 <= pad <= 16 and out[-pad:] == bytes([pad]) * pad:
            out = out[:-pad]
    return out


def run_native_hls(url: str, folder: Path, quality: str, headers: dict[str, str], progress=None) -> Path | None:
    """Pure-Python HLS engine: picks the playlist variant closest to the
    requested quality, then downloads segments in parallel with retries and
    AES-128 decryption when needed. Needs no external binaries, so direct
    .m3u8 links work even on a bare container."""
    from concurrent.futures import ThreadPoolExecutor
    from urllib.parse import urljoin

    import requests

    if ".m3u8" not in url.lower():
        return None
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / "video.mp4"

    def fetch_text(target: str) -> str | None:
        try:
            reply = requests.get(target, headers=headers or {}, timeout=30)
            if reply.status_code != 200:
                return None
            return reply.text
        except Exception as exc:
            log.debug("native-hls fetch %s failed: %r", target, exc)
            return None

    text = fetch_text(url)
    if text is None or not text.lstrip().startswith("#EXTM3U"):
        return None
    playlist_url = url
    for _hop in range(2):  # master -> variant (one extra hop for nested masters)
        variants = _parse_master_variants(text)
        if not variants:
            break
        playlist_url = urljoin(playlist_url, _pick_variant(variants, quality)[2])
        text = fetch_text(playlist_url)
        if text is None:
            return None
    init_url, segments = _parse_media_playlist(text, playlist_url)
    if not segments or len(segments) > 20000:
        return None
    if any((k or {}).get("method") not in (None, "AES-128") for _u, k, _s in segments):
        return None  # SAMPLE-AES and friends: leave to ffmpeg/yt-dlp

    part_paths = [folder / f"video.hls{i}.tmp" for i in range(len(segments))]
    for p in part_paths:
        p.unlink(missing_ok=True)
    keys_cache: dict[str, bytes] = {}
    key_lock = threading.Lock()
    done_count = [0]
    done_bytes = [0]
    started = time.monotonic()
    total_segments = len(segments)

    def key_bytes_for(key: dict) -> bytes | None:
        uri = key.get("uri") or ""
        if not uri:
            return None
        with key_lock:
            if uri in keys_cache:
                return keys_cache[uri]
        try:
            reply = requests.get(uri, headers=headers or {}, timeout=30)
            if reply.status_code != 200:
                return None
            kb = reply.content
        except Exception:
            return None
        with key_lock:
            keys_cache[uri] = kb
        return kb

    def fetch_segment(idx: int) -> None:
        seg_url, key, seq = segments[idx]
        data = None
        for attempt in range(3):
            try:
                reply = requests.get(seg_url, headers=headers or {}, timeout=60)
                if reply.status_code == 200 and reply.content:
                    data = reply.content
                    break
            except Exception:
                pass
            if attempt < 2:
                time.sleep(0.5 * (attempt + 1))
        if data is None:
            raise ValueError(f"segment {idx} failed after retries")
        if key:
            kb = key_bytes_for(key)
            if not kb:
                raise ValueError("hls key fetch failed")
            iv = key.get("iv")
            if iv is None:
                iv = int(seq).to_bytes(16, "big")  # IV defaults to media sequence
            plain = _hls_decrypt(data, kb, iv)
            if plain is None:
                raise ValueError("hls decrypt failed")
            data = plain
        part_paths[idx].write_bytes(data)
        with key_lock:
            done_count[0] += 1
            done_bytes[0] += len(data)
            done_n, done_b = done_count[0], done_bytes[0]
        elapsed = max(0.001, time.monotonic() - started)
        speed = done_b / elapsed
        eta = ((total_segments - done_n) / (done_n / elapsed)) if done_n else 0
        _report(progress, engine="native-hls", done=done_b, total=0,
                pct=done_n / total_segments * 100 if total_segments else 0.0,
                speed=speed, eta=eta)

    try:
        init_data = b""
        if init_url:
            reply = requests.get(init_url, headers=headers or {}, timeout=60)
            if reply.status_code != 200:
                return None
            init_data = reply.content
        with ThreadPoolExecutor(max_workers=6) as pool:
            futures = [pool.submit(fetch_segment, i) for i in range(total_segments)]
            for fut in futures:
                fut.result()  # first failure aborts the engine
    except Exception as exc:
        log.debug("native-hls failed for %s: %r", url, exc)
        for p in part_paths:
            p.unlink(missing_ok=True)
        _discard(out)
        return None
    with open(out, "wb") as fh:
        if init_data:
            fh.write(init_data)
        for p in part_paths:
            with open(p, "rb") as src:
                shutil.copyfileobj(src, fh, length=1024 * 1024)
    for p in part_paths:
        p.unlink(missing_ok=True)
    if _valid(out):
        _report(progress, engine="native-hls", done=_size(out), total=_size(out),
                pct=100.0, speed=0, eta=0)
        return out
    _discard(out)
    return None


def run_ffmpeg(url: str, folder: Path, quality: str, headers: dict[str, str], progress=None) -> Path | None:
    exe = shutil.which("ffmpeg")
    if not exe:
        return None
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / "video.mp4"
    url = _hls_variant_url(url, headers, quality)
    cmd = [exe, "-y", "-loglevel", "error"]
    if url.lower().startswith(("http://", "https://")):
        # ride out CDN hiccups instead of aborting the whole episode
        cmd += ["-rw_timeout", "15000000", "-reconnect", "1", "-reconnect_streamed", "1",
                "-reconnect_delay_max", "5"]
    cmd += ["-i", url, "-c", "copy", str(out)]
    if headers:
        cmd[cmd.index("-i"):cmd.index("-i")] = ["-headers", "".join(f"{k}: {v}\r\n" for k, v in headers.items())]
    return _run_cli(cmd, out, "ffmpeg", progress=progress)


def run_aria2(url: str, folder: Path, quality: str, headers: dict[str, str], progress=None) -> Path | None:
    exe = shutil.which("aria2c")
    if not exe:
        return None
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / "video.mp4"
    try:
        from . import memguard

        tight = memguard.tight()
    except Exception:
        tight = False
    conns = 2 if tight else config.aria2_conns(config.MEMORY_LIMIT)
    cmd = [exe, "-x", str(conns), "-s", str(conns), "-k", "1M", "-c", "--timeout=30", "--connect-timeout=10",
           "--retry-wait=5", "--console-log-level=warn",
           "--allow-overwrite=true", "--auto-file-renaming=false", "-o", out.name, "-d", str(folder),
           *_header_args(headers), url]
    return _run_cli(cmd, out, "aria2", progress=progress, total=_content_length(url, headers),
                    keep_partial=True)


def run_streamdownloader(url: str, folder: Path, quality: str, headers: dict[str, str], progress=None) -> Path | None:
    """Rust stream-downloader CLI for HLS/DASH playlists (auto-detected when installed)."""
    exe = shutil.which("stream-downloader")
    if not exe:
        return None
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / "video.mp4"
    for cmd in ([exe, "--input", url, "--output", str(out)],
                [exe, url, "-o", str(out)]):
        if _run_cli(cmd, out, "stream-downloader", progress=progress):
            return out
    return None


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
    _run_quiet([exe, "-d", str(folder), url], timeout=1200)
    return _find_output(folder, before)


def run_lux(url: str, folder: Path, quality: str, headers: dict[str, str], progress=None) -> Path | None:
    exe = shutil.which("lux")
    if not exe:
        return None
    folder.mkdir(parents=True, exist_ok=True)
    before = set(folder.iterdir())
    _run_quiet([exe, "-o", str(folder), url], timeout=1200)
    return _find_output(folder, before)


def run_nm3u8dl(url: str, folder: Path, quality: str, headers: dict[str, str], progress=None) -> Path | None:
    exe = shutil.which("N_m3u8DL-RE") or shutil.which("nm3u8dl-re")
    if not exe:
        return None
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / "video.mp4"
    cmd = [exe, url, "--save-dir", str(folder), "--save-name", "video", "--auto-select"]
    for key, value in (headers or {}).items():  # -H "Name: value", repeatable
        cmd += ["-H", f"{key}: {value}"]
    return _run_cli(cmd, out, "N_m3u8DL-RE", progress=progress)


def run_wget2(url: str, folder: Path, quality: str, headers: dict[str, str], progress=None) -> Path | None:
    exe = shutil.which("wget2")
    if not exe:
        return None
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / "video.mp4"
    cmd = [exe, "-q", "-c", "-t", "3", "--timeout=30", "-O", str(out), *_header_args(headers), url]
    return _run_cli(cmd, out, "wget2", progress=progress, total=_content_length(url, headers),
                    keep_partial=True)


def run_wget(url: str, folder: Path, quality: str, headers: dict[str, str], progress=None) -> Path | None:
    exe = shutil.which("wget")
    if not exe:
        return None
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / "video.mp4"
    cmd = [exe, "-q", "-c", "--tries=3", "--waitretry=5", "--timeout=30", "-O", str(out),
           *_header_args(headers), url]
    return _run_cli(cmd, out, "wget", progress=progress, total=_content_length(url, headers),
                    keep_partial=True)


def run_curl(url: str, folder: Path, quality: str, headers: dict[str, str], progress=None) -> Path | None:
    exe = shutil.which("curl")
    if not exe:
        return None
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / "video.mp4"
    # -f: HTTP errors must fail instead of being saved as a fake video.mp4; -C - resumes
    cmd = [exe, "-L", "-f", "-s", "-C", "-", "--retry", "3", "--retry-delay", "5",
           "--connect-timeout", "15", "-o", str(out), *_header_args(headers, "-H"), url]
    return _run_cli(cmd, out, "curl", progress=progress, total=_content_length(url, headers),
                    keep_partial=True)


def run_axel(url: str, folder: Path, quality: str, headers: dict[str, str], progress=None) -> Path | None:
    exe = shutil.which("axel")
    if not exe:
        return None
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / "video.mp4"
    cmd = [exe, "-n", "8", "-o", str(out), *_header_args(headers, "-H"), url]
    return _run_cli(cmd, out, "axel", progress=progress, total=_content_length(url, headers),
                    keep_partial=True)


def _range_total(url: str, headers: dict[str, str]) -> int:
    """Total size from a one-byte Range probe, or 0 when the server will not
    play along (no 206/Content-Range) — the caller then downloads sequentially."""
    try:
        import requests
        with requests.get(url, headers={**(headers or {}), "Range": "bytes=0-1"},
                          stream=True, timeout=30) as reply:
            if reply.status_code != 206:
                return 0
            m = re.search(r"/(\d+)$", reply.headers.get("Content-Range") or "")
            return int(m.group(1)) if m else 0
    except Exception as exc:
        log.debug("range probe failed for %s: %r", url, exc)
        return 0


def _parallel_download(url: str, folder: Path, out: Path, headers: dict[str, str],
                       progress=None, parts: int = 4) -> bool:
    """Download a large direct file over parallel byte ranges (4 connections),
    then concatenate. Returns False (cleaning up) on any failure so the plain
    resumable sequential path can take over."""
    import requests

    total = _range_total(url, headers)
    if total < 8 * 1024 * 1024:
        return False
    bounds: list[tuple[int, int]] = []
    step = (total + parts - 1) // parts
    for i in range(parts):
        start = i * step
        if start >= total:
            break
        bounds.append((start, min(total - 1, start + step - 1)))
    if len(bounds) < 2:
        return False
    part_paths = [folder / f"video.part{i}.tmp" for i in range(len(bounds))]
    for p in part_paths:
        p.unlink(missing_ok=True)
    done = [0]
    lock = threading.Lock()
    failed: list[Exception] = []
    started = time.monotonic()

    def worker(idx: int, begin: int, end: int) -> None:
        path = part_paths[idx]
        for attempt in range(3):
            try:
                req_headers = {**(headers or {}), "Range": f"bytes={begin}-{end}"}
                with requests.get(url, headers=req_headers, stream=True, timeout=60) as reply:
                    if reply.status_code != 206:
                        raise ValueError(f"range status {reply.status_code}")
                    got = 0
                    with open(path, "wb") as fh:
                        for chunk in reply.iter_content(chunk_size=256 * 1024):
                            if not chunk:
                                continue
                            fh.write(chunk)
                            got += len(chunk)
                            with lock:
                                done[0] += len(chunk)
                                current = done[0]
                            elapsed = max(0.001, time.monotonic() - started)
                            speed = current / elapsed
                            _report(progress, engine="http", done=current, total=total,
                                    pct=current / total * 100 if total else 0.0, speed=speed,
                                    eta=((total - current) / speed) if speed > 0 else 0)
                    if got == end - begin + 1:
                        return
                    raise ValueError(f"short range: {got} != {end - begin + 1}")
            except Exception as exc:
                if attempt == 2:
                    failed.append(exc)
                else:
                    time.sleep(1)

    threads = [threading.Thread(target=worker, args=(i, s, e), daemon=True)
               for i, (s, e) in enumerate(bounds)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if failed:
        for p in part_paths:
            p.unlink(missing_ok=True)
        return False
    with open(out, "wb") as dst:
        for p in part_paths:
            with open(p, "rb") as src:
                shutil.copyfileobj(src, dst, length=1024 * 1024)
    for p in part_paths:
        p.unlink(missing_ok=True)
    return _valid(out)


def run_http(url: str, folder: Path, quality: str, headers: dict[str, str], progress=None) -> Path | None:
    import requests

    folder.mkdir(parents=True, exist_ok=True)
    out = folder / "video.mp4"
    have = _size(out)
    if not have and _parallel_download(url, folder, out, headers, progress):
        return out  # fresh large file: parallel ranges beat one slow stream
    req_headers = dict(headers or {})
    if have:
        req_headers["Range"] = f"bytes={have}-"
    try:
        with requests.get(url, headers=req_headers, stream=True, timeout=30) as reply:
            if reply.status_code == 416 and have:
                # range past the end: the partial is already the whole file (or garbage)
                if _valid(out):
                    return out
                _discard(out)
                return None
            resumed = reply.status_code == 206 and have > 0
            if reply.status_code not in (200, 206):
                return None
            if not resumed:
                have = 0  # server ignored the Range header: start over
            total = have + int(reply.headers.get("Content-Length") or 0)
            done, grabbed, start = have, 0, time.monotonic()
            with open(out, "ab" if resumed else "wb") as fh:
                for chunk in reply.iter_content(chunk_size=256 * 1024):
                    if not chunk:
                        continue
                    fh.write(chunk)
                    done += len(chunk)
                    grabbed += len(chunk)
                    elapsed = max(0.001, time.monotonic() - start)
                    speed = grabbed / elapsed
                    pct = (done / total * 100) if total else 0.0
                    eta = ((total - done) / speed) if total and speed > 0 else 0
                    _report(progress, engine="http", done=done, total=total, pct=pct, speed=speed, eta=eta)
    except Exception as exc:
        log.debug("http engine failed: %r", exc)
        return None  # partial stays on disk so a retry resumes it
    if _valid(out):
        return out
    if _looks_like_error_page(out):
        _discard(out)
    return None


def _container(path: Path) -> str:
    """Sniff the real container from the header bytes (extensions lie)."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(16)
    except OSError:
        return "unknown"
    if len(head) >= 8 and head[4:8] == b"ftyp":
        return "mp4"
    if head.startswith(b"\x1a\x45\xdf\xa3"):
        return "ebml"   # mkv / webm
    if head.startswith(b"RIFF"):
        return "riff"   # avi / wav
    if head[:1] == b"\x47":
        return "ts"
    return "unknown"


def _convert_to_mp4(path: Path, allow_transcode: bool) -> Path | None:
    """ffmpeg-convert a file to a real .mp4 (copy first, transcode if allowed)."""
    exe = shutil.which("ffmpeg")
    if not exe:
        return None
    tmp = path.with_name(path.stem + ".fix.mp4")
    final = path.with_suffix(".mp4")
    for transcode in (False, True):
        if transcode and not allow_transcode:
            break
        cmd = [exe, "-y", "-v", "error", "-i", str(path)]
        if transcode:
            cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-c:a", "aac", "-b:a", "128k"]
        else:
            cmd += ["-c", "copy"]
        cmd += [str(tmp)]
        _run_quiet(cmd, timeout=1800)
        if _valid(tmp):
            tmp.replace(final)
            return final
        _discard(tmp)
    return None


def ensure_mp4_or_mkv(path: Path) -> Path | None:
    """Make a downloaded file sendable: users only ever receive MP4 or MKV.

    MP4 bytes keep/get a .mp4 name. Matroska/WebM bytes are remuxed to MP4
    when ffmpeg can do it with stream copy, otherwise honestly renamed .mkv
    (a full transcode of an episode is too slow for this host). Anything
    else (avi/ts/unknown) is converted with ffmpeg, transcoding if needed.
    Returns None (and deletes the file) when nothing playable was downloaded.
    """
    if not _valid(path):
        _discard(path)
        return None
    kind = _container(path)
    suffix = path.suffix.lower()
    if kind == "mp4":
        if suffix == ".mp4":
            return path
        target = path.with_suffix(".mp4")
        path.replace(target)
        return target
    if kind == "ebml":
        if suffix == ".mkv":
            return path
        converted = _convert_to_mp4(path, allow_transcode=False)
        if converted:
            _discard(path)
            return converted
        target = path.with_suffix(".mkv")
        path.replace(target)
        return target
    converted = _convert_to_mp4(path, allow_transcode=True)
    if converted:
        if converted != path:
            _discard(path)
        return converted
    if suffix != ".mkv":
        target = path.with_suffix(".mkv")
        path.replace(target)
        return target
    return path


def extract_thumbnail(video: Path, at: float = 10.0) -> Path | None:
    """Grab a small JPEG frame from a downloaded episode (for send_video's thumb)."""
    exe = shutil.which("ffmpeg")
    if not exe or not video.exists():
        return None
    thumb = video.with_name(video.stem + ".thumb.jpg")
    vf = "scale=min(640\\,iw):-2"
    attempts = [
        [exe, "-y", "-v", "error", "-ss", str(at), "-i", str(video),
         "-frames:v", "1", "-vf", vf, "-q:v", "3", str(thumb)],
        [exe, "-y", "-v", "error", "-i", str(video),
         "-frames:v", "1", "-vf", vf, "-q:v", "3", str(thumb)],
    ]
    for cmd in attempts:
        try:
            thumb.unlink(missing_ok=True)
        except OSError:
            pass
        _run_quiet(cmd, timeout=60)
        try:
            with open(thumb, "rb") as fh:
                magic = fh.read(2)
        except OSError:
            continue
        if magic == b"\xff\xd8" and _size(thumb) > 0:
            return thumb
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
    ("native-hls", "Native HLS (parallel)", run_native_hls, True),
    ("yt-dlp", "yt-dlp", run_ytdlp, True),
    ("streamlink", "Streamlink", run_streamlink, True),
    ("ffmpeg", "FFmpeg", run_ffmpeg, True),
    ("stream-downloader", "Stream Downloader", run_streamdownloader, True),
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
    if key in ("http", "native-hls"):
        return True  # pure-Python engines: always available
    if key == "aria2":
        return shutil.which("aria2c") is not None  # the binary is aria2c, not aria2
    if key == "N_m3u8DL-RE":
        return shutil.which("N_m3u8DL-RE") is not None or shutil.which("nm3u8dl-re") is not None
    return shutil.which(key) is not None


def available() -> list[tuple[str, str]]:
    return [(key, label) for key, label, _runner, _media in ENGINES if installed(key)]


# /animeengines shows engines in the order downloads actually try them:
# fast engines first, yt-dlp as the last stage for direct media, and the
# page-only engines (you-get/lux/gallery-dl) at the end.
_STATUS_ORDER = ["native-hls", "ffmpeg", "stream-downloader", "N_m3u8DL-RE",
                 "streamlink", "aria2", "wget2", "wget", "curl", "axel", "http",
                 "yt-dlp", "you-get", "lux", "gallery-dl"]


def status_rows() -> list[tuple[str, str]]:
    rank = {key: i for i, key in enumerate(_STATUS_ORDER)}
    rows = []
    for key, label, _runner, _media in sorted(
            ENGINES, key=lambda e: rank.get(e[0], len(_STATUS_ORDER))):
        if installed(key):
            rows.append((label, "✅ installed"))
        elif key == "stream-downloader":
            # no canonical binary exists; the built-in parallel HLS engine
            # covers exactly what it used to do
            rows.append((label, "— superseded by Native HLS"))
        else:
            rows.append((label, "❌ missing"))
    return rows
