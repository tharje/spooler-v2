# The new frontend (web/, SvelteKit) is built here and served at /. Built
# on the build machine's own platform: the output is plain HTML/JS/CSS, the
# same for every image architecture, so arm64 doesn't need Node under QEMU.
FROM --platform=$BUILDPLATFORM node:22-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

FROM python:3.12-slim
WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends openssl \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir websockets==17.1 aiomqtt bcrypt pywebpush cryptography==50.0.2 fastapi==0.168.3 uvicorn==0.58.0 pydantic==2.14.4

# Glob rather than an explicit file list -- an explicit list silently drops
# new top-level modules when one is added and this file isn't updated to
# match (happened with backup.py and features.py: both shipped fine in dev,
# then crash-looped in the actual Docker image with ModuleNotFoundError since
# the old explicit COPY line never named them).
COPY *.py ./
COPY printers/ printers/
COPY plugins/ plugins/
COPY power/ power/
COPY notify/ notify/
COPY changelog.json ./
COPY --from=web /web/build web/build/

# Runtime data lives in /data (mounted as volume)
ENV DATA_DIR=/data
ENV PYTHONUNBUFFERED=1
# Which image this is (docker.yml passes it): an install on the old one is told where Spooler lives now.
ARG SPOOLER_IMAGE=
ENV SPOOLER_IMAGE=$SPOOLER_IMAGE
# Only beta.yml sets it (2.5.0+beta.<sha>), so a test image does not pass for the release (#293).
# Empty in a release image: the version is then changelog.json's.
ARG SPOOLER_VERSION=
ENV SPOOLER_VERSION=$SPOOLER_VERSION

EXPOSE 8080 8443 8765 8766

# No curl/wget in python:slim — use urllib so the check needs no extra package.
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python3 -c "import os, urllib.request; urllib.request.urlopen('http://localhost:' + os.environ.get('HTTP_PORT', '8080') + '/api/health', timeout=3)" || exit 1

CMD ["python3", "server.py"]
