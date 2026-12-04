# Platform Control Plane — port 8007 (deploy/ports.yaml, 80xx band).
#
# Deliberately NOT modelled on AgentCore's runtime, which decision 002 records
# as unreproducible: the only uvicorn.run in that codebase binds 127.0.0.1 with
# reload=True inside an `if __name__ == "__main__"` block that a container CMD
# bypasses entirely — and reload=True silently disables the workers argument.
#
# So: bind 0.0.0.0 (127.0.0.1 is unreachable from nginx or a health probe
# inside a container), no reload, and worker count from the environment rather
# than from cpu_count() — under a container CPU limit cpu_count() reports the
# HOST's cores, so (cpu_count()*2)+1 on a 64-core node is 129 workers in a
# 1-vCPU container.

FROM python:3.12-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

RUN apt-get update \
 && apt-get install -y --no-install-recommends curl \
 && rm -rf /var/lib/apt/lists/*

# INSTALL FROM pyproject.toml, NOT FROM A SECOND LIST.
#
# This used to COPY pyproject.toml and then pip install a hardcoded set that
# duplicated it -- so the file was copied in and never read, and the two lists
# drifted the moment Sprint 1 landed. app/api/identity.py imports `jwt` and
# `cryptography`; main.py imports that router; neither package was in either
# list, so the built image raised ModuleNotFoundError on startup and all three
# health probes were unreachable. Nothing caught it because the tests run in a
# developer environment where PyJWT is already present.
#
# One list now. `pip install .` reads the dependencies that are actually
# declared, so this cannot drift again -- a new import must be declared to run
# locally, and declaring it is what puts it in the image.
COPY pyproject.toml ./
COPY app ./app
RUN pip install --no-cache-dir . "uvicorn[standard]>=0.30" "asyncpg>=0.29"

COPY alembic ./alembic
COPY alembic.ini ./
COPY contract ./contract

# Non-root. The control plane holds the only copy of every identity in the
# platform; it does not need to be able to write to its own image.
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin platform \
 && chown -R platform:platform /app
USER platform

EXPOSE 8007

# Liveness only. /readyz touches the database and is the readiness probe; using
# it here would kill the pod during a database outage and restart it into the
# same outage.
HEALTHCHECK --interval=15s --timeout=3s --start-period=10s --retries=3 \
  CMD curl -fsS http://127.0.0.1:8007/healthz || exit 1

# --factory is NOT used: app is a module-level instance, not a factory.
# WEB_CONCURRENCY is read by uvicorn directly and defaults to 1.
CMD ["uvicorn", "app.main:app", \
     "--host", "0.0.0.0", \
     "--port", "8007", \
     "--no-server-header", \
     "--proxy-headers", \
     "--forwarded-allow-ips", "*"]
