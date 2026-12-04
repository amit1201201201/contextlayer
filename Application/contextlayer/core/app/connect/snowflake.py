"""Snowflake — the second warehouse connector in this catalogue.

Two things make this connector's shape different from `bigquery.py`, the
first warehouse built:

**The source with the biggest 2026 change, and it dictated the whole auth
design.** `LEGACY_SERVICE` (password) authentication was deprecated November
2025; final human-user password enforcement lands August-October 2026. A
connector shipping new in 2026 has no reason to build something already
scheduled for removal — `auth_methods()` below offers zero password-based
methods, not even as a legacy fallback. Every method here is one Snowflake
itself lists as staying available: key-pair JWT, Workload Identity
Federation, a Programmatic Access Token, or OAuth client credentials.

**Streams are a stateful object, not a stateless function — this is the
harder half of "no CDC library exists for this source."** BigQuery's
`CHANGES()` takes a timestamp bound and returns an answer; nothing is
created, nothing needs draining. A Snowflake Stream is a queue: created once
(`CREATE STREAM`), and its offset only advances when something actually
*consumes* it — a bare `SELECT * FROM stream` does not move the needle, only
a DML statement that reads from the stream inside a transaction does. Helix
never writes to a customer's own tables, so `capture()` below consumes a
stream through a **session-scoped `TEMPORARY` table** instead: Snowflake
drops it automatically at session end, it is never visible to any other
session, and it touches no customer data or permanent schema object. That is
the narrowest mechanism that advances the stream without breaking this
catalogue's "read in place, never write" guarantee — the same category of
"elevated but explicit, clearly bounded" action `oracle.py`'s LogMiner
section and `sqlserver.py`'s CDC tables already represent, not a new kind of
promise this catalogue hasn't made before.

**Identifiers fold to UPPERCASE unless quoted** — the same class of surprise
`oracle.py`'s module docstring calls out for the identical reason. Every
identifier this connector emits is double-quoted.

**Three specific spots are lower-confidence than the rest of this file**,
stated here rather than left implicit:

1. Whether `CREATE OR REPLACE TEMPORARY TABLE ... AS SELECT * FROM <stream>`
   inside an explicit transaction actually advances the stream's offset on
   `COMMIT` — this is the single most load-bearing assumption in
   `capture()`, believed correct (Snowflake documents consuming a stream via
   any DML that reads from it, and a CTAS reads from it), but not confirmed
   against a real account. If it turns out NOT to advance the offset, the
   failure mode is safe rather than silent: `capture()` would re-yield the
   same pending rows on every call instead of losing any, since nothing here
   discards a row it has already yielded without Snowflake's own
   confirmation that the offset moved.
2. The exact `connect()` keyword for a Programmatic Access Token (`token=`
   alongside `authenticator="PROGRAMMATIC_ACCESS_TOKEN"` — PAT support is a
   newer driver feature).
3. The exact `connect()` keywords `WORKLOAD_IDENTITY` needs beyond
   `authenticator=`/`workload_identity_provider=` (a 2025-era feature).

All three are implemented per Snowflake's own documented behavior and field
list; all three need confirming against the installed driver version and a
real account the first time this runs live.

**Untested against a live Snowflake account.** No account was reachable from
this environment — the same disclaimer `oracle.py`, `mysql.py` and
`bigquery.py` all ship with. Structurally correct, not proven, until a real
account exercises it (see `scripts/smoke_test_snowflake.py`).
"""
from __future__ import annotations

import logging
import re
import time
import uuid
from typing import Any, Iterable, Mapping

from .errors import AuthFailed, ConnectorError, NotSupported, QuotaExceeded, RateLimited
from .spi import (
    AuthMethod,
    Capabilities,
    Connector,
    DiscoveredObject,
    HealthResult,
    ProfileResult,
    TestResult,
)

logger = logging.getLogger(__name__)

#: Conservative, same shape as `oracle.py`'s `_IDENT` — this connector only
#: ever emits identifiers read back from Snowflake's own SHOW/DESCRIBE
#: output, but every one is still validated before being interpolated into
#: SQL. `$` is included because Snowflake permits it in unquoted identifiers;
#: a quoted identifier containing spaces or a leading digit is out of scope
#: for v1, same conservative trade-off `oracle.py` makes.
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_$]{0,254}")

