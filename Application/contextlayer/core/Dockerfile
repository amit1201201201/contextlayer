# Context Helix — API and worker, one image.
#
# There was no Dockerfile. The service was deployable only by somebody who
# already knew that it needs a Python 3.11+ interpreter, that migrations run
# separately from the app, that the worker is a SECOND process rather than a
# thread, and that the document stack is an optional extra whose absence turns
# every PDF into a catalogued-but-unread file. None of that was written down
# anywhere a deployment could execute.
#
# ONE IMAGE, TWO ENTRYPOINTS. The API and the worker share every line of code
# and must share a build, or a deploy can put a worker running one version of
# `compile_stages` beside an API running another — and the failure of that is
# not a crash, it is two components disagreeing about what a build produced.
#
#   docker build -t helix-core .
#   docker run --rm helix-core migrate            # alembic upgrade head
#   docker run -p 8000:8000 helix-core api        # the service
#   docker run helix-core worker                  # the job/Pulse runtime
#
# BUILD ARGUMENTS
#   EXTRAS   which optional dependency groups to install. Defaults to the
#            document + graph stacks, because a deployment WITHOUT them
#            silently degrades: files are catalogued and never read. Set to
#            an empty string for a metadata-only deployment that reads
#            relational sources alone.

FROM python:3.12-slim AS base

# `PYTHONUNBUFFERED` so logs appear as they happen rather than when a buffer
# fills — a build that narrates its stages is useless if the narration arrives
# after the build ends.
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# `libpq5` for psycopg. The rest is what the document stack links against:
# `libgl1`/`libglib2.0-0` are pulled in by the layout model's image handling,
# and their absence surfaces as an ImportError from inside a conversion rather
# than at install time.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
        libpq5 \
        libgl1 \
        libglib2.0-0 \
        curl \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# ---------------------------------------------------------------------------
#  Dependencies first, as their own layer.
#
#  Copying the whole tree before installing would invalidate the dependency
#  layer on every source edit, which turns a one-second rebuild into a
#  several-minute one — and the document stack is a large download.
# ---------------------------------------------------------------------------
ARG EXTRAS="connectors,graph,semantic"
COPY pyproject.toml ./
COPY app/__init__.py app/__init__.py
RUN python -m pip install --upgrade pip \
 && if [ -n "$EXTRAS" ]; then \
        pip install ".[${EXTRAS}]"; \
    else \
        pip install "."; \
    fi

COPY . .

# Reinstalled so the package metadata matches the copied source. Cheap: every
# dependency is already resolved and present from the layer above.
RUN pip install --no-deps -e .

# ---------------------------------------------------------------------------
#  NOT ROOT.
#
#  The `fs` object-store backend writes under the working tree, so the runtime
#  user must own it — and a container that writes releases as root leaves
#  artefacts a later non-root run cannot read.
# ---------------------------------------------------------------------------
RUN useradd --create-home --uid 10001 helix \
 && mkdir -p /app/var/objects \
 && chown -R helix:helix /app/var
USER helix

# 8100, not 8000. This image and deploy/ports.yaml disagreed: the registry (and
# the frontend proxy, and scripts/run_local.py) have always said 8100, while
# this file said 8000 and was self-consistent enough that nothing caught it.
# The registry is the authority — it is the file CI checks EXPOSE against.
ENV HELIX_APP_ENV=prod \
    HELIX_OBJECT_STORE_ROOT=/app/var/objects \
    PORT=8100

EXPOSE 8100

# The API answers `/health` without touching the database, so this reports
# whether the PROCESS is up. Database reachability is a separate question with
# a separate answer — conflating them makes a restart loop out of a slow
# migration.
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD curl -fsS "http://127.0.0.1:${PORT}/health" || exit 1

COPY --chown=helix:helix docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]
CMD ["api"]
