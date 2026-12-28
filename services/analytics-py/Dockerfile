# syntax=docker/dockerfile:1
# analytics-py: slim, non-root Python 3.12 image for Cloud Run (min-instances=0).
# Base images are pinned by digest; Dependabot updates the tag and the digest together.

# A stage of its own, because Dependabot reads FROM lines but not COPY --from.
FROM ghcr.io/astral-sh/uv:0.13.5@sha256:32a7bb39b496babbd997b0a39a4d66c126bdaf5661b302bf6f06abda8deca6ff AS uv

# ---------------------------------------------------------------------------- build stage
FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76 AS builder

COPY --from=uv /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv

WORKDIR /app

# Dependencies first (cached layer), resolved strictly from the committed lockfile.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY src ./src
RUN uv sync --frozen --no-dev --no-editable

# -------------------------------------------------------------------------- runtime stage
FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76 AS runtime

# Apply Debian security fixes not yet rolled into the base image, so the deploy.yml
# `trivy image` gate (HIGH/CRITICAL, fixed CVEs) passes.
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/*

# The official image ships the standard library without .pyc files and the non-root runtime cannot
# write them, so every cold start would recompile each stdlib module it imports.
RUN python -m compileall -q -j 0 -x site-packages /usr/local/lib/python3.12

RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --no-create-home --shell /usr/sbin/nologin app

WORKDIR /app

COPY --from=builder --chown=root:root /app/.venv /app/.venv
# Alembic assets: deploy.yml runs migrations from this image's code against DIRECT_DATABASE_URL.
COPY --chown=root:root alembic.ini ./
COPY --chown=root:root alembic ./alembic

ENV PATH="/app/.venv/bin:${PATH}" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080

USER 10001:10001
EXPOSE 8080

# Exec form: uvicorn is PID 1 and receives Cloud Run's SIGTERM for graceful shutdown.
# uvicorn access logs are plain text: request logs come from the JSON trace middleware instead.
CMD ["uvicorn", "spawnops_analytics.main:app", "--host", "0.0.0.0", "--port", "8080", \
     "--no-server-header", "--no-access-log", "--log-level", "warning"]
