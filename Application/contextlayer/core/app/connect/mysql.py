"""
MySQL / MariaDB — the connector that proves the SPI is not Postgres-shaped.

Building one relational connector and calling the interface general is how an
SPI ends up with PostgreSQL's assumptions baked into it. MySQL differs in ways
that matter and that a Postgres-first design gets wrong:

* **A "schema" IS a database.** There is no `schema.table` inside a database —
  `information_schema.tables` is keyed on `TABLE_SCHEMA`, which holds the
  database name. Code that asks for the `public` schema finds nothing and
  reports a successful connection with zero objects.
* **`SHOW GRANTS` has no `has_table_privilege`.** Read-only verification has to
  parse grant text, and the honest answer when it cannot is *unverified* rather
  than *verified*.
* **Identifiers quote with backticks**, and a double-quoted identifier is a
  string literal unless `ANSI_QUOTES` is set — so a Postgres-style quoted query
  silently compares a column against its own name.
* **DDL is not transactional.** A grant script cannot be wrapped in a
  transaction and told to roll back, so the script hands the DBA an explicit
  revoke instead of implying one.

**Tested against a live server as of 2026-08-20.** `test()`, `discover()` and
watermark `read()` were exercised end-to-end against a real MySQL 8 instance,
which caught two real bugs neither unit tests nor code review had: `_engine()`
built its URL with plain string interpolation (broke on a password containing
`@`), and `read()` accepted spec keys (`object_name`, `watermark_column`,
`since`) that the actual caller in `app/pulse/events.py` never sends (`object`,
`cursor_column`, `cursor`) — every watermark poll raised `KeyError` before
reading a row. Both fixed. `capture()` (binlog CDC) remains unexercised.
"""

from __future__ import annotations

import re
from typing import Any, Iterable

from .aws_iam import fetch_rds_token
from .gcp_iam import fetch_gcp_token
from .spi import (
    AuthMethod,
    Capabilities,
    Connector,
    DiscoveredObject,
    HealthResult,
    ProfileResult,
    TestResult,
)

#: Databases MySQL ships with. Discovering them would fill a customer's lake
#: with the server's own bookkeeping and bury their two real tables.
SYSTEM_SCHEMAS = frozenset({
    "information_schema", "mysql", "performance_schema", "sys",
})


def _q(ident: str) -> str:
    """Backtick-quote an identifier, doubling any backtick inside it.

    Backticks, not double quotes: without `ANSI_QUOTES` MySQL reads a
    double-quoted identifier as a string literal, so `WHERE "id" = 1` compares
    the constant 'id' to 1 and quietly returns nothing.
    """
    return "`" + str(ident).replace("`", "``") + "`"


