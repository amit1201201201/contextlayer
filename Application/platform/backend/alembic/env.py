"""Alembic environment for the Platform Control Plane.

CONDITION 1 AND CONDITION 2 LIVE IN THIS FILE. Read the two blocks below before
changing anything in it.

WHY THIS LINEAGE IS SEPARATE FROM AGENTCORE'S — and it is not tidiness.
AgentCore's boot opens a raw synchronous connection, reads every row of
`alembic_version`, and DELETEs any `version_num` it does not recognise from its
own ScriptDirectory — committing immediately, with errors swallowed to a debug
log (`services/database/service.py`, ~lines 326-350). And
`services/database/utils.py:53` executes `DROP TABLE alembic_version` outright
as an error-recovery path.

Both statements name `alembic_version` as a literal. With a separate version
table both remain correct and this lineage is untouched. Share one table and an
AgentCore boot silently wipes the platform's migration state.

NEVER ADD A STAMP-ON-FAILURE FALLBACK HERE. AgentCore has two
`command.stamp(alembic_cfg, "heads")` calls; one of them sat in the
`command.check()` failure path and recorded success over a genuine model/DB
mismatch. It was deleted in Sprint 0. Do not reintroduce the pattern in a new
lineage: fail the deploy loudly instead.
"""

from __future__ import annotations

import os
import sys
from logging.config import fileConfig
from pathlib import Path

from alembic import context
from sqlalchemy import engine_from_config, pool, text

# The package lives beside this directory, not on the path by default.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db.base import platform_metadata  # noqa: E402

config = context.config

if config.config_file_name is not None:
    # disable_existing_loggers=False, and it is not cosmetic.
    #
    # The default is True, which SILENCES every logger configured before this
    # runs. That is harmless for `alembic upgrade` on a command line, and
    # actively dangerous now that the service can apply its own migrations at
    # boot (PLATFORM_MANAGE_SCHEMA_ON_BOOT): alembic ran inside the lifespan,
    # turned off uvicorn's loggers on its way past, and a subsequent failure
    # exited the process with NO output at all -- not even "Application startup
    # failed". Observed 2026-08-07 while testing a migration as a role without
    # DDL rights: 0 tables, exit 0, five lines of log, no error.
    fileConfig(config.config_file_name, disable_existing_loggers=False)

# PLATFORM_ADMIN_DSN FIRST, and this used to be PLATFORM_DATABASE_URL alone.
#
# `app/main.py` already prefers the admin DSN when it self-migrates, for a
# stated reason: the application connects as `platform_app_rw`, which owns
# nothing and is NOBYPASSRLS by design (decision 009 R5), and that role gets
# `permission denied for schema public` on any DDL. This file did not, so the
# SAME lineage was applied with two different credentials depending on whether
# a human ran `alembic upgrade` or the service did it at boot — and only one of
# those two ways could ever have worked.
#
# `0000_shared_conventions` made it load-bearing rather than merely
# inconsistent: `CREATE ROLE` is cluster-level and `platform_app_rw` cannot
# issue one at all.
#
# The fallback is deliberate and matches main.py: a local single-DSN setup
# where `postgres` is both roles keeps working with no extra variable.
if url := (os.environ.get("PLATFORM_ADMIN_DSN", "").strip()
           or os.environ.get("PLATFORM_DATABASE_URL", "").strip()):
    config.set_main_option("sqlalchemy.url", url)

# CONDITION 3. Its own MetaData, never sqlmodel.SQLModel.metadata.
# `sqlmodel` is absent from this package's pyproject.toml, so the wrong import
# is an ImportError rather than a code-review conversation. See app/db/base.py.
target_metadata = platform_metadata

# CONDITION 1 · a version table of our own. See the module docstring for what
# sharing AgentCore's would cost. version_table_schema is set EXPLICITLY so a
# future search_path change cannot silently relocate it.
VERSION_TABLE = "alembic_version_platform"
VERSION_TABLE_SCHEMA = "public"

# One advisory lock id per lineage. NOT AgentCore's 112233: they share one
# keyspace inside one database, and AgentCore's env.py sets
# `lock_timeout '60s'` -- so a slow platform migration holding 112233 would
# time out an AgentCore deploy. helix uses 880412.
ADVISORY_LOCK_ID = 770311
LOCK_TIMEOUT = "120s"


def _include_name(name, type_, parent_names):
    """ALLOW-list: this lineage sees `platform_*` and nothing else.

    CONDITION 2. Without it, autogenerate compares platform_metadata against
    EVERY table in the database and emits `drop_table` for all of AgentCore's
    and all of Helix's.

    AgentCore's failure mode is loud -- it refuses to boot. THIS ONE IS QUIET:
    it produces a generated migration script full of drops that a human has to
    notice before running. That is why the allow-list is here and why
    `test_autogenerate_emits_no_foreign_drop` exists.
    """
    if type_ != "table":
        return True
    if name is None:
        return True
    # The version table is EXCLUDED, and the reason is precise enough to be
    # worth writing down, because the obvious `startswith("alembic_version")
    # -> True` is what broke it.
    #
    # alembic/autogenerate/compare/tables.py:52 discards the version table
    # BEFORE running any name filter:
    #
    #     if schema_name == version_table_schema:
    #         tables = tables.difference([... version_table])
    #
    # With include_schemas=False, `schema_name` is None. We set
    # version_table_schema="public" explicitly (so a future search_path change
    # cannot relocate the table), and `None != "public"` -- so the discard is
    # SKIPPED and the version table reaches this filter after all. Returning
    # True for it then made autogenerate emit
    # `drop_table('alembic_version_platform')`: a generated script that drops
    # the lineage's own bookkeeping.
    #
    # Observed on the first autogenerate run against a real database, 52
    # legitimate proposals in and one illegitimate one among them.
    #
    # AgentCore's env.py carries the same `startswith("alembic_version")`
    # clause and is NOT affected: it sets neither version_table nor
    # version_table_schema, so both default to None, None == None, and the
    # discard happens before its filter is consulted. Do not "fix" it by
    # copying this line -- and do not remove this line by copying its.
    if name.startswith("alembic_version"):
        return False
    return name.startswith("platform_")


def run_migrations_offline() -> None:
    """Offline mode still needs the filter.

    A filter installed in only one of the two configure() calls is a filter
    that works until somebody runs offline mode. Both sites carry it.
    """
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        version_table=VERSION_TABLE,
        version_table_schema=VERSION_TABLE_SCHEMA,
        include_name=_include_name,          # CONDITION 2 -- site 1 of 2
        include_schemas=False,
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def _do_run_migrations(connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        version_table=VERSION_TABLE,
        version_table_schema=VERSION_TABLE_SCHEMA,
        include_name=_include_name,          # CONDITION 2 -- site 2 of 2
        include_schemas=False,
        compare_type=True,
    )
    with context.begin_transaction():
        # Transaction-scoped, so it releases on commit OR rollback. A session
        # lock leaks on a crashed deploy and blocks every subsequent one.
        connection.execute(text(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}';"))
        connection.execute(text(f"SELECT pg_advisory_xact_lock({ADVISORY_LOCK_ID});"))
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
        # Server-side prepared statements do not survive a transaction-mode
        # PgBouncer, which is the reference deployment.
        connect_args={"prepare_threshold": None},
    )
    with connectable.connect() as connection:
        _do_run_migrations(connection)
    connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
