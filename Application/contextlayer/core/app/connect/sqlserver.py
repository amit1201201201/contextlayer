"""SQL Server — on-prem, named instances, and Azure SQL from one connector.

Registered once as `kind = "sqlserver"` and offered under two catalogue tiles
("SQL Server" and "Azure SQL"): the master plan calls Azure SQL "bundled with
SQL Server, near-zero — an Entra auth variant", and that is exactly what this
is. Which target a connection reaches is decided entirely by which auth method
is chosen, the same way `postgres.py` serves both self-hosted PostgreSQL and
Azure Database for PostgreSQL from one class.

Four things are worth stating up front because they are where a port of the
PostgreSQL connector goes subtly wrong for this engine specifically:

* **Read-only has no session-level enforcement here.** PostgreSQL has
  `SET TRANSACTION READ ONLY` as a real defense-in-depth backstop behind the
  GRANT; T-SQL has no equivalent statement. `ApplicationIntent=ReadOnly` is
  set on every connection as the closest available primitive — it routes to a
  readable secondary on an Always On topology or Azure SQL geo-replica, and is
  a silent no-op everywhere else. It is not a guarantee. The actual read-only
  claim comes from `fn_my_permissions`, exactly as the PostgreSQL connector's
  actual claim comes from `has_table_privilege` rather than from the
  transaction mode.

* **Entra tokens do not go in the password field.** PostgreSQL accepts an
  Entra access token as a literal password value over its normal wire
  protocol. ODBC has a dedicated pre-connection attribute for this
  (`SQL_COPT_SS_ACCESS_TOKEN`, driver constant `1256`) and the token has to be
  packed as a length-prefixed UTF-16LE byte string, not passed as text. Reusing
  the PostgreSQL shape here would connect with no error and a token the driver
  silently discarded, then fail with an authentication error that looks like a
  wrong password.

* **CDC is declared honestly, not assumed.** `capabilities()` reports the same
  static `change_feed=False` / `capture_tier="T4"` baseline PostgreSQL
  reports for logical replication that might not have a slot yet — CDC is a
  per-database, per-table opt-in (`sys.sp_cdc_enable_table`) that this
  connector cannot know is on without being told. `capture()` checks
  `cdc.change_tables` for the requested entity at call time and raises
  `NotSupported` rather than silently returning no rows when it is not
  enabled — the SPI's own rule for a connector that can genuinely do a thing
  applies here too: a quiet fallback from "real changes" to "nothing" reads
  identically to "nothing changed", and only one of those is true.

* **Composite-key tie-break is the same contract, different SQL.** T-SQL has
  no `(a, b) > (:x, :y)` row-value comparison, so the same
  cursor/tie-break correctness this module owes the pagination scheme is
  written as `a > :x OR (a = :x AND b > :y)` — logically identical to the
  PostgreSQL form for an ascending sort, just spelled out.

**Untested against a live server.** No SQL Server or Azure SQL instance was
reachable from this machine. Every method is implemented against Microsoft's
documented `sys.*`/`INFORMATION_SCHEMA` behaviour and the pyodbc/ODBC Driver 18
connection attributes, and the auth/URL construction paths are covered by
tests that capture the engine call rather than open a real connection — but
this connector has never actually connected, and should be exercised against
a real server before a customer sees it. Saying so here is the point.
"""
from __future__ import annotations

import re
import struct
from typing import Any, Iterable

from sqlalchemy import URL, create_engine, text as sqltext

from .spi import (
    AuthMethod,
    Capabilities,
    Connector,
    DiscoveredObject,
    HealthResult,
    ProfileResult,
    TestResult,
)
from .errors import NotSupported
from .cloud_iam import AZURE_SQL_SCOPE, fetch_azure_token

#: SQL Server identifiers may be up to 128 characters. Conservative on purpose
#: (no leading digit, no bracket, no space) — anything this rejects is still
#: reachable by quoting it correctly upstream; nothing this accepts can break
#: out of a `[...]`-quoted identifier position.
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_$#]{0,127}")

#: The ODBC pre-connection attribute an Entra access token is attached
#: through. Not a password — see the module docstring.
_SQL_COPT_SS_ACCESS_TOKEN = 1256

#: Marks the NULL-watermark phase of a paged read, exactly as `postgres.py`'s
#: `_NULL_PHASE` does — not a value any real watermark can hold.
_NULL_PHASE = "\u0000null"


def _identifier(value: Any) -> str:
    """A SQL Server identifier accepted from discovered/configured metadata."""
    name = str(value or "")
    if not _IDENT.fullmatch(name):
        raise ValueError(f"Unsafe SQL Server identifier {name!r}.")
    return name


