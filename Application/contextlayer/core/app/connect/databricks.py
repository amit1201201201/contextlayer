"""Databricks SQL Warehouse & Unity Catalog — the third and last warehouse
connector in this catalogue's original build wave.

**Two Databricks libraries, not one, and that split is the whole design.**
`discover()` goes through `databricks-sdk`'s `WorkspaceClient` — a REST call
against Unity Catalog's own metadata service. `profile()`/`read()`/
`capture()`/`test()`/`health()` go through `databricks-sql-connector` — an
actual SQL session against the customer's SQL warehouse. The reason these
are two different clients rather than one convenient wrapper: **the
warehouse auto-stops and takes 15 seconds to 5 minutes to cold-start**.
Route discovery through the REST path and browsing a catalog never wakes
anything; route it through SQL and every unrelated "what tables exist"
click pays a cold-start tax the customer will notice and blame on the
platform. This is Doc 04 §A.9's gotcha #1, designed around rather than
merely written down.

**`capture()` here is simpler than `snowflake.py`'s.** Delta Change Data
Feed's `table_changes()` is a stateless, version-bound table-valued
function — the same shape as `bigquery.py`'s `CHANGES()`, not Snowflake's
stateful Streams. Nothing is created, nothing needs consuming through a
temporary table. What this connector still has to get right: Databricks
itself raises when the requested start version has been `VACUUM`ed (gotcha
#2) or when CDF was never enabled for the table — both get translated to
`errors.NotSupported`, naming the fix, the same "a gap must never look like
silence" contract every capture()-capable connector in this catalogue keeps.

**Two spots are lower-confidence than the rest of this file**, stated here
rather than left implicit:

1. The exact `databricks-sql-connector` kwargs for OAuth M2M
   (`auth_type="databricks-oauth"` plus `client_id=`/`client_secret=`) —
   pairing two separate Databricks libraries, each with its own auth
   parameter shape, is the newest-documented territory in this build.
2. The exact exception text Databricks raises for a VACUUMed
   `table_changes()` start version or a table with CDF never enabled —
   matched here by a case-insensitive substring check ("vacuum" / "change
   data feed"), not a typed exception class, because none is documented.

Both need confirming against a real workspace the first time this runs live
— same honesty standard `bigquery.py` and `snowflake.py` already set.

**Untested against a live Databricks workspace.** No workspace was
reachable from this environment — the same disclaimer every connector in
this catalogue that shipped without one carries. Structurally correct, not
proven (see `scripts/smoke_test_databricks.py`).
"""
from __future__ import annotations

import logging
import re
import time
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

#: Conservative, same shape as `bigquery.py`'s `_IDENT` — this connector only
#: ever emits identifiers read back from Unity Catalog's own metadata, but
#: every one is still validated before being interpolated into SQL.
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,254}")


def _identifier(value: Any) -> str:
    name = str(value or "")
    if not _IDENT.fullmatch(name):
        raise ValueError(f"Unsafe Databricks identifier {name!r}.")
    return name


def _quote(name: str) -> str:
    """`` `name` `` — Unity Catalog's backtick identifier escape, same as BigQuery's."""
    return "`" + str(name).replace("`", "") + "`"


def _qualified(catalog: str, schema: str, table: str) -> str:
    return ".".join(_quote(_identifier(p)) for p in (catalog, schema, table))


def _cfg(config: Mapping[str, Any], key: str, default: Any = "") -> Any:
    value = config.get(key)
    return value if value not in (None, "") else default


