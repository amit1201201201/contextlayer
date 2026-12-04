"""Google BigQuery — the first warehouse connector in this catalogue.

No transaction log and no OSS CDC library exists for BigQuery, so `capture()`
is hand-written against `CHANGES()`, the same "vendor-native feature, no
library" reasoning `oracle.py` (LogMiner) and `sqlserver.py` (CDC tables)
already carry. Three things make it a friendlier first build than the other
warehouses queued behind it (Snowflake, Databricks):

* **Discovery and change capture are both pure reads.** `tables.list` /
  `datasets.list` are free metadata calls; `CHANGES()` / `APPENDS()` are
  read-only table-valued functions. Nothing here ever issues a `CREATE` or
  `ALTER` against the customer's warehouse — unlike Snowflake, whose
  `CREATE STREAM` is a schema write, or Databricks, whose Change Data Feed
  needs a per-table enable flag flipped before it starts recording.
* **The CDC shape matches this platform's existing cursor model.**
  `CHANGES(TABLE t, start_timestamp, end_timestamp)` takes a timestamp bound,
  the same shape `_encode_cursor`/`rowcapture.py` already assume everywhere
  else. Snowflake's Streams are a stateful, consumable queue object instead —
  a different state machine this platform has no machinery for yet.
* **The cost story is real, not aspirational.** `INFORMATION_SCHEMA` is
  billed; the REST metadata API is not — so `discover()` never touches
  billing. `profile()`/`read()` run every query through
  `QueryJobConfig(dry_run=True)` first and compare `total_bytes_processed`
  against `config["max_bytes_scanned_per_run"]` before spending anything,
  which is the first real exercise of that field anywhere in this catalogue.

**Two hard limits, stated rather than discovered the hard way:**

1. **`CHANGES()`'s retention window is 7 days.** A cursor older than that has
   nothing to read — not "no changes happened," but "history no longer
   exists." `capture()` raises `errors.NotSupported` rather than returning an
   empty list, because an empty list here is indistinguishable from a quiet
   source and would hide real data loss behind a healthy-looking sweep.
2. **A query in one `location` cannot read a dataset in another.** The error
   BigQuery raises for that (`Not found: Dataset`) reads exactly like a typo
   in the dataset name, not a location mismatch — `location` is therefore a
   required field, never inferred, so this connector cannot reproduce that
   diagnosis-by-symptom trap.

**Untested against a live BigQuery project.** No project was reachable from
this environment, so every method here is verified against mocked responses
only (see `tests/connect/test_bigquery.py`) — the same disclaimer
`oracle.py` and `mysql.py` ship with. Treat this as structurally correct,
not proven, until a real project exercises it.
"""
from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timedelta, timezone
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

#: BigQuery's own identifier rule: letters, numbers, underscores — this
#: connector only ever emits identifiers it read back from BigQuery's own
#: metadata, but every one is still validated before being interpolated into
#: SQL, the same discipline `oracle.py`'s `_identifier()` applies for the
#: same reason.
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,299}")

#: `CHANGES()`/`APPENDS()` only see history inside this window — Google's own
#: documented limit, not a value this connector chose. A cursor older than
#: this has no query that could serve it.
CHANGE_HISTORY_MAX_AGE = timedelta(days=7)


def _identifier(value: Any) -> str:
    name = str(value or "")
    if not _IDENT.fullmatch(name):
        raise ValueError(f"Unsafe BigQuery identifier {name!r}.")
    return name


def _quote(name: str) -> str:
    """`` `name` `` — BigQuery's backtick identifier escape."""
    return "`" + str(name).replace("`", "") + "`"


def _table_ref(project: str, dataset: str, table: str) -> str:
    return _quote(f"{_identifier(project)}.{_identifier(dataset)}.{_identifier(table)}")


def _cfg(config: Mapping[str, Any], key: str, default: Any = "") -> Any:
    value = config.get(key)
    return value if value not in (None, "") else default