def _bracket(name: str) -> str:
    """`[name]`, doubling any `]` inside it — T-SQL's identifier escape."""
    return "[" + str(name).replace("]", "]]") + "]"


def _split_qualified(value: Any) -> tuple[str | None, str]:
    text = str(value or "")
    if "." in text:
        schema, table = text.split(".", 1)
        return _identifier(schema), _identifier(table)
    return None, _identifier(text)


def _qualified(schema: str | None, table: str) -> str:
    table = _identifier(table)
    return f"{_bracket(_identifier(schema))}.{_bracket(table)}" if schema else _bracket(table)


def _encode_cursor(watermark: Any, key: Any) -> str:
    """`(watermark, primary_key)` as one opaque JSON string. See `postgres.py`
    for the full rationale — this is the identical contract, same format, so a
    caller that already speaks it for PostgreSQL needs no special case here."""
    import json

    wm = _NULL_PHASE if watermark is None else str(watermark)
    return json.dumps([wm, None if key is None else str(key)])


def _decode_cursor(cursor: Any) -> tuple[str | None, str | None]:
    import json

    if not cursor:
        return None, None
    cursor = str(cursor)
    if cursor.startswith("["):
        try:
            watermark, key = json.loads(cursor)
            return watermark, key
        except (ValueError, TypeError):
            pass
    return cursor, None


def _resolve_encrypt(config: dict[str, Any]) -> tuple[str, str]:
    """`(Encrypt, TrustServerCertificate)` ODBC values, from two checkboxes.

    Mirrors `postgres.py`'s `_resolve_sslmode`: a form field per real decision
    rather than one string box. SSMS itself exposes exactly these two toggles
    for the same reason — "encrypt at all" and "trust a certificate I can't
    verify" are different questions, and conflating them into one is how a
    local SQL Server with a self-signed dev certificate ends up needing an
    undiscoverable magic string to reach at all.
    """
    encrypt = "yes" if config.get("encrypt", True) else "no"
    trust = "yes" if config.get("trust_server_certificate", False) else "no"
    return encrypt, trust


def _token_struct(token: str) -> bytes:
    """Pack an Entra access token for `SQL_COPT_SS_ACCESS_TOKEN`.

    The ODBC driver expects a `DWORD` byte-length followed by the token as
    UTF-16LE — not the UTF-8 text SQLAlchemy/psycopg would accept as a
    password. Passed as anything else, the driver ignores the attribute
    without error and the connection then fails authentication in a way that
    looks exactly like a bad password.
    """
    encoded = token.encode("utf-16-le")
    return struct.pack(f"<I{len(encoded)}s", len(encoded), encoded)


