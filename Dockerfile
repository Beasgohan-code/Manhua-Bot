# Manhua Bot — for Render (Web Service, Docker deploy) and plain Docker alike.
#
# Set API_ID, API_HASH, BOT_TOKEN and OWNER_ID in the host's environment
# (never bake them into the image). On hosts with an ephemeral filesystem
# (Render's free tier), also set DATABASE_URL to a PostgreSQL address —
# otherwise everything is kept in /data, so mount a volume there.
FROM python:3.12-slim

# MALLOC_*: keep glibc from hoarding freed image buffers - large blocks go
# straight back to the OS instead of sitting in arena free lists.
ENV PYTHONUNBUFFERED=1 \
    PYTHONMALLOC=malloc \
    PIP_NO_CACHE_DIR=1 \
    DATA_DIR=/data \
    PORT=8080 \
    MALLOC_ARENA_MAX=2 \
    MALLOC_MMAP_THRESHOLD_=262144 \
    MALLOC_TRIM_THRESHOLD_=65536

WORKDIR /app

# Download engines: ffmpeg (merge/HLS), aria2, wget2/wget, curl, axel.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg aria2 ca-certificates \
       wget2 wget curl axel unzip \
    && rm -rf /var/lib/apt/lists/*

# Vendored downloader binary (optional; see binary/README.md). Copied in
# early so the install step below can prefer it over the GitHub API fetch.
COPY binary/ /tmp/vendored-bin/

# Optional extra engines (best-effort: a failed download never breaks the build,
# but the build log says so). N_m3u8DL-RE comes from the vendored binary/ copy
# when present, else the latest release via the GitHub API. Latest-release
# linux/amd64 assets via the GitHub
# API: lux ships Linux_x86_64.tar.gz; N_m3u8DL-RE ships linux-x64.tar.gz since
# v0.6 (the old .zip pattern matched nothing and the engine silently vanished).
RUN (url=$(curl -fsSL https://api.github.com/repos/iawia002/lux/releases/latest \
        | grep -o '"browser_download_url": *"[^"]*Linux_x86_64[^"]*\.tar\.gz"' | head -n1 | cut -d'"' -f4); \
     if [ -n "$url" ]; then curl -fsSL "$url" -o /tmp/lux.tar.gz \
        && tar -xzf /tmp/lux.tar.gz -C /usr/local/bin lux && chmod +x /usr/local/bin/lux \
        && test -x /usr/local/bin/lux; fi) || echo "WARN: lux install failed, continuing without it"; \
    (if [ -f /tmp/vendored-bin/N_m3u8DL-RE ]; then install -m755 /tmp/vendored-bin/N_m3u8DL-RE /usr/local/bin/N_m3u8DL-RE \
        && echo "engine present: N_m3u8DL-RE (vendored binary)"; \
     else url=$(curl -fsSL https://api.github.com/repos/nilaoda/N_m3u8DL-RE/releases/latest \
        | grep -o '"browser_download_url": *"[^"]*linux-x64[^"]*\.tar\.gz"' | head -n1 | cut -d'"' -f4); \
        if [ -n "$url" ]; then curl -fsSL "$url" -o /tmp/nm3u8.tar.gz \
           && mkdir -p /tmp/nm3u8 && tar -xzf /tmp/nm3u8.tar.gz -C /tmp/nm3u8 \
           && bin=$(find /tmp/nm3u8 -name 'N_m3u8DL-RE' -type f | head -n1) \
           && { [ -n "$bin" ] || bin=$(find /tmp/nm3u8 -name 'N_m3u8DL-RE*' -type f | head -n1); } \
           && install -m755 "$bin" /usr/local/bin/N_m3u8DL-RE; fi; fi \
     && test -x /usr/local/bin/N_m3u8DL-RE) || echo "WARN: N_m3u8DL-RE install failed, continuing without it"; \
    for b in ffmpeg aria2c wget2 wget curl axel lux N_m3u8DL-RE; do \
        command -v "$b" >/dev/null 2>&1 && echo "engine present: $b" || echo "engine MISSING: $b"; \
    done; \
    rm -rf /tmp/lux.tar.gz /tmp/nm3u8.tar.gz /tmp/nm3u8

# Dependencies first, so code changes do not reinstall everything.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# The pip-installed engines must import, or /animeengines would show them missing.
RUN python -c "import yt_dlp, streamlink, you_get, gallery_dl; print('python engines present: yt-dlp, streamlink, you-get, gallery-dl')" \
    || echo "WARN: a python download engine is missing or broken"

COPY . .
# Pre-compiled bytecode: the first import in the container does not pay for parsing.
RUN python -m compileall -q bot.py config.py keep_alive.py manhua richgram sources Webs plugins models tools \
    && mkdir -p /data

# keep_alive.py listens on $PORT (Render injects its own value at runtime).
EXPOSE 8080
HEALTHCHECK --interval=60s --timeout=10s --start-period=30s --retries=3 \
    CMD python -c "import os,urllib.request;urllib.request.urlopen('http://127.0.0.1:'+os.environ.get('PORT','8080')+'/health',timeout=5)"

VOLUME ["/data"]
CMD ["python", "bot.py"]
