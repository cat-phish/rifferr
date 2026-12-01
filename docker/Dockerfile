# syntax=docker/dockerfile:1
# Rifferr image (F-PACKAGING PACKAGING-7 to -12). Build from the repository root:
#   docker build -f docker/Dockerfile -t rifferr .

# -- frontend ---------------------------------------------------------------------------
FROM node:22-trixie-slim AS frontend
WORKDIR /src/frontend
RUN corepack enable
COPY frontend/package.json frontend/pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile
COPY frontend/ ./
RUN pnpm build && pnpm licenses list --prod --json > /licenses.json

# -- wheel ------------------------------------------------------------------------------
FROM python:3.12-slim-trixie AS wheel
COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /usr/local/bin/uv
ENV UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /src
COPY README.md ./
COPY backend/ backend/
COPY scripts/build_release.py scripts/
COPY --from=frontend /src/frontend/dist /frontend-dist
COPY --from=frontend /licenses.json /licenses.json
ARG VERSION=""
RUN python3 scripts/build_release.py ${VERSION:+--version "$VERSION"} \
        --frontend-dist /frontend-dist --frontend-licenses /licenses.json \
 && cd backend \
 && uv export --frozen --no-dev --extra plugins --no-emit-project --no-header \
        > dist/requirements.txt

# -- runtime ----------------------------------------------------------------------------
FROM python:3.12-slim-trixie
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg libchromaprint-tools tini \
 && rm -rf /var/lib/apt/lists/*
COPY --from=wheel /src/backend/dist/ /tmp/dist/
RUN python3 -m venv /opt/rifferr \
 && /opt/rifferr/bin/pip install --no-cache-dir --disable-pip-version-check \
        --require-hashes -r /tmp/dist/requirements.txt \
 && /opt/rifferr/bin/pip install --no-cache-dir --disable-pip-version-check --no-deps \
        /tmp/dist/rifferr-*.whl \
 && mkdir -p /usr/share/doc/rifferr \
 && cp "$(/opt/rifferr/bin/python -c 'import rifferr, pathlib; print(pathlib.Path(rifferr.__file__).parent)')"/LICENSES.md \
        /usr/share/doc/rifferr/ \
 && rm -rf /tmp/dist \
 && mkdir -p /config /music
COPY docker/entrypoint.sh /usr/local/bin/entrypoint.sh
COPY docker/rifferr.sh /usr/local/bin/rifferr
COPY docker/ids.sh /usr/local/lib/rifferr/ids.sh
ENV RIFFERR_CONFIG_DIR=/config \
    HOME=/config \
    UMASK=022 \
    PYTHONUNBUFFERED=1
VOLUME ["/config", "/music"]
EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD ["/opt/rifferr/bin/python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/healthz', timeout=4)"]
STOPSIGNAL SIGTERM
ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/entrypoint.sh"]
CMD ["serve", "--host", "0.0.0.0", "--port", "8765", "--no-browser", "--await-password"]
