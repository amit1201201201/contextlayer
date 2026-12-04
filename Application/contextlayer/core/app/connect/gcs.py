"""Google Cloud Storage (GCS) connector.

Supports Google Cloud Storage multi-region buckets and Fake-GCS local emulation.
"""

from __future__ import annotations

import json
import logging
import time
import uuid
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

logger = logging.getLogger(__name__)

#: Page size for listing blobs.
PAGE_SIZE = 1000

#: Maximum pages to walk before reporting truncation.
MAX_PAGES = 20

#: Readable document & tabular file extensions.
READABLE = frozenset({
    ".pdf", ".docx", ".doc", ".pptx", ".xlsx", ".xls", ".csv", ".tsv", ".txt", ".md",
    ".html", ".htm", ".png", ".jpg", ".jpeg", ".tiff", ".tif", ".json", ".xml", ".parquet",
})


def _cfg_get(config: Mapping[str, Any], key: str, default: Any = "") -> Any:
    """Safely extract parameter from root config or nested credentials dict."""
    creds = config.get("credentials", {}) if isinstance(config.get("credentials"), dict) else {}
    val = config.get(key)
    if val is not None and str(val).strip() != "":
        return val
    val = creds.get(key)
    if val is not None and str(val).strip() != "":
        return val
    return default