def _identifier(value: Any) -> str:
    name = str(value or "")
    if not _IDENT.fullmatch(name):
        raise ValueError(f"Unsafe Snowflake identifier {name!r}.")
    return name


def _quote(name: str) -> str:
    """`"NAME"`, doubling any embedded `"` — Snowflake's identifier escape."""
    return '"' + str(name).replace('"', '""') + '"'


def _qualified(*parts: str) -> str:
    return ".".join(_quote(_identifier(p)) for p in parts if p)


def _cfg(config: Mapping[str, Any], key: str, default: Any = "") -> Any:
    value = config.get(key)
    return value if value not in (None, "") else default


class SnowflakeConnector(Connector):
    kind = "snowflake"
    display_name = "Snowflake"
    version = "1.0.0"

    def capabilities(self) -> Capabilities:
        return Capabilities(
            incremental=True,
            # Streams report METADATA$ACTION (INSERT/DELETE) and
            # METADATA$ISUPDATE -- deletions are genuinely visible, the same
            # honest claim bigquery.py makes via _CHANGE_TYPE.
            change_feed=True,
            pushdown=True,
            schema_evolution=True,
            deletes_detectable=True,
            capture_tier="T1",
        )

    def auth_methods(self) -> list[AuthMethod]:
        common = [
            {"name": "account", "label": "Account identifier", "type": "string", "required": True,
             "placeholder": "orgname-account_name",
             "help": "Not the account URL. The three common forms "
                     "(orgname-account_name, xy12345.us-east-1, a full URL) "
                     "are NOT interchangeable -- the wrong one gives a DNS "
                     "timeout that reads like a network problem, not an "
                     "identifier problem."},
            {"name": "user", "label": "User", "type": "string", "required": True},
            {"name": "role", "label": "Role", "type": "string", "required": False},
            {"name": "warehouse", "label": "Warehouse", "type": "string", "required": True,
             "help": "The compute this connection queries with. A small "
                     "warehouse (XS) is the cost control for this source -- "
                     "Snowflake bills per warehouse-second, not per byte "
                     "scanned, so there is no per-query budget this "
                     "connector can enforce the way bigquery.py does."},
            {"name": "database", "label": "Database", "type": "string", "required": True},
            {"name": "schema", "label": "Schema (optional)", "type": "string", "required": False,
             "help": "Leave blank to discover every schema in the database."},
        ]
        return [
            AuthMethod(
                key="key_pair",
                label="Key-pair (JWT)",
                fields=[
                    *common,
                    {"name": "private_key", "label": "Private key (PEM, PKCS#8)", "type": "secret",
                     "required": True,
                     "help": "Must be PKCS#8. A PKCS#1 key (starts with "
                             "'-----BEGIN RSA PRIVATE KEY-----') will fail "
                             "to parse -- convert it first."},
                    {"name": "private_key_pwd", "label": "Private key passphrase", "type": "secret",
                     "required": False, "help": "Only if the key above is encrypted."},
                ],
                secretless=False,
            ),
            AuthMethod(
                key="workload_identity",
                label="Workload Identity Federation",
                fields=[
                    *common,
                    {"name": "workload_identity_provider", "label": "Provider", "type": "string",
                     "required": True, "placeholder": "AWS | AZURE | GCP | OIDC"},
                ],
                secretless=True,
            ),
            AuthMethod(
                key="programmatic_access_token",
                label="Programmatic Access Token",
                fields=[
                    *common,
                    {"name": "token", "label": "Token", "type": "secret", "required": True},
                ],
                secretless=False,
            ),
            AuthMethod(
                key="oauth_client_credentials",
                label="OAuth (client credentials)",
                fields=[
                    *common,
                    {"name": "oauth_client_id", "label": "Client ID", "type": "string", "required": True},
                    {"name": "oauth_client_secret", "label": "Client secret", "type": "secret", "required": True},
                ],
                secretless=False,
            ),
        ]

    # ------------------------------------------------------------------ #
    def _client(self, config: Mapping[str, Any]):
        try:
            import snowflake.connector
        except ImportError as exc:
            raise ConnectorError(
                "Missing 'snowflake-connector-python'. Install with: "
                "pip install 'snowflake-connector-python>=3.12'"
            ) from exc

        account = str(_cfg(config, "account")).strip()
        user = str(_cfg(config, "user")).strip()
        if not account or not user:
            raise AuthFailed("account and user are required.")

        kwargs: dict[str, Any] = {
            "account": account,
            "user": user,
            "warehouse": str(_cfg(config, "warehouse")).strip() or None,
            "database": str(_cfg(config, "database")).strip() or None,
            "schema": str(_cfg(config, "schema")).strip() or None,
            "role": str(_cfg(config, "role")).strip() or None,
            "client_session_keep_alive": False,
            "login_timeout": 20,
            "network_timeout": 30,
        }

        auth_method = str(_cfg(config, "auth_method", "key_pair"))
        if auth_method == "key_pair":
            kwargs["authenticator"] = "SNOWFLAKE_JWT"
            kwargs["private_key"] = self._der_private_key(config)
        elif auth_method == "workload_identity":
            kwargs["authenticator"] = "WORKLOAD_IDENTITY"
            provider = str(_cfg(config, "workload_identity_provider")).strip()
            if not provider:
                raise AuthFailed("workload_identity_provider is required for Workload Identity.")
            kwargs["workload_identity_provider"] = provider
        elif auth_method == "programmatic_access_token":
            token = _cfg(config, "token")
            if not token:
                raise AuthFailed("token is required for a Programmatic Access Token.")
            kwargs["authenticator"] = "PROGRAMMATIC_ACCESS_TOKEN"
            kwargs["token"] = str(token)
        elif auth_method == "oauth_client_credentials":
            client_id = _cfg(config, "oauth_client_id")
            client_secret = _cfg(config, "oauth_client_secret")
            if not client_id or not client_secret:
                raise AuthFailed("oauth_client_id and oauth_client_secret are required.")
            kwargs["authenticator"] = "OAUTH_CLIENT_CREDENTIALS"
            kwargs["oauth_client_id"] = str(client_id)
            kwargs["oauth_client_secret"] = str(client_secret)
        else:
            raise AuthFailed(f"Unknown auth_method {auth_method!r}.")

        try:
            return snowflake.connector.connect(**{k: v for k, v in kwargs.items() if v is not None})
        except Exception as exc:  # noqa: BLE001
            raise self._map_error(exc) from exc

    def _der_private_key(self, config: Mapping[str, Any]) -> bytes:
        """PEM (PKCS#8) from the vault -> DER bytes, what the driver's
        `private_key` kwarg expects. Parsing here rather than trusting the
        stored bytes directly means a malformed or PKCS#1 key fails with
        `AuthFailed` and the PKCS#8 hint, not a driver-internal traceback."""
        raw = _cfg(config, "private_key")
        if not raw:
            raise AuthFailed("private_key is required for key-pair authentication.")
        try:
            from cryptography.hazmat.primitives import serialization
        except ImportError as exc:  # pragma: no cover - deployment dependent
            raise AuthFailed(
                "Key-pair authentication requires the 'cryptography' package."
            ) from exc

        pwd = _cfg(config, "private_key_pwd")
        password = str(pwd).encode() if pwd else None
        data = raw.encode() if isinstance(raw, str) else bytes(raw)
        try:
            key = serialization.load_pem_private_key(data, password=password)
        except Exception as exc:  # noqa: BLE001
            raise AuthFailed(
                f"Could not parse private_key -- it must be PKCS#8 PEM: {exc}"
            ) from exc
        return key.private_bytes(
            encoding=serialization.Encoding.DER,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )

    def _map_error(self, exc: Exception) -> Exception:
        """Snowflake's driver raises `snowflake.connector.errors.Error`
        subclasses carrying a numeric `.errno`; translated to this
        catalogue's typed errors so a caller can decide retry/backoff policy
        without importing the driver's own error module."""
        text = str(exc)
        errno = getattr(exc, "errno", None)
        if errno in (250001, 251006, 390100, 390101) or "JWT token is invalid" in text:
            return AuthFailed(text)
        if errno == 390318 or "exceeded the maximum number of concurrent" in text.lower():
            return QuotaExceeded(text)
        if "rate" in text.lower() and "limit" in text.lower():
            return RateLimited(retry_after=1.0, message=text)
        return ConnectorError(text)

    # ------------------------------------------------------------------ #
    def test(self, config: dict[str, Any]) -> TestResult:
        try:
            conn = self._client(config)
            try:
                cur = conn.cursor()
                cur.execute("SELECT CURRENT_USER(), CURRENT_ROLE()")
                user, role = cur.fetchone()
            finally:
                conn.close()
            return TestResult(
                ok=True,
                detail=f"Connected as {user!r} with role {role!r}.",
                # No self-introspectable "am I read-only" signal the way
                # `has_table_privilege`/`ALL_TAB_PRIVS_RECD` give the SQL
                # connectors -- honest default until the grant script's own
                # scoped role is the only thing ever handed out.
                read_only_verified=False,
                permitted_operations=["select"],
                grant_script=self.generate_grant_script(config),
            )
        except ConnectorError as exc:
            return TestResult(ok=False, detail=str(exc))
        except Exception as exc:  # noqa: BLE001
            mapped = self._map_error(exc)
            return TestResult(ok=False, detail=f"{type(mapped).__name__}: {mapped}")

    def discover(self, config: dict[str, Any]) -> list[DiscoveredObject]:
        """`SHOW`/`DESCRIBE` only -- no warehouse required, free, instant.
        `INFORMATION_SCHEMA` and `SNOWFLAKE.ACCOUNT_USAGE` are never used
        here: the first needs a running warehouse for no benefit over `SHOW`,
        the second is 2-hour-stale account-wide telemetry, not a per-
        connection discovery path."""
        conn = self._client(config)
        database = _identifier(str(_cfg(config, "database")))
        configured_schema = str(_cfg(config, "schema")).strip()

        try:
            cur = conn.cursor()
            if configured_schema:
                schemas = [configured_schema]
            else:
                cur.execute(f"SHOW SCHEMAS IN DATABASE {_quote(database)}")
                show_cols = [d[0].lower() for d in cur.description]
                schemas = [dict(zip(show_cols, r))["name"] for r in cur.fetchall()]

            out: list[DiscoveredObject] = []
            for schema in schemas:
                schema_id = _identifier(schema)
                qualified_schema = _qualified(database, schema_id)

                cur.execute(f"SHOW TABLES IN SCHEMA {qualified_schema}")
                table_rows = cur.fetchall()
                table_cols = [d[0].lower() for d in cur.description]
                cur.execute(f"SHOW VIEWS IN SCHEMA {qualified_schema}")
                view_rows = cur.fetchall()
                view_cols = [d[0].lower() for d in cur.description]

                objects = (
                    [(dict(zip(table_cols, r)), "table") for r in table_rows]
                    + [(dict(zip(view_cols, r)), "view") for r in view_rows]
                )
                for row, kind in objects:
                    table_name = row["name"]
                    cur.execute(
                        f"DESCRIBE TABLE {_qualified(database, schema_id, table_name)}"
                    )
                    desc_cols = [d[0].lower() for d in cur.description]
                    columns = [
                        {
                            "name": d.get("name"),
                            "type": d.get("type"),
                            "nullable": str(d.get("null?", "Y")).upper() == "Y",
                        }
                        for d in (dict(zip(desc_cols, r)) for r in cur.fetchall())
                    ]
                    out.append(DiscoveredObject(
                        object_kind=kind,
                        object_name=table_name,
                        schema_name=schema_id,
                        columns=columns,
                        # SHOW TABLES' own `rows` column -- metadata, never a
                        # scan, the same free-count shape bigquery.py reads
                        # off `table.num_rows`.
                        row_count_estimate=int(row["rows"]) if row.get("rows") is not None else None,
                    ))
            return out
        except Exception as exc:  # noqa: BLE001
            raise self._map_error(exc) from exc
        finally:
            conn.close()

    def profile(
        self, config: dict[str, Any], *, objects: Iterable[str], sample_limit: int = 20
    ) -> list[ProfileResult]:
        """Data plane. No dry-run budget gate the way `bigquery.py` has one
        -- Snowflake bills warehouse-seconds, not bytes scanned, and there is
        no equivalent free cost estimate. Cost control here is the warehouse
        size the grant script scopes the reader role to."""
        conn = self._client(config)
        database = _identifier(str(_cfg(config, "database")))
        out: list[ProfileResult] = []
        try:
            cur = conn.cursor()
            for name in objects:
                schema, _, table = str(name).partition(".")
                if not table:
                    continue
                ref = _qualified(database, schema, table)
                try:
                    cur.execute(f"SELECT * FROM {ref} LIMIT {int(sample_limit)}")
                    cols = [d[0] for d in cur.description]
                    rows = cur.fetchall()
                except Exception:  # noqa: BLE001
                    # Missing table or lost privilege between discovery and
                    # profiling is a fact about that object, not a reason to
                    # abort the batch -- same as `oracle.py`.
                    continue
                out.append(ProfileResult(
                    object_name=name, column_name=None,
                    row_count=len(rows),
                    sample_values=[dict(zip(cols, r)) for r in rows[:5]],
                ))
            return out
        finally:
            conn.close()

    def read(self, config: dict[str, Any], spec: dict[str, Any]) -> Iterable[dict[str, Any]]:
        """Bounded, cursor-aware extraction. Incremental filtering uses the
        caller-declared cursor column -- never guessed."""
        conn = self._client(config)
        database = _identifier(str(_cfg(config, "database")))
        schema = _identifier(spec.get("schema_name") or spec.get("schema") or _cfg(config, "schema"))
        table = _identifier(spec.get("object") or spec.get("object_name"))
        ref = _qualified(database, schema, table)
        cursor_col = spec.get("cursor_column")
        cursor = spec.get("cursor")
        limit = max(1, min(int(spec.get("limit", 1000)), 100_000))

        try:
            cur = conn.cursor()
            if cursor_col:
                oc = _quote(_identifier(cursor_col))
                if cursor:
                    cur.execute(
                        f"SELECT * FROM {ref} WHERE {oc} > %s ORDER BY {oc} LIMIT {limit}",
                        (cursor,),
                    )
                else:
                    cur.execute(f"SELECT * FROM {ref} ORDER BY {oc} LIMIT {limit}")
            else:
                cur.execute(f"SELECT * FROM {ref} LIMIT {limit}")

            cols = [d[0] for d in cur.description]
            for row in cur.fetchall():
                yield dict(zip(cols, row))
        except Exception as exc:  # noqa: BLE001
            raise self._map_error(exc) from exc
        finally:
            conn.close()

    def capture(self, config: dict[str, Any], cursor: str | None) -> Iterable[dict[str, Any]]:
        """Streams, consumed through a session-scoped TEMPORARY table -- see
        the module docstring for why. `cursor` is unused as a timestamp bound
        here (unlike `bigquery.py`): a Stream's own offset IS the cursor,
        held server-side by Snowflake, not something this connector encodes
        and passes back. What `cursor` selects instead is whether a stream
        should exist to consume at all -- see the staleness check below."""
        conn = self._client(config)
        database = _identifier(str(_cfg(config, "database")))
        schema = _identifier(str(_cfg(config, "schema")))
        table = _identifier(str(config.get("entity") or ""))
        stream_name = f"HELIX_STREAM_{table}"
        stream_ref = _qualified(database, schema, stream_name)

        try:
            cur = conn.cursor()

            # Staleness/existence check FIRST -- the cheapest, most
            # diagnostic call, before ever attempting to consume anything.
            # Zero rows means no stream exists yet; `stale = 'true'` means
            # one existed but its history is gone. Both get the same
            # `NotSupported`, naming the fix, rather than a silent empty
            # yield that would look identical to "nothing changed" -- the
            # same contract `bigquery.py`'s 7-day-window check and
            # `oracle.py`'s supplemental-logging check both make.
            cur.execute(f"SHOW STREAMS LIKE '{stream_name}' IN SCHEMA {_qualified(database, schema)}")
            stream_cols = [d[0].lower() for d in cur.description]
            stream_rows = [dict(zip(stream_cols, r)) for r in cur.fetchall()]
            if not stream_rows:
                raise NotSupported(
                    "change_feed",
                    f"No stream exists for {table!r} yet. Run the optional CDC "
                    f"section of generate_grant_script() to create one, then "
                    f"re-run discover()/profile() to establish a baseline "
                    f"before capturing changes.",
                )
            if str(stream_rows[0].get("stale", "")).lower() == "true":
                raise NotSupported(
                    "change_feed",
                    f"The stream for {table!r} is stale -- its change history "
                    f"is gone, not merely empty. Drop and recreate it via the "
                    f"optional CDC section of generate_grant_script(), then "
                    f"re-run discover()/profile() to re-baseline rather than "
                    f"treating this gap as 'no changes'.",
                )

            # Consume via a session-scoped TEMPORARY table. Explicit
            # transaction so the CTAS's read FROM the stream is what advances
            # its offset on COMMIT -- a bare SELECT against a stream does not.
            temp_name = f"HELIX_CAPTURE_{uuid.uuid4().hex[:12]}"
            cur.execute("BEGIN")
            try:
                cur.execute(
                    f"CREATE OR REPLACE TEMPORARY TABLE {_quote(temp_name)} AS "
                    f"SELECT * FROM {stream_ref}"
                )
                cur.execute(f"SELECT * FROM {_quote(temp_name)}")
                cols = [d[0] for d in cur.description]
                rows = cur.fetchall()
                cur.execute("COMMIT")
            except Exception:
                cur.execute("ROLLBACK")
                raise
            for row in rows:
                yield dict(zip(cols, row))
        except NotSupported:
            raise
        except Exception as exc:  # noqa: BLE001
            raise self._map_error(exc) from exc
        finally:
            conn.close()

    def health(self, config: dict[str, Any]) -> HealthResult:
        started = time.perf_counter()
        try:
            conn = self._client(config)
            try:
                conn.cursor().execute("SELECT 1")
            finally:
                conn.close()
            return HealthResult(
                reachable=True,
                latency_ms=round((time.perf_counter() - started) * 1000, 2),
            )
        except Exception as exc:  # noqa: BLE001
            return HealthResult(reachable=False, detail=str(self._map_error(exc)))

    def generate_grant_script(self, config: dict[str, Any]) -> str:
        """The doc's own FUTURE-clause grant, required; the Stream setup,
        separately labeled and explicitly optional -- same two-part shape
        `oracle.py` uses for its base grant vs. LogMiner section. The FUTURE
        clauses are not optional: a point-in-time grant works on day 1 and
        silently misses every table created afterwards."""
        database = str(_cfg(config, "database", "<database>"))
        schema = str(_cfg(config, "schema", "")).strip()
        warehouse = str(_cfg(config, "warehouse", "<warehouse>"))
        # Two separately quoted identifiers joined by a dot, never one quoted
        # string containing a literal dot -- `"DB.SCHEMA"` names a single
        # object literally called `DB.SCHEMA`, not the SCHEMA object inside
        # DB, and would fail at the customer's console with an object-not-
        # found error that has nothing to do with the real cause.
        schema_scope = f'"{database}"."{schema}"' if schema else f'"{database}"."<schema>"'

        return f"""-- Run as a role with MANAGE GRANTS, or ACCOUNTADMIN.
-- Helix reads only. This script grants exactly that and nothing more.

CREATE ROLE IF NOT EXISTS helix_reader;
GRANT USAGE ON WAREHOUSE "{warehouse}" TO ROLE helix_reader;
GRANT USAGE ON DATABASE "{database}" TO ROLE helix_reader;
GRANT USAGE  ON ALL SCHEMAS    IN DATABASE "{database}" TO ROLE helix_reader;
GRANT USAGE  ON FUTURE SCHEMAS IN DATABASE "{database}" TO ROLE helix_reader;
GRANT SELECT ON ALL TABLES     IN DATABASE "{database}" TO ROLE helix_reader;
GRANT SELECT ON ALL VIEWS      IN DATABASE "{database}" TO ROLE helix_reader;
GRANT SELECT ON FUTURE TABLES  IN DATABASE "{database}" TO ROLE helix_reader;
GRANT SELECT ON FUTURE VIEWS   IN DATABASE "{database}" TO ROLE helix_reader;

-- Optional, and NOT required for polling: enable change capture so
-- capture() can read row-level changes instead of only structural
-- re-discovery. Each ALTER TABLE may require table OWNERSHIP rather than
-- this reader role alone -- confirm with whoever owns the table before
-- running it, the same "instance-wide, confirm the cost" caveat
-- oracle.py's LogMiner section carries for its own elevated setup step.
-- GRANT CREATE STREAM ON SCHEMA {schema_scope} TO ROLE helix_reader;
-- ALTER TABLE "{database}"."{schema or '<schema>'}"."<table>" SET CHANGE_TRACKING = TRUE;
-- CREATE STREAM IF NOT EXISTS "{database}"."{schema or '<schema>'}"."HELIX_STREAM_<TABLE>"
--   ON TABLE "{database}"."{schema or '<schema>'}"."<table>";
"""
