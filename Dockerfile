# syntax=docker/dockerfile:1
#
# SpindleSage: one multi-stage image with two targets.
#
#   docker compose build                  -> target "api" (default, last stage)
#   docker compose --profile camera build -> also target "camera" (adds only the camera extra)
#
# Advisory only: nothing in this image can send a command to a machine.
# No secrets, keys, databases or datasets are copied in. Settings come from the
# environment at run time (compose reads .env); never pass secrets as build args.
#
# Base images are pinned to exact tags. Pin them to digests (name:tag@sha256:...)
# before publishing an image.

ARG PYTHON_IMAGE=python:3.12.13-slim-trixie
ARG NODE_IMAGE=node:24.14.1-trixie-slim
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.11.19

# -- uv binary only ------------------------------------------------------------
FROM ${UV_IMAGE} AS uv

# -- dashboard: build the static files with Node ---------------------------------
FROM ${NODE_IMAGE} AS dashboard
WORKDIR /src/apps/dashboard
COPY apps/dashboard/package.json apps/dashboard/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY apps/dashboard/ ./
RUN npm run build

# -- Python packages from uv.lock, without the dev group -----------------------
FROM ${PYTHON_IMAGE} AS python-build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_NO_CACHE=1
WORKDIR /app
COPY pyproject.toml uv.lock .python-version ./

FROM python-build AS deps-api
# oidc: PyJWT for optional company sign-in; it does nothing until SPINDLESAGE_OIDC_ISSUER is set.
RUN uv sync --frozen --no-dev --no-install-project --extra openai --extra oidc

FROM python-build AS deps-camera
RUN uv sync --frozen --no-dev --no-install-project --extra camera

# -- shared runtime: non-root user, code, one data volume ----------------------
FROM ${PYTHON_IMAGE} AS runtime
# libgomp1: OpenMP runtime that xgboost needs on slim images.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system --gid 10001 spindlesage \
    && useradd --system --uid 10001 --gid 10001 --no-create-home \
       --home-dir /nonexistent --shell /usr/sbin/nologin spindlesage \
    && mkdir -p /data /checks \
    && chown 10001:10001 /data /checks
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp \
    SPINDLESAGE_DATA_DIR=/data
# The code reads knowledge/, datasets/fixtures/ and apps/dashboard/dist/ relative to /app.
WORKDIR /app
COPY LICENSE ./
COPY apps/__init__.py apps/
COPY apps/api/ apps/api/
COPY core/ core/
COPY integrations/ integrations/
COPY intelligence/ intelligence/
COPY knowledge/ knowledge/
COPY datasets/fixtures/ datasets/fixtures/
# The root file system is read-only at run time, so compile the code now.
RUN python -m compileall -q apps core integrations intelligence
# Database and API key hashes live here: mount one volume at /data.
VOLUME ["/data"]

# -- camera watcher (target "camera") -------------------------------------------
FROM runtime AS camera
COPY --from=deps-camera /opt/venv /opt/venv
USER 10001:10001
# No HTTP server here, so no health check.
HEALTHCHECK NONE
ENTRYPOINT ["python", "-m", "integrations.camera"]
CMD ["--help"]

# -- API and dashboard (target "api", the default) ------------------------------
FROM runtime AS api
COPY --from=deps-api /opt/venv /opt/venv
COPY --from=dashboard /src/apps/dashboard/dist/ apps/dashboard/dist/
USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=90s --retries=3 \
    CMD ["python", "-c", "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4).status == 200 else 1)"]
# 0.0.0.0 inside the container only; compose publishes the port on 127.0.0.1.
CMD ["python", "-m", "apps.api", "--host", "0.0.0.0", "--port", "8000"]