class DatabricksConnector(Connector):
    kind = "databricks"
    display_name = "Databricks"
    version = "1.0.0"

    def capabilities(self) -> Capabilities:
        return Capabilities(
            incremental=True,
            # CDF's own _change_type column includes 'delete' -- deletions
            # are genuinely visible, the same honest claim bigquery.py and
            # snowflake.py both make for their own change feeds.
            change_feed=True,
            pushdown=True,
            schema_evolution=True,
            deletes_detectable=True,
            capture_tier="T1",
        )

    def auth_methods(self) -> list[AuthMethod]:
        common = [
            {"name": "server_hostname", "label": "Server hostname", "type": "string", "required": True,
             "placeholder": "dbc-a1b2c3d4-e5f6.cloud.databricks.com",
             "help": "No scheme, no trailing slash -- just the hostname."},
            {"name": "http_path", "label": "Warehouse HTTP path", "type": "string", "required": True,
             "placeholder": "/sql/1.0/warehouses/abc123def456",
             "help": "Must be a SQL WAREHOUSE path, not an all-purpose "
                     "cluster path -- the two look similar and only one "
                     "works here."},
            {"name": "catalog", "label": "Catalog", "type": "string", "required": True},
            {"name": "schema", "label": "Schema (optional)", "type": "string", "required": False,
             "help": "Leave blank to discover every schema in the catalog."},
        ]
        return [
            AuthMethod(
                key="oauth_m2m",
                label="OAuth (machine-to-machine)",
                fields=[
                    *common,
                    {"name": "client_id", "label": "Client ID", "type": "string", "required": True},
                    {"name": "client_secret", "label": "Client secret", "type": "secret", "required": True},
                ],
                secretless=False,
            ),
            AuthMethod(
                key="personal_access_token",
                label="Personal access token",
                fields=[
                    *common,
                    {"name": "token", "label": "Token", "type": "secret", "required": True,
                     "help": "Auto-revoked after 90 days unused; 730-day "
                             "maximum lifetime regardless of use -- plan to "
                             "rotate it before either limit, not after this "
                             "connection starts failing."},
                ],
                secretless=False,
            ),
        ]

    # ------------------------------------------------------------------ #
    def _host_url(self, config: Mapping[str, Any]) -> str:
        hostname = str(_cfg(config, "server_hostname")).strip()
        if not hostname:
            raise AuthFailed("server_hostname is required.")
        return f"https://{hostname}"

    def _sdk_client(self, config: Mapping[str, Any]):
        """`WorkspaceClient` for `discover()` — REST only, never touches the
        SQL warehouse."""
        try:
            from databricks.sdk import WorkspaceClient
        except ImportError as exc:
            raise ConnectorError(
                "Missing 'databricks-sdk'. Install with: pip install 'databricks-sdk>=0.35'"
            ) from exc

        kwargs = self._auth_kwargs(config, for_sql=False)
        try:
            return WorkspaceClient(host=self._host_url(config), **kwargs)
        except Exception as exc:  # noqa: BLE001
            raise self._map_error(exc) from exc

    def _sql_client(self, config: Mapping[str, Any]):
        """`databricks.sql.connect` for everything that touches the actual
        warehouse. May cold-start (15s-5min) if the warehouse is stopped --
        this is the one method in this connector allowed to be slow."""
        try:
            from databricks import sql
        except ImportError as exc:
            raise ConnectorError(
                "Missing 'databricks-sql-connector'. Install with: "
                "pip install 'databricks-sql-connector>=3.5'"
            ) from exc

        http_path = str(_cfg(config, "http_path")).strip()
        if not http_path:
            raise AuthFailed("http_path is required.")

        kwargs = self._auth_kwargs(config, for_sql=True)
        try:
            return sql.connect(
                server_hostname=str(_cfg(config, "server_hostname")).strip(),
                http_path=http_path,
                catalog=str(_cfg(config, "catalog")).strip() or None,
                schema=str(_cfg(config, "schema")).strip() or None,
                **kwargs,
            )
        except Exception as exc:  # noqa: BLE001
            raise self._map_error(exc) from exc

    def _auth_kwargs(self, config: Mapping[str, Any], *, for_sql: bool) -> dict[str, Any]:
        auth_method = str(_cfg(config, "auth_method", "oauth_m2m"))
        if auth_method == "personal_access_token":
            token = _cfg(config, "token")
            if not token:
                raise AuthFailed("token is required for a personal access token.")
            return {"access_token": str(token)} if for_sql else {"token": str(token)}
        if auth_method == "oauth_m2m":
            client_id = _cfg(config, "client_id")
            client_secret = _cfg(config, "client_secret")
            if not client_id or not client_secret:
                raise AuthFailed("client_id and client_secret are required for OAuth M2M.")
            if for_sql:
                return {
                    "auth_type": "databricks-oauth",
                    "client_id": str(client_id),
                    "client_secret": str(client_secret),
                }
            return {"client_id": str(client_id), "client_secret": str(client_secret)}
        raise AuthFailed(f"Unknown auth_method {auth_method!r}.")

    def _map_error(self, exc: Exception) -> Exception:
        """Databricks' two clients raise different exception hierarchies
        (`databricks.sdk.errors` vs. the SQL connector's own `Error`
        subclasses); both carry the HTTP status or a recognisable message,
        so this maps on message content rather than importing both error
        modules just to catch by type."""
        text = str(exc)
        lowered = text.lower()
        if "401" in text or "unauthorized" in lowered or "invalid access token" in lowered:
            return AuthFailed(text)
        if "429" in text or "too many requests" in lowered:
            return RateLimited(retry_after=1.0, message=text)
        if "quota" in lowered or "resource_exhausted" in lowered:
            return QuotaExceeded(text)
        return ConnectorError(text)

    # ------------------------------------------------------------------ #
    def test(self, config: dict[str, Any]) -> TestResult:
        try:
            conn = self._sql_client(config)
            try:
                cur = conn.cursor()
                cur.execute("SELECT current_user()")
                user = cur.fetchone()[0]
            finally:
                conn.close()
            return TestResult(
                ok=True,
                detail=(
                    f"Connected as {user!r}. If the warehouse was stopped, "
                    f"this call may have taken up to 5 minutes to cold-start "
                    f"-- discover() avoids this by never touching the "
                    f"warehouse."
                ),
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
        """Unity Catalog REST API only, via `WorkspaceClient` -- never the
        SQL warehouse, so browsing a catalog never triggers a cold start.
        The SDK's own `.list()` iterators handle pagination internally; the
        doc's warning about a page returning zero rows alongside a
        `next_page_token` is about the raw REST endpoint, which this
        connector never calls directly."""
        w = self._sdk_client(config)
        catalog = str(_cfg(config, "catalog")).strip()
        if not catalog:
            raise AuthFailed("catalog is required.")
        configured_schema = str(_cfg(config, "schema")).strip()

        try:
            schemas = (
                [configured_schema] if configured_schema
                else [s.name for s in w.schemas.list(catalog_name=catalog)]
            )

            out: list[DiscoveredObject] = []
            for schema_name in schemas:
                for table in w.tables.list(catalog_name=catalog, schema_name=schema_name):
                    columns = [
                        {
                            "name": c.name,
                            "type": str(getattr(c, "type_name", "")),
                            "nullable": bool(getattr(c, "nullable", True)),
                        }
                        for c in (table.columns or [])
                    ]
                    out.append(DiscoveredObject(
                        object_kind="view" if str(table.table_type) == "VIEW" else "table",
                        object_name=table.name,
                        schema_name=schema_name,
                        columns=columns,
                        # Unity Catalog does not report a free row estimate
                        # the way BigQuery's `num_rows` or Snowflake's `SHOW
                        # TABLES` do -- left None rather than paying for a
                        # COUNT(*) that discover() has no business running.
                        row_count_estimate=None,
                    ))
            return out
        except Exception as exc:  # noqa: BLE001
            raise self._map_error(exc) from exc

    def profile(
        self, config: dict[str, Any], *, objects: Iterable[str], sample_limit: int = 20
    ) -> list[ProfileResult]:
        """Data plane, via the SQL warehouse -- may cold-start. No dry-run
        budget gate the way bigquery.py has one: Databricks SQL warehouses
        bill by cluster-time, not bytes scanned, same reasoning snowflake.py
        gives for skipping that gate."""
        conn = self._sql_client(config)
        catalog = _identifier(str(_cfg(config, "catalog")))
        out: list[ProfileResult] = []
        try:
            cur = conn.cursor()
            for name in objects:
                schema, _, table = str(name).partition(".")
                if not table:
                    continue
                ref = _qualified(catalog, schema, table)
                try:
                    cur.execute(f"SELECT * FROM {ref} LIMIT {int(sample_limit)}")
                    cols = [d[0] for d in cur.description]
                    rows = cur.fetchall()
                except Exception:  # noqa: BLE001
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
        """Bounded, cursor-aware extraction via the SQL warehouse."""
        conn = self._sql_client(config)
        catalog = _identifier(str(_cfg(config, "catalog")))
        schema = _identifier(spec.get("schema_name") or spec.get("schema") or _cfg(config, "schema"))
        table = _identifier(spec.get("object") or spec.get("object_name"))
        ref = _qualified(catalog, schema, table)
        cursor_col = spec.get("cursor_column")
        cursor = spec.get("cursor")
        limit = max(1, min(int(spec.get("limit", 1000)), 100_000))

        try:
            cur = conn.cursor()
            if cursor_col:
                oc = _quote(_identifier(cursor_col))
                if cursor:
                    cur.execute(
                        f"SELECT * FROM {ref} WHERE {oc} > %(cursor)s ORDER BY {oc} LIMIT {limit}",
                        {"cursor": cursor},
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
        """`table_changes()` -- stateless, version-bound, no consumption
        state machine (unlike snowflake.py). `cursor` is the last-read Delta
        version as decimal text; `None` starts from the table's CURRENT
        version forward, the same "begin from now" default `oracle.py`/
        `sqlserver.py` make when no earlier cursor exists.

        Both of Databricks' own failure modes for this call -- a VACUUMed
        start version, or CDF never enabled for the table -- are translated
        to `NotSupported` rather than left as an opaque driver exception, so
        the caller gets the same "re-baseline" guidance every other
        capture()-capable connector in this catalogue gives for the
        identical class of gap.
        """
        conn = self._sql_client(config)
        catalog = _identifier(str(_cfg(config, "catalog")))
        schema = _identifier(str(_cfg(config, "schema")))
        table = _identifier(str(config.get("entity") or ""))
        ref = _qualified(catalog, schema, table)
        full_name = f"{catalog}.{schema}.{table}"

        try:
            cur = conn.cursor()
            if cursor:
                start = cursor
            else:
                cur.execute(f"DESCRIBE HISTORY {ref} LIMIT 1")
                row = cur.fetchone()
                start = str(row[0]) if row else "0"  # `version` is column 0

            try:
                cur.execute(f"SELECT * FROM table_changes('{full_name}', {start})")
            except Exception as exc:  # noqa: BLE001
                text = str(exc).lower()
                if "vacuum" in text:
                    raise NotSupported(
                        "change_feed",
                        f"The requested version for {table!r} has been VACUUMed "
                        f"-- its change history is gone, not merely empty. "
                        f"Re-run discover()/profile() to re-baseline rather "
                        f"than treating this gap as 'no changes'.",
                    ) from exc
                if "change data feed" in text or "cdf" in text:
                    raise NotSupported(
                        "change_feed",
                        f"Change Data Feed is not enabled for {table!r}. Run "
                        f"the optional CDF section of generate_grant_script() "
                        f"first, then re-run discover()/profile() to "
                        f"establish a baseline before capturing changes.",
                    ) from exc
                raise

            cols = [d[0] for d in cur.description]
            for row in cur.fetchall():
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
            conn = self._sql_client(config)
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
        """Three sections: the required base grant, an optional lighter
        discovery-only grant (`BROWSE`, the same real "see the shape" vs.
        "read the data" IAM split `bigquery.py`'s metadataViewer/dataViewer
        already embodies), and the optional, separately labeled CDF
        enablement -- not required for polling, the third connector in this
        catalogue making that identical promise."""
        catalog = str(_cfg(config, "catalog", "<catalog>"))
        schema = str(_cfg(config, "schema", "")).strip()
        schema_ref = f"{catalog}.{schema}" if schema else f"{catalog}.<schema>"
        principal = "`helix-sp-app-id`"

        return f"""-- Run as a workspace/catalog admin.
-- Helix reads only. This script grants exactly that and nothing more.

GRANT USE CATALOG ON CATALOG `{catalog}` TO {principal};
GRANT USE SCHEMA  ON SCHEMA `{schema_ref}` TO {principal};
GRANT SELECT      ON SCHEMA `{schema_ref}` TO {principal};

-- Optional, narrower alternative for discover() ONLY (no profile/read/
-- capture): BROWSE grants discovery WITHOUT USE CATALOG/USE SCHEMA. Does
-- NOT exist in Unity Catalog OSS.
-- GRANT BROWSE ON CATALOG `{catalog}` TO {principal};

-- Optional, and NOT required for polling: enable Change Data Feed so
-- capture() can read row-level changes instead of only structural
-- re-discovery. Per table -- CDF only records changes made AFTER
-- enablement, there is no backfill, and a later VACUUM on the table can
-- still delete the very history this enables.
-- ALTER TABLE `{schema_ref}`.`<table>` SET TBLPROPERTIES (delta.enableChangeDataFeed = true);
"""
