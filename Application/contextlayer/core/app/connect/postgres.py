"""The PostgreSQL connector.

The reference implementation of the SPI, and the one the demo runs on. Three
details are worth stating because they are where a connector usually goes
subtly wrong:

* **Read-only is verified, not assumed** — and verified by asking the database
  for the role's grants rather than by probing. "We only issue SELECTs" is a
  property of our code; the customer is buying a property of their database.

  This check previously attempted ``CREATE TEMP TABLE`` and read success as
  "writable". PostgreSQL grants TEMP on a database to PUBLIC by default, so
  **every role passed it** — including one holding SELECT and nothing else. The
  gate refused every correctly-configured least-privilege connection, which is
  precisely the failure that teaches an operator to route around a gate.
  ``has_table_privilege`` answers the question that was actually being asked —
  *can this connection modify my data?* — and needs no write attempt against
  customer tables, which a rolled-back INSERT still is as far as the WAL, any
  trigger, and any audit log are concerned.

* **The grant script includes ``ALTER DEFAULT PRIVILEGES``.** Without it the
  connector sees today's tables and silently misses every table created
  afterwards — which surfaces months later as "new tables aren't appearing" and
  is nearly impossible to diagnose from the symptom.

* **Discovery reads ``information_schema`` only.** No counts beyond the
  planner's estimate, no values. Row counts and samples require ``profile()``,
  which is a different elevation.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Iterable

import re

from sqlalchemy import URL, create_engine, event, text as sqltext

from .spi import (
    AuthMethod,
    Capabilities,
    Connector,
    DiscoveredObject,
    HealthResult,
    ProfileResult,
    TestResult,
    classify_columns,
)
from .aws_iam import fetch_rds_token
from .cloud_iam import fetch_azure_token
from .gcp_iam import fetch_gcp_token


_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_$]{0,62}")


def _identifier(value: Any) -> str:
    """A PostgreSQL identifier accepted from discovered/configured metadata."""
    name = str(value or "")
    if not _IDENT.fullmatch(name):
        raise ValueError(f"Unsafe PostgreSQL identifier {name!r}.")
    return name


def _split_qualified(value: Any) -> tuple[str | None, str]:
    text = str(value or "")
    if "." in text:
        schema, table = text.split(".", 1)
        return _identifier(schema), _identifier(table)
    return None, _identifier(text)


def _qualified(schema: str | None, table: str) -> str:
    table = _identifier(table)
    return (
        f'"{_identifier(schema)}"."{table}"' if schema else f'"{table}"'
    )


def _encode_cursor(watermark: Any, key: Any) -> str:
    """`(watermark, primary_key)` as one opaque JSON string.

    JSON, not a delimiter: a text primary key containing a delimiter character would
    otherwise corrupt the cursor, and a corrupted cursor gets persisted and poisons every
    later poll for that entity.

    A NULL watermark encodes as the `_NULL_PHASE` sentinel, not the bare string "None" --
    a caller building the next cursor from the last row it received (the documented pattern)
    must resume correctly through a NULL-watermark row without needing any special-case
    knowledge of this module's internals.
    """
    import json

    wm = _NULL_PHASE if watermark is None else str(watermark)
    return json.dumps([wm, None if key is None else str(key)])


def _decode_cursor(cursor: Any) -> tuple[str | None, str | None]:
    """Split a composite cursor. Tolerates a bare scalar for backward compatibility with any
    cursor value written before this composite format existed."""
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


#: Marks the NULL-watermark phase of a paged read. Not a value any real watermark can hold.
_NULL_PHASE = "\u0000null"


def _resolve_sslmode(config: dict[str, Any]) -> str:
    """The connection's actual `sslmode`, from a checkbox rather than a string box.

    The form asks for `require_ssl` (a checkbox — "does this source support SSL at
    all?"), not the six-value `sslmode` enum: a Postgres run locally for development
    has no TLS listener configured, and defaulting to `"require"` with only a raw
    text field to override it meant typing the literal word `disable` to connect to
    it — undiscoverable, and the failure ("server does not support SSL, but SSL was
    required") does not say so.

    `sslmode` itself is still honoured if a caller sets it directly (a connection
    created before this field existed, or a script that wants `verify-full`), so
    existing rows keep working unchanged.
    """
    legacy = config.get("sslmode")
    if legacy:
        return str(legacy)
    return "require" if config.get("require_ssl", True) else "disable"


def _quoted_identifier(value: Any) -> str:
    """Quote an identifier for an operator-facing DDL script.

    Entra principal display names may contain spaces or hyphens, so the much
    stricter runtime table-name grammar is not appropriate here. Doubling a
    quote is PostgreSQL's identifier escaping rule and keeps the generated
    script inert even when the display name contains punctuation.
    """
    return '"' + str(value or "").replace('"', '""') + '"'


class PostgresConnector(Connector):
    kind = "postgres"
    version = "1.0.0"

    def capabilities(self) -> Capabilities:
        return Capabilities(
            incremental=True,
            # Logical replication is available on PostgreSQL, but claiming T1
            # before the slot exists would put a "live" badge over a poll. The
            # tier is raised when a slot is actually created.
            change_feed=False,
            pushdown=True,
            schema_evolution=True,
            # A watermark poll cannot see deletions: a row that vanishes leaves
            # no updated_at behind. Declaring this honestly is what stops the
            # lake drifting upward forever without anyone noticing.
            deletes_detectable=False,
            capture_tier="T4",
        )

    def auth_methods(self) -> list[AuthMethod]:
        return [
            AuthMethod(
                key="password",
                label="Username and password",
                fields=[
                    {"name": "host", "type": "string", "required": True},
                    {"name": "port", "type": "int", "default": 5432},
                    {"name": "database", "type": "string", "required": True},
                    {"name": "username", "type": "string", "required": True},
                    {"name": "password", "type": "secret", "required": True},
                    {"name": "require_ssl", "type": "bool", "default": True},
                    {"name": "sslrootcert", "type": "string", "required": False},
                    {"name": "schemas", "type": "string", "required": False},
                ],
            ),
            AuthMethod(
                key="managed_identity",
                label="Managed identity (secretless)",
                secretless=True,
                fields=[
                    {"name": "host", "type": "string", "required": True},
                    # PostgreSQL still needs a database role name when the
                    # password is an Entra token.  The previous form omitted
                    # it, so the advertised auth method could never connect.
                    {"name": "username", "type": "string", "required": True},
                    {"name": "port", "type": "int", "default": 5432},
                    {"name": "database", "type": "string", "required": True},
                    {"name": "identity_client_id", "type": "string", "required": False},
                    {"name": "require_ssl", "type": "bool", "default": True},
                    {"name": "sslrootcert", "type": "string", "required": False},
                    {"name": "schemas", "type": "string", "required": False},
                ],
            ),
            AuthMethod(
                key="cloud_iam",
                label="Microsoft Entra service principal (cloud-iam)",
                secretless=False,
                fields=[
                    {"name": "host", "type": "string", "required": True},
                    {"name": "username", "type": "string", "required": True},
                    {"name": "port", "type": "int", "default": 5432},
                    {"name": "database", "type": "string", "required": True},
                    {"name": "cloud", "type": "string", "default": "azure"},
                    {"name": "tenant_id", "type": "string", "required": True},
                    {"name": "client_id", "type": "string", "required": True},
                    {"name": "client_secret", "type": "secret", "required": True},
                    {"name": "require_ssl", "type": "bool", "default": True},
                    {"name": "schemas", "type": "string", "required": False},
                ],
            ),
            AuthMethod(
                key="aws_iam",
                label="AWS IAM authentication (RDS / Aurora)",
                secretless=False,
                fields=[
                    {"name": "host", "type": "string", "required": True},
                    {"name": "username", "type": "string", "required": True},
                    {"name": "port", "type": "int", "default": 5432},
                    {"name": "database", "type": "string", "required": True},
                    {"name": "region", "type": "string", "required": True},
                    # Both optional together: leaving them blank uses boto3's
                    # own ambient credential chain (an instance profile, an
                    # IRSA role) instead of an access key — see `aws_iam.py`.
                    {"name": "aws_access_key_id", "type": "string", "required": False},
                    {"name": "aws_secret_access_key", "type": "secret", "required": False},
                    {"name": "aws_session_token", "type": "secret", "required": False},
                    {"name": "require_ssl", "type": "bool", "default": True},
                    {"name": "schemas", "type": "string", "required": False},
                ],
            ),
            AuthMethod(
                key="gcp_iam",
                label="GCP IAM authentication (Cloud SQL)",
                secretless=False,
                fields=[
                    {"name": "host", "type": "string", "required": True},
                    {"name": "username", "type": "string", "required": True},
                    {"name": "port", "type": "int", "default": 5432},
                    {"name": "database", "type": "string", "required": True},
                    # Blank uses Application Default Credentials (a GKE
                    # Workload Identity binding, a Cloud Run service identity)
                    # instead of an explicit key — see `gcp_iam.py`.
                    {"name": "service_account_json", "type": "secret", "required": False},
                    {"name": "require_ssl", "type": "bool", "default": True},
                    {"name": "schemas", "type": "string", "required": False},
                ],
            ),
        ]

    # ------------------------------------------------------------------ #
    def _engine(self, config: dict[str, Any]):
        url = config.get("url")
        auth_method = str(config.get("auth_method") or config.get("_auth_method") or "")

        # Azure Database for PostgreSQL accepts a short-lived Entra access
        # token as the PostgreSQL password.  Resolve it for each short-lived
        # connector engine rather than storing it in the catalogue or vault.
        # Presence of identity_client_id is also accepted for connections
        # created before auth_method was copied into connector config.
        cloud_iam = auth_method == "cloud_iam" or bool(config.get("tenant_id"))
        managed = cloud_iam or auth_method == "managed_identity" or bool(
            config.get("identity_client_id")
        ) or (
            not config.get("password")
            and str(config.get("host") or "").lower().endswith(
                ".postgres.database.azure.com"
            )
        )
        if managed:
            if url:
                raise ValueError(
                    "Managed identity uses host, database and username fields; "
                    "a password-bearing URL must not be supplied."
                )
            host = str(config.get("host") or "")
            database = str(config.get("database") or "")
            username = str(config.get("username") or "")
            if not (host and database and username):
                raise ValueError(
                    "Azure managed identity requires host, database and username."
                )
            token = fetch_azure_token(config) if cloud_iam else self._managed_identity_token(config)
            query = {"sslmode": _resolve_sslmode(config)}
            if config.get("sslrootcert"):
                query["sslrootcert"] = str(config["sslrootcert"])
            url = URL.create(
                "postgresql+psycopg",
                username=username,
                password=token,
                host=host,
                port=int(config.get("port") or 5432),
                database=database,
                query=query,
            )
        elif auth_method in ("aws_iam", "gcp_iam"):
            if url:
                raise ValueError(
                    f"{auth_method} uses host, database and username fields; "
                    "a password-bearing URL must not be supplied."
                )
            host = str(config.get("host") or "")
            database = str(config.get("database") or "")
            username = str(config.get("username") or "")
            if not (host and database and username):
                raise ValueError(f"{auth_method} requires host, database and username.")
            port = int(config.get("port") or 5432)
            # Different clouds, same shape: a short-lived credential minted
            # per connection attempt rather than stored, in the password
            # position of an otherwise ordinary URL.
            token = (
                fetch_rds_token(config, port=port) if auth_method == "aws_iam"
                else fetch_gcp_token(config)
            )
            query = {"sslmode": _resolve_sslmode(config)}
            if config.get("sslrootcert"):
                query["sslrootcert"] = str(config["sslrootcert"])
            url = URL.create(
                "postgresql+psycopg", username=username, password=token,
                host=host, port=port, database=database, query=query,
            )
        if not url:
            user, pwd = config.get("username"), config.get("password", "")
            host, port = config.get("host", "localhost"), config.get("port", 5432)
            db = config.get("database")
            # URL.create quotes passwords and usernames correctly.  Building a
            # URL with string interpolation broke on ordinary passwords that
            # contained '@', ':' or '/'.
            query = {"sslmode": _resolve_sslmode(config)}
            if config.get("sslrootcert"):
                query["sslrootcert"] = str(config["sslrootcert"])
            url = URL.create(
                "postgresql+psycopg", username=user, password=pwd,
                host=host, port=int(port), database=db,
                query=query,
            )

        # A customer pastes a plain `postgresql://` URL, which SQLAlchemy maps
        # to the psycopg2 driver — absent here, since the platform runs on
        # psycopg 3. Left alone this surfaces as "No module named 'psycopg2'",
        # which reads as a broken platform rather than a URL that needs one word
        # changed, so the driver is pinned rather than inferred.
        if isinstance(url, str) and url.startswith("postgresql://"):
            url = "postgresql+psycopg://" + url[len("postgresql://") :]
        elif isinstance(url, str) and url.startswith("postgres://"):
            url = "postgresql+psycopg://" + url[len("postgres://") :]

        # Every source-touching call is bounded — an unbounded introspection
        # against a large warehouse is how a discover call hangs a worker. The
        # bound is applied AFTER connect rather than as a startup parameter,
        # because managed poolers (Neon, PgBouncer in transaction mode) reject
        # startup options outright and the refusal reads as an unreachable host.
        engine = create_engine(url, pool_pre_ping=True, connect_args={"connect_timeout": 20})

        @event.listens_for(engine, "connect")
        def _bound_every_statement(dbapi_conn, _record):
            with dbapi_conn.cursor() as cur:
                cur.execute("SET statement_timeout = 30000")
                cur.execute("SET idle_in_transaction_session_timeout = 60000")

        return engine

    @staticmethod
    def _managed_identity_token(config: dict[str, Any]) -> str:
        """Acquire an Azure PostgreSQL token without ever persisting it."""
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
            return credential.get_token(
                "https://ossrdbms-aad.database.windows.net/.default"
            ).token
        finally:
            close = getattr(credential, "close", None)
            if callable(close):
                close()

    def test(self, config: dict[str, Any]) -> TestResult:
        try:
            eng = self._engine(config)
            with eng.connect() as c:
                c.execute(sqltext("SELECT 1"))
                role = c.execute(sqltext("SELECT current_user")).scalar_one()

                # Ask the DATABASE what this role may do to the customer's
                # tables, rather than inferring it from a probe.
                #
                # The previous check attempted `CREATE TEMP TABLE` and treated
                # success as "writable". PostgreSQL grants TEMP on a database to
                # PUBLIC by default, so **every role passes it**, including one
                # holding SELECT and nothing else. The gate therefore refused
                # every correctly-configured least-privilege connection, which
                # is the failure mode that teaches an operator to bypass a gate.
                #
                # `has_table_privilege` is the authoritative answer and needs no
                # write attempt against customer data — a rolled-back INSERT is
                # still an INSERT in the WAL, in a trigger, and in an audit log
                # somebody will ask about.
                grants = c.execute(
                    sqltext(
                        """
                        SELECT
                          count(*) FILTER (WHERE has_table_privilege(
                              current_user, c.oid, 'INSERT')) AS ins,
                          count(*) FILTER (WHERE has_table_privilege(
                              current_user, c.oid, 'UPDATE')) AS upd,
                          count(*) FILTER (WHERE has_table_privilege(
                              current_user, c.oid, 'DELETE')) AS del_count,
                          count(*) AS total
                        FROM pg_class c
                        JOIN pg_namespace n ON n.oid = c.relnamespace
                        WHERE c.relkind IN ('r', 'p')
                          AND n.nspname NOT IN ('pg_catalog', 'information_schema')
                          AND n.nspname NOT LIKE 'pg_toast%'
                        """
                    )
                ).first()

                superuser = c.execute(
                    sqltext("SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user")
                ).scalar()

            # `del` is a Python keyword, so the column is aliased del_count.
            writes = max(grants.ins or 0, grants.upd or 0, grants.del_count or 0)
            read_only = not writes and not superuser

            if superuser:
                detail = (f"connected as {role}, which is a superuser or bypasses RLS. "
                          f"Read-only cannot be guaranteed for such a role.")
            elif writes:
                detail = (f"connected as {role}, which holds write privileges on "
                          f"{writes} of {grants.total} tables.")
            else:
                detail = (f"connected as {role}: SELECT only, on {grants.total} tables. "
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
            if not schemas:
                # Azure estates commonly use several application schemas and
                # do not use `public`. Discover every non-system schema the
                # least-privilege role can actually use; an explicit list still
                # narrows this for very large databases.
                schemas = list(c.execute(
                    sqltext(
                        "SELECT schema_name FROM information_schema.schemata "
                        " WHERE schema_name NOT IN ('pg_catalog', 'information_schema') "
                        "   AND schema_name NOT LIKE 'pg_toast%' "
                        "   AND schema_name NOT LIKE 'pg_temp_%' "
                        "   AND has_schema_privilege(current_user, schema_name, 'USAGE') "
                        " ORDER BY schema_name"
                    )
                ).scalars())
            cols = c.execute(
                sqltext(
                    """
                    SELECT t.table_schema, t.table_name, t.table_type,
                           c.column_name, c.data_type, c.is_nullable,
                           c.ordinal_position
                    FROM information_schema.tables t
                    JOIN information_schema.columns c
                      ON c.table_schema = t.table_schema AND c.table_name = t.table_name
                    WHERE t.table_schema = ANY(:schemas)
                      AND t.table_name NOT LIKE 'helix\\_%'
                      AND t.table_name NOT LIKE '\\_%'
                    ORDER BY t.table_name, c.ordinal_position
                    """
                ),
                {"schemas": schemas},
            ).all()

            # Foreign keys come from pg_catalog, NOT information_schema.
            #
            # `information_schema.constraint_column_usage` is privilege-filtered:
            # it shows only constraints on tables the caller owns. Helix connects
            # as a least-privilege reader and is therefore never the owner, so the
            # information_schema form returns ZERO rows on every real customer
            # database — silently. The symptom is a Composition Plan with no join
            # rules and no error anywhere, which is close to undiagnosable.
            #
            # pg_constraint is visible to anyone who can see the table, and
            # unnest WITH ORDINALITY keeps composite keys correctly paired rather
            # than producing a cross-product of their columns.
            fks = c.execute(
                sqltext(
                    """
                    SELECT ns.nspname      AS table_schema,
                           src.relname     AS table_name,
                           srccol.attname  AS column_name,
                           nstgt.nspname   AS references_schema,
                           tgt.relname     AS references_table,
                           tgtcol.attname  AS references_column,
                           con.conname     AS constraint_name,
                           k.ord           AS position
                    FROM pg_constraint con
                    JOIN pg_class src ON src.oid = con.conrelid
                    JOIN pg_namespace ns ON ns.oid = src.relnamespace
                    JOIN pg_class tgt ON tgt.oid = con.confrelid
                    JOIN pg_namespace nstgt ON nstgt.oid = tgt.relnamespace
                    JOIN LATERAL unnest(con.conkey)  WITH ORDINALITY AS k(attnum, ord) ON TRUE
                    JOIN LATERAL unnest(con.confkey) WITH ORDINALITY AS f(attnum, ord)
                      ON f.ord = k.ord
                    JOIN pg_attribute srccol
                      ON srccol.attrelid = con.conrelid AND srccol.attnum = k.attnum
                    JOIN pg_attribute tgtcol
                      ON tgtcol.attrelid = con.confrelid AND tgtcol.attnum = f.attnum
                    WHERE con.contype = 'f' AND ns.nspname = ANY(:schemas)
                      AND has_table_privilege(src.oid, 'SELECT')
                    ORDER BY src.relname, con.conname, k.ord
                    """
                ),
                {"schemas": schemas},
            ).all()

            # The PLANNER's estimate, not a count. An exact count is a full scan
            # and a data-plane read; the estimate is metadata.
            estimate_rows = c.execute(
                    sqltext(
                        "SELECT n.nspname, relname, reltuples::bigint FROM pg_class c "
                        "JOIN pg_namespace n ON n.oid = c.relnamespace "
                        "WHERE n.nspname = ANY(:schemas) AND c.relkind IN ('r','v','m','p')"
                    ),
                    {"schemas": schemas},
                ).all()
            estimates = {
                (r.nspname, r.relname): r.reltuples for r in estimate_rows
            }

        # Schema is part of a PostgreSQL object's identity.  Keying this map by
        # table name merged `sales.orders` and `archive.orders` into one object,
        # mixed their columns, and retained whichever schema happened to be
        # visited first.
        by_table: dict[tuple[str, str], DiscoveredObject] = {}
        for r in cols:
            key = (r.table_schema, r.table_name)
            obj = by_table.setdefault(
                key,
                DiscoveredObject(
                    object_kind="view" if "VIEW" in r.table_type else "table",
                    object_name=r.table_name,
                    schema_name=r.table_schema,
                    row_count_estimate=estimates.get(key),
                ),
            )
            obj.columns.append(
                {"name": r.column_name, "type": r.data_type,
                 "nullable": r.is_nullable == "YES", "position": r.ordinal_position}
            )

        # Group by constraint so a composite key is ONE relationship with two
        # column pairs, not two relationships that each look complete and are
        # each wrong. A join built from half a composite key silently returns
        # more rows than it should.
        grouped: dict[tuple[str, str, str], dict[str, Any]] = {}
        for r in fks:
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
            c.execute(sqltext("SET TRANSACTION READ ONLY"))
            for name in objects:
                schema, table = _split_qualified(name)
                if not table:
                    continue
                try:
                    count = c.execute(
                        sqltext(f"SELECT count(*) FROM {_qualified(schema, table)}")
                    ).scalar_one()
                except Exception:
                    continue
                out.append(ProfileResult(object_name=name, column_name=None, row_count=count))
        return out

    def read(self, config: dict[str, Any], spec: dict[str, Any]) -> Iterable[dict[str, Any]]:
        """Read one bounded batch of rows, optionally resuming from a cursor.

        Cursor contract: when `spec["cursor_column"]` is set, `spec["cursor"]` (if given)
        must be the JSON pair produced by `_encode_cursor(watermark, primary_key)` — i.e.
        `_encode_cursor(last_row[cursor_column], last_row[primary_key_column])` built from
        the LAST row of the previous batch, not a bare watermark scalar. A caller doing
        incremental sync resumes by round-tripping that pair back in as the next call's
        `spec["cursor"]`. This composite shape (rather than the watermark alone) is what
        lets a resumed read advance past rows that share a tied watermark instead of
        skipping or re-yielding them, and what lets it recover rows whose watermark is
        NULL rather than stranding them forever. A bare scalar is still accepted for
        backward compatibility (see `_decode_cursor`), but a caller that wants correct
        resumption across ties/NULLs must use the pair form.

        Resuming from a row whose watermark was NULL needs no special case: call
        `_encode_cursor(row[cursor_column], row[primary_key_column])` exactly as for any
        other row. `_encode_cursor` internally substitutes the NULL-phase sentinel for a
        `None` watermark, so the caller never sees or needs to know about that internal.

        `spec["primary_key_column"]`: a caller doing incremental/resumable sync should pass
        this explicitly, naming the exact column it wants used for tie-breaking. When it is
        omitted, `read()` auto-discovers a primary key column internally (and falls back to
        no tie-break at all if the table has no PK, or if the PK is composite -- more than
        one column -- since a single column of a composite key is not unique on its own).
        That auto-discovered column is never surfaced back to the caller, so a caller that
        builds `_encode_cursor(row[cursor_column], row[primary_key_column])` per the contract
        above has no way to know which column `primary_key_column` should be unless it names
        one itself. Passing `spec["primary_key_column"]` explicitly is therefore required for
        a caller to reliably use this contract, not merely an optional hint.
        """
        eng = self._engine(config)
        schema = spec.get("schema_name") or spec.get("schema")
        table = _identifier(spec.get("object") or spec.get("object_name"))
        schema = _identifier(schema) if schema else None
        cursor_col = spec.get("cursor_column")
        limit = max(1, min(int(spec.get("limit", 1000)), 100_000))

        with eng.connect() as c:
            c.execute(sqltext("SET TRANSACTION READ ONLY"))

            pk_col = spec.get("primary_key_column")
            if cursor_col and not pk_col:
                pk_rows = c.execute(
                    sqltext(
                        """
                        SELECT a.attname AS col
                        FROM pg_constraint con
                        JOIN pg_class c2 ON c2.oid = con.conrelid
                        JOIN pg_namespace n ON n.oid = c2.relnamespace
                        JOIN unnest(con.conkey) WITH ORDINALITY AS k(attnum, ord) ON TRUE
                        JOIN pg_attribute a ON a.attrelid = c2.oid AND a.attnum = k.attnum
                        WHERE con.contype = 'p' AND n.nspname = COALESCE(:schema, 'public')
                          AND c2.relname = :table
                          AND has_table_privilege(c2.oid, 'SELECT')
                        ORDER BY k.ord
                        """
                    ),
                    {"schema": schema, "table": table},
                ).all()
                # A composite primary key (more than one column) is not unique in
                # any single column alone. Taking just the first column here --
                # what `ORDER BY k.ord LIMIT 1` alone used to do -- would let the
                # row-wise tie-break comparison `(oc, tie) > (:wm, :key)` silently
                # skip rows that share both the watermark and that first column
                # but differ in the remaining PK columns: the exact row-loss bug
                # class this pagination scheme exists to prevent. Degrade to the
                # connector's existing documented no-tie-break fallback (same as
                # when there's no PK at all) instead of claiming a correctness
                # guarantee a single column of a composite key can't deliver.
                pk_col = pk_rows[0].col if len(pk_rows) == 1 else None

            oc = _identifier(cursor_col) if cursor_col else None
            tie = _identifier(pk_col) if (pk_col and pk_col != cursor_col) else None
            table_ref = _qualified(schema, table)

            if not oc:
                # No watermark column: one bounded batch, no cursor. Same as before.
                for row in c.execute(
                    sqltext(f"SELECT * FROM {table_ref} LIMIT {limit}")
                ).mappings():
                    yield dict(row)
                return

            wm, key = _decode_cursor(spec.get("cursor"))
            in_null_phase = wm is None or wm == _NULL_PHASE

            # Phase A: rows where the watermark IS NULL. `NULL > anything` is NULL in SQL, so
            # these rows can never satisfy a `>` predicate and would otherwise be stranded
            # forever once the table exceeds one batch.
            if in_null_phase:
                oc_ident, tie_ident = f'"{oc}"', (f'"{tie}"' if tie else None)
                null_rows: list = []
                if tie_ident:
                    if key is None:
                        sql = (f'SELECT * FROM {table_ref} WHERE {oc_ident} IS NULL '
                               f'ORDER BY {tie_ident} LIMIT {limit + 1}')
                        params: dict[str, Any] = {}
                    else:
                        sql = (f'SELECT * FROM {table_ref} WHERE {oc_ident} IS NULL '
                               f'AND {tie_ident} > :key ORDER BY {tie_ident} LIMIT {limit + 1}')
                        params = {"key": key}
                    null_rows = list(c.execute(sqltext(sql), params).mappings())

                if len(null_rows) > limit:
                    # More NULL-phase data remains beyond this page — stay in phase A.
                    for row in null_rows[:limit]:
                        yield dict(row)
                    return

                # NULL phase exhausted within this fetch (0..limit rows, or no tie-break
                # available at all). Yield what we found, then use the REMAINING budget to
                # continue into phase B in this same call — so a batch shorter than `limit`
                # reliably means "no more data at all", not "one phase ended". Without this,
                # a caller using the natural "short batch means done" convention would stop
                # here and silently miss every phase-B row still behind it.
                for row in null_rows:
                    yield dict(row)
                remaining = limit - len(null_rows)
                wm, key = None, None
                if remaining <= 0:
                    return
                limit = remaining

            oc_ident = f'"{oc}"'
            tie_ident = f'"{tie}"' if tie else None
            if wm is None:
                if tie_ident:
                    sql = (f'SELECT * FROM {table_ref} WHERE {oc_ident} IS NOT NULL '
                           f'ORDER BY {oc_ident}, {tie_ident} LIMIT {limit}')
                else:
                    # No tie-break column available, so there is no way to page
                    # through NULL-watermark rows via a phase-A pass. Filtering
                    # them out here (as an unconditional `IS NOT NULL` used to)
                    # would silently drop them on every call, forever -- a real
                    # regression against the pre-cursor-pagination behaviour
                    # (`SELECT * LIMIT n`, no filter at all), not a neutral
                    # change. PostgreSQL sorts NULL last under ascending
                    # `ORDER BY` by default, so leaving the filter off surfaces
                    # NULL rows exactly when they fit in this batch -- matching
                    # that original single-batch behaviour for tables with no
                    # tie-break column. The tie-break path above is unaffected:
                    # this branch only runs when `tie_ident` is falsy.
                    sql = f'SELECT * FROM {table_ref} ORDER BY {oc_ident} LIMIT {limit}'
                params = {}
            elif tie_ident and key is not None:
                # Row-wise comparison so the cursor advances PAST ties rather than over them.
                # A watermark is not unique — a bulk update stamps many rows with one
                # timestamp, and a bare `> cursor` would skip every row tied with it.
                sql = (f'SELECT * FROM {table_ref} WHERE {oc_ident} IS NOT NULL '
                       f'AND ({oc_ident}, {tie_ident}) > (:wm, :key) '
                       f'ORDER BY {oc_ident}, {tie_ident} LIMIT {limit}')
                params = {"wm": wm, "key": key}
            else:
                sql = (f'SELECT * FROM {table_ref} WHERE {oc_ident} IS NOT NULL '
                       f'AND {oc_ident} > :wm ORDER BY {oc_ident}' +
                       (f', {tie_ident}' if tie_ident else '') + f' LIMIT {limit}')
                params = {"wm": wm}

            for row in c.execute(sqltext(sql), params).mappings():
                yield dict(row)

    def fetch_rows(
        self,
        config: dict[str, Any],
        statement: str,
        *,
        limit: int = 5000,
        params: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Execute one read and return its rows, hard-bounded, for rule sweeps.

        Same enforcement stance as `run_readonly`: `SET TRANSACTION READ ONLY`
        is the control, the upstream keyword denylist is only the assertion
        that we never asked for more. The statement is wrapped as a subquery to
        bound it — appending `LIMIT` to caller SQL breaks the moment the SQL
        ends in its own clause, and a sweep must never be the thing that drags
        a customer's whole prescriptions table over the wire.

        The bound is enforced with `limit + 1` and an exception on overflow
        rather than a silent cap: a patrol that reads the first 5,000 of 5,001
        candidates and reports "checked everything" is worse than one that
        refuses and says the binding needs a WHERE clause.
        """
        eng = self._engine(config)
        capped = int(limit)
        with eng.connect() as c:
            c.execute(sqltext("SET TRANSACTION READ ONLY"))
            c.execute(sqltext("SET LOCAL statement_timeout = '30s'"))
            rows = [
                dict(r)
                for r in c.execute(
                    sqltext(
                        f"SELECT * FROM ({statement}) AS sweep_candidates "
                        f"LIMIT {capped + 1}"
                    ),
                    # BOUND, never interpolated. The governed data query builds a
                    # row-filter predicate whose VALUES come from a grant, and a
                    # filter that reached the database as a literal would be the
                    # one injection point in a read path that exists to enforce
                    # policy.
                    params or {},
                ).mappings()
            ]
        if len(rows) > capped:
            raise ValueError(
                f"The candidate query returned more than {capped} rows. "
                f"Narrow the binding's SQL (a WHERE on recency is usually "
                f"right) rather than sweeping a sample and calling it "
                f"coverage."
            )
        return rows

    def run_readonly(self, config: dict[str, Any], statement: str) -> dict[str, Any]:
        """Execute one caller-composed read for the metric preview.

        **`SET TRANSACTION READ ONLY` is the enforcement here, not the keyword
        denylist upstream.** A denylist is a filter over strings and is only ever
        as good as the last exploit someone thought of; this makes a write fail
        in the database regardless of what got past it. The statement also runs
        with a hard timeout, because an editor preview must never be the thing
        that pins a customer's production database.

        The row count is returned alongside the value so the author can see the
        formula produced 41.3 *from 12,400 rows* — a number with no denominator
        is not a review.
        """
        eng = self._engine(config)
        with eng.connect() as c:
            c.execute(sqltext("SET TRANSACTION READ ONLY"))
            c.execute(sqltext("SET LOCAL statement_timeout = '15s'"))
            value = c.execute(sqltext(statement)).scalar()

            # Best effort, and explicitly optional: a preview that fails because
            # the denominator query failed would be a worse outcome than a
            # preview with no denominator.
            rows = None
            m = re.search(r"\bFROM\s+([A-Za-z0-9_.\"]+)", statement, re.I)
            if m:
                try:
                    rows = c.execute(
                        sqltext(f"SELECT count(*) FROM {m.group(1)}")
                    ).scalar()
                except Exception:  # noqa: BLE001
                    rows = None

        return {"value": value, "row_count": rows}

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
        """The exact DDL, including the FUTURE clause.

        The ``ALTER DEFAULT PRIVILEGES`` line is the one that matters. Without
        it the grant is point-in-time: the connector works on day 1 and silently
        misses every table created afterwards.
        """
        auth_method = str(config.get("auth_method") or "")
        managed = auth_method == "managed_identity"
        cloud_role_methods = ("managed_identity", "aws_iam", "gcp_iam")
        role = str(
            config.get("username") if auth_method in cloud_role_methods
            else config.get("grant_role", "helix_reader")
        ).strip()
        if not role:
            role = "helix_reader"
        quoted_role = _quoted_identifier(role)
        # Database names may legally contain `-`; quote for copy/paste DDL
        # instead of applying the stricter runtime table-identifier grammar.
        db = str(config.get("database", "your_database")).replace('"', '""')
        raw_schemas = config.get("schemas") or ["public"]
        if isinstance(raw_schemas, str):
            raw_schemas = [part.strip() for part in raw_schemas.split(",") if part.strip()]
        schemas = [_identifier(value) for value in raw_schemas] or ["public"]
        grants = "\n".join(
            f'GRANT USAGE ON SCHEMA "{schema}" TO {quoted_role};\n'
            f'GRANT SELECT ON ALL TABLES IN SCHEMA "{schema}" TO {quoted_role};\n'
            f'ALTER DEFAULT PRIVILEGES IN SCHEMA "{schema}" '
            f'GRANT SELECT ON TABLES TO {quoted_role};'
            for schema in schemas
        )
        if managed:
            principal = role.replace("'", "''")
            create_role = f"""-- First enable Microsoft Entra authentication on the
-- Azure Database for PostgreSQL server and connect as its Entra administrator.
-- This maps the managed identity to a PostgreSQL role; no password is created
-- or stored by Helix.
SELECT * FROM pgaadauth_create_principal('{principal}', false, false);"""
        elif auth_method == "aws_iam":
            create_role = f"""-- RDS/Aurora's IAM database authentication needs the role granted the
-- built-in `rds_iam` role instead of a password — that grant is what lets an
-- IAM auth token be presented in the password position at all.
CREATE USER {quoted_role};
GRANT rds_iam TO {quoted_role};"""
        elif auth_method == "gcp_iam":
            create_role = f"""-- Cloud SQL's IAM database authentication needs the role granted the
-- built-in `cloudsqliamuser` role instead of a password — that grant is what
-- lets an IAM access token be presented in the password position at all.
-- The role name below must be the exact IAM identity Helix authenticates as
-- (a service account email, or a user's email with '@' and '.' replaced by
-- '_' per Google's Postgres username mapping for user — not service-account —
-- principals).
CREATE USER {quoted_role} WITH LOGIN;
GRANT cloudsqliamuser TO {quoted_role};"""
        else:
            create_role = (
                f"CREATE ROLE {quoted_role} LOGIN PASSWORD "
                "'<set-a-strong-password>' NOBYPASSRLS NOSUPERUSER;"
            )
        return f"""-- Run as a superuser or the schema owner on {db}.
-- Helix reads only. This script grants exactly that and nothing more.

{create_role}

GRANT CONNECT ON DATABASE "{db}" TO {quoted_role};
{grants}

-- The ALTER DEFAULT PRIVILEGES lines above are the lines people omit. Without
-- them the grants are point-in-time: this role
-- reads today's tables and silently sees nothing created tomorrow. That
-- presents months later as "the connector stopped picking up new tables" and is
-- close to undiagnosable from the symptom.

-- Optional: let Helix mine query shapes for join evidence. Literals are
-- normalised out before anything is persisted.
-- GRANT pg_read_all_stats TO {quoted_role};
"""
