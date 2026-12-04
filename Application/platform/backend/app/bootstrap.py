"""Make an empty database usable, on boot, with no manual step.

THE PROBLEM THIS SOLVES. The platform's migrations default every tenant table's
org_id to `app_current_org()`, and that function is not in this lineage -- it
comes from `app/sql/db-conventions/`, which is packaged with this service and
applied here rather than by a migration, for the three reasons below. So a
freshly created database failed sixty frames deep in psycopg with "function
app_current_org() does not exist", and the fix was five psql commands nobody
could be expected to know. Worse, nothing in the codebase referenced that pack
at all: it was required, and documented only in a handover file.

WHY NOT PUT IT IN ALEMBIC. Three reasons, and they are not stylistic:

  * ROLES ARE CLUSTER-LEVEL. `CREATE ROLE platform_app_rw` changes the whole
    server, not one database. A migration recorded in alembic_version_platform
    would claim a per-database fact about a server-wide object -- and be
    "already applied" for a second database that never got it.
  * THREE LINEAGES SHARE THEM. Whichever alembic owned them, the other two
    would depend on that one having migrated first.
  * PRIVILEGES. Event triggers need SUPERUSER and extensions need rights the
    app role deliberately does not have -- the entire point of the nine roles
    is that no connection holds two powers at once.

WHY NOT template1. Because it is a property of one PostgreSQL server, not of
the repository. A colleague who clones this repo gets an empty template1 and
the same failure, and the project would work on one laptop for a reason that
exists nowhere in the source.

SO: a bootstrap that runs from the repo, on every environment, and reports what
it could not do rather than dying. Idempotent -- the fast path is one SELECT.
"""
from __future__ import annotations

import os
import logging
from pathlib import Path
from typing import Any

# stdlib logging, not loguru: the control plane's dependencies are
# deliberately narrow and loguru is not among them.
logger = logging.getLogger("platform.bootstrap")

# The five the PLATFORM lineage needs. NOT `vector`: that is Helix's, for
# helix_concept_embeddings.embedding, and it is not installable everywhere --
# creating it here would fail a platform boot over a Helix dependency.
#
# Measured usage, so the list can be defended rather than copied:
#   citext     5 identity columns (emails, org slug). Without it
#              Owner@x.com and owner@x.com are two accounts.
#   ltree      5 scope_path columns. RBAC inheritance is a prefix test
#              (`@>`); plain text cannot do it indexably.
#   pgcrypto   digest() for the ledger hash chain. NOT for gen_random_uuid(),
#              which has been built into PostgreSQL since 13.
#   btree_gin  declared for composite graph indexes, currently unused.
#   pg_trgm    declared for fuzzy search, currently unused.
REQUIRED_EXTENSIONS = ("pgcrypto", "citext", "ltree", "btree_gin", "pg_trgm")

# Order matters: roles before anything that grants to them, tenancy last
# because app_apply_tenancy() issues CREATE POLICY ... TO <role>.
CONVENTION_FILES = (
    "010_roles.sql",
    "020_revokes.sql",
    "030_reconcilers.sql",
    "040_namespace_guard.sql",
    "050_tenancy.sql",
)

# The statement inside 040 that needs SUPERUSER. Everything above it is an
# ordinary function definition; only the trigger itself is privileged.
EVENT_TRIGGER_MARKER = "DROP EVENT TRIGGER IF EXISTS"

# REQUIRED vs HARDENING, and the difference is not cosmetic.
#
# 010 (roles), 030 (reconcilers) and 050 (app_current_org, app_apply_tenancy)
# are prerequisites: without them the migrations cannot run at all, so a
# failure there must stop the boot.
#
# 020 and 040 make an already-working database SAFER -- 020 revokes the PUBLIC
# grants, 040 installs the namespace ownership trigger. Both need privileges a
# managed service may withhold, and both were observed failing for a
# NOSUPERUSER principal:
#
#   020  ALTER DEFAULT PRIVILEGES FOR ROLE platform_owner -- needs membership
#        of a role that, being cluster-level, may have been created by another
#        principal entirely, on another day, for another database
#   040  CREATE EVENT TRIGGER -- superuser only, and Azure Flexible Server
#        grants superuser to nobody
#
# Treating those as fatal trades a hardening step for total unavailability.
# They are attempted, and a failure is reported loudly enough to act on.
BEST_EFFORT_FILES = {"020_revokes.sql", "040_namespace_guard.sql"}

