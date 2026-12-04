#!/bin/sh
# One image, several roles. The role is the first argument.
#
# Written as a script rather than three CMD variants because two of them have a
# precondition worth enforcing in one place: the API and the worker both need
# the schema to be at head, and a worker that starts against an old schema does
# not fail loudly — it claims jobs and writes rows into columns that moved.
set -eu

role="${1:-api}"
shift 2>/dev/null || true

wait_for_db() {
    # The database is a separate container and starts on its own schedule.
    # Without this the first deploy of a stack is a restart loop that looks
    # like a broken image.
    if [ -z "${HELIX_DATABASE_URL:-}" ]; then
        echo "HELIX_DATABASE_URL is not set." >&2
        exit 78   # EX_CONFIG — a configuration fault, not a crash
    fi
    tries="${DB_WAIT_TRIES:-60}"
    i=0
    while [ "$i" -lt "$tries" ]; do
        if python -c "
import os, sys
from sqlalchemy import create_engine, text
try:
    create_engine(os.environ['HELIX_DATABASE_URL']).connect().execute(text('SELECT 1'))
except Exception:
    sys.exit(1)
" 2>/dev/null; then
            return 0
        fi
        i=$((i + 1))
        echo "waiting for the database ($i/$tries)…"
        sleep 2
    done
    echo "The database did not become reachable." >&2
    exit 75   # EX_TEMPFAIL — retryable, so an orchestrator restarts rather than
              # marking the deployment permanently failed
}

assert_schema_at_head() {
    # NOT a migration. Running `alembic upgrade` from every replica means two
    # replicas racing the same DDL on a rollout. Migration is its own step —
    # `docker run … migrate` — and this only refuses to start against a schema
    # that step has not yet been run for.
    python - <<'PY'
import os
import sys

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, text

# `alembic_version_helix`, NOT `alembic_version`.
#
# THREE version tables coexist in this database — the plain `alembic_version`
# belongs to another component of the platform, `alembic_version_platform` to a
# third. Reading the default name here would compare Helix's expected head
# against a stranger's revision, and every correctly-migrated deployment would
# refuse to start with a message naming a revision Helix has never heard of.
#
# READ out of env.py rather than restated, so this cannot drift from what the
# migrations actually write. Parsed rather than imported: env.py runs inside an
# Alembic context and raises `AttributeError: module 'alembic.context' has no
# attribute 'config'` when imported on its own.
import ast

HELIX_VERSION_TABLE = None
with open("alembic/env.py", encoding="utf-8") as fh:
    for node in ast.parse(fh.read()).body:
        if isinstance(node, ast.Assign) and any(
            getattr(t, "id", None) == "HELIX_VERSION_TABLE" for t in node.targets
        ) and isinstance(node.value, ast.Constant):
            HELIX_VERSION_TABLE = node.value.value
if not HELIX_VERSION_TABLE:
    print("Could not determine Helix's alembic version table.", file=sys.stderr)
    sys.exit(78)

cfg = Config("alembic.ini")
heads = set(ScriptDirectory.from_config(cfg).get_heads())
with create_engine(os.environ["HELIX_DATABASE_URL"]).connect() as c:
    try:
        current = {
            r[0] for r in c.execute(
                text(f"SELECT version_num FROM {HELIX_VERSION_TABLE}")  # noqa: S608
            )
        }
    except Exception:
        current = set()

if current != heads:
    print(
        f"The Helix schema is at {sorted(current) or ['(none)']} and this build "
        f"expects {sorted(heads)}. Run `migrate` before starting the service.",
        file=sys.stderr,
    )
    sys.exit(78)
PY
}

case "$role" in
    api)
        wait_for_db
        assert_schema_at_head
        exec uvicorn app.main:app \
            --host 0.0.0.0 \
            --port "${PORT:-8000}" \
            --workers "${WEB_CONCURRENCY:-1}" \
            "$@"
        ;;
    worker)
        wait_for_db
        assert_schema_at_head
        # A SECOND PROCESS, deliberately. Running the job runtime inside the API
        # would tie a build's lifetime to a request worker's, so a rolling
        # restart would abandon leases mid-build.
        exec python -m app.jobs.worker "$@"
        ;;
    migrate)
        wait_for_db
        # The ONE place DDL runs. Alembic takes an advisory lock, so two
        # simultaneous migrate jobs serialise rather than corrupt.
        exec alembic upgrade head
        ;;
    shell)
        exec /bin/sh "$@"
        ;;
    *)
        # Anything else is run verbatim, so `docker run helix-core python -c …`
        # still works for diagnosis.
        exec "$role" "$@"
        ;;
esac