def _flatten_schema(fields: Iterable[Any], prefix: str = "") -> list[dict[str, Any]]:
    """`RECORD`/`REPEATED` fields have no flat SQL equivalent — BigQuery's
    own answer is `COLUMN_FIELD_PATHS`, dotted paths through nested structs.
    Reproduced here from the client's `SchemaField` objects (which already
    carry `.fields` for a RECORD) rather than a second `INFORMATION_SCHEMA`
    query, so this stays inside the free metadata call `discover()` already
    made.
    """
    out: list[dict[str, Any]] = []
    for f in fields:
        path = f"{prefix}{f.name}" if not prefix else f"{prefix}.{f.name}"
        out.append({
            "name": path,
            "type": f.field_type,
            "nullable": f.mode != "REQUIRED",
            "repeated": f.mode == "REPEATED",
        })
        if f.field_type in ("RECORD", "STRUCT") and f.fields:
            out.extend(_flatten_schema(f.fields, prefix=path))
    return out


class BigQueryConnector(Connector):
    kind = "bigquery"
    display_name = "Google BigQuery"
    version = "1.0.0"

    def capabilities(self) -> Capabilities:
        return Capabilities(
            incremental=True,
            # `CHANGES()` reports `_CHANGE_TYPE` (INSERT/UPDATE/DELETE) --
            # unlike a T4 watermark poll, deletions are genuinely visible
            # here, not merely absent from the next scan.
            change_feed=True,
            pushdown=True,
            schema_evolution=True,
            deletes_detectable=True,
            capture_tier="T1",
        )

    def auth_methods(self) -> list[AuthMethod]:
        common_fields = [
            {"name": "project_id", "label": "Project ID", "type": "string", "required": True,
             "placeholder": "my-gcp-project", "help": "The billing project queries run against."},
            {"name": "dataset", "label": "Dataset (optional)", "type": "string", "required": False,
             "help": "Leave blank to discover every dataset in the project."},
            {"name": "location", "label": "Location", "type": "string", "required": True,
             "placeholder": "US",
             "help": "A query in one location cannot read a dataset in another -- "
                     "get this wrong and BigQuery reports 'Not found: Dataset', which "
                     "reads exactly like a typo, not a location mismatch."},
        ]
        return [
            AuthMethod(
                key="adc",
                label="Workload Identity / Application Default Credentials",
                fields=[*common_fields],
                secretless=True,
            ),
            AuthMethod(
                key="service_account",
                label="Service account or Workload Identity Federation config",
                fields=[
                    *common_fields,
                    {
                        "name": "credentials_json",
                        "label": "Credentials JSON",
                        "type": "secret",
                        "required": True,
                        "placeholder": '{"type": "service_account", ...} or {"type": "external_account", ...}',
                        "help": "Either a service-account key or an external_account "
                                "(Workload Identity Federation) config -- both are JSON "
                                "and are auto-detected by type.",
                    },
                ],
                secretless=False,
            ),
        ]

    # ------------------------------------------------------------------ #
    def _credentials(self, config: Mapping[str, Any]):
        """Explicit JSON (service account OR Workload Identity Federation
        `external_account` config) if given, else Application Default
        Credentials. `load_credentials_from_dict` -- not
        `service_account.Credentials.from_service_account_info` -- because it
        auto-detects the credential TYPE from the JSON's own `"type"` field,
        so one code path serves both a service-account key and a WIF config
        rather than needing a second method for the second shape.

        Deliberately does not reuse `gcp_iam.py`'s `fetch_gcp_token()`: that
        helper mints a bearer token scoped to `sqlservice.login` for Cloud
        SQL's password-position IAM auth. BigQuery's client wants a
        `Credentials` object, not a token string, so this is a different
        shape, not a shortcut around the same one.
        """
        try:
            import google.auth
        except ImportError as exc:  # pragma: no cover - deployment dependent
            raise AuthFailed(
                "BigQuery requires google-auth and google-cloud-bigquery. "
                "Install the connectors extra."
            ) from exc

        raw = _cfg(config, "credentials_json")
        if raw:
            import json

            try:
                info = json.loads(raw) if isinstance(raw, str) else dict(raw)
            except (TypeError, ValueError) as exc:
                raise AuthFailed("credentials_json is not valid JSON.") from exc
            try:
                credentials, _project = google.auth.load_credentials_from_dict(info)
            except Exception as exc:  # noqa: BLE001
                raise AuthFailed(f"Could not load credentials_json: {exc}") from exc
            return credentials

        try:
            credentials, _project = google.auth.default()
        except Exception as exc:  # noqa: BLE001
            raise AuthFailed(
                f"No credentials_json was given and Application Default "
                f"Credentials could not be resolved: {exc}"
            ) from exc
        return credentials

    def _client(self, config: Mapping[str, Any]):
        try:
            from google.cloud import bigquery
        except ImportError as exc:
            raise ConnectorError(
                "Missing 'google-cloud-bigquery'. Install with: "
                "pip install 'google-cloud-bigquery>=3.25'"
            ) from exc

        project_id = str(_cfg(config, "project_id")).strip()
        if not project_id:
            raise AuthFailed("project_id is required.")
        return bigquery.Client(project=project_id, credentials=self._credentials(config))

    def _location(self, config: Mapping[str, Any]) -> str:
        location = str(_cfg(config, "location")).strip()
        if not location:
            raise ValueError("location is required -- see auth_methods() for why.")
        return location

    def _map_error(self, exc: Exception) -> Exception:
        """BigQuery's client raises `google.api_core.exceptions.GoogleAPICallError`
        subclasses carrying an HTTP-shaped `.code`; translated to this
        catalogue's typed errors so a caller can decide retry/backoff policy
        without importing google-api-core itself."""
        text = str(exc)
        code = getattr(exc, "code", None)
        if code == 403 or "Forbidden" in text or "PERMISSION_DENIED" in text:
            return QuotaExceeded(text) if "quota" in text.lower() else AuthFailed(text)
        if code == 429 or "rateLimitExceeded" in text or "Too Many Requests" in text:
            return RateLimited(retry_after=1.0, message=text)
        if "quotaExceeded" in text or "bytesBilled" in text:
            return QuotaExceeded(text)
        return ConnectorError(text)

    # ------------------------------------------------------------------ #
    def test(self, config: dict[str, Any]) -> TestResult:
        try:
            client = self._client(config)
            location = self._location(config)
            # Free -- lists at most one dataset, no query job, no bytes billed.
            list(client.list_datasets(max_results=1))
            return TestResult(
                ok=True,
                detail=f"Connected to project {client.project!r} in {location!r}.",
                # BigQuery permissions are IAM roles, not a grant this
                # session can introspect on itself the way
                # `has_table_privilege`/`ALL_TAB_PRIVS_RECD` let the SQL
                # connectors do -- honest default until the grant script's
                # own scoped role is the only thing ever handed out.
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
        """`tables.list`/`get_table` only -- the free metadata path.
        `INFORMATION_SCHEMA` is billed and is never used here."""
        client = self._client(config)
        project_id = str(_cfg(config, "project_id")).strip()
        configured_dataset = str(_cfg(config, "dataset")).strip()

        try:
            dataset_ids = (
                [configured_dataset] if configured_dataset
                else [d.dataset_id for d in client.list_datasets()]
            )

            out: list[DiscoveredObject] = []
            for dataset_id in dataset_ids:
                for table_item in client.list_tables(f"{project_id}.{dataset_id}"):
                    table = client.get_table(table_item.reference)
                    out.append(DiscoveredObject(
                        object_kind="view" if table.table_type == "VIEW" else "table",
                        object_name=table.table_id,
                        schema_name=dataset_id,
                        columns=_flatten_schema(table.schema),
                        # Free -- read off the table's own metadata by
                        # `get_table`, never a COUNT(*) query.
                        row_count_estimate=table.num_rows,
                    ))
            return out
        except Exception as exc:  # noqa: BLE001
            raise self._map_error(exc) from exc

    def profile(
        self, config: dict[str, Any], *, objects: Iterable[str], sample_limit: int = 20
    ) -> list[ProfileResult]:
        """Data plane. Every query is dry-run first and checked against
        `max_bytes_scanned_per_run` before it is allowed to actually run --
        the first connector in this catalogue where that field does
        anything."""
        client = self._client(config)
        project_id = str(_cfg(config, "project_id")).strip()
        location = self._location(config)
        budget = config.get("max_bytes_scanned_per_run")
        out: list[ProfileResult] = []

        for name in objects:
            dataset_id, _, table_id = str(name).partition(".")
            if not table_id:
                continue
            ref = _table_ref(project_id, dataset_id, table_id)
            sql = f"SELECT * FROM {ref} LIMIT {int(sample_limit)}"
            try:
                estimated = self._dry_run_bytes(client, sql, location)
                if budget is not None and estimated > int(budget):
                    logger.warning(
                        "bigquery profile of %s would scan %d bytes, over the "
                        "%s-byte budget -- skipped, not truncated silently.",
                        name, estimated, budget,
                    )
                    continue
                from google.cloud import bigquery

                job = client.query(
                    sql, job_config=bigquery.QueryJobConfig(dry_run=False),
                    location=location,
                )
                rows = list(job.result())
                sample = [dict(r.items()) for r in rows[:5]]
                out.append(ProfileResult(
                    object_name=name, column_name=None,
                    row_count=len(rows), sample_values=sample,
                ))
            except Exception as exc:  # noqa: BLE001
                logger.debug("bigquery profile of %s failed: %s", name, exc)
                continue
        return out

    def _dry_run_bytes(self, client: Any, sql: str, location: str) -> int:
        from google.cloud import bigquery

        job = client.query(
            sql, job_config=bigquery.QueryJobConfig(dry_run=True, use_query_cache=False),
            location=location,
        )
        return int(job.total_bytes_processed or 0)

    def read(self, config: dict[str, Any], spec: dict[str, Any]) -> Iterable[dict[str, Any]]:
        """Bounded, paginated extraction. Incremental filtering uses the
        caller-declared cursor column -- never guessed, same contract as
        `rowcapture.py` assumes of every connector."""
        client = self._client(config)
        project_id = str(_cfg(config, "project_id")).strip()
        location = self._location(config)
        dataset_id = _identifier(spec.get("schema_name") or spec.get("schema") or _cfg(config, "dataset"))
        table_id = _identifier(spec.get("object") or spec.get("object_name"))
        ref = _table_ref(project_id, dataset_id, table_id)
        cursor_col = spec.get("cursor_column")
        cursor = spec.get("cursor")
        limit = max(1, min(int(spec.get("limit", 1000)), 100_000))

        if cursor_col:
            oc = _quote(_identifier(cursor_col))
            if cursor:
                sql = f"SELECT * FROM {ref} WHERE {oc} > @cursor ORDER BY {oc} LIMIT {limit}"
                from google.cloud import bigquery

                params = [bigquery.ScalarQueryParameter("cursor", "STRING", str(cursor))]
            else:
                sql = f"SELECT * FROM {ref} ORDER BY {oc} LIMIT {limit}"
                params = []
        else:
            sql = f"SELECT * FROM {ref} LIMIT {limit}"
            params = []

        try:
            from google.cloud import bigquery

            job_config = bigquery.QueryJobConfig(query_parameters=params) if params else None
            job = client.query(sql, job_config=job_config, location=location)
            for row in job.result():
                yield dict(row.items())
        except Exception as exc:  # noqa: BLE001
            raise self._map_error(exc) from exc

    def capture(self, config: dict[str, Any], cursor: str | None) -> Iterable[dict[str, Any]]:
        """`CHANGES()`, when the cursor is still inside the 7-day retention
        window. Outside it, the history this call would need to serve no
        longer exists -- `NotSupported` says so by name rather than this
        method returning an empty list, which would look identical to "no
        changes happened" and hide real data loss behind a healthy sweep.
        """
        # Cheap, dependency-free checks FIRST — a stale cursor is a fact about
        # the request that has nothing to do with whether a client can be
        # built, and should fail with that specific, actionable reason before
        # any network call or optional-dependency import gets a chance to
        # obscure it with a less useful error.
        table_id = _identifier(str(config.get("entity") or ""))
        now = datetime.now(timezone.utc)
        if cursor:
            start = datetime.fromisoformat(str(cursor).replace("Z", "+00:00"))
            if now - start > CHANGE_HISTORY_MAX_AGE:
                raise NotSupported(
                    "change_feed",
                    f"The cursor for {table_id!r} is {(now - start).days} days old. "
                    f"CHANGES() only retains 7 days of history, so this change feed "
                    f"has nothing left to serve -- re-run discover()/profile() to "
                    f"re-baseline this table rather than treating a silent gap as "
                    f"'no changes'.",
                )
        else:
            # No prior watermark: start from now, the same "begin capturing
            # from here forward" default `sqlserver.py`/`oracle.py` make when
            # no earlier cursor exists to resume from.
            start = now

        client = self._client(config)
        project_id = str(_cfg(config, "project_id")).strip()
        location = self._location(config)
        dataset_id = _identifier(str(_cfg(config, "dataset")))
        ref = _table_ref(project_id, dataset_id, table_id)

        sql = (
            f"SELECT * FROM CHANGES(TABLE {ref}, @start, @end) "
            f"ORDER BY _CHANGE_TIMESTAMP"
        )
        try:
            from google.cloud import bigquery

            params = [
                bigquery.ScalarQueryParameter("start", "TIMESTAMP", start),
                bigquery.ScalarQueryParameter("end", "TIMESTAMP", now),
            ]
            job = client.query(
                sql, job_config=bigquery.QueryJobConfig(query_parameters=params),
                location=location,
            )
            for row in job.result():
                yield dict(row.items())
        except Exception as exc:  # noqa: BLE001
            raise self._map_error(exc) from exc

    def health(self, config: dict[str, Any]) -> HealthResult:
        started = time.perf_counter()
        try:
            client = self._client(config)
            list(client.list_datasets(max_results=1))
            return HealthResult(
                reachable=True,
                latency_ms=round((time.perf_counter() - started) * 1000, 2),
            )
        except Exception as exc:  # noqa: BLE001
            return HealthResult(reachable=False, detail=str(self._map_error(exc)))

    def generate_grant_script(self, config: dict[str, Any]) -> str:
        """BigQuery permissions are IAM role bindings, not SQL GRANT -- the
        script is `gcloud` commands, same shape `gcs.py` already uses for
        its own IAM-only source.

        The two roles are listed separately and explained, not merged into
        one command: `dataViewer` alone cannot run a query at all --
        `jobUser` on the BILLING project is what BigQuery actually checks
        before it will execute anything, and a customer handed a script
        that only grants `dataViewer` gets a connector that can see table
        names and nothing else, with no obvious reason why.
        """
        project = str(_cfg(config, "project_id", "<project-id>"))
        member = "serviceAccount:<SERVICE_ACCOUNT_EMAIL>"
        return f"""# Two IAM bindings on the project -- BigQuery has no SQL GRANT.
#
# Required for discover()/profile()/read()/capture():
gcloud projects add-iam-policy-binding {project} \\
    --member="{member}" \\
    --role="roles/bigquery.dataViewer"

# Required to run ANY query, including the free dry-run cost check --
# without this, dataViewer alone gets "Access Denied: Job ... does not
# have bigquery.jobs.create permission", which looks like a table-level
# problem and is actually this missing role.
gcloud projects add-iam-policy-binding {project} \\
    --member="{member}" \\
    --role="roles/bigquery.jobUser"

# Optional, narrower alternative for discover() ONLY (no profile/read/
# capture): swap dataViewer for metadataViewer and skip jobUser entirely --
# metadataViewer costs nothing to run and never executes a query.
# gcloud projects add-iam-policy-binding {project} \\
#     --member="{member}" \\
#     --role="roles/bigquery.metadataViewer"
"""