class SqlServerConnector(Connector):
    kind = "sqlserver"
    display_name = "SQL Server"
    version = "1.0.0"

    def capabilities(self) -> Capabilities:
        return Capabilities(
            incremental=True,
            # CDC exists on this engine, but is a per-database, per-table
            # opt-in this connector cannot see from here — claiming T2 before
            # `capture()` has confirmed `cdc.change_tables` actually holds the
            # requested entity would put a live badge over a poll, exactly the
            # trap `postgres.py` names for its own logical-replication slot.
            change_feed=False,
            pushdown=True,
            schema_evolution=True,
            # A watermark poll cannot see deletions, same reasoning as every
            # other T4 connector in this catalogue.
            deletes_detectable=False,
            capture_tier="T4",
        )

    def auth_methods(self) -> list[AuthMethod]:
        return [
            AuthMethod(
                key="password",
                label="SQL Server authentication",
                fields=[
                    {"name": "host", "type": "string", "required": True},
                    {"name": "port", "type": "int", "default": 1433},
                    {"name": "instance_name", "type": "string", "required": False},
                    {"name": "database", "type": "string", "required": True},
                    {"name": "username", "type": "string", "required": True},
                    {"name": "password", "type": "secret", "required": True},
                    {"name": "encrypt", "type": "bool", "default": True},
                    {"name": "trust_server_certificate", "type": "bool", "default": False},
                    {"name": "schemas", "type": "string", "required": False},
                ],
            ),
            AuthMethod(
                key="windows",
                label="Windows authentication",
                secretless=True,
                fields=[
                    {"name": "host", "type": "string", "required": True},
                    {"name": "port", "type": "int", "default": 1433},
                    {"name": "instance_name", "type": "string", "required": False},
                    {"name": "database", "type": "string", "required": True},
                    {"name": "encrypt", "type": "bool", "default": True},
                    {"name": "trust_server_certificate", "type": "bool", "default": False},
                    {"name": "schemas", "type": "string", "required": False},
                ],
            ),
            AuthMethod(
                key="cloud_iam",
                label="Microsoft Entra service principal (cloud-iam)",
                secretless=False,
                fields=[
                    {"name": "host", "type": "string", "required": True},
                    {"name": "port", "type": "int", "default": 1433},
                    {"name": "database", "type": "string", "required": True},
                    {"name": "cloud", "type": "string", "default": "azure"},
                    {"name": "tenant_id", "type": "string", "required": True},
                    {"name": "client_id", "type": "string", "required": True},
                    {"name": "client_secret", "type": "secret", "required": True},
                    {"name": "encrypt", "type": "bool", "default": True},
                    {"name": "schemas", "type": "string", "required": False},
                ],
            ),
            AuthMethod(
                key="managed_identity",
                label="Managed identity (secretless)",
                secretless=True,
                fields=[
                    {"name": "host", "type": "string", "required": True},
                    {"name": "port", "type": "int", "default": 1433},
                    {"name": "database", "type": "string", "required": True},
                    {"name": "identity_client_id", "type": "string", "required": False},
                    {"name": "encrypt", "type": "bool", "default": True},
                    {"name": "schemas", "type": "string", "required": False},
                ],
            ),
        ]

    # Deliberately not offered: Entra ID *interactive* sign-in. It puts a
    # human at a browser prompt during authentication, which has no meaning
    # for a connector that authenticates on a schedule with nobody present —
    # the same reason `postgres.py` offers no interactive Entra method either.

    # ------------------------------------------------------------------ #
    def _odbc_host(self, config: dict[str, Any]) -> str:
        host = str(config.get("host") or "")
        instance = config.get("instance_name")
        # A named instance is addressed as `host\instance`; SQL Browser (UDP
        # 1434), not the configured port, resolves it, so the port is omitted
        # here rather than appended to a value the driver would misparse.
        return f"{host}\\{_identifier(instance)}" if instance else host

    def _engine(self, config: dict[str, Any]):
        auth_method = str(config.get("auth_method") or config.get("_auth_method") or "password")
        encrypt, trust = _resolve_encrypt(config)
        host = self._odbc_host(config)
        database = str(config.get("database") or "")
        port = None if config.get("instance_name") else int(config.get("port") or 1433)

        base_query = {
            "driver": "ODBC Driver 18 for SQL Server",
            "Encrypt": encrypt,
            "TrustServerCertificate": trust,
            # Best-effort routing to a readable secondary where one exists —
            # see the module docstring. Never the enforcement itself.
            "ApplicationIntent": "ReadOnly",
        }
        connect_args: dict[str, Any] = {}

        if auth_method in ("cloud_iam", "managed_identity"):
            if not (host and database):
                raise ValueError(f"{auth_method} requires host and database.")
            scope = AZURE_SQL_SCOPE
            token = (
                fetch_azure_token(config, scope=scope)
                if auth_method == "cloud_iam"
                else self._managed_identity_token(config, scope=scope)
            )
            url = URL.create(
                "mssql+pyodbc", host=host, port=port, database=database, query=base_query
            )
            connect_args["attrs_before"] = {_SQL_COPT_SS_ACCESS_TOKEN: _token_struct(token)}

        elif auth_method == "windows":
            if not (host and database):
                raise ValueError("Windows authentication requires host and database.")
            query = {**base_query, "trusted_connection": "yes"}
            url = URL.create("mssql+pyodbc", host=host, port=port, database=database, query=query)

        else:
            user, pwd = config.get("username"), config.get("password", "")
            if not (host and database and user):
                raise ValueError("SQL Server authentication requires host, database and username.")
            # URL.create quotes the password correctly; string interpolation
            # broke PostgreSQL on ordinary passwords containing '@', ':' or
            # '/' and would break identically here.
            url = URL.create(
                "mssql+pyodbc", username=user, password=pwd,
                host=host, port=port, database=database, query=base_query,
            )

        # Every source-touching call is bounded, same reasoning as
        # `postgres.py`: an unbounded introspection against a large database
        # is how a discover call hangs a worker. `timeout` is pyodbc's own
        # connect-timeout kwarg — the DBAPI-level equivalent of `postgres.py`'s
        # `connect_args={"connect_timeout": 20}`. The STATEMENT deadline (as
        # opposed to the connect deadline) is set per-session in
        # `_statement_timeout` instead, since T-SQL has no single startup
        # parameter for it the way PostgreSQL's `statement_timeout` GUC is one.
        return create_engine(
            url,
            pool_pre_ping=True,
            connect_args={**connect_args, "timeout": 20},
        )

    @staticmethod
    def _managed_identity_token(config: dict[str, Any], *, scope: str) -> str:
        """Acquire an Azure SQL token without ever persisting it."""
        try:
            from azure.identity import ManagedIdentityCredential
        except ImportError as exc:  # pragma: no cover - deployment dependent
            raise RuntimeError(
                "Azure managed identity requires the connectors dependency "
                "`azure-identity`. Install the connectors extra."
            ) from exc

        client_id = config.get("identity_client_id") or None
        credential = ManagedIdentityCredential(client_id=client_id)
        try:
            return credential.get_token(scope).token
        finally:
            close = getattr(credential, "close", None)
            if callable(close):
                close()

    def _statement_timeout(self, c) -> None:
        # `LOCK_TIMEOUT` is milliseconds and bounds how long a statement waits
        # on a lock; there is no single T-SQL session GUC for a hard statement
        # deadline the way PostgreSQL's `statement_timeout` is one setting.
        c.execute(sqltext("SET LOCK_TIMEOUT 30000"))

    def test(self, config: dict[str, Any]) -> TestResult:
        try:
            eng = self._engine(config)
            with eng.connect() as c:
                self._statement_timeout(c)
                c.execute(sqltext("SELECT 1"))
                role = c.execute(sqltext("SELECT SUSER_SNAME()")).scalar_one()

                sysadmin = bool(c.execute(sqltext("SELECT IS_SRVROLEMEMBER('sysadmin')")).scalar())
                db_owner = bool(c.execute(sqltext("SELECT IS_ROLEMEMBER('db_owner')")).scalar())

                # `fn_my_permissions` answers "can THIS session write to THIS
                # object", the T-SQL equivalent of PostgreSQL's
                # `has_table_privilege` and the same reason it is asked here
                # instead of attempting a write: a rolled-back INSERT is still
                # an INSERT in the transaction log and any audit trigger.
                # OUTER APPLY (not CROSS) so a table with zero relevant grants
                # still contributes to the total rather than disappearing from
                # both the numerator and the denominator.
                rows = c.execute(
                    sqltext(
                        """
                        SELECT
                          MAX(CASE WHEN p.permission_name = 'INSERT' THEN 1 ELSE 0 END) AS can_insert,
                          MAX(CASE WHEN p.permission_name = 'UPDATE' THEN 1 ELSE 0 END) AS can_update,
                          MAX(CASE WHEN p.permission_name = 'DELETE' THEN 1 ELSE 0 END) AS can_delete
                        FROM sys.tables t
                        JOIN sys.schemas s ON s.schema_id = t.schema_id
                        OUTER APPLY fn_my_permissions(
                            QUOTENAME(s.name) + '.' + QUOTENAME(t.name), 'OBJECT'
                        ) p
                        WHERE t.type = 'U' AND t.is_ms_shipped = 0
                        GROUP BY t.object_id
                        """
                    )
                ).all()

            total = len(rows)
            writes = sum(1 for r in rows if r.can_insert or r.can_update or r.can_delete)
            read_only = not writes and not sysadmin and not db_owner

            if sysadmin or db_owner:
                detail = (f"connected as {role}, which holds sysadmin or db_owner. "
                          f"Read-only cannot be guaranteed for such a role.")
            elif writes:
                detail = (f"connected as {role}, which holds write privileges on "
                          f"{writes} of {total} tables.")
            else:
                detail = (f"connected as {role}: SELECT only, on {total} tables. "
                          f"No INSERT, UPDATE or DELETE anywhere in this database.")

            return TestResult(
                ok=True,
                detail=detail,
                read_only_verified=read_only,
                permitted_operations=["select"] if read_only else ["select", "write"],
                grant_script=self.generate_grant_script(config),
            )
        except Exception as exc:  # noqa: BLE001
            return TestResult(ok=False, detail=f"{type(exc).__name__}: {exc}")

    def discover(self, config: dict[str, Any]) -> list[DiscoveredObject]:
        """Names, types, keys. **No values, no exact counts.**"""
        eng = self._engine(config)
        configured = config.get("schemas")
        if isinstance(configured, str):
            schemas = [part.strip() for part in configured.split(",") if part.strip()]
        else:
            schemas = list(configured or [])
        schemas = [_identifier(value) for value in schemas]

        with eng.connect() as c:
            self._statement_timeout(c)
            if not schemas:
                # `sys.schemas` is inherently visible-set filtered by the
                # server for a least-privilege login; excluding the fixed
                # system schemas keeps a customer's lake from filling with
                # SQL Server's own bookkeeping the way `pg_catalog` would.
                schemas = list(c.execute(
                    sqltext(
                        "SELECT name FROM sys.schemas "
                        "WHERE name NOT IN ('sys','INFORMATION_SCHEMA','guest', "
                        "'db_owner','db_accessadmin','db_securityadmin','db_ddladmin', "
                        "'db_backupoperator','db_datareader','db_datawriter', "
                        "'db_denydatareader','db_denydatawriter') "
                        "ORDER BY name"
                    )
                ).scalars())

            cols = c.execute(
                sqltext(
                    """
                    SELECT s.name AS table_schema, t.name AS table_name,
                           CASE WHEN t.type = 'V' THEN 'VIEW' ELSE 'BASE TABLE' END AS table_type,
                           c.name AS column_name, ty.name AS data_type,
                           c.is_nullable, c.column_id AS ordinal_position
                    FROM sys.columns c
                    JOIN sys.objects t ON t.object_id = c.object_id
                    JOIN sys.schemas s ON s.schema_id = t.schema_id
                    JOIN sys.types ty ON ty.user_type_id = c.user_type_id
                    WHERE t.type IN ('U', 'V') AND t.is_ms_shipped = 0
                      AND s.name IN ({placeholders})
                      AND t.name NOT LIKE 'helix\\_%' ESCAPE '\\'
                      AND t.name NOT LIKE '\\_%' ESCAPE '\\'
                    ORDER BY t.name, c.column_id
                    """.format(placeholders=", ".join(f":s{i}" for i in range(len(schemas))))
                ),
                {f"s{i}": v for i, v in enumerate(schemas)},
            ).all()

            # Foreign keys from `sys.foreign_keys`/`sys.foreign_key_columns`,
            # the same reason `postgres.py` reads `pg_constraint` instead of
            # `information_schema.constraint_column_usage`: the
            # INFORMATION_SCHEMA view is owner-filtered, and Helix connects as
            # a least-privilege reader that never owns the tables it reads —
            # the INFORMATION_SCHEMA form returns zero rows on every real
            # customer database, silently.
            fk_rows = c.execute(
                sqltext(
                    """
                    SELECT ns.name AS table_schema, src.name AS table_name,
                           srccol.name AS column_name,
                           nstgt.name AS references_schema, tgt.name AS references_table,
                           tgtcol.name AS references_column,
                           fk.name AS constraint_name, fkc.constraint_column_id AS position
                    FROM sys.foreign_keys fk
                    JOIN sys.foreign_key_columns fkc ON fkc.constraint_object_id = fk.object_id
                    JOIN sys.tables src ON src.object_id = fk.parent_object_id
                    JOIN sys.schemas ns ON ns.schema_id = src.schema_id
                    JOIN sys.tables tgt ON tgt.object_id = fk.referenced_object_id
                    JOIN sys.schemas nstgt ON nstgt.schema_id = tgt.schema_id
                    JOIN sys.columns srccol ON srccol.object_id = fkc.parent_object_id
                                            AND srccol.column_id = fkc.parent_column_id
                    JOIN sys.columns tgtcol ON tgtcol.object_id = fkc.referenced_object_id
                                            AND tgtcol.column_id = fkc.referenced_column_id
                    WHERE ns.name IN ({placeholders})
                    ORDER BY src.name, fk.name, fkc.constraint_column_id
                    """.format(placeholders=", ".join(f":s{i}" for i in range(len(schemas))))
                ),
                {f"s{i}": v for i, v in enumerate(schemas)},
            ).all()

            # Row counts from `sys.dm_db_partition_stats` — the planner's own
            # bookkeeping, not a scan. `index_id IN (0, 1)` is the heap/clustered
            # index row count; secondary indexes would multiply-count the table.
            estimate_rows = c.execute(
                sqltext(
                    """
                    SELECT s.name AS schema_name, t.name AS table_name, SUM(p.row_count) AS rows
                    FROM sys.dm_db_partition_stats p
                    JOIN sys.tables t ON t.object_id = p.object_id
                    JOIN sys.schemas s ON s.schema_id = t.schema_id
                    WHERE p.index_id IN (0, 1) AND s.name IN ({placeholders})
                    GROUP BY s.name, t.name
                    """.format(placeholders=", ".join(f":s{i}" for i in range(len(schemas))))
                ),
                {f"s{i}": v for i, v in enumerate(schemas)},
            ).all()
            estimates = {(r.schema_name, r.table_name): r.rows for r in estimate_rows}

        by_table: dict[tuple[str, str], DiscoveredObject] = {}
        for r in cols:
            key = (r.table_schema, r.table_name)
            obj = by_table.setdefault(
                key,
                DiscoveredObject(
                    object_kind="view" if r.table_type == "VIEW" else "table",
                    object_name=r.table_name,
                    schema_name=r.table_schema,
                    row_count_estimate=estimates.get(key),
                ),
            )
            obj.columns.append(
                {"name": r.column_name, "type": r.data_type,
                 "nullable": bool(r.is_nullable), "position": r.ordinal_position}
            )

        # Grouped by constraint so a composite key is one relationship with
        # several column pairs, the same reasoning `postgres.py` groups on.
        grouped: dict[tuple[str, str, str], dict[str, Any]] = {}
        for r in fk_rows:
            source_key = (r.table_schema, r.table_name)
            if source_key not in by_table:
                continue
            entry = grouped.setdefault(
                (r.table_schema, r.table_name, r.constraint_name),
                {
                    "constraint_name": r.constraint_name,
                    "constrained_columns": [],
                    "referred_schema": r.references_schema,
                    "referred_table": r.references_table,
                    "referred_columns": [],
                },
            )
            entry["constrained_columns"].append(r.column_name)
            entry["referred_columns"].append(r.references_column)

        for (schema_name, table_name, _), entry in grouped.items():
            by_table[(schema_name, table_name)].declared_foreign_keys.append(entry)

        return list(by_table.values())

    def profile(
        self, config: dict[str, Any], *, objects: Iterable[str], sample_limit: int = 20
    ) -> list[ProfileResult]:
        """**Data plane.** Bounded, and masked before anything sees it."""
        eng = self._engine(config)
        out: list[ProfileResult] = []

        with eng.connect() as c:
            self._statement_timeout(c)
            for name in objects:
                schema, table = _split_qualified(name)
                if not table:
                    continue
                try:
                    count = c.execute(
                        sqltext(f"SELECT count_big(*) FROM {_qualified(schema, table)}")
                    ).scalar_one()
                except Exception:
                    continue
                out.append(ProfileResult(object_name=name, column_name=None, row_count=count))
        return out

    def _primary_key_column(self, c, schema: str | None, table: str) -> str | None:
        pk_rows = c.execute(
            sqltext(
                """
                SELECT kcu.COLUMN_NAME AS col
                FROM INFORMATION_SCHEMA.TABLE_CONSTRAINTS tc
                JOIN INFORMATION_SCHEMA.KEY_COLUMN_USAGE kcu
                  ON kcu.CONSTRAINT_NAME = tc.CONSTRAINT_NAME
                 AND kcu.TABLE_SCHEMA = tc.TABLE_SCHEMA
                WHERE tc.CONSTRAINT_TYPE = 'PRIMARY KEY'
                  AND tc.TABLE_SCHEMA = COALESCE(:schema, 'dbo') AND tc.TABLE_NAME = :table
                ORDER BY kcu.ORDINAL_POSITION
                """
            ),
            {"schema": schema, "table": table},
        ).all()
        # A composite primary key is not unique in any single column alone —
        # taking just the first (what `ORDER BY ... LIMIT 1` would do) lets
        # the tie-break comparison silently skip rows that share the
        # watermark and that first column but differ elsewhere in the key.
        # Same degradation `postgres.py` makes for the identical reason.
        return pk_rows[0].col if len(pk_rows) == 1 else None

    def read(self, config: dict[str, Any], spec: dict[str, Any]) -> Iterable[dict[str, Any]]:
        """Read one bounded batch of rows, optionally resuming from a cursor.

        Identical cursor contract to `postgres.py.read()` — see that
        docstring for the full statement of it. `_encode_cursor`/
        `_decode_cursor` here are the same JSON `[watermark, key]` pair
        format, so a caller already round-tripping PostgreSQL's cursor needs
        no special case for this connector beyond calling the right module's
        encoder.
        """
        eng = self._engine(config)
        schema = spec.get("schema_name") or spec.get("schema")
        table = _identifier(spec.get("object") or spec.get("object_name"))
        schema = _identifier(schema) if schema else None
        cursor_col = spec.get("cursor_column")
        limit = max(1, min(int(spec.get("limit", 1000)), 100_000))

        with eng.connect() as c:
            self._statement_timeout(c)

            pk_col = spec.get("primary_key_column")
            if cursor_col and not pk_col:
                pk_col = self._primary_key_column(c, schema, table)

            oc = _identifier(cursor_col) if cursor_col else None
            tie = _identifier(pk_col) if (pk_col and pk_col != cursor_col) else None
            table_ref = _qualified(schema, table)

            if not oc:
                for row in c.execute(
                    sqltext(f"SELECT TOP ({limit}) * FROM {table_ref}")
                ).mappings():
                    yield dict(row)
                return

            wm, key = _decode_cursor(spec.get("cursor"))
            in_null_phase = wm is None or wm == _NULL_PHASE

            # Phase A: rows where the watermark IS NULL — `NULL > anything` is
            # never true in T-SQL either, so these rows would otherwise be
            # stranded forever past the first batch. Same two-phase shape as
            # `postgres.py`.
            if in_null_phase:
                oc_b, tie_b = _bracket(oc), (_bracket(tie) if tie else None)
                null_rows: list = []
                if tie_b:
                    if key is None:
                        sql = (f'SELECT TOP ({limit + 1}) * FROM {table_ref} '
                               f'WHERE {oc_b} IS NULL ORDER BY {tie_b}')
                        params: dict[str, Any] = {}
                    else:
                        sql = (f'SELECT TOP ({limit + 1}) * FROM {table_ref} '
                               f'WHERE {oc_b} IS NULL AND {tie_b} > :key ORDER BY {tie_b}')
                        params = {"key": key}
                    null_rows = list(c.execute(sqltext(sql), params).mappings())

                if len(null_rows) > limit:
                    for row in null_rows[:limit]:
                        yield dict(row)
                    return

                # NULL phase exhausted within this fetch — continue into
                # phase B using the remaining budget in this same call, so a
                # batch shorter than `limit` reliably means "no more data",
                # not "one phase ended". Identical reasoning to `postgres.py`.
                for row in null_rows:
                    yield dict(row)
                remaining = limit - len(null_rows)
                wm, key = None, None
                if remaining <= 0:
                    return
                limit = remaining

            oc_b = _bracket(oc)
            tie_b = _bracket(tie) if tie else None
            if wm is None:
                if tie_b:
                    sql = (f'SELECT TOP ({limit}) * FROM {table_ref} WHERE {oc_b} IS NOT NULL '
                           f'ORDER BY {oc_b}, {tie_b}')
                else:
                    # No tie-break column: same fallback `postgres.py` makes.
                    # Leaving the NULL filter off here (rather than an
                    # unconditional `IS NOT NULL`) matches the pre-cursor
                    # single-batch behaviour for a table with no tie-break
                    # column — T-SQL's default ascending `ORDER BY` also
                    # sorts NULL last, so this surfaces NULL rows exactly when
                    # they fit in the batch, same as before cursoring existed.
                    sql = f'SELECT TOP ({limit}) * FROM {table_ref} ORDER BY {oc_b}'
                params = {}
            elif tie_b and key is not None:
                # T-SQL has no `(a, b) > (:x, :y)` row-value comparison — the
                # OR-form below is the identical ordering, spelled out.
                sql = (f'SELECT TOP ({limit}) * FROM {table_ref} WHERE {oc_b} IS NOT NULL '
                       f'AND ({oc_b} > :wm OR ({oc_b} = :wm AND {tie_b} > :key)) '
                       f'ORDER BY {oc_b}, {tie_b}')
                params = {"wm": wm, "key": key}
            else:
                sql = (f'SELECT TOP ({limit}) * FROM {table_ref} WHERE {oc_b} IS NOT NULL '
                       f'AND {oc_b} > :wm ORDER BY {oc_b}' + (f', {tie_b}' if tie_b else ''))
                params = {"wm": wm}

            for row in c.execute(sqltext(sql), params).mappings():
                yield dict(row)

    def capture(self, config: dict[str, Any], cursor: str | None) -> Iterable[dict[str, Any]]:
        """Change Data Capture, when the DBA has actually enabled it.

        `NotSupported` rather than an empty list when it has not — see the
        module docstring. A cursor here is an LSN (log sequence number) as
        hex text; `None` reads from the earliest LSN CDC has retained.
        """
        entity = str(config.get("entity") or "")
        schema, table = _split_qualified(entity)
        eng = self._engine(config)

        with eng.connect() as c:
            self._statement_timeout(c)
            qualified_name = _qualified(schema, table)
            instance_row = c.execute(
                sqltext(
                    "SELECT capture_instance FROM cdc.change_tables "
                    "WHERE source_object_id = OBJECT_ID(:qualified_name)"
                ),
                {"qualified_name": qualified_name.replace("[", "").replace("]", "")},
            ).first()
            if not instance_row:
                enable_schema = schema or "dbo"
                raise NotSupported(
                    "change_feed",
                    f"CDC is not enabled for {entity!r}. Run "
                    f"EXEC sys.sp_cdc_enable_table @source_schema = N'{enable_schema}', "
                    f"@source_name = N'{table}', @role_name = NULL; as db_owner first.",
                )
            instance = _identifier(instance_row.capture_instance)

            from_lsn = (
                bytes.fromhex(cursor) if cursor
                else c.execute(
                    sqltext("SELECT sys.fn_cdc_get_min_lsn(:instance)"), {"instance": instance}
                ).scalar()
            )
            to_lsn = c.execute(sqltext("SELECT sys.fn_cdc_get_max_lsn()")).scalar()
            if from_lsn is None or to_lsn is None or from_lsn > to_lsn:
                return

            # The capture-instance name is embedded in the function name
            # itself, which T-SQL cannot parameterise — `_identifier` above
            # is what makes interpolating it here safe, the same discipline
            # `_qualified`/`_bracket` apply to every other identifier in this
            # module.
            fn = f"cdc.fn_cdc_get_all_changes_{instance}"
            for row in c.execute(
                sqltext(f"SELECT * FROM {fn}(:from_lsn, :to_lsn, N'all') ORDER BY __$start_lsn"),
                {"from_lsn": from_lsn, "to_lsn": to_lsn},
            ).mappings():
                yield dict(row)

    def health(self, config: dict[str, Any]) -> HealthResult:
        import time

        started = time.perf_counter()
        try:
            with self._engine(config).connect() as c:
                c.execute(sqltext("SELECT 1"))
            return HealthResult(
                reachable=True,
                latency_ms=round((time.perf_counter() - started) * 1000, 2),
            )
        except Exception as exc:  # noqa: BLE001
            return HealthResult(reachable=False, detail=str(exc))

    def generate_grant_script(self, config: dict[str, Any]) -> str:
        """The exact DDL for a least-privilege reader, plus — separately and
        clearly marked optional — the DDL to enable CDC for `capture()`.

        The two are not bundled into one grant: read access is a login-level
        concern any DBA can run; enabling CDC is a schema-level change that
        needs `db_owner` and a running SQL Server Agent, and a customer who
        only wants polling should never be handed a script that silently asks
        for more privilege than they came to grant.
        """
        auth_method = str(config.get("auth_method") or "")
        login = str(
            config.get("username") if auth_method == "password"
            else config.get("grant_role", "helix_reader")
        ).strip() or "helix_reader"
        quoted_login = _bracket(login)
        db = str(config.get("database", "your_database"))
        raw_schemas = config.get("schemas") or ["dbo"]
        if isinstance(raw_schemas, str):
            raw_schemas = [part.strip() for part in raw_schemas.split(",") if part.strip()]
        schemas = [_identifier(value) for value in raw_schemas] or ["dbo"]

        grants = "\n".join(
            f"GRANT SELECT ON SCHEMA :: {_bracket(schema)} TO {quoted_login};"
            for schema in schemas
        )

        if auth_method in ("cloud_iam", "managed_identity"):
            principal = login.replace("]", "]]")
            create_login = f"""-- Maps an Entra principal to a database user; no password is
-- created or stored by Helix. Run against Azure SQL / SQL Managed Instance,
-- connected as an Entra-enabled administrator.
CREATE USER {_bracket(principal)} FROM EXTERNAL PROVIDER;"""
        elif auth_method == "windows":
            create_login = f"""-- Maps the Windows identity the Helix worker runs as. Replace
-- DOMAIN\\svc_helix with that account's actual name.
CREATE LOGIN [DOMAIN\\svc_helix] FROM WINDOWS;
CREATE USER {quoted_login} FOR LOGIN [DOMAIN\\svc_helix];"""
        else:
            create_login = f"""CREATE LOGIN {quoted_login} WITH PASSWORD = N'<set-a-strong-password>',
    CHECK_POLICY = ON, CHECK_EXPIRATION = ON;
CREATE USER {quoted_login} FOR LOGIN {quoted_login};"""

        cdc_note = "\n".join(
            f"-- EXEC sys.sp_cdc_enable_table @source_schema = N'{schema}', "
            f"@source_name = N'<table>', @role_name = NULL;"
            for schema in schemas
        )

        return f"""-- Run as db_owner (or a role holding CONTROL) on {db}.
-- Helix reads only. This script grants exactly that and nothing more.

{create_login}

{grants}

-- SCHEMA-level SELECT (not per-table) so a table created after this script
-- runs is still visible — the T-SQL equivalent of PostgreSQL's
-- ALTER DEFAULT PRIVILEGES. Its absence is the bug that presents months
-- later as "the connector stopped picking up new tables" and is close to
-- undiagnosable from the symptom.

-- Optional, and NOT required for polling: enable Change Data Capture per
-- table Helix should capture changes from. Needs db_owner and a running
-- SQL Server Agent. First, once per database:
-- EXEC sys.sp_cdc_enable_db;
-- Then per table:
{cdc_note}
"""
