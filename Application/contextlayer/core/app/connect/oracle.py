"""Oracle Database — no OSS CDC library exists for it, so `capture()` is a
hand-written LogMiner reader, the same reasoning `sqlserver.py` (CDC tables)
and `postgres.py` (logical replication) already carry.

Three things make Oracle its own connector rather than a variant of the other
two relational ones:

* **Identifiers fold to UPPERCASE unless quoted.** `SELECT * FROM employees`
  actually queries `EMPLOYEES` — Oracle's own case-folding, not a bug in this
  module. Every identifier this connector emits or accepts back is quoted, so
  a table created as `"Employees"` (case-sensitive, quoted at creation) and
  one created as `employees` (folded to `EMPLOYEES`) are both addressed
  correctly rather than one of them silently failing to be found.
* **"Schema" IS a user**, not a separate namespace a user owns — the same
  shape MySQL's module docstring calls out for "database", for the same
  reason: code that assumes a Postgres-shaped `schema.table` two-level
  namespace already has the right shape here by accident, but the exclusion
  list for what NOT to discover is Oracle's own shipped schemas, not
  `information_schema`.
* **A service is addressed by service name or SID, not a bare database
  name.** The `password` auth method below offers `service_name` as the
  modern, recommended field and `sid` as the legacy alternate; exactly one of
  the two must be given.

**Untested against a live server.** No Oracle instance was reachable from this
machine, so `test()`, `discover()`, `read()` and `capture()` have never run
against a real one — every other connector in this catalogue that shipped
with that same disclaimer (`mysql.py` most recently) turned out to have at
least one real bug that only a live connection surfaced. Treat this
implementation as structurally correct, not proven, until it has been.
"""
from __future__ import annotations

import re
from typing import Any, Iterable

from .errors import NotSupported
from .spi import (
    AuthMethod,
    Capabilities,
    Connector,
    DiscoveredObject,
    HealthResult,
    ProfileResult,
    TestResult,
)

_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_$#]{0,127}")

#: Schemas Oracle ships with the database itself. Detected primarily via
#: `ALL_USERS.ORACLE_MAINTAINED` (12c+, authoritative and version-proof) —
#: this fixed list is the fallback for servers where that column is absent
#: (pre-12c) or where a maintained schema's flag was never set correctly, a
#: real occurrence after some upgrade paths. Kept short and well-known rather
#: than exhaustive: an unrecognised schema is a customer's, and belongs in
#: discovery, not silently swallowed by an over-eager exclusion list.
FALLBACK_SYSTEM_SCHEMAS = frozenset({
    "SYS", "SYSTEM", "OUTLN", "DBSNMP", "APPQOSSYS", "ORDSYS", "ORDDATA",
    "MDSYS", "CTXSYS", "XDB", "ANONYMOUS", "WMSYS", "EXFSYS", "OLAPSYS",
    "SI_INFORMTN_SCHEMA", "DIP", "ORACLE_OCM", "DVSYS", "DVF", "LBACSYS",
    "AUDSYS", "GSMADMIN_INTERNAL", "GSMCATUSER", "GSMUSER", "SYS$UMF",
    "REMOTE_SCHEDULER_AGENT", "SYSBACKUP", "SYSDG", "SYSKM", "SYSRAC",
    "DBSFWUSER", "PDBADMIN", "GGSYS", "APEX_PUBLIC_USER",
})

#: A JSON-encoded pair is a real cursor; this string is the sentinel for "the
#: watermark was NULL", not a value any real one can hold — identical
#: contract to `postgres.py`/`sqlserver.py`.
_NULL_PHASE = "__NULL_WATERMARK__"


def _identifier(value: Any) -> str:
    name = str(value or "")
    if not _IDENT.fullmatch(name):
        raise ValueError(f"Unsafe Oracle identifier {name!r}.")
    return name


def _quote(name: str) -> str:
    """`"NAME"`, doubling any `"` inside it — Oracle's identifier escape."""
    return '"' + str(name).replace('"', '""') + '"'


def _split_qualified(value: Any) -> tuple[str | None, str]:
    text = str(value or "")
    if "." in text:
        schema, table = text.split(".", 1)
        return _identifier(schema), _identifier(table)
    return None, _identifier(text)


def _qualified(schema: str | None, table: str) -> str:
    table = _identifier(table)
    return f"{_quote(_identifier(schema))}.{_quote(table)}" if schema else _quote(table)