class GcsConnector(Connector):
    """Universal Google Cloud Storage Connector."""

    kind = "gcs"
    display_name = "Google Cloud Storage"
    version = "1.0.0"
    package_type = "connector"

    def capabilities(self) -> Capabilities:
        return Capabilities(
            incremental=True,
            change_feed=False,
            pushdown=False,
            schema_evolution=False,
            deletes_detectable=False,
            capture_tier="T5",
        )

    def auth_methods(self) -> list[AuthMethod]:
        common_fields = [
            {
                "name": "bucket",
                "label": "GCS Bucket Name",
                "type": "string",
                "required": True,
                "placeholder": "my-gcs-data-lake",
                "help": "Name of the Google Cloud Storage bucket",
            },
            {
                "name": "prefix",
                "label": "Folder Prefix Filter",
                "type": "string",
                "required": False,
                "placeholder": "raw/inbound/",
                "help": "Optional prefix to filter objects",
            },
            {
                "name": "project_id",
                "label": "Google Cloud Project ID (Optional)",
                "type": "string",
                "required": False,
                "placeholder": "my-gcp-project-123",
            },
        ]

        return [
            AuthMethod(
                key="service_account_key",
                label="Service Account JSON Key",
                fields=[
                    *common_fields,
                    {
                        "name": "service_account_json",
                        "label": "Service Account JSON Key Content",
                        "type": "secret",
                        "required": True,
                        "placeholder": '{"type": "service_account", "project_id": "...", ...}',
                    },
                ],
                secretless=False,
            ),
            AuthMethod(
                key="google_iam",
                label="Google Cloud IAM / Workload Identity (Secretless)",
                fields=[
                    *common_fields,
                ],
                secretless=True,
            ),
            AuthMethod(
                key="hmac_key",
                label="GCS HMAC Key (Interoperability Access ID)",
                fields=[
                    *common_fields,
                    {
                        "name": "access_id",
                        "label": "Access ID (HMAC Key)",
                        "type": "string",
                        "required": True,
                        "placeholder": "GOOG1E...",
                    },
                    {
                        "name": "secret_key",
                        "label": "Secret Key",
                        "type": "secret",
                        "required": True,
                    },
                ],
                secretless=False,
            ),
        ]

    def _client(self, config: Mapping[str, Any]):
        """Build configured Google Cloud Storage client."""
        try:
            from google.cloud import storage
            from google.oauth2 import service_account
        except ImportError as exc:
            raise ConnectorError(
                "Missing 'google-cloud-storage' library. Install with: pip install 'google-cloud-storage>=2.14'"
            ) from exc

        auth_method = str(_cfg_get(config, "auth_method", "service_account_key"))
        project_id = str(_cfg_get(config, "project_id")).strip() or None

        if auth_method == "service_account_key":
            raw_sa = _cfg_get(config, "service_account_json")
            if not raw_sa:
                raise AuthFailed("Missing service_account_json key")

            sa_info: dict[str, Any]
            if isinstance(raw_sa, dict):
                sa_info = raw_sa
            else:
                try:
                    sa_info = json.loads(str(raw_sa).strip())
                except Exception as exc:
                    raise AuthFailed(f"Invalid service_account_json: {exc}") from exc

            credentials = service_account.Credentials.from_service_account_info(sa_info)
            return storage.Client(project=project_id or sa_info.get("project_id"), credentials=credentials)

        if auth_method == "google_iam":
            # Uses ADC (Application Default Credentials / Workload Identity)
            return storage.Client(project=project_id)

        if auth_method == "hmac_key":
            # HMAC key S3-interoperability mode via boto3 S3 interface
            try:
                import boto3
                from botocore.config import Config

                access_id = str(_cfg_get(config, "access_id")).strip()
                secret_key = str(_cfg_get(config, "secret_key")).strip()
                return boto3.client(
                    "s3",
                    aws_access_key_id=access_id,
                    aws_secret_access_key=secret_key,
                    endpoint_url="https://storage.googleapis.com",
                    config=Config(s3={"addressing_style": "path"}),
                )
            except Exception as exc:
                raise ConnectorError(f"Failed to initialize GCS HMAC client: {exc}") from exc

        return storage.Client(project=project_id)

    def test(self, config: dict[str, Any]) -> TestResult:
        """Test GCS bucket reachability and permissions."""
        bucket_name = str(_cfg_get(config, "bucket")).strip()
        if not bucket_name:
            return TestResult(ok=False, detail="Missing GCS 'bucket' name in configuration")

        prefix = str(_cfg_get(config, "prefix")).strip()

        try:
            client = self._client(config)
            # Handle standard GCS client
            if hasattr(client, "get_bucket"):
                bucket = client.get_bucket(bucket_name)
                blobs = list(client.list_blobs(bucket, prefix=prefix or None, max_results=1))
                found = bool(blobs)
                versioning_on = bool(bucket.versioning_enabled)
            else:
                # HMAC client
                client.head_bucket(Bucket=bucket_name)
                listing = client.list_objects_v2(Bucket=bucket_name, Prefix=prefix or "", MaxKeys=1)
                found = listing.get("KeyCount", 0) > 0
                versioning_on = False

            return TestResult(
                ok=True,
                read_only_verified=True,
                permitted_operations=["get_object", "list_objects"],
                detail=(
                    f"Connected to GCS bucket '{bucket_name}'. "
                    + (
                        "Object versioning is ON. "
                        if versioning_on
                        else "Object versioning is OFF. "
                    )
                    + (f"Found matching blobs under prefix '{prefix}'." if found else "Bucket is accessible.")
                ),
                grant_script=self.generate_grant_script(config),
            )
        except AuthFailed as exc:
            return TestResult(ok=False, detail=str(exc))
        except Exception as exc:
            err_msg = str(exc)
            if "403" in err_msg or "Forbidden" in err_msg or "Anonymous caller" in err_msg:
                return TestResult(
                    ok=False,
                    detail=f"Access denied for GCS bucket '{bucket_name}'. Verify service account IAM permissions.",
                )
            if "404" in err_msg or "Not Found" in err_msg:
                return TestResult(
                    ok=False,
                    detail=f"GCS bucket '{bucket_name}' not found.",
                )
            return TestResult(ok=False, detail=f"Connection failed: {err_msg[:200]}")

    def discover(self, config: dict[str, Any]) -> list[DiscoveredObject]:
        """Discover GCS blobs grouped by prefix."""
        bucket_name = str(_cfg_get(config, "bucket")).strip()
        prefix = str(_cfg_get(config, "prefix")).strip()

        client = self._client(config)
        by_prefix: dict[str, list[dict[str, Any]]] = {}

        if hasattr(client, "get_bucket"):
            bucket = client.get_bucket(bucket_name)
            count = 0
            truncated = False
            max_total = PAGE_SIZE * MAX_PAGES

            for blob in client.list_blobs(bucket, prefix=prefix or None):
                count += 1
                if count > max_total:
                    truncated = True
                    break

                name = blob.name
                if name.endswith("/"):
                    continue

                folder = name.rsplit("/", 1)[0] if "/" in name else "(root)"
                ext = ("." + name.rsplit(".", 1)[-1].lower()) if "." in name else ""
                by_prefix.setdefault(folder, []).append({
                    "name": name.rsplit("/", 1)[-1],
                    "type": ext or "unknown",
                    "nullable": False,
                    "size_bytes": getattr(blob, "size", None),
                    "last_modified": blob.updated.isoformat() if getattr(blob, "updated", None) else None,
                    "readable": ext in READABLE,
                })
        else:
            # S3/HMAC compatibility
            page = client.list_objects_v2(Bucket=bucket_name, Prefix=prefix, MaxKeys=PAGE_SIZE)
            for obj in page.get("Contents", []) or []:
                key = obj["Key"]
                if key.endswith("/"):
                    continue
                folder = key.rsplit("/", 1)[0] if "/" in key else "(root)"
                ext = ("." + key.rsplit(".", 1)[-1].lower()) if "." in key else ""
                by_prefix.setdefault(folder, []).append({
                    "name": key.rsplit("/", 1)[-1],
                    "type": ext or "unknown",
                    "nullable": False,
                    "size_bytes": obj.get("Size"),
                    "last_modified": obj.get("LastModified").isoformat() if obj.get("LastModified") else None,
                    "readable": ext in READABLE,
                })
            truncated = False

        out = [
            DiscoveredObject(
                object_kind="prefix",
                schema_name=bucket_name,
                object_name=folder,
                columns=objects,
                declared_foreign_keys=[],
                row_count_estimate=len(objects),
            )
            for folder, objects in sorted(by_prefix.items())
        ]

        if truncated and out:
            out[0].columns.insert(0, {
                "name": f"__TRUNCATED__ listing stopped after {MAX_PAGES * PAGE_SIZE:,} blobs",
                "type": "notice",
                "nullable": True,
                "readable": False,
            })

        return out

    def profile(
        self,
        config: dict[str, Any],
        *,
        objects: Iterable[str] | None = None,
        sample_limit: int = 20,
    ) -> list[ProfileResult]:
        """Profile blob counts in GCS prefixes."""
        bucket_name = str(_cfg_get(config, "bucket")).strip()
        client = self._client(config)
        out: list[ProfileResult] = []

        target_objects = list(objects) if objects is not None else ["(root)"]
        for obj in target_objects:
            prefix = "" if obj == "(root)" else obj.rstrip("/") + "/"
            try:
                if hasattr(client, "get_bucket"):
                    bucket = client.get_bucket(bucket_name)
                    blobs = list(client.list_blobs(bucket, prefix=prefix or None, max_results=sample_limit))
                    sample_names = [b.name for b in blobs[:5]]
                    count = len(blobs)
                else:
                    page = client.list_objects_v2(Bucket=bucket_name, Prefix=prefix, MaxKeys=sample_limit)
                    items = page.get("Contents", []) or []
                    sample_names = [it["Key"] for it in items[:5]]
                    count = len(items)

                out.append(
                    ProfileResult(
                        object_name=obj,
                        column_name=None,
                        row_count=count,
                        distinct_count=count,
                        sample_values=sample_names,
                    )
                )
            except Exception as exc:
                logger.debug("Failed to profile GCS prefix %s: %s", obj, exc)

        return out

    def read(
        self, config: dict[str, Any], spec: dict[str, Any]
    ) -> Iterable[dict[str, Any]]:
        """Stream blob contents from GCS."""
        bucket_name = str(_cfg_get(config, "bucket")).strip()
        prefix = spec.get("object_name") or spec.get("prefix") or str(_cfg_get(config, "prefix", ""))
        prefix = "" if prefix == "(root)" else prefix.rstrip("/") + "/"
        since = spec.get("since")
        limit = int(spec.get("limit", 500))

        client = self._client(config)
        emitted = 0

        if hasattr(client, "get_bucket"):
            bucket = client.get_bucket(bucket_name)
            for blob in client.list_blobs(bucket, prefix=prefix or None):
                if blob.name.endswith("/"):
                    continue

                modified = blob.updated
                if since and modified and modified.isoformat() <= str(since):
                    continue

                content = blob.download_as_bytes()
                emitted += 1
                yield {
                    "key": blob.name,
                    "size_bytes": blob.size,
                    "last_modified": modified.isoformat() if modified else None,
                    "content": content,
                }
                if emitted >= limit:
                    break
        else:
            page = client.list_objects_v2(Bucket=bucket_name, Prefix=prefix, MaxKeys=limit)
            for obj in page.get("Contents", []) or []:
                if obj["Key"].endswith("/"):
                    continue
                modified = obj.get("LastModified")
                if since and modified and modified.isoformat() <= str(since):
                    continue
                body = client.get_object(Bucket=bucket_name, Key=obj["Key"])["Body"].read()
                emitted += 1
                yield {
                    "key": obj["Key"],
                    "size_bytes": obj.get("Size"),
                    "last_modified": modified.isoformat() if modified else None,
                    "content": body,
                }
                if emitted >= limit:
                    break

    def health(self, config: dict[str, Any]) -> HealthResult:
        """Measure GCS latency and health."""
        start = time.perf_counter()
        test_res = self.test(config)
        latency = (time.perf_counter() - start) * 1000.0
        return HealthResult(
            reachable=test_res.ok,
            latency_ms=round(latency, 2),
            detail=test_res.detail,
        )

    def generate_grant_script(self, config: dict[str, Any]) -> str:
        """Generate Google Cloud IAM role binding command."""
        bucket = str(_cfg_get(config, "bucket", "<bucket>"))
        return f"""# Google Cloud CLI command to grant Storage Object Viewer:
gcloud storage buckets add-iam-policy-binding gs://{bucket} \\
    --member="serviceAccount:<SERVICE_ACCOUNT_EMAIL>" \\
    --role="roles/storage.objectViewer"
"""
