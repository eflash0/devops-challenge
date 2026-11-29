# syntax=docker/dockerfile:1

# Base image pinned by tag *and* digest: reproducible builds, and a base
# update shows up as a reviewable diff (Dependabot bumps the digest).

# ---- build stage: install dependencies into a self-contained virtualenv ----
FROM python:3.13-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS build

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# The venv gets no pip of its own: the system pip installs into it, so no package
# installer (and none of pip's vendored libraries) ends up in the runtime image.
RUN python -m venv --without-pip /opt/venv
WORKDIR /build

# Copy only the lock file first so the dependency layer is cached until it changes.
COPY requirements.txt .
RUN pip --python /opt/venv/bin/python install --no-cache-dir -r requirements.txt

# ---- runtime stage: no build tooling, no tests, no secrets, non-root ----
FROM python:3.13-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

ARG APP_VERSION=0.1.0

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080 \
    APP_ENV=production \
    APP_VERSION=${APP_VERSION}

# - Apply Debian security updates published since the base image was built
#   (the digest pin keeps the base reproducible; this keeps it patched).
# - Remove pip: not needed at runtime, and it vendors its own (vulnerable) libraries.
# - Fixed numeric UID/GID so Kubernetes runAsNonRoot can verify it.
# hadolint ignore=DL3005
RUN apt-get update \
 && apt-get upgrade -y --no-install-recommends \
 && rm -rf /var/lib/apt/lists/* \
 && python -m pip uninstall -y pip \
 && groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app --no-create-home --shell /usr/sbin/nologin app

WORKDIR /app
COPY --from=build /opt/venv /opt/venv
COPY gunicorn.conf.py ./
COPY app/ ./app/

USER 10001:10001
EXPOSE 8080

# For plain `docker run`/compose. Kubernetes ignores this and uses its own probes.
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.environ.get('PORT', '8080') + '/healthz', timeout=2)"]

# Exec form: gunicorn is PID 1 and receives SIGTERM directly for a graceful shutdown.
CMD ["gunicorn", "--config", "gunicorn.conf.py", "app.main:app"]