def _encode_cursor(watermark: Any, key: Any) -> str:
    """`(watermark, primary_key)` as one opaque JSON string — identical
    contract to `postgres.py`/`sqlserver.py`; see `postgres.py` for the full
    rationale."""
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


class OracleConnector(Connector):
    kind = "oracle"
    display_name = "Oracle Database"
    version = "1.0.0"

    def capabilities(self) -> Capabilities:
        return Capabilities(
            incremental=True,
            # LogMiner exists on this engine but needs supplemental logging
            # and mining privileges this connector cannot see are granted
            # from here — claiming T2 before `capture()` has confirmed
            # LogMiner actually starts for the requested table would put a
            # live badge over a poll, the exact trap `postgres.py` and
            # `sqlserver.py` both name for their own equivalents.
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
                label="Oracle database authentication",
                fields=[
                    {"name": "host", "type": "string", "required": True},
                    {"name": "port", "type": "int", "default": 1521},
                    # Exactly one of these two. `service_name` is the modern,
                    # recommended field; `sid` exists for older instances
                    # that still address themselves that way.
                    {"name": "service_name", "type": "string", "required": False},
                    {"name": "sid", "type": "string", "required": False},
                    {"name": "username", "type": "string", "required": True},
                    {"name": "password", "type": "secret", "required": True},
                    {"name": "schemas", "type": "string", "required": False},
                ],
            ),
        ]

    # ------------------------------------------------------------------ #
    def _engine(self, config: dict[str, Any]):
        from sqlalchemy import create_engine
        from sqlalchemy.engine import URL

        user = config.get("username")
        pwd = config.get("password", "")
        host = config.get("host", "localhost")
        port = int(config.get("port") or 1521)
        service_name = config.get("service_name")
        sid = config.get("sid")
        if not (service_name or sid):
            raise ValueError("Oracle authentication requires service_name or sid.")

        query: dict[str, Any] = {}
        # SQLAlchemy's oracledb dialect treats the URL's own database segment
        # as a SID; a service name travels as a query parameter instead —
        # unverified against a live instance, same disclaimer as the module
        # docstring.
        database = sid if sid else None
        if service_name:
            query["service_name"] = service_name

        url = URL.create(
            "oracle+oracledb", username=user, password=pwd,
            host=host, port=port, database=database, query=query,
        )
        return create_engine(
            url, pool_pre_ping=True, connect_args={"tcp_connect_timeout": 20},
        )

    def _statement_timeout(self, c) -> None:
        # No single session-level statement deadline exists in Oracle the way
        # PostgreSQL's `statement_timeout` GUC is one setting — CALL_TIMEOUT
        # is the closest analogue, a client round-trip timeout in
        # milliseconds enforced by the driver itself.
        c.connection.dbapi_connection.call_timeout = 30_000

    def test(self, config: dict[str, Any]) -> TestResult:
        try:
            from sqlalchemy import text as sqltext

            eng = self._engine(config)
            with eng.connect() as c:
                self._statement_timeout(c)
                c.execute(sqltext("SELECT 1 FROM DUAL"))
                role = c.execute(sqltext("SELECT USER FROM DUAL")).scalar_one()

                dba = bool(
                    c.execute(
                        sqltext("SELECT COUNT(*) FROM SESSION_ROLES WHERE ROLE = 'DBA'")
                    ).scalar()
                )
                write_priv = bool(
                    c.execute(
                        sqltext(
                            "SELECT COUNT(*) FROM SESSION_PRIVS "
                            "WHERE PRIVILEGE IN ('CREATE ANY TABLE', 'DROP ANY TABLE', "
                            "'INSERT ANY TABLE', 'UPDATE ANY TABLE', 'DELETE ANY TABLE')"
                        )
                    ).scalar()
                )

                # `ALL_TAB_PRIVS_RECD` answers "can THIS session write to THIS
                # object" per table — the Oracle equivalent of PostgreSQL's
                # `has_table_privilege`, asked here instead of attempting a
                # write for the same reason `sqlserver.py` asks
                # `fn_my_permissions`: a rolled-back INSERT is still an INSERT
                # in the redo log and any audit trigger.
                rows = c.execute(
                    sqltext(
                        "SELECT COUNT(*) FROM ALL_TAB_PRIVS_RECD "
                        "WHERE PRIVILEGE IN ('INSERT', 'UPDATE', 'DELETE')"
                    )
                ).scalar()

            writes = bool(rows) or write_priv
            read_only = not writes and not dba

            if dba:
                detail = (f"connected as {role}, which holds the DBA role. "
                          f"Read-only cannot be guaranteed for such a role.")
            elif writes:
                detail = f"connected as {role}, which holds write privileges on at least one table."
            else:
                detail = f"connected as {role}: SELECT only, on the tables this session can see."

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
        from sqlalchemy import text as sqltext

        eng = self._engine(config)
        configured = config.get("schemas")
        if isinstance(configured, str):
            schemas = [part.strip().upper() for part in configured.split(",") if part.strip()]
        else:
            schemas = [str(v).upper() for v in (configured or [])]
        schemas = [_identifier(value) for value in schemas]

        with eng.connect() as c:
            self._statement_timeout(c)
            if not schemas:
                # `ORACLE_MAINTAINED` (12c+) is the authoritative signal for
                # "Oracle shipped this schema"; the fallback list covers
                # servers where that column is absent or unset. Either way,
                # a least-privilege reader only ever sees schemas it has been
                # granted visibility into via `ALL_USERS`.
                has_maintained_col = bool(
                    c.execute(
                        sqltext(
                            "SELECT COUNT(*) FROM ALL_TAB_COLUMNS WHERE TABLE_NAME = 'ALL_USERS' "
                            "AND COLUMN_NAME = 'ORACLE_MAINTAINED'"
                        )
                    ).scalar()
                )
                if has_maintained_col:
                    schemas = list(c.execute(
                        sqltext(
                            "SELECT USERNAME FROM ALL_USERS WHERE ORACLE_MAINTAINED = 'N' "
                            "ORDER BY USERNAME"
                        )
                    ).scalars())
                else:
                    all_schemas = list(c.execute(
                        sqltext("SELECT USERNAME FROM ALL_USERS ORDER BY USERNAME")
                    ).scalars())
                    schemas = [s for s in all_schemas if s not in FALLBACK_SYSTEM_SCHEMAS]

            if not schemas:
                return []

            placeholders = ", ".join(f":s{i}" for i in range(len(schemas)))
            cols = c.execute(
                sqltext(
                    f"""
                    SELECT c.OWNER AS table_schema, c.TABLE_NAME AS table_name,
                           CASE WHEN v.VIEW_NAME IS NOT NULL THEN 'VIEW' ELSE 'TABLE' END
                               AS table_type,
                           c.COLUMN_NAME AS column_name, c.DATA_TYPE AS data_type,
                           c.NULLABLE AS nullable, c.COLUMN_ID AS ordinal_position
                    FROM ALL_TAB_COLUMNS c
                    LEFT JOIN ALL_VIEWS v ON v.OWNER = c.OWNER AND v.VIEW_NAME = c.TABLE_NAME
                    WHERE c.OWNER IN ({placeholders})
                    ORDER BY c.TABLE_NAME, c.COLUMN_ID
                    """
                ),
                {f"s{i}": v for i, v in enumerate(schemas)},
            ).all()

            # Row-count estimates from the optimizer's own stats, never a
            # scan — same reasoning as `sys.dm_db_partition_stats` in
            # `sqlserver.py`. NULL until stats have been gathered at least
            # once (`DBMS_STATS`), which is the honest answer, not zero.
            estimate_rows = c.execute(
                sqltext(
                    f"""
                    SELECT OWNER AS schema_name, TABLE_NAME AS table_name, NUM_ROWS AS rows
                    FROM ALL_TABLES
                    WHERE OWNER IN ({placeholders})
                    """
                ),
                {f"s{i}": v for i, v in enumerate(schemas)},
            ).all()
            estimates = {(r.schema_name, r.table_name): r.rows for r in estimate_rows}

            # Foreign keys from `ALL_CONSTRAINTS`/`ALL_CONS_COLUMNS` — the
            # dictionary views, not a derived report — same reason
            # `postgres.py` reads `pg_constraint` and `sqlserver.py` reads
            # `sys.foreign_keys` instead of an owner-filtered
            # INFORMATION_SCHEMA-style view: Helix connects as a
            # least-privilege reader that never owns the tables it reads.
            fk_rows = c.execute(
                sqltext(
                    f"""
                    SELECT fk.OWNER AS table_schema, fk.TABLE_NAME AS table_name,
                           fkc.COLUMN_NAME AS column_name,
                           pk.OWNER AS references_schema, pk.TABLE_NAME AS references_table,
                           pkc.COLUMN_NAME AS references_column,
                           fk.CONSTRAINT_NAME AS constraint_name,
                           fkc.POSITION AS position
                    FROM ALL_CONSTRAINTS fk
                    JOIN ALL_CONS_COLUMNS fkc
                      ON fkc.OWNER = fk.OWNER AND fkc.CONSTRAINT_NAME = fk.CONSTRAINT_NAME
                    JOIN ALL_CONSTRAINTS pk
                      ON pk.OWNER = fk.R_OWNER AND pk.CONSTRAINT_NAME = fk.R_CONSTRAINT_NAME
                    JOIN ALL_CONS_COLUMNS pkc
                      ON pkc.OWNER = pk.OWNER AND pkc.CONSTRAINT_NAME = pk.CONSTRAINT_NAME
                     AND pkc.POSITION = fkc.POSITION
                    WHERE fk.CONSTRAINT_TYPE = 'R' AND fk.OWNER IN ({placeholders})
                    ORDER BY fk.TABLE_NAME, fk.CONSTRAINT_NAME, fkc.POSITION
                    """
                ),
                {f"s{i}": v for i, v in enumerate(schemas)},
            ).all()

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
                 "nullable": r.nullable == "Y", "position": r.ordinal_position}
            )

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
        from sqlalchemy import text as sqltext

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
                        sqltext(f"SELECT COUNT(*) FROM {_qualified(schema, table)}")
                    ).scalar_one()
                except Exception:  # noqa: BLE001
                    # Missing table or lost privilege between discovery and
                    # profiling is a fact about that object, not a reason to
                    # abort the batch — same as `sqlserver.py`.
                    continue
                out.append(ProfileResult(object_name=name, column_name=None, row_count=count))
        return out

    def _primary_key_column(self, c, schema: str | None, table: str) -> str | None:
        from sqlalchemy import text as sqltext

        pk_rows = c.execute(
            sqltext(
                """
                SELECT cc.COLUMN_NAME AS col
                FROM ALL_CONSTRAINTS con
                JOIN ALL_CONS_COLUMNS cc
                  ON cc.OWNER = con.OWNER AND cc.CONSTRAINT_NAME = con.CONSTRAINT_NAME
                WHERE con.CONSTRAINT_TYPE = 'P'
                  AND con.OWNER = :schema AND con.TABLE_NAME = :table
                ORDER BY cc.POSITION
                """
            ),
            {"schema": schema, "table": table},
        ).all()
        # A composite primary key is not unique in any single column alone —
        # same degradation `postgres.py`/`sqlserver.py` make for the same
        # reason.
        return pk_rows[0].col if len(pk_rows) == 1 else None

    def read(self, config: dict[str, Any], spec: dict[str, Any]) -> Iterable[dict[str, Any]]:
        """Read one bounded batch of rows, optionally resuming from a cursor.

        Identical cursor contract to `postgres.py.read()` — see that
        docstring for the full statement of it. `_encode_cursor`/
        `_decode_cursor` here are the same JSON `[watermark, key]` pair
        format.
        """
        from sqlalchemy import text as sqltext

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
                    sqltext(f"SELECT * FROM {table_ref} FETCH FIRST {limit} ROWS ONLY")
                ).mappings():
                    yield dict(row)
                return

            wm, key = _decode_cursor(spec.get("cursor"))
            in_null_phase = wm is None or wm == _NULL_PHASE

            # Phase A: rows where the watermark IS NULL — same two-phase
            # shape as `postgres.py`/`sqlserver.py`, for the identical
            # reason: `NULL > anything` is never true here either, so these
            # rows would otherwise be stranded forever past the first batch.
            if in_null_phase:
                oc_q, tie_q = _quote(oc), (_quote(tie) if tie else None)
                null_rows: list = []
                if tie_q:
                    if key is None:
                        sql = (f"SELECT * FROM {table_ref} WHERE {oc_q} IS NULL "
                               f"ORDER BY {tie_q} FETCH FIRST {limit + 1} ROWS ONLY")
                        params: dict[str, Any] = {}
                    else:
                        sql = (f"SELECT * FROM {table_ref} WHERE {oc_q} IS NULL "
                               f"AND {tie_q} > :key ORDER BY {tie_q} "
                               f"FETCH FIRST {limit + 1} ROWS ONLY")
                        params = {"key": key}
                    null_rows = list(c.execute(sqltext(sql), params).mappings())

                if len(null_rows) > limit:
                    for row in null_rows[:limit]:
                        yield dict(row)
                    return

                # NULL phase exhausted within this fetch — continue into
                # phase B using the remaining budget in this same call, so a
                # batch shorter than `limit` reliably means "no more data".
                for row in null_rows:
                    yield dict(row)
                remaining = limit - len(null_rows)
                wm, key = None, None
                if remaining <= 0:
                    return
                limit = remaining

            oc_q = _quote(oc)
            tie_q = _quote(tie) if tie else None
            if wm is None:
                if tie_q:
                    sql = (f"SELECT * FROM {table_ref} WHERE {oc_q} IS NOT NULL "
                           f"ORDER BY {oc_q}, {tie_q} FETCH FIRST {limit} ROWS ONLY")
                else:
                    sql = (f"SELECT * FROM {table_ref} ORDER BY {oc_q} "
                           f"FETCH FIRST {limit} ROWS ONLY")
                params = {}
            elif tie_q and key is not None:
                # Oracle supports row-value comparison `(a, b) > (:x, :y)` in
                # recent versions, but the OR-form below is used instead for
                # the same portability reason `sqlserver.py` spells it out —
                # correct across the widest range of Oracle versions in the
                # wild rather than the newest ones only.
                sql = (f"SELECT * FROM {table_ref} WHERE {oc_q} IS NOT NULL "
                       f"AND ({oc_q} > :wm OR ({oc_q} = :wm AND {tie_q} > :key)) "
                       f"ORDER BY {oc_q}, {tie_q} FETCH FIRST {limit} ROWS ONLY")
                params = {"wm": wm, "key": key}
            else:
                sql = (f"SELECT * FROM {table_ref} WHERE {oc_q} IS NOT NULL "
                       f"AND {oc_q} > :wm ORDER BY {oc_q}"
                       + (f", {tie_q}" if tie_q else "")
                       + f" FETCH FIRST {limit} ROWS ONLY")
                params = {"wm": wm}

            for row in c.execute(sqltext(sql), params).mappings():
                yield dict(row)

    def capture(self, config: dict[str, Any], cursor: str | None) -> Iterable[dict[str, Any]]:
        """LogMiner, when supplemental logging and mining privileges are
        actually granted.

        `NotSupported` rather than an empty list when they are not — see the
        module docstring. A cursor here is an SCN (system change number) as
        decimal text; `None` reads from the database's current SCN forward,
        the same "start from now" default `sqlserver.py` makes when no CDC
        min-LSN watermark exists yet.
        """
        from sqlalchemy import text as sqltext

        entity = str(config.get("entity") or "")
        schema, table = _split_qualified(entity)
        eng = self._engine(config)

        with eng.connect() as c:
            self._statement_timeout(c)

            logging_on = c.execute(
                sqltext(
                    "SELECT SUPPLEMENTAL_LOG_DATA_MIN FROM V$DATABASE"
                )
            ).scalar()
            if str(logging_on or "").upper() not in ("YES", "IMPLICIT"):
                raise NotSupported(
                    "change_feed",
                    f"Supplemental logging is not enabled for this database, so LogMiner "
                    f"has nothing to read for {entity!r}. Run "
                    f"ALTER DATABASE ADD SUPPLEMENTAL LOG DATA; as a DBA first, and grant "
                    f"the mining role — see generate_grant_script().",
                )

            current_scn = c.execute(sqltext("SELECT CURRENT_SCN FROM V$DATABASE")).scalar_one()
            from_scn = int(cursor) if cursor else current_scn
            to_scn = current_scn
            if from_scn >= to_scn:
                return

            try:
                c.execute(
                    sqltext(
                        "BEGIN DBMS_LOGMNR.START_LOGMNR("
                        "STARTSCN => :from_scn, ENDSCN => :to_scn, "
                        "OPTIONS => DBMS_LOGMNR.DICT_FROM_ONLINE_CATALOG + "
                        "DBMS_LOGMNR.COMMITTED_DATA_ONLY); END;"
                    ),
                    {"from_scn": from_scn, "to_scn": to_scn},
                )
                seg_owner = schema or str(config.get("username") or "").upper()
                rows = c.execute(
                    sqltext(
                        "SELECT SCN, TIMESTAMP, OPERATION, SEG_OWNER, TABLE_NAME, "
                        "SQL_REDO, ROW_ID "
                        "FROM V$LOGMNR_CONTENTS "
                        "WHERE SEG_OWNER = :owner AND TABLE_NAME = :tbl "
                        "AND OPERATION IN ('INSERT', 'UPDATE', 'DELETE') "
                        "ORDER BY SCN"
                    ),
                    {"owner": seg_owner, "tbl": table},
                ).mappings().all()
                for row in rows:
                    yield dict(row)
            finally:
                # END_LOGMNR must run even if the SELECT above raised, or the
                # mining session leaks and the next capture call on this
                # connection fails with "no LogMiner session active" for a
                # reason that has nothing to do with the actual next call.
                c.execute(sqltext("BEGIN DBMS_LOGMNR.END_LOGMNR; END;"))

    def health(self, config: dict[str, Any]) -> HealthResult:
        import time

        from sqlalchemy import text as sqltext

        started = time.perf_counter()
        try:
            with self._engine(config).connect() as c:
                c.execute(sqltext("SELECT 1 FROM DUAL"))
            return HealthResult(
                reachable=True,
                latency_ms=round((time.perf_counter() - started) * 1000, 2),
            )
        except Exception as exc:  # noqa: BLE001
            return HealthResult(reachable=False, detail=str(exc))

    def generate_grant_script(self, config: dict[str, Any]) -> str:
        """The exact DDL for a least-privilege reader, plus — separately and
        clearly marked optional — the DDL LogMiner needs for `capture()`.

        The two are not bundled, same reasoning `sqlserver.py` keeps CDC
        enablement out of the base read-only grant: enabling supplemental
        logging is an instance-wide change with a real redo-volume cost, and
        a customer who only wants polling should never be handed a script
        that silently asks for more than they came to grant.
        """
        user = str(config.get("username", "helix_reader")).strip() or "helix_reader"
        quoted_user = _quote(user)
        raw_schemas = config.get("schemas") or []
        if isinstance(raw_schemas, str):
            raw_schemas = [part.strip().upper() for part in raw_schemas.split(",") if part.strip()]
        schemas = [_identifier(str(v).upper()) for v in raw_schemas]

        grants = "\n".join(
            f"GRANT SELECT ANY TABLE TO {quoted_user}; -- or, narrower, per schema:\n"
            f'-- GRANT SELECT ON ALL TABLES OWNED BY {_quote(schema)} (Oracle has no schema-\n'
            f'-- wide SELECT grant the way SQL Server or PostgreSQL do; a new table in\n'
            f'-- "{schema}" needs its own GRANT SELECT ON "{schema}"."<table>" TO {quoted_user};\n'
            f"-- unless SELECT ANY TABLE above is used instead.)"
            for schema in schemas
        ) if schemas else f"GRANT SELECT ANY TABLE TO {quoted_user};"

        return f"""-- Run as a DBA, or a user holding GRANT ANY PRIVILEGE.
-- Helix reads only. This script grants exactly that and nothing more.

CREATE USER {quoted_user} IDENTIFIED BY "<set-a-strong-password>";
GRANT CREATE SESSION TO {quoted_user};

-- Needed for discovery to read the data dictionary as a non-DBA user.
GRANT SELECT_CATALOG_ROLE TO {quoted_user};

{grants}

-- Oracle has no per-schema "grant on everything, including tables created
-- later" the way PostgreSQL's ALTER DEFAULT PRIVILEGES or SQL Server's
-- schema-level GRANT do — SELECT ANY TABLE above is the only grant that
-- covers a table created after this script runs without being re-run.

-- Optional, and NOT required for polling: enable LogMiner so `capture()`
-- can read row-level changes instead of only structural re-discovery. This
-- is an INSTANCE-WIDE change with a real redo-log volume cost — confirm
-- that cost is acceptable before running it, and note it applies to every
-- table in the database, not just the ones Helix reads.
-- ALTER DATABASE ADD SUPPLEMENTAL LOG DATA;
-- GRANT SELECT ANY TRANSACTION TO {quoted_user};
-- GRANT LOGMINING TO {quoted_user}; -- 19c and later
-- GRANT EXECUTE_CATALOG_ROLE TO {quoted_user}; -- pre-19c
"""
