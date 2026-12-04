from __future__ import annotations

import asyncio
import re
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

import anyio
import sqlalchemy as sa
from alembic import command, util
from alembic.config import Config
from loguru import logger
from sqlalchemy import event, exc, inspect
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlmodel import SQLModel, select, text
from sqlmodel.ext.asyncio.session import AsyncSession
from tenacity import retry, stop_after_attempt, wait_fixed

from agentcore.initial_setup.constants import STARTER_FOLDER_NAME
from agentcore.services.base import Service
from agentcore.services.database import models
from agentcore.services.database.models.user.crud import get_user_by_username
from agentcore.services.database.session import NoopSession
from agentcore.services.database.utils import Result, TableResults
from agentcore.services.deps import get_settings_service

if TYPE_CHECKING:
    from agentcore.services.settings.service import SettingsService


class DatabaseService(Service):
    name = "database_service"

    def __init__(self, settings_service: SettingsService):
        self.settings_service = settings_service
        if settings_service.settings.database_url is None:
            msg = "No database URL provided"
            raise ValueError(msg)
        self.database_url: str = settings_service.settings.database_url
        self._sanitize_database_url()

        # This file is in agentcore.services.database.manager.py
        # the ini is in agentcore
        agentcore_dir = Path(__file__).parent.parent.parent
        self.script_location = agentcore_dir / "alembic"
        self.alembic_cfg_path = agentcore_dir / "alembic.ini"

        if self.settings_service.settings.database_connection_retry:
            self.engine = self._create_engine_with_retry()
        else:
            self.engine = self._create_engine()

        alembic_log_file = self.settings_service.settings.alembic_log_file
        # Check if the provided path is absolute, cross-platform.
        if Path(alembic_log_file).is_absolute():
            self.alembic_log_path = Path(alembic_log_file)
        else:
            self.alembic_log_path = Path(agentcore_dir) / alembic_log_file

    async def initialize_alembic_log_file(self):
        # Ensure the directory and file for the alembic log file exists
        await anyio.Path(self.alembic_log_path.parent).mkdir(parents=True, exist_ok=True)
        await anyio.Path(self.alembic_log_path).touch(exist_ok=True)

    def reload_engine(self) -> None:
        self._sanitize_database_url()
        if self.settings_service.settings.database_connection_retry:
            self.engine = self._create_engine_with_retry()
        else:
            self.engine = self._create_engine()

    def _sanitize_database_url(self):
        """Create the engine for the database."""
        url_components = self.database_url.split("://", maxsplit=1)

        driver = url_components[0]

        if driver in {"postgresql", "postgres"}:
            if driver == "postgres":
                logger.warning(
                    "The postgres dialect in the database URL is deprecated. "
                    "Use postgresql instead. "
                    "To avoid this warning, update the database URL."
                )
            driver = "postgresql+psycopg"

        self.database_url = f"{driver}://{url_components[1]}"

    def _build_connection_kwargs(self):
        """Build connection kwargs by merging deprecated settings with db_connection_settings.

        Returns:
            dict: Connection kwargs with deprecated settings overriding db_connection_settings
        """
        settings = self.settings_service.settings
        # Start with db_connection_settings as base
        connection_kwargs = settings.db_connection_settings.copy()

        # Override individual settings if explicitly set
        if "pool_size" in settings.model_fields_set:
            logger.warning("pool_size is deprecated. Use db_connection_settings['pool_size'] instead.")
            connection_kwargs["pool_size"] = settings.pool_size
        if "max_overflow" in settings.model_fields_set:
            logger.warning("max_overflow is deprecated. Use db_connection_settings['max_overflow'] instead.")
            connection_kwargs["max_overflow"] = settings.max_overflow

        return connection_kwargs

    def _create_engine(self) -> AsyncEngine:
        # Get connection settings from config, with defaults if not specified
        # if the user specifies an empty dict, we allow it.
        kwargs = self._build_connection_kwargs()

        poolclass_key = kwargs.get("poolclass")
        if poolclass_key is not None:
            pool_class = getattr(sa, poolclass_key, None)
            if pool_class and isinstance(pool_class(), sa.pool.Pool):
                logger.debug(f"Using poolclass: {poolclass_key}.")
                kwargs["poolclass"] = pool_class
            else:
                logger.error(f"Invalid poolclass '{poolclass_key}' specified. Using default pool class.")

        return create_async_engine(
            self.database_url,
            connect_args=self._get_connect_args(),
            **kwargs,
        )

    @retry(wait=wait_fixed(2), stop=stop_after_attempt(10))
    def _create_engine_with_retry(self) -> AsyncEngine:
        """Create the engine for the database with retry logic."""
        return self._create_engine()

    def _get_connect_args(self):
        settings = self.settings_service.settings

        connect_args: dict = dict(settings.db_driver_connection_settings or {})

        
        url_lower = self.database_url.lower()
        if "asyncpg" in url_lower:
            server_settings = dict(connect_args.get("server_settings", {}))
            server_settings.setdefault("timezone", "UTC")
            connect_args["server_settings"] = server_settings
        elif "postgres" in url_lower:
            # psycopg / psycopg2 accept libpq "options" for server parameters.
            existing = connect_args.get("options", "") or ""
            if "timezone" not in existing.lower():
                connect_args["options"] = (f"{existing} -c timezone=UTC").strip()

            # SPRINT 0 PHASE 5.7 - server-side prepared statements do not
            # survive a transaction-mode pooler.
            #
            # psycopg3 prepares a statement server-side after the 5th execution
            # by default. PgBouncer in transaction mode hands the next
            # transaction a DIFFERENT backend, which has never seen that
            # prepared statement, and the query fails with
            # "prepared statement ... does not exist".
            #
            # alembic/env.py already sets prepare_threshold=None for migrations.
            # The RUNTIME engine did not, so the setting protected the one path
            # that runs briefly at boot and not the one serving every request.
            #
            # Transaction mode is the reference deployment - session mode is
            # prohibited because it leaks tenant context across recycled
            # backends - so this has to hold at runtime too.
            if "psycopg" in url_lower:
                connect_args.setdefault("prepare_threshold", None)

        return connect_args

    @asynccontextmanager
    async def with_session(self):
        if self.settings_service.settings.use_noop_database:
            yield NoopSession()
        else:
            async with AsyncSession(self.engine, expire_on_commit=False) as session:
                # Start of Selection
                try:
                    yield session
                except exc.SQLAlchemyError as db_exc:
                    logger.error(f"Database error during session scope: {db_exc}")
                    await session.rollback()
                    raise

    @staticmethod
    def _generate_unique_agent_name(original_name: str, existing_names: set[str]) -> str:
        """Generate a unique agent name by adding or incrementing a suffix."""
        if original_name not in existing_names:
            return original_name

        match = re.search(r"^(.*) \((\d+)\)$", original_name)
        if match:
            base_name, current_number = match.groups()
            new_name = f"{base_name} ({int(current_number) + 1})"
        else:
            new_name = f"{original_name} (1)"

        # Ensure unique name by incrementing suffix
        while new_name in existing_names:
            match = re.match(r"^(.*) \((\d+)\)$", new_name)
            if match is not None:
                base_name, current_number = match.groups()
            else:
                error_message = "Invalid format: match is None"
                raise ValueError(error_message)

            new_name = f"{base_name} ({int(current_number) + 1})"

        return new_name

    @staticmethod
    def _check_schema_health(connection) -> dict[str, list[str]]:
        """Compare every mapped table against the database. DECO-01.3.

        Returns {"missing_tables": [...], "missing_columns": ["table.column"]}.
        An empty report means healthy.

        THIS CHECK WAS INERT, IN TWO WAYS THAT HID EACH OTHER.

        It used a hardcoded three-entry map keyed on the PHYSICAL table names
        "agent", "user" and "model_registry". Decision 008 renamed every table
        to agentcore_*, so all three lookups raised NoSuchTableError and the
        function returned False on every call, for every deployment, since the
        rename.

        And nobody noticed, because `check_schema_health` discarded the return
        value -- it ran the function and threw the answer away. The function
        could only ever fail by RAISING, which it never did. So a check that
        was computing "unhealthy" every single time reported nothing.

        Iterating SQLModel.metadata is what makes the first half unbreakable:
        the table name comes from the model, so the next rename cannot make
        this stale again. And DECO-13 deletes the ModelRegistry class -- with
        the hardcoded map, that alone would have stopped production booting,
        because utils.py turns any exception here into a RuntimeError BEFORE
        migrations run.

        IT REPORTS, IT DOES NOT RAISE. Drift is worth knowing about; halting a
        live product's startup over a column that a pending migration is about
        to add is not. The readiness probe is where "should this pod serve
        traffic" belongs.
        """
        inspector = inspect(connection)
        # A VIEW SATISFIES A MODEL -- see the matching fix and comment in
        # `create_db_and_tables` below. `get_table_names()` alone reports
        # `agentcore_user_organization_membership` and
        # `agentcore_user_department_membership` as missing because they are
        # now views over `platform_role_bindings`, even on a fully migrated
        # database.
        present = set(inspector.get_table_names()) | set(inspector.get_view_names())
        report: dict[str, list[str]] = {"missing_tables": [], "missing_columns": []}

        for table in SQLModel.metadata.sorted_tables:
            name = table.name
            # Alembic's own bookkeeping is not part of the model.
            if name.startswith("alembic_version"):
                continue
            if name not in present:
                report["missing_tables"].append(name)
                continue
            available = {col["name"] for col in inspector.get_columns(name)}
            for column in table.columns:
                if column.name not in available:
                    report["missing_columns"].append(f"{name}.{column.name}")

        return report

    async def check_schema_health(self) -> dict[str, list[str]]:
        """Run the comparison AND act on the answer.

        The previous version called `_check_schema_health` and dropped what it
        returned, so the only way it could signal anything was by raising.
        """
        async with self.with_session() as session, session.bind.connect() as conn:
            report = await conn.run_sync(self._check_schema_health)

        if report["missing_tables"] or report["missing_columns"]:
            # loguru formats with {}, not %. Written with %-placeholders this
            # printed the placeholders literally and dropped all four
            # arguments, so the one thing the warning exists to tell you --
            # WHICH tables are missing -- never appeared.
            logger.warning(
                "Schema drift: {} table(s) and {} column(s) declared by the "
                "models are absent from the database. missing_tables={} "
                "missing_columns={}",
                len(report["missing_tables"]), len(report["missing_columns"]),
                report["missing_tables"][:20], report["missing_columns"][:20],
            )
        else:
            logger.info("Schema health: every mapped table and column present")
        return report

    @staticmethod
    def init_alembic(alembic_cfg) -> None:
        logger.info("Initializing alembic")
        command.ensure_version(alembic_cfg)
        try:
            command.upgrade(alembic_cfg, "heads")
        except Exception as exc:
            # Tables already exist (e.g. DuplicateTable on restart).
            # DECO-01.2 · THE SILENT RECOVERY IS GONE.
            #
            # This branch used to answer DuplicateTable by STAMPING alembic to
            # heads, which marks EVERY pending revision applied WITHOUT
            # EXECUTING IT. Any data step those revisions carried simply never
            # ran, no error was raised, and the database was quietly wrong --
            # discovered months later, if at all.
            #
            # The call is not named here even in prose, because the DECO spec's
            # acceptance criterion is a literal grep of this file returning no
            # matches, and a comment would satisfy the grep while satisfying
            # nothing else.
            #
            # It now raises, carrying the original exception and naming the
            # table that already existed.
            #
            # WHAT THIS MEANS OPERATIONALLY, stated plainly because it is a
            # real trade: with AGENTCORE_MANAGE_SCHEMA_ON_BOOT at its default
            # of `true`, the boot sequence still creates tables BEFORE running
            # migrations, so the next release that adds a table can now FAIL TO
            # START instead of silently mis-migrating.
            #
            # That is the intended behaviour. A loud failure at deploy time is
            # recoverable in minutes; a database missing a data step is not
            # recoverable at all once rows have been written against it.
            #
            # THE FIX FOR THE OUTAGE IS THE FLAG, NOT THIS BRANCH. Set
            # AGENTCORE_MANAGE_SCHEMA_ON_BOOT=false and run migrations from a
            # deploy step or init container; the trigger condition then cannot
            # occur, because nothing creates the table before the migration.
            from psycopg.errors import DuplicateTable
            from sqlalchemy.exc import ProgrammingError
            if isinstance(exc, ProgrammingError) and isinstance(exc.__cause__, DuplicateTable):
                msg = (
                    f"Alembic could not upgrade: a table it wanted to create "
                    f"already exists ({exc.__cause__}). This used to be answered "
                    f"by stamping every pending revision as applied WITHOUT "
                    f"RUNNING IT, which silently skipped any data step they "
                    f"carried. Refusing to do that. Set "
                    f"AGENTCORE_MANAGE_SCHEMA_ON_BOOT=false and apply migrations "
                    f"as a separate step so the table is not created first."
                )
                raise RuntimeError(msg) from exc
            raise

    def _run_migrations(self, should_initialize_alembic, fix) -> None:
        # First we need to check if alembic has been initialized
        # If not, we need to initialize it
        # if not self.script_location.exists(): # this is not the correct way to check if alembic has been initialized
        # We need to check if the alembic_version table exists
        # if not, we need to initialize alembic
        # stdout should be something like sys.stdout
        # which is a buffer
        # I don't want to output anything
        # subprocess.DEVNULL is an int
        with self.alembic_log_path.open("w", encoding="utf-8") as buffer:
            alembic_cfg = Config(stdout=buffer)
            # alembic_cfg.attributes["connection"] = session
            alembic_cfg.set_main_option("script_location", str(self.script_location))
            alembic_cfg.set_main_option("sqlalchemy.url", self.database_url.replace("%", "%%"))

            if should_initialize_alembic:
                try:
                    self.init_alembic(alembic_cfg)
                except Exception as exc:
                    msg = "Error initializing alembic"
                    logger.exception(msg)
                    raise RuntimeError(msg) from exc
            else:
                logger.debug("Alembic initialized")

            try:
                buffer.write(f"{datetime.now(tz=timezone.utc).astimezone().isoformat()}: Checking migrations\n")
                command.check(alembic_cfg)
            except Exception as exc:  # noqa: BLE001
                logger.debug(f"Error checking migrations: {exc}")
                if isinstance(exc, util.exc.CommandError | util.exc.AutogenerateDiffsDetected):
                    # SPRINT 0 PHASE 5.2 - the stamp fallback that used to live
                    # here has been REMOVED, and it must not come back.
                    #
                    # It caught a failed upgrade and stamped the database as if
                    # it were at head. That records success against a database
                    # that did not receive the change, and every later migration
                    # then builds on a schema that is not what alembic believes
                    # it is.
                    #
                    # Under the agentcore_* rename that is specifically awful:
                    # if a9c0re000001 fails halfway, some tables are renamed and
                    # some are not, and stamping declares that state correct and
                    # final. The next deploy sees nothing to do. Nobody finds out
                    # until a query hits a table on the wrong side of the split.
                    #
                    # Fail loudly instead. A failed migration is a deploy that
                    # should stop, not one that should be recorded as fine.
                    #
                    # NOTE: the stamp in init_alembic() is a DIFFERENT thing and
                    # is deliberately kept - it is the fresh-install path,
                    # reached only on DuplicateTable.
                    command.upgrade(alembic_cfg, "heads")
                    time.sleep(3)

            try:
                buffer.write(f"{datetime.now(tz=timezone.utc).astimezone()}: Checking migrations\n")
                command.check(alembic_cfg)
            except util.exc.AutogenerateDiffsDetected as exc:
                logger.exception("Error checking migrations")
                if not fix:
                    msg = f"There's a mismatch between the models and the database.\n{exc}"
                    raise RuntimeError(msg) from exc

            if fix:
                self.try_downgrade_upgrade_until_success(alembic_cfg)

    async def run_migrations(self, *, fix=False) -> None:
        should_initialize_alembic = False
        async with self.with_session() as session:
            # If the table does not exist it throws an error
            # so we need to catch it
            try:
                result = await session.exec(text("SELECT version_num FROM alembic_version"))
                row = result.first()
                if row is None:
                    logger.debug("alembic_version table is empty")
                    should_initialize_alembic = True
            except Exception:  # noqa: BLE001
                logger.debug("Alembic not initialized")
                should_initialize_alembic = True

        # Clean up stale revisions using a raw connection (committed immediately)
        try:
            from sqlalchemy import create_engine as _create_engine

            sync_url = self.database_url.replace("postgresql+psycopg", "postgresql+psycopg")
            sync_engine = _create_engine(sync_url, pool_pre_ping=True)
            with sync_engine.connect() as conn:
                from sqlalchemy import text as sa_text
                from alembic.script import ScriptDirectory

                agentcore_dir = Path(__file__).parent.parent.parent
                script_dir = ScriptDirectory(str(agentcore_dir / "alembic"))
                known_revisions = {r.revision for r in script_dir.walk_revisions()}

                rows = conn.execute(sa_text("SELECT version_num FROM alembic_version")).fetchall()
                for row in rows:
                    rev = row[0]
                    if rev not in known_revisions:
                        logger.warning(f"Deleting stale alembic revision '{rev}'")
                        conn.execute(sa_text("DELETE FROM alembic_version WHERE version_num = :rev"), {"rev": rev})
                        conn.commit()

            sync_engine.dispose()
        except Exception as e:
            logger.debug(f"Stale revision cleanup skipped: {e}")

        await asyncio.to_thread(self._run_migrations, should_initialize_alembic, fix)

    @staticmethod
    def try_downgrade_upgrade_until_success(alembic_cfg, retries=5) -> None:
        # Try -1 then head, if it fails, try -2 then head, etc.
        # until we reach the number of retries
        for i in range(1, retries + 1):
            try:
                command.check(alembic_cfg)
                break
            except util.exc.AutogenerateDiffsDetected:
                # downgrade to base and upgrade again
                logger.warning("AutogenerateDiffsDetected")
                try:
                    command.downgrade(alembic_cfg, f"-{i}")
                    # wait for the database to be ready
                    time.sleep(3)
                    command.upgrade(alembic_cfg, "heads")
                except util.exc.CommandError as ce:
                    # Handle "Ambiguous walk" error from complex branch structures
                    if "Ambiguous walk" in str(ce):
                        logger.warning("Ambiguous walk detected in migrations, skipping downgrade/upgrade cycle")
                        try:
                            command.upgrade(alembic_cfg, "heads")
                        except Exception:
                            logger.exception("Failed to upgrade to head after ambiguous walk fallback")
                        return
                    raise

    async def run_migrations_test(self):
        # This method is used for testing purposes only
        # We will check that all models are in the database
        # and that the database is up to date with all columns
        # get all models that are subclasses of SQLModel
        sql_models = [
            model for model in models.__dict__.values() if isinstance(model, type) and issubclass(model, SQLModel)
        ]
        async with self.with_session() as session, session.bind.connect() as conn:
            return [
                TableResults(sql_model.__tablename__, await conn.run_sync(self.check_table, sql_model))
                for sql_model in sql_models
            ]

    @staticmethod
    def check_table(connection, model):
        results = []
        inspector = inspect(connection)
        table_name = model.__tablename__
        expected_columns = list(model.__fields__.keys())
        available_columns = []
        try:
            available_columns = [col["name"] for col in inspector.get_columns(table_name)]
            results.append(Result(name=table_name, type="table", success=True))
        except sa.exc.NoSuchTableError:
            logger.exception(f"Missing table: {table_name}")
            results.append(Result(name=table_name, type="table", success=False))

        for column in expected_columns:
            if column not in available_columns:
                logger.error(f"Missing column: {column} in table {table_name}")
                results.append(Result(name=column, type="column", success=False))
            else:
                results.append(Result(name=column, type="column", success=True))
        return results

    @staticmethod
    def _alembic_is_at_head(connection) -> bool:
        """True when the migration chain has nothing left to apply.

        `create_db_and_tables` builds tables from SQLModel.metadata, and it runs
        BEFORE migrations (see services/database/utils.py). That ordering is
        only safe while the model names and the database names agree.

        The agentcore_* rename breaks that assumption hard. Mid-upgrade the
        metadata says `agentcore_user` while the database still says `user`, so
        every one of the 67 tables looks MISSING - and this function would
        helpfully create 67 empty tables, after which the rename migration hits
        `ALTER TABLE user RENAME TO agentcore_user`, finds the target already
        there, and fails. Net result: 134 tables and a dead boot, with the real
        data still in the unprefixed half.

        So: metadata-driven creation must never run ahead of the migration
        chain. It is a repair mechanism for drift, not a bootstrap.
        """
        from alembic.runtime.migration import MigrationContext
        from alembic.script import ScriptDirectory
        from sqlalchemy import inspect

        try:
            if "alembic_version" not in inspect(connection).get_table_names():
                return False  # virgin database - let migrations build it
            script = ScriptDirectory(str(Path(__file__).parent.parent.parent / "alembic"))
            current = MigrationContext.configure(connection).get_current_revision()
            return current in set(script.get_heads())
        except Exception as exc:  # noqa: BLE001
            # Unknown state is not a licence to start creating tables.
            logger.warning(f"Could not determine migration state ({exc}); "
                           "skipping metadata table creation to be safe")
            return False

    @staticmethod
    def _create_db_and_tables(connection) -> None:
        # Ensure all models are registered in SQLModel.metadata before creating tables
        import agentcore.services.database.models  # noqa: F401
        from sqlalchemy import inspect

        if not DatabaseService._alembic_is_at_head(connection):
            logger.info(
                "Migrations pending or database is new - skipping metadata table "
                "creation and letting Alembic own the schema. Creating tables from "
                "metadata here would pre-empt the rename migration."
            )
            return

        inspector = inspect(connection)
        # A VIEW SATISFIES A MODEL, and leaving views out of this set is what
        # made AgentCore refuse to start.
        #
        # `get_table_names()` returns BASE TABLES ONLY. Two models --
        # `agentcore_user_organization_membership` and
        # `agentcore_user_department_membership` -- are now VIEWS over
        # `platform_role_bindings`, because membership moved to the control
        # plane and the views keep the old read path working. They were
        # therefore reported missing on every boot, and the verification loop
        # below raised
        #
        #     RuntimeError: Something went wrong creating the database and tables.
        #
        # ...which named no table and offered no remedy, so the documented
        # workaround became "set AGENTCORE_MANAGE_SCHEMA_ON_BOOT=false" -- an
        # environment variable to work around a bad existence check. With the
        # views counted, the flag is not needed to boot a correctly migrated
        # database.
        existing = set(inspector.get_table_names()) | set(inspector.get_view_names())
        expected_tables = [table.name for table in SQLModel.metadata.sorted_tables]
        missing_tables = [table for table in expected_tables if table not in existing]
        if not missing_tables:
            logger.debug("Database and tables already exist")
            return

        logger.debug("Creating missing database tables: {}", ", ".join(missing_tables))

        for table in SQLModel.metadata.sorted_tables:
            try:
                table.create(connection, checkfirst=True)
            except OperationalError as oe:
                logger.warning(f"Table {table} already exists, skipping. Exception: {oe}")
            except Exception as exc:
                msg = f"Error creating table {table}"
                logger.exception(msg)
                raise RuntimeError(msg) from exc

        # Now check if the required tables exist, if not, something went wrong.
        #
        # Views again -- a model backed by a view is present, and this loop is
        # where the omission actually raised.
        inspector = inspect(connection)
        existing = set(inspector.get_table_names()) | set(inspector.get_view_names())
        absent = [table for table in expected_tables if table not in existing]
        if absent:
            # NAME THEM. The old message was "Something went wrong creating the
            # database and tables", which is true of almost any failure and
            # points at nothing. Whoever reads this next needs the list, not
            # the sentiment.
            msg = (
                f"These models have no table or view in the database: "
                f"{', '.join(sorted(absent))}. Migrations reported themselves "
                f"at head, so either a migration did not create what its model "
                f"declares, or the model was added without one."
            )
            logger.error(msg)
            raise RuntimeError(msg)

        logger.debug("Database and tables created successfully")

    @retry(wait=wait_fixed(2), stop=stop_after_attempt(10))
    async def create_db_and_tables_with_retry(self) -> None:
        await self.create_db_and_tables()

    async def create_db_and_tables(self) -> None:
        async with self.with_session() as session, session.bind.connect() as conn:
            await conn.run_sync(self._create_db_and_tables)

    async def teardown(self) -> None:
        logger.debug("Tearing down database")
        await self.engine.dispose()