MARKER_FUNCTION = "app_current_org"


def prepare_on_boot() -> bool:
    """Default ON. An empty database is the common case for a new developer,
    and the fast path costs one SELECT when there is nothing to do."""
    return os.getenv("PLATFORM_PREPARE_DATABASE_ON_BOOT", "true").strip().lower() not in {
        "false", "0", "no", "off",
    }


def conventions_dir() -> Path | None:
    """Where the shared SQL lives, in order of specificity.

    A deployed image may not carry the repository, so the env var comes first
    and a copy shipped inside the package is honoured -- that is what a
    Dockerfile should COPY. Returns None rather than guessing.
    """
    configured = os.getenv("PLATFORM_CONVENTIONS_DIR", "").strip()
    if configured:
        path = Path(configured)
        return path if path.is_dir() else None

    here = Path(__file__).resolve()
    # ONE candidate now, and it is the packaged one this function always
    # preferred. `shared/db-conventions/sql/` was the repo-relative fallback;
    # the files moved INTO the package, so the fallback would only ever have
    # found a directory that no longer exists. A Dockerfile that COPYs `app/`
    # now gets them for free, which is what the packaged path was for.
    candidate = here.parent / "sql" / "db-conventions"
    return candidate if candidate.is_dir() else None


def _pg_dsn(dsn: str) -> str:
    """A libpq DSN, with any SQLAlchemy driver suffix removed.

    These files are executed through psycopg DIRECTLY, not through SQLAlchemy.
    `exec_driver_sql` runs the text through paramstyle handling, and
    010_roles.sql contains `EXECUTE format('CREATE ROLE %I ...')` -- plpgsql
    format() placeholders, which SQLAlchemy reads as bind parameters:

        ProgrammingError: only '%s', '%b', '%t' are allowed as placeholders,
        got '%R'

    psycopg with no parameters does no such parsing, which is what running a
    .sql file requires. Verified against all five files.
    """
    for suffix in ("+psycopg", "+psycopg2", "+asyncpg"):
        dsn = dsn.replace(suffix, "", 1)
    return dsn


def _split_privileged_tail(sql: str) -> tuple[str, str]:
    """040 into (the function, the event trigger).

    Split on a literal line rather than on semicolons: the function body is
    dollar-quoted and contains semicolons of its own, so a naive split
    truncates it mid-body and the file "succeeds" having created nothing.
    """
    index = sql.find(EVENT_TRIGGER_MARKER)
    if index == -1:
        return sql, ""
    return sql[:index], sql[index:]


