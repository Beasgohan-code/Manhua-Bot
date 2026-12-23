# Manhua Bot — for Render (Web Service, Docker deploy) and plain Docker alike.
#
# Set API_ID, API_HASH, BOT_TOKEN and OWNER_ID in the host's environment
# (never bake them into the image). On hosts with an ephemeral filesystem
# (Render's free tier), also set DATABASE_URL to a PostgreSQL address —
# otherwise everything is kept in /data, so mount a volume there.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    DATA_DIR=/data \
    PORT=8080

WORKDIR /app

# Download engines: ffmpeg (merge/HLS), aria2, wget2/wget, curl, axel.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg aria2 ca-certificates \
       wget2 wget curl axel \
    && rm -rf /var/lib/apt/lists/*

# Dependencies first, so code changes do not reinstall everything.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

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
