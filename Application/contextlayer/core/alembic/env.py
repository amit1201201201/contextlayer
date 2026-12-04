"""Alembic environment for the **Helix** lineage.

Three products share one PostgreSQL database (`infra_decisions.md` §1). This
file carries three of the four conditions that make that safe, and each guards
a different door.

**Condition 1 — its own version table.** ``alembic_version_helix``, never the
default. AgentCore reads ``alembic_version`` on every boot and *rubs out any
line it does not recognise as its own handwriting*; it was written for a world
where it is the only application in the building. A shared table means: Monday
Helix writes its revision, Tuesday an AgentCore deploy deletes it, Wednesday
Helix concludes the database is brand new and replays from revision one against
tables that already exist — and the resulting error string is one of the two
AgentCore's recovery code watches for, whose response is to throw the version
table away entirely, wiping the history of all three products at once.

**Condition 3 — ``include_object`` as an ALLOW-list.** Helix pays attention to
``helix_`` and nothing else. The polarity differs from AgentCore's deliberately:
AgentCore's table set is open-ended so it must be described by exclusion, while
Helix's is closed by construction. Without this, ``alembic revision
--autogenerate`` writes ``op.drop_table()`` for every foreign table it sees —
and whether that reaches production depends on whether a human read the
generated file. **AgentCore's filter fails loudly; ours fails quietly**, which
is why the quiet one gets its own test.

**The advisory lock — 880412.** Under three databases the lock keyspaces were
unrelated and a collision would have been harmless. ``pg_advisory_xact_lock``
keys are scoped **per database**, so under one database they genuinely share a
keyspace: AgentCore holds 112233, the control plane 770311, Helix 880412. Reuse
one and a slow Helix migration silently blocks an AgentCore deploy for the
``lock_timeout`` and then fails it.

Note what this file does **not** cover: ``include_object`` is an Alembic hook
with no effect on ``create_all``. That door is guarded by the private
``MetaData()`` in ``app/db/base.py``. Both are required.
"""
from __future__ import annotations

import os
import sys
from logging.config import fileConfig
from pathlib import Path

from alembic import context
from sqlalchemy import engine_from_config, pool, text

CORE_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE_ROOT))

from app.db.base import TABLE_PREFIX, helix_metadata  # noqa: E402
import app.models  # noqa: F401,E402  — registers every mapper

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = helix_metadata

#: Helix's own advisory lock. Must differ from 112233 (AgentCore) and 770311
#: (control plane) because they now share one keyspace.
HELIX_ADVISORY_LOCK = 880412
AGENTCORE_ADVISORY_LOCK = 112233
PLATFORM_ADVISORY_LOCK = 770311

#: Version table for this lineage. Never `alembic_version`.
HELIX_VERSION_TABLE = "alembic_version_helix"


def _database_url() -> str:
    url = (
        os.environ.get("HELIX_MIGRATION_DATABASE_URL")
        or os.environ.get("HELIX_DATABASE_URL")
        or config.get_main_option("sqlalchemy.url", "")
    )
    if not url:
        # last resort: the repo-root .env
        env = CORE_ROOT.parents[1] / ".env"
        if env.exists():
            for line in env.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line.startswith("HELIX_MIGRATION_DATABASE_URL=") and not line.startswith("#"):
                    url = line.split("=", 1)[1].strip().strip('"').strip("'")
                    break
    if not url:
        raise RuntimeError(
            "No database URL. Set HELIX_MIGRATION_DATABASE_URL (the helix_owner "
            "connection). Helix has no SQLite fallback: the tenancy model is "
            "built from PostgreSQL features SQLite does not have."
        )
    if url.startswith("postgresql://"):
        url = url.replace("postgresql://", "postgresql+psycopg://", 1)
    elif url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql+psycopg://", 1)
    if not url.startswith("postgresql+psycopg://"):
        raise RuntimeError(f"Helix requires a PostgreSQL URL; got {url.split('://')[0]}://")
    return url


def include_object(obj, name, type_, reflected, compare_to) -> bool:
    """ALLOW-list: this lineage sees ``helix_`` and its own version table only.

    Applies to tables, indexes, constraints and sequences alike — an index on a
    foreign table is just as much a foreign object as the table itself, and
    autogenerate will happily propose dropping one.
    """
    if type_ == "table":
        return name.startswith(TABLE_PREFIX)

    # For everything hanging off a table, decide by the parent's name.
    parent = getattr(obj, "table", None)
    parent_name = getattr(parent, "name", None)
    if parent_name is not None:
        return parent_name.startswith(TABLE_PREFIX)

    # Standalone objects (sequences, types) — decide by their own name.
    return bool(name) and name.startswith(TABLE_PREFIX)


def _assert_no_foreign_locks(connection) -> None:
    """Refuse to run while another product's migration lock is held by us.

    A sanity check rather than a race guard: it catches the copy-paste error of
    reusing another lineage's lock id, which would otherwise present as an
    unexplained deploy stall in a different product.
    """
    held = connection.execute(
        text(
            """
            SELECT objid FROM pg_locks
            WHERE locktype = 'advisory'
              AND pid = pg_backend_pid()
              AND objid IN (:ac, :pl)
            """
        ),
        {"ac": AGENTCORE_ADVISORY_LOCK, "pl": PLATFORM_ADVISORY_LOCK},
    ).scalars().all()
    if held:
        raise RuntimeError(
            f"this session holds another lineage's advisory lock {held}. "
            "Helix migrations take 880412 and nothing else."
        )


def run_migrations_offline() -> None:
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        include_object=include_object,
        include_schemas=False,
        version_table=HELIX_VERSION_TABLE,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        compare_server_default=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    section = config.get_section(config.config_ini_section, {})
    section["sqlalchemy.url"] = _database_url()

    connectable = engine_from_config(section, prefix="sqlalchemy.", poolclass=pool.NullPool)

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            include_object=include_object,
            include_schemas=False,
            version_table=HELIX_VERSION_TABLE,
            compare_type=True,
            compare_server_default=True,
            # ONE transaction for the whole upgrade, so that pg_advisory_xact_lock
            # below is held for its full duration and released on commit.
            #
            # `transaction_per_migration=True` is tempting -- it makes each
            # revision individually atomic -- but it makes the outer
            # begin_transaction() a no-op, and then ANY statement issued on this
            # connection beforehand opens an implicit transaction that Alembic
            # nests inside and never commits. The whole upgrade then rolls back
            # on close while still exiting 0: a migration that reports success
            # and changes nothing. That failure mode is silent, so the structure
            # here is deliberate rather than incidental.
            transaction_per_migration=False,
        )

        with context.begin_transaction():
            # Both statements must run INSIDE the transaction Alembic owns.
            _assert_no_foreign_locks(connection)
            connection.execute(
                text("SELECT pg_advisory_xact_lock(:k)"), {"k": HELIX_ADVISORY_LOCK}
            )
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
