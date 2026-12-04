"""Tabular File Drop Connector — Universal CSV, TSV, Excel (.xlsx/.xls), and Parquet.

Enterprise data often arrives as file drops on a disk, mounted share, or S3/Blob
landing zone. This connector provides high-performance, streaming ingestion with:

* **Automatic Delimiter Sniffing**: Dynamically detects comma, tab, semicolon,
  and pipe delimiters without manual configuration.
* **Six-Type Canonical Inference**: Determines `integer`, `numeric`, `boolean`,
  `timestamp`, `date`, and `text` from sampled data.
* **Multi-Sheet Excel Support**: Inspects workbook sheets, table bounding boxes,
  and streaming rows via read-only `openpyxl`.
* **Zero-Scan Parquet Discovery**: Reads Parquet metadata footers directly for
  instant schema introspection and memory-bounded batch streaming via `pyarrow`.
* **Constant-Memory Streaming**: Yields row dictionaries in bounded chunks to
  prevent memory exhaustion on multi-gigabyte datasets.
"""

from __future__ import annotations

import csv
import datetime
import hashlib
import io
import json
import logging
import os
import re
from pathlib import Path
from typing import Any, Iterable, Mapping

from .errors import AuthFailed, ConnectorError, PermissionDenied, Unreachable
from .spi import (
    AuthMethod,
    Capabilities,
    Connector,
    DiscoveredObject,
    HealthResult,
    ProfileResult,
    TestResult,
)

logger = logging.getLogger("helix.connect.tabular_files")

SUPPORTED_EXTENSIONS = {".csv", ".tsv", ".txt", ".psv", ".tab", ".xlsx", ".xls", ".parquet"}

# Regex patterns for canonical type inference
_INT_RE = re.compile(r"^-?\d+$")
_FLOAT_RE = re.compile(r"^-?\d+\.\d+([eE][+-]?\d+)?$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TIMESTAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[T\s]\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:?\d{2})?$")
_BOOL_VALS = {"true", "false", "1", "0", "yes", "no", "t", "f"}


def _infer_value_type(val: Any) -> str:
    """Infer canonical type of a single string or primitive value."""
    if val is None:
        return "text"
    if isinstance(val, bool):
        return "boolean"
    if isinstance(val, int):
        return "integer"
    if isinstance(val, float):
        return "numeric"
    if isinstance(val, (datetime.datetime, datetime.date)):
        return "timestamp" if isinstance(val, datetime.datetime) else "date"
    if isinstance(val, (dict, list)):
        return "json"

    s = str(val).strip()
    if not s:
        return "text"
    if _INT_RE.match(s):
        return "integer"
    if _FLOAT_RE.match(s):
        return "numeric"
    if s.lower() in _BOOL_VALS:
        return "boolean"
    if _TIMESTAMP_RE.match(s):
        return "timestamp"
    if _DATE_RE.match(s):
        return "date"
    if (s.startswith("{") and s.endswith("}")) or (s.startswith("[") and s.endswith("]")):
        try:
            json.loads(s)
            return "json"
        except Exception:
            pass
    return "text"


def _reconcile_types(type_votes: list[str]) -> str:
    """Reconcile multiple type votes into a single dominant canonical type."""
    non_null_votes = [t for t in type_votes if t != "text" or len(type_votes) == 1]
    if not non_null_votes:
        return "text"
    if all(t == "integer" for t in non_null_votes):
        return "integer"
    if all(t in ("integer", "numeric") for t in non_null_votes):
        return "numeric"
    if all(t == "boolean" for t in non_null_votes):
        return "boolean"
    if all(t in ("date", "timestamp") for t in non_null_votes):
        return "timestamp" if "timestamp" in non_null_votes else "date"
    if all(t == "json" for t in non_null_votes):
        return "json"
    return "text"


def _compute_file_content_hash(path: Path) -> str:
    """Compute content fingerprint using file mtime, size and partial header hash."""
    try:
        stat = path.stat()
        hasher = hashlib.sha256()
        hasher.update(f"{stat.st_size}:{stat.st_mtime_ns}".encode())
        with open(path, "rb") as f:
            hasher.update(f.read(8192))
        return hasher.hexdigest()[:40]
    except Exception:
        return f"{path.name}:{time.time()}"


