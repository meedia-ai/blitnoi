# An image with Blitnoï installed, to build apps' images FROM (docs/deploy.md).
# This builds its wheel from this checkout, the Rust extension and the
# frontend built from Streamlit's sources, then installs it in a slim Python
# image. From the repository's root:
#
#     docker build -f scripts/docker/Dockerfile -t blitnoi .
#
# The build fetches Streamlit's source archive pinned in frontend/SOURCE,
# checked against its digest, and the frontend's packages with yarn.

# The Node release frontend/SOURCE names: scripts/build-session-frontend.py
# refuses another.
ARG NODE_VERSION=24.21.0

FROM node:${NODE_VERSION}-trixie-slim AS frontend
RUN apt-get update \
    && apt-get install --no-install-recommends -y ca-certificates patch python3 \
    && rm -rf /var/lib/apt/lists/*
ENV COREPACK_ENABLE_DOWNLOAD_PROMPT=0
WORKDIR /src
COPY . .
RUN python3 scripts/build-session-frontend.py --source-dir /tmp/upstream \
        --output /frontend

FROM rust:1-trixie AS build
RUN apt-get update \
    && apt-get install --no-install-recommends -y python3 python3-pip python3-venv \
    && rm -rf /var/lib/apt/lists/*
RUN python3 -m venv /venv && /venv/bin/pip install --no-cache-dir "maturin>=1.9,<2.0"
WORKDIR /src
COPY . .
# The frontend goes in the package as the wheel serves it
# (scripts/build-wheel.py does the same, with the launcher of
# `blitnoi bundle`, which a server does not need).
COPY --from=frontend /frontend python/blitnoi/_frontend_session
RUN /venv/bin/maturin build --release --compatibility off \
        --interpreter /venv/bin/python --out /wheels

FROM python:3.13-slim-trixie
COPY --from=build /wheels /wheels
# With the `fast` extra, orjson, which this Python takes.
RUN pip install --no-cache-dir "$(echo /wheels/*.whl)[fast]" && rm -rf /wheels
# Blitnoï runs as a user of its own, never as root.
RUN useradd --create-home --uid 10001 blitnoi
USER blitnoi
WORKDIR /app
ENV PYTHONUNBUFFERED=1 \
    STREAMLIT_SERVER_HEADLESS=true \
    STREAMLIT_SERVER_ADDRESS=0.0.0.0 \
    STREAMLIT_SERVER_PORT=8501 \
    STREAMLIT_BROWSER_GATHER_USAGE_STATS=false
EXPOSE 8501
# The health check follows the port and the base path the environment gives;
# set them there, not only in config.toml, for it to find the server.
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
    CMD python -c "import os, urllib.request; base = os.environ.get('STREAMLIT_SERVER_BASE_URL_PATH', '').strip('/'); port = os.environ.get('STREAMLIT_SERVER_PORT', '8501'); urllib.request.urlopen(f'http://127.0.0.1:{port}/' + (base + '/' if base else '') + '_stcore/health', timeout=4)"