def ensure_prepared(admin_dsn: str) -> dict[str, Any]:
    """Bring an empty database up to the point where migrations can run.

    Returns a report rather than raising for the things that are legitimately
    impossible somewhere -- an extension that a managed service has not
    allowlisted, an event trigger that needs a superuser nobody has. It raises
    only when the result is unusable, because a half-prepared database that
    boots is worse than one that refuses.
    """
    import psycopg

    report: dict[str, Any] = {"extensions_created": [], "extensions_failed": [],
                              "files_applied": [], "skipped": []}
    dsn = _pg_dsn(admin_dsn)

    with psycopg.connect(dsn) as conn:
        present = conn.execute(
            f"SELECT to_regproc('{MARKER_FUNCTION}') IS NOT NULL").fetchone()[0]
        installed = {r[0] for r in
                     conn.execute("SELECT extname FROM pg_extension").fetchall()}

    # The fast path, which is what almost every boot takes.
    if present and set(REQUIRED_EXTENSIONS) <= installed:
        report["status"] = "already prepared"
        return report

    directory = conventions_dir()
    if directory is None:
        msg = (
            "This database is missing the shared conventions "
            f"({MARKER_FUNCTION}(), the nine roles, the tenancy helpers) and "
            "the SQL to create them cannot be found. Set "
            "PLATFORM_CONVENTIONS_DIR to the directory holding "
            "010_roles.sql .. 050_tenancy.sql, or run them by hand with psql."
        )
        raise RuntimeError(msg)

    logger.info(f"Preparing the database: applying shared conventions from {directory}")

    for extension in REQUIRED_EXTENSIONS:
        if extension in installed:
            continue
        try:
            with psycopg.connect(dsn, autocommit=True) as conn:
                conn.execute(f'CREATE EXTENSION IF NOT EXISTS "{extension}"')
            report["extensions_created"].append(extension)
        except Exception as exc:  # noqa: BLE001
            # Azure Flexible Server refuses any extension not present in the
            # `azure.extensions` SERVER PARAMETER -- a control-plane setting no
            # SQL can change. Collected, not fatal here: the check below decides
            # whether what is missing actually matters.
            report["extensions_failed"].append(f"{extension}: {str(exc)[:120]}")

    for name in CONVENTION_FILES:
        path = directory / name
        if not path.is_file():
            report["skipped"].append(f"{name}: not found in {directory}")
            continue
        sql = path.read_text(encoding="utf-8")
        body, privileged = _split_privileged_tail(sql) if name.startswith("040") else (sql, "")
        try:
            with psycopg.connect(dsn) as conn:
                conn.execute(body)
                conn.commit()
            report["files_applied"].append(name)
        except Exception as exc:  # noqa: BLE001
            if name in BEST_EFFORT_FILES:
                report["skipped"].append(
                    f"{name}: {str(exc)[:110]} -- hardening only; the database "
                    f"works without it. Apply it later with a role that has "
                    f"the privilege.")
                continue
            msg = (
                f"Could not apply {name}: {exc}\n"
                "The role used for preparation must be able to create roles, "
                "functions and policies. Set PLATFORM_ADMIN_DSN to one that "
                "can, or prepare the database by hand and set "
                "PLATFORM_PREPARE_DATABASE_ON_BOOT=false."
            )
            raise RuntimeError(msg) from exc

        if privileged:
            try:
                with psycopg.connect(dsn) as conn:
                    conn.execute(privileged)
                    conn.commit()
                report["files_applied"].append(f"{name} (event trigger)")
            except Exception as exc:  # noqa: BLE001
                # PROVEN, not assumed: a NOSUPERUSER role with CREATEDB and
                # CREATEROLE still gets "permission denied to create event
                # trigger". Azure Flexible Server grants superuser to nobody,
                # so this guard simply cannot exist there.
                #
                # Skipped rather than fatal, because the trigger is a SECOND
                # line of defence: scripts/check_table_names.py already refuses
                # an unprefixed table in CI. Losing it means a bad table is
                # caught at review instead of inside the transaction.
                report["skipped"].append(
                    "namespace ownership guard (event trigger): "
                    f"{str(exc)[:100]} -- CI check_table_names.py still covers "
                    "the repository path")

    with psycopg.connect(dsn) as conn:
        ok = conn.execute(
            f"SELECT to_regproc('{MARKER_FUNCTION}') IS NOT NULL").fetchone()[0]
    if not ok:
        msg = (
            f"Preparation ran but {MARKER_FUNCTION}() still does not exist, so "
            "the migrations cannot succeed. "
            f"Extensions that failed: {report['extensions_failed'] or 'none'}. "
            f"Files applied: {report['files_applied'] or 'none'}."
        )
        raise RuntimeError(msg)

    report["status"] = "prepared"
    for line in report["skipped"]:
        logger.warning(f"Database preparation skipped: {line}")
    for line in report["extensions_failed"]:
        logger.warning(
            f"Extension not created: {line}. On a managed service this is a "
            f"server-parameter change (Azure: azure.extensions), not something "
            f"SQL can do.")
    logger.info(
        f"Database prepared: {len(report['files_applied'])} convention files, "
        f"{len(report['extensions_created'])} extensions created")
    return report