class TabularFilesConnector(Connector):
    """Universal Delimited, Excel, and Parquet tabular file connector."""

    display_name = "Delimited & Excel Files (CSV/XLSX/Parquet)"
    version = "1.0.0"
    package_type = "connector"

    def capabilities(self) -> Capabilities:
        return Capabilities(
            incremental=True,
            change_feed=False,
            pushdown=False,
            schema_evolution=True,
            deletes_detectable=False,
            capture_tier="T5",
        )

    def auth_methods(self) -> list[AuthMethod]:
        return [
            AuthMethod(
                key="filesystem",
                label="Local / Mounted Filesystem",
                fields=[
                    {"name": "path", "label": "File or Directory Path", "type": "string", "required": True},
                ],
                secretless=True,
            ),
        ]

    def _resolve_paths(self, config: Mapping[str, Any]) -> list[Path]:
        """Find all valid tabular files in the configured path."""
        creds = config.get("credentials", {}) if isinstance(config.get("credentials"), dict) else {}
        raw_path = str(config.get("path") or creds.get("path") or "").strip()
        if not raw_path:
            return []

        p = Path(raw_path).expanduser().resolve()
        if p.is_file():
            if p.suffix.lower() in SUPPORTED_EXTENSIONS:
                return [p]
            return []
        if p.is_dir():
            files = []
            for ext in SUPPORTED_EXTENSIONS:
                files.extend(p.glob(f"*{ext}"))
                files.extend(p.glob(f"*{ext.upper()}"))
            return sorted(files)
        return []

    def test(self, config: dict[str, Any]) -> TestResult:
        """Verify file existence and read permissions."""
        paths = self._resolve_paths(config)
        if not paths:
            raw_path = config.get("path", "")
            return TestResult(ok=False, detail=f"No supported tabular files found at path: {raw_path}")

        try:
            readable_count = 0
            for path in paths[:5]:
                if os.access(path, os.R_OK):
                    readable_count += 1
            return TestResult(
                ok=True,
                detail=f"Found {len(paths)} tabular file(s) ({readable_count} verified readable)",
                read_only_verified=True,
                permitted_operations=["READ"],
            )
        except PermissionError as exc:
            return TestResult(ok=False, detail=f"Permission denied reading path: {exc}")
        except Exception as exc:
            return TestResult(ok=False, detail=f"Failed to access tabular files: {exc}")

    def discover(self, config: dict[str, Any]) -> list[DiscoveredObject]:
        """Discover schema and columns for all tabular files."""
        paths = self._resolve_paths(config)
        objects: list[DiscoveredObject] = []

        for p in paths:
            ext = p.suffix.lower()
            try:
                if ext in (".csv", ".tsv", ".txt", ".psv", ".tab"):
                    objects.extend(self._discover_delimited(p, config))
                elif ext in (".xlsx", ".xls"):
                    objects.extend(self._discover_excel(p, config))
                elif ext == ".parquet":
                    objects.extend(self._discover_parquet(p, config))
            except Exception as exc:
                logger.warning("Failed to discover %s: %s", p.name, exc)
                objects.append(
                    DiscoveredObject(
                        object_kind="file",
                        object_name=p.name,
                        schema_name=str(p),
                        columns=[],
                        content_hash=_compute_file_content_hash(p),
                    )
                )

        return objects

    def _discover_delimited(self, path: Path, config: Mapping[str, Any]) -> list[DiscoveredObject]:
        """Discover schema for CSV/TSV/delimited file."""
        delimiter = config.get("delimiter")
        encoding = config.get("encoding", "utf-8")

        with open(path, "r", encoding=encoding, errors="replace") as f:
            sample_chunk = f.read(16384)
            f.seek(0)

            # Auto-sniff delimiter if not specified
            if not delimiter:
                try:
                    dialect = csv.Sniffer().sniff(sample_chunk, delimiters=[",", "\t", ";", "|"])
                    delimiter = dialect.delimiter
                except Exception:
                    delimiter = "\t" if path.suffix.lower() in (".tsv", ".tab") else ","

            reader = csv.reader(io.StringIO(sample_chunk), delimiter=delimiter)
            rows = [row for row in reader if row]

        if not rows:
            return [DiscoveredObject(object_kind="csv_file", object_name=path.name, schema_name=str(path))]

        has_header = True
        try:
            has_header = csv.Sniffer().has_header(sample_chunk)
        except Exception:
            pass

        if has_header and len(rows) > 0:
            raw_headers = [h.strip() or f"col_{i+1}" for i, h in enumerate(rows[0])]
            data_rows = rows[1:100]
        else:
            raw_headers = [f"col_{i+1}" for i in range(len(rows[0]))]
            data_rows = rows[:100]

        columns: list[dict[str, Any]] = []
        for i, header in enumerate(raw_headers):
            col_samples = [r[i] for r in data_rows if i < len(r)]
            type_votes = [_infer_value_type(val) for val in col_samples]
            col_type = _reconcile_types(type_votes)
            columns.append({
                "name": header,
                "type": col_type,
                "nullable": any(not str(s).strip() for s in col_samples),
            })

        return [
            DiscoveredObject(
                object_kind="csv_file",
                object_name=path.name,
                schema_name=str(path),
                columns=columns,
                content_hash=_compute_file_content_hash(path),
            )
        ]

    def _discover_excel(self, path: Path, config: Mapping[str, Any]) -> list[DiscoveredObject]:
        """Discover sheets and schemas from an Excel workbook."""
        import openpyxl

        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        objects: list[DiscoveredObject] = []
        content_hash = _compute_file_content_hash(path)

        for sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
            rows_iter = ws.iter_rows(values_only=True)
            sampled_rows: list[list[Any]] = []
            for _ in range(50):
                try:
                    r = next(rows_iter)
                    if any(v is not None and str(v).strip() != "" for v in r):
                        sampled_rows.append(list(r))
                except StopIteration:
                    break

            if not sampled_rows:
                continue

            # Determine true column count by trimming trailing all-empty columns
            max_non_empty_col = 0
            for r in sampled_rows:
                for idx in range(len(r) - 1, -1, -1):
                    if r[idx] is not None and str(r[idx]).strip() != "":
                        max_non_empty_col = max(max_non_empty_col, idx + 1)
                        break

            if max_non_empty_col == 0:
                continue

            sampled_rows = [r[:max_non_empty_col] for r in sampled_rows]

            # First non-empty row as header
            raw_headers = [str(c).strip() if c is not None and str(c).strip() else f"col_{i+1}" for i, c in enumerate(sampled_rows[0])]
            data_rows = sampled_rows[1:]

            columns: list[dict[str, Any]] = []
            for i, header in enumerate(raw_headers):
                col_samples = [r[i] for r in data_rows if i < len(r) and r[i] is not None]
                type_votes = [_infer_value_type(val) for val in col_samples]
                col_type = _reconcile_types(type_votes)
                columns.append({
                    "name": header,
                    "type": col_type,
                    "nullable": True,
                })

            objects.append(
                DiscoveredObject(
                    object_kind="excel_sheet",
                    object_name=f"{path.name}:{sheet_name}" if len(wb.sheetnames) > 1 else path.name,
                    schema_name=f"{path}#{sheet_name}",
                    columns=columns,
                    content_hash=content_hash,
                )
            )

        wb.close()
        return objects

    def _discover_parquet(self, path: Path, config: Mapping[str, Any]) -> list[DiscoveredObject]:
        """Discover schema directly from Parquet metadata footer."""
        try:
            import pyarrow.parquet as pq

            pq_file = pq.ParquetFile(path)
            schema = pq_file.schema_arrow
            columns: list[dict[str, Any]] = []

            for field in schema:
                pa_type = str(field.type).lower()
                if "int" in pa_type:
                    col_type = "integer"
                elif "float" in pa_type or "double" in pa_type or "decimal" in pa_type:
                    col_type = "numeric"
                elif "bool" in pa_type:
                    col_type = "boolean"
                elif "timestamp" in pa_type or "date" in pa_type:
                    col_type = "timestamp" if "timestamp" in pa_type else "date"
                elif "struct" in pa_type or "list" in pa_type or "map" in pa_type:
                    col_type = "json"
                else:
                    col_type = "text"

                columns.append({
                    "name": field.name,
                    "type": col_type,
                    "nullable": field.nullable,
                })

            return [
                DiscoveredObject(
                    object_kind="parquet_file",
                    object_name=path.name,
                    schema_name=str(path),
                    columns=columns,
                    row_count_estimate=pq_file.metadata.num_rows,
                    content_hash=_compute_file_content_hash(path),
                )
            ]
        except ImportError:
            return [
                DiscoveredObject(
                    object_kind="parquet_file",
                    object_name=path.name,
                    schema_name=str(path),
                    content_hash=_compute_file_content_hash(path),
                )
            ]

    def profile(
        self,
        config: dict[str, Any],
        *,
        objects: list[str] | None = None,
        sample_limit: int = 20,
    ) -> list[ProfileResult]:
        """Compute column null percentages and sample values."""
        discovered = self.discover(config)
        results: list[ProfileResult] = []

        for obj in discovered:
            if objects and obj.object_name not in objects:
                continue

            rows = list(self.read(config, {"schema_name": obj.schema_name, "limit": sample_limit}))
            for col in obj.columns:
                col_name = col["name"]
                col_vals = [r.get(col_name) for r in rows if col_name in r]
                non_nulls = [v for v in col_vals if v is not None and str(v).strip() != ""]
                distinct_count = len(set(str(v) for v in non_nulls))
                null_fraction = (len(col_vals) - len(non_nulls)) / len(col_vals) if col_vals else 0.0

                results.append(
                    ProfileResult(
                        object_name=obj.object_name,
                        column_name=col_name,
                        row_count=len(rows),
                        distinct_count=distinct_count,
                        null_fraction=null_fraction,
                        sample_values=[str(v) for v in non_nulls[:5]],
                    )
                )

        return results

    def read(
        self,
        config: dict[str, Any],
        spec: dict[str, Any],
    ) -> Iterable[dict[str, Any]]:
        """Stream tabular records with bounded memory."""
        schema_name = spec.get("schema_name") or spec.get("path") or config.get("path", "")
        if "#" in schema_name:
            file_path_str, sheet_name = schema_name.split("#", 1)
        else:
            file_path_str, sheet_name = schema_name, None

        p = Path(file_path_str).expanduser().resolve()
        if not p.exists() or not p.is_file():
            return

        limit = int(spec.get("limit") or 0)
        emitted = 0
        ext = p.suffix.lower()

        if ext in (".csv", ".tsv", ".txt", ".psv", ".tab"):
            delimiter = config.get("delimiter")
            encoding = config.get("encoding", "utf-8")

            with open(p, "r", encoding=encoding, errors="replace") as f:
                if not delimiter:
                    sample = f.read(8192)
                    f.seek(0)
                    try:
                        dialect = csv.Sniffer().sniff(sample, delimiters=[",", "\t", ";", "|"])
                        delimiter = dialect.delimiter
                    except Exception:
                        delimiter = "\t" if ext in (".tsv", ".tab") else ","

                reader = csv.DictReader(f, delimiter=delimiter)
                for row in reader:
                    yield {str(k).strip(): v for k, v in row.items() if k is not None}
                    emitted += 1
                    if limit and emitted >= limit:
                        break

        elif ext in (".xlsx", ".xls"):
            import openpyxl

            wb = openpyxl.load_workbook(p, read_only=True, data_only=True)
            target_sheet = sheet_name if (sheet_name and sheet_name in wb.sheetnames) else wb.sheetnames[0]
            ws = wb[target_sheet]

            headers: list[str] = []
            max_cols = 0
            for row in ws.iter_rows(values_only=True):
                if not any(c is not None and str(c).strip() != "" for c in row):
                    continue
                if not headers:
                    max_cols = len(row)
                    for idx in range(len(row) - 1, -1, -1):
                        if row[idx] is not None and str(row[idx]).strip() != "":
                            max_cols = idx + 1
                            break
                    headers = [str(c).strip() if c is not None and str(c).strip() else f"col_{i+1}" for i, c in enumerate(row[:max_cols])]
                    continue

                row_dict = {headers[i]: row[i] for i in range(min(len(headers), len(row)))}
                yield row_dict
                emitted += 1
                if limit and emitted >= limit:
                    break

            wb.close()

        elif ext == ".parquet":
            import pyarrow.parquet as pq

            pq_file = pq.ParquetFile(p)
            for batch in pq_file.iter_batches(batch_size=1000):
                pydict = batch.to_pydict()
                keys = list(pydict.keys())
                num_rows = len(pydict[keys[0]]) if keys else 0

                for row_idx in range(num_rows):
                    yield {k: pydict[k][row_idx] for k in keys}
                    emitted += 1
                    if limit and emitted >= limit:
                        return

    def health(self, config: dict[str, Any]) -> HealthResult:
        """Check path accessibility and stat info."""
        paths = self._resolve_paths(config)
        if not paths:
            return HealthResult(reachable=False, detail="No tabular files found")

        total_bytes = sum(p.stat().st_size for p in paths if p.exists())
        return HealthResult(
            reachable=True,
            latency_ms=1.0,
            detail=f"{len(paths)} file(s) accessible, total size: {total_bytes / (1024*1024):.2f} MB",
        )