class MySQLConnector(Connector):
    kind = "mysql"
    version = "1.0.0"

    def capabilities(self) -> Capabilities:
        return Capabilities(
            incremental=True,
            change_feed=False,
            pushdown=True,
            schema_evolution=True,
            # The flag teams forget. Without binlog CDC a poll cannot see a
            # DELETE at all, so a lake grounded here accumulates concepts
            # pointing at rows that no longer exist — and nothing reports it.
            deletes_detectable=False,
        )

    def auth_methods(self) -> list[AuthMethod]:
        return [
            AuthMethod(
                key="password",
                label="Username and password",
                fields=[
                    {"name": "host", "type": "string", "required": True},
                    {"name": "port", "type": "number", "required": False, "default": 3306},
                    # Called `database`, not `schema`. In MySQL they are the same
                    # thing, and offering both would invite a customer to fill in
                    # two boxes that contradict each other.
                    {"name": "database", "type": "string", "required": True},
                    {"name": "username", "type": "string", "required": True},
                    {"name": "password", "type": "secret", "required": True},
                    {"name": "ssl", "type": "boolean", "required": False, "default": True},
                ],
            ),
            AuthMethod(
                key="aws_iam",
                label="AWS IAM authentication (RDS / Aurora)",
                secretless=False,
                fields=[
                    {"name": "host", "type": "string", "required": True},
                    {"name": "username", "type": "string", "required": True},
                    {"name": "port", "type": "number", "required": False, "default": 3306},
                    {"name": "database", "type": "string", "required": True},
                    {"name": "region", "type": "string", "required": True},
                    # Both optional together: leaving them blank uses boto3's
                    # own ambient credential chain — see `aws_iam.py`.
                    {"name": "aws_access_key_id", "type": "string", "required": False},
                    {"name": "aws_secret_access_key", "type": "secret", "required": False},
                    {"name": "aws_session_token", "type": "secret", "required": False},
                    {"name": "ssl", "type": "boolean", "required": False, "default": True},
                ],
            ),
            AuthMethod(
                key="gcp_iam",
                label="GCP IAM authentication (Cloud SQL)",
                secretless=False,
                fields=[
                    {"name": "host", "type": "string", "required": True},
                    {"name": "username", "type": "string", "required": True},
                    {"name": "port", "type": "number", "required": False, "default": 3306},
                    {"name": "database", "type": "string", "required": True},
                    # Blank uses Application Default Credentials instead of an
                    # explicit key — see `gcp_iam.py`.
                    {"name": "service_account_json", "type": "secret", "required": False},
                    {"name": "ssl", "type": "boolean", "required": False, "default": True},
                ],
            ),
        ]

    # ------------------------------------------------------------------ #
    def _engine(self, config: dict[str, Any]):
        from sqlalchemy import create_engine
        from sqlalchemy.engine import URL

        url = config.get("url")
        auth_method = str(config.get("auth_method") or "")
        if not url and auth_method in ("aws_iam", "gcp_iam"):
            host = str(config.get("host") or "")
            database = str(config.get("database") or "")
            username = str(config.get("username") or "")
            if not (host and database and username):
                raise ValueError(f"{auth_method} requires host, database and username.")
            port = int(config.get("port") or 3306)
            # Different clouds, same shape: a short-lived credential minted
            # per connection attempt rather than stored, in the password
            # position of an otherwise ordinary URL.
            token = (
                fetch_rds_token(config, port=port) if auth_method == "aws_iam"
                else fetch_gcp_token(config)
            )
            url = URL.create(
                "mysql+pymysql", username=username, password=token,
                host=host, port=port, database=database,
                query={"ssl_verify_cert": "false"} if config.get("ssl", True) else {},
            )
        if not url:
            # `URL.create` quotes the password correctly — plain f-string
            # interpolation broke PostgreSQL and SQL Server on an ordinary
            # password containing `@`, `:` or `/` (see their `_engine`
            # comments) and broke identically here: a password like
            # `Abdul@123` produced `mysql+pymysql://root:Abdul@123@host/db`,
            # which a URL parser reads as user `root`, password `Abdul`, host
            # `123`, and everything after that mangled into the wrong field —
            # exactly the "can't connect" that looks like a wrong password.
            url = URL.create(
                "mysql+pymysql",
                username=config.get("username"),
                password=config.get("password", ""),
                host=config.get("host", "localhost"),
                port=config.get("port", 3306),
                database=config.get("database"),
                query={"ssl_verify_cert": "false"} if config.get("ssl", True) else {},
            )
        return create_engine(url, pool_pre_ping=True, pool_size=1, max_overflow=0)

    def test(self, config: dict[str, Any]) -> TestResult:
        """Reachability, and an honest read of what we are allowed to do."""
        from sqlalchemy import text as sqltext

        try:
            with self._engine(config).connect() as c:
                c.execute(sqltext("SELECT 1"))
                grants = [r[0] for r in c.execute(sqltext("SHOW GRANTS FOR CURRENT_USER()"))]
        except Exception as exc:  # noqa: BLE001
            return TestResult(
                ok=False, read_only_verified=False,
                detail=(
                    f"{str(exc)[:220]} — check host, port, database name, and "
                    f"that the user may connect FROM THIS ADDRESS: MySQL grants "
                    f"are per host as well as per user, which is the failure "
                    f"that looks like a wrong password."
                ),
            )

        # Parsed from grant text because MySQL has no `has_table_privilege`.
        # Anything we cannot prove is reported as unverified, never assumed safe.
        writeish = re.compile(
            r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|TRUNCATE|ALL PRIVILEGES)\b", re.I)
        can_write = any(writeish.search(g) for g in grants)

        return TestResult(
            ok=True,
            read_only_verified=not can_write,
            permitted_operations=["select"],
            detail=(
                "Connected. Grants show read-only access."
                if not can_write else
                "Connected, but this account can also write. Helix only issues "
                "SELECTs; the grant does not stop anything else from writing. "
                "Use the generated script to create a SELECT-only user."
            ),
            grant_script=self.generate_grant_script(config),
        )

    def discover(self, config: dict[str, Any]) -> list[DiscoveredObject]:
        """Structure only. No values are read here — that is `profile()`."""
        from sqlalchemy import text as sqltext

        db = config.get("database")
        if not db or db in SYSTEM_SCHEMAS:
            return []

        with self._engine(config).connect() as c:
            rows = c.execute(sqltext(
                "SELECT t.TABLE_NAME, t.TABLE_TYPE, c.COLUMN_NAME, c.DATA_TYPE, "
                "       c.IS_NULLABLE, c.ORDINAL_POSITION "
                "  FROM information_schema.TABLES t "
                "  JOIN information_schema.COLUMNS c "
                "    ON c.TABLE_SCHEMA = t.TABLE_SCHEMA AND c.TABLE_NAME = t.TABLE_NAME "
                # TABLE_SCHEMA holds the DATABASE name. A Postgres-shaped query
                # asking for 'public' here matches nothing and reports success
                # with zero objects.
                " WHERE t.TABLE_SCHEMA = :db "
                " ORDER BY t.TABLE_NAME, c.ORDINAL_POSITION"
            ), {"db": db}).all()

            fks = c.execute(sqltext(
                "SELECT TABLE_NAME, COLUMN_NAME, REFERENCED_TABLE_NAME, "
                "       REFERENCED_COLUMN_NAME "
                "  FROM information_schema.KEY_COLUMN_USAGE "
                " WHERE TABLE_SCHEMA = :db AND REFERENCED_TABLE_NAME IS NOT NULL"
            ), {"db": db}).all()

        by_table: dict[str, dict[str, Any]] = {}
        for r in rows:
            entry = by_table.setdefault(r.TABLE_NAME, {
                "kind": "view" if "VIEW" in (r.TABLE_TYPE or "") else "table",
                "columns": [], "fks": [],
            })
            entry["columns"].append({
                "name": r.COLUMN_NAME, "type": r.DATA_TYPE,
                "nullable": r.IS_NULLABLE == "YES",
                "position": r.ORDINAL_POSITION,
            })
        for f in fks:
            if f.TABLE_NAME in by_table:
                by_table[f.TABLE_NAME]["fks"].append({
                    "column": f.COLUMN_NAME,
                    "references_table": f.REFERENCED_TABLE_NAME,
                    "references_column": f.REFERENCED_COLUMN_NAME,
                })

        return [
            DiscoveredObject(
                object_kind=v["kind"],
                # The database IS the schema. Reporting it as such keeps the
                # `schema.table` resource form working across both engines.
                schema_name=db,
                object_name=name,
                columns=v["columns"],
                declared_foreign_keys=v["fks"],
            )
            for name, v in sorted(by_table.items())
        ]

    def profile(
        self, config: dict[str, Any], *, objects: Iterable[str], sample_limit: int = 20
    ) -> list[ProfileResult]:
        """Row counts and samples. **Data plane** — a separate elevation."""
        from sqlalchemy import text as sqltext

        db = config.get("database")
        out: list[ProfileResult] = []
        with self._engine(config).connect() as c:
            for obj in objects:
                table = obj.split(".")[-1]
                try:
                    n = c.execute(sqltext(
                        f"SELECT count(*) FROM {_q(db)}.{_q(table)}")).scalar()
                except Exception:  # noqa: BLE001
                    # A table we cannot read is a fact about grants. Skipped
                    # rather than reported as zero rows, which would read as an
                    # empty table and send a steward looking in the wrong place.
                    continue
                out.append(ProfileResult(object_name=obj, column_name=None, row_count=n))
        return out

    def read(self, config: dict[str, Any], spec: dict[str, Any]) -> Iterable[dict[str, Any]]:
        """Full or watermark-incremental extraction."""
        from sqlalchemy import text as sqltext

        db = config.get("database")
        # `object`/`cursor_column`/`cursor` — not `object_name`/`watermark_column`/
        # `since` — are the keys the framework actually sends: `poll_watermark`
        # and `snapshot_diff` in `app/pulse/events.py` build `spec` with these
        # exact names for every connector. The old keys were never sent by any
        # real caller, so every watermark poll raised `KeyError` before a row
        # was ever read — unreachable until this connector was first tested
        # against a live MySQL server.
        table = str(spec.get("object") or spec.get("object_name")).split(".")[-1]
        column = spec.get("cursor_column")
        since = spec.get("cursor")
        limit = int(spec.get("limit", 10_000))

        sql = f"SELECT * FROM {_q(db)}.{_q(table)}"
        params: dict[str, Any] = {}
        if column and since is not None:
            # The value is a bind parameter; only the identifier is quoted, and
            # it comes from our own discovery output rather than from a caller.
            sql += f" WHERE {_q(column)} > :since"
            params["since"] = since
        if column:
            sql += f" ORDER BY {_q(column)}"
        sql += f" LIMIT {limit}"

        with self._engine(config).connect() as c:
            for row in c.execute(sqltext(sql), params):
                yield dict(row._mapping)

    def health(self, config: dict[str, Any]) -> HealthResult:
        import time

        from sqlalchemy import text as sqltext

        started = time.monotonic()
        try:
            with self._engine(config).connect() as c:
                version = c.execute(sqltext("SELECT version()")).scalar()
            return HealthResult(
                reachable=True,
                latency_ms=int((time.monotonic() - started) * 1000),
                detail=f"MySQL {version}",
            )
        except Exception as exc:  # noqa: BLE001
            return HealthResult(reachable=False, detail=str(exc)[:200])

    def generate_grant_script(self, config: dict[str, Any]) -> str:
        """The exact DDL a DBA runs — including the future-table clause.

        `GRANT SELECT ON db.*` covers tables created later, which is the whole
        reason it is written this way: a point-in-time grant on each table works
        on day one and silently misses every table added afterwards.

        No transaction wrapper. MySQL DDL is not transactional, so a script that
        looked rollback-safe would be lying about what happens if step three
        fails — the explicit REVOKE below is the honest undo.
        """
        db = config.get("database", "<database>")
        user = config.get("username", "helix_reader")
        auth_method = str(config.get("auth_method") or "")
        if auth_method == "aws_iam":
            # RDS/Aurora MySQL's own IAM-auth plugin — the mechanism that lets
            # an IAM auth token be presented in the password position at all.
            # Verify this against current AWS documentation before running:
            # unlike the plain-password path above, this has not been
            # exercised against a live RDS/Aurora instance.
            create_user = (
                f"CREATE USER '{user}'@'%' IDENTIFIED WITH AWSAuthenticationPlugin "
                "AS 'RDS';"
            )
        elif auth_method == "gcp_iam":
            # Cloud SQL for MySQL's own IAM-auth plugin. Postgres on Cloud SQL
            # uses a role grant instead (see postgres.py) — MySQL does not have
            # the same role model, so Google implemented this as a distinct
            # authentication plugin. Verify against current GCP documentation
            # before running; unexercised against a live Cloud SQL instance.
            create_user = (
                f"CREATE USER '{user}' IDENTIFIED WITH 'cloudsql_iam_authentication';"
            )
        else:
            create_user = (
                f"CREATE USER IF NOT EXISTS '{user}'@'%' IDENTIFIED BY "
                "'<set-a-strong-password>';"
            )
        return f"""-- Run as a MySQL administrator.
-- MySQL DDL is NOT transactional: these statements each take effect
-- immediately and cannot be rolled back as a group. The revoke at the bottom
-- is the undo.

{create_user}

-- Database-wide, so tables created AFTER today are covered. A per-table grant
-- works on day one and silently misses everything added later.
GRANT SELECT ON {db}.* TO '{user}'@'%';

-- Needed for discovery to see declared foreign keys.
GRANT SELECT ON information_schema.* TO '{user}'@'%';

FLUSH PRIVILEGES;

-- To undo:
-- REVOKE ALL PRIVILEGES ON {db}.* FROM '{user}'@'%';
-- DROP USER '{user}'@'%';
"""
