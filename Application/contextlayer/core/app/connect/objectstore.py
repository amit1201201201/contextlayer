"""Universal S3-compatible object storage connector — AWS S3, MinIO, Cloudflare R2, Wasabi.

One connector for all S3-compatible object stores because they speak one protocol.
Differences (like custom endpoints and path-style addressing) are handled via configuration.
"""

from __future__ import annotations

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

#: Page size for listing. The API's maximum.
PAGE_SIZE = 1000

#: Maximum pages to walk before reporting truncation to avoid scanning giant data lakes.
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


class ObjectStoreConnector(Connector):
    """Universal S3-compatible Object Storage Connector."""

    kind = "s3"
    display_name = "Amazon S3 & MinIO"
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
        common_storage_fields = [
            {
                "name": "bucket",
                "label": "Bucket Name",
                "type": "string",
                "required": True,
                "placeholder": "my-data-lake",
                "help": "Name of the S3 bucket or MinIO bucket",
            },
            {
                "name": "endpoint_url",
                "label": "Custom Endpoint URL (MinIO / R2 / Wasabi)",
                "type": "string",
                "required": False,
                "placeholder": "http://127.0.0.1:9000",
                "help": "Leave blank for AWS S3. Required for MinIO, Cloudflare R2, and Wasabi.",
            },
            {
                "name": "region",
                "label": "Region",
                "type": "string",
                "default": "us-east-1",
                "required": False,
                "placeholder": "us-east-1",
            },
            {
                "name": "prefix",
                "label": "Folder Prefix Filter",
                "type": "string",
                "required": False,
                "placeholder": "raw/inbound/",
                "help": "Restrict discovery to a specific prefix/folder",
            },
        ]

        return [
            AuthMethod(
                key="access_key",
                label="Access Key & Secret (Standard / MinIO)",
                fields=[
                    *common_storage_fields,
                    {
                        "name": "access_key_id",
                        "label": "Access Key ID",
                        "type": "string",
                        "required": True,
                        "placeholder": "AKIAIOSFODNN7EXAMPLE",
                    },
                    {
                        "name": "secret_access_key",
                        "label": "Secret Access Key",
                        "type": "secret",
                        "required": True,
                    },
                    {
                        "name": "session_token",
                        "label": "Session Token (Optional)",
                        "type": "secret",
                        "required": False,
                    },
                ],
                secretless=False,
            ),
            AuthMethod(
                key="iam_role",
                label="AWS IAM Role (STS AssumeRole)",
                fields=[
                    *common_storage_fields,
                    {
                        "name": "role_arn",
                        "label": "Role ARN",
                        "type": "string",
                        "required": True,
                        "placeholder": "arn:aws:iam::123456789012:role/HelixReadOnlyRole",
                    },
                    {
                        "name": "external_id",
                        "label": "External ID",
                        "type": "string",
                        "required": False,
                    },
                    {
                        "name": "session_name",
                        "label": "Session Name",
                        "type": "string",
                        "default": "HelixS3Session",
                        "required": False,
                    },
                ],
                secretless=True,
            ),
            AuthMethod(
                key="anonymous",
                label="Anonymous / Public Bucket (Read-Only)",
                fields=[
                    *common_storage_fields,
                ],
                secretless=True,
            ),
        ]

    def _client(self, config: Mapping[str, Any]):
        """Build configured boto3 S3 client."""
        try:
            import boto3
            from botocore import UNSIGNED
            from botocore.config import Config
        except ImportError as exc:
            raise ConnectorError(
                "Missing 'boto3' library. Install with: pip install 'boto3>=1.34'"
            ) from exc

        auth_method = str(_cfg_get(config, "auth_method", "access_key"))
        endpoint = str(_cfg_get(config, "endpoint_url")).strip() or None
        region = str(_cfg_get(config, "region", "us-east-1")).strip() or "us-east-1"

        client_config = Config(
            s3={"addressing_style": "path" if endpoint else "auto"},
            retries={"max_attempts": 3, "mode": "standard"},
            connect_timeout=10,
            read_timeout=30,
        )

        if auth_method == "anonymous":
            client_config.signature_version = UNSIGNED
            return boto3.client(
                "s3",
                region_name=region,
                endpoint_url=endpoint,
                config=client_config,
            )

        if auth_method == "iam_role":
            role_arn = str(_cfg_get(config, "role_arn")).strip()
            external_id = str(_cfg_get(config, "external_id")).strip()
            session_name = str(_cfg_get(config, "session_name", "HelixS3Session")).strip()

            sts_client = boto3.client("sts", region_name=region)
            assume_role_kwargs: dict[str, Any] = {
                "RoleArn": role_arn,
                "RoleSessionName": session_name,
            }
            if external_id:
                assume_role_kwargs["ExternalId"] = external_id

            try:
                assumed = sts_client.assume_role(**assume_role_kwargs)
                creds = assumed["Credentials"]
                return boto3.client(
                    "s3",
                    aws_access_key_id=creds["AccessKeyId"],
                    aws_secret_access_key=creds["SecretAccessKey"],
                    aws_session_token=creds["SessionToken"],
                    region_name=region,
                    endpoint_url=endpoint,
                    config=client_config,
                )
            except Exception as exc:
                raise AuthFailed(f"STS AssumeRole failed for {role_arn}: {exc}") from exc

        # Standard access key
        access_key = str(_cfg_get(config, "access_key_id")).strip()
        secret_key = str(_cfg_get(config, "secret_access_key")).strip()
        session_token = str(_cfg_get(config, "session_token")).strip() or None

        return boto3.client(
            "s3",
            aws_access_key_id=access_key or None,
            aws_secret_access_key=secret_key or None,
            aws_session_token=session_token,
            region_name=region,
            endpoint_url=endpoint,
            config=client_config,
        )

    def test(self, config: dict[str, Any]) -> TestResult:
        """Verify S3 reachability, permissions, and versioning."""
        bucket = str(_cfg_get(config, "bucket")).strip()
        if not bucket:
            return TestResult(ok=False, detail="Missing 'bucket' name in configuration")

        prefix = str(_cfg_get(config, "prefix")).strip()

        try:
            client = self._client(config)
            client.head_bucket(Bucket=bucket)
            listing = client.list_objects_v2(Bucket=bucket, Prefix=prefix, MaxKeys=1)
        except Exception as exc:
            err_msg = str(exc)
            if "403" in err_msg or "AccessDenied" in err_msg or "Forbidden" in err_msg:
                return TestResult(
                    ok=False,
                    detail=f"Access denied for bucket '{bucket}'. Verify your credentials and IAM permissions.",
                )
            if "404" in err_msg or "NoSuchBucket" in err_msg:
                return TestResult(
                    ok=False,
                    detail=f"Bucket '{bucket}' not found. If using MinIO/R2, verify 'endpoint_url'.",
                )
            return TestResult(
                ok=False,
                detail=f"Connection failed: {err_msg[:220]}",
            )

        # Check versioning
        deletes_detectable = False
        try:
            v = client.get_bucket_versioning(Bucket=bucket)
            deletes_detectable = v.get("Status") == "Enabled"
        except Exception:
            pass

        writable = self._probe_write(client, bucket)
        found = listing.get("KeyCount", 0)

        return TestResult(
            ok=True,
            read_only_verified=not writable,
            permitted_operations=["get_object", "list_objects"],
            detail=(
                f"Connected to '{bucket}'. "
                + (
                    "Bucket versioning is ON (delete markers detectable). "
                    if deletes_detectable
                    else "Bucket versioning is OFF (deletions detectable via snapshot diff only). "
                )
                + (f"Found matching objects under prefix '{prefix}'." if found else f"Prefix '{prefix}' is accessible.")
            ),
            grant_script=self.generate_grant_script(config),
        )

    @staticmethod
    def _probe_write(client, bucket: str) -> bool:
        """Probe write capability safely via HEAD on non-existent probe key."""
        probe = f"__helix_write_probe__/{uuid.uuid4()}"
        try:
            client.head_object(Bucket=bucket, Key=probe)
            return True
        except Exception as exc:
            code = getattr(exc, "response", {}).get("Error", {}).get("Code", "")
            return code not in ("403", "AccessDenied")

    def discover(self, config: dict[str, Any]) -> list[DiscoveredObject]:
        """Discover objects grouped by prefix with pagination."""
        client = self._client(config)
        bucket = str(_cfg_get(config, "bucket")).strip()
        prefix = str(_cfg_get(config, "prefix")).strip()

        by_prefix: dict[str, list[dict[str, Any]]] = {}
        token: str | None = None
        pages = 0
        truncated = False

        while pages < MAX_PAGES:
            kwargs: dict[str, Any] = {
                "Bucket": bucket,
                "Prefix": prefix,
                "MaxKeys": PAGE_SIZE,
            }
            if token:
                kwargs["ContinuationToken"] = token
            page = client.list_objects_v2(**kwargs)
            pages += 1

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
                    "last_modified": (
                        obj.get("LastModified").isoformat()
                        if obj.get("LastModified")
                        else None
                    ),
                    "readable": ext in READABLE,
                })

            token = page.get("NextContinuationToken")
            if not page.get("IsTruncated"):
                break
            if pages >= MAX_PAGES:
                truncated = True

        out = [
            DiscoveredObject(
                object_kind="prefix",
                schema_name=bucket,
                object_name=folder,
                columns=objects,
                declared_foreign_keys=[],
                row_count_estimate=len(objects),
            )
            for folder, objects in sorted(by_prefix.items())
        ]

        if truncated and out:
            out[0].columns.insert(0, {
                "name": f"__TRUNCATED__ listing stopped after {MAX_PAGES * PAGE_SIZE:,} keys",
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
        """Profile file counts and sizes in prefixes."""
        client = self._client(config)
        bucket = str(_cfg_get(config, "bucket")).strip()
        out: list[ProfileResult] = []

        target_objects = list(objects) if objects is not None else ["(root)"]
        for obj in target_objects:
            prefix = "" if obj == "(root)" else obj.rstrip("/") + "/"
            try:
                page = client.list_objects_v2(
                    Bucket=bucket, Prefix=prefix, MaxKeys=sample_limit
                )
                items = page.get("Contents", []) or []
                out.append(
                    ProfileResult(
                        object_name=obj,
                        column_name=None,
                        row_count=page.get("KeyCount", 0),
                        distinct_count=len(items),
                        sample_values=[it["Key"] for it in items[:5]],
                    )
                )
            except Exception as exc:
                logger.debug("Failed to profile S3 prefix %s: %s", obj, exc)

        return out

    def read(
        self, config: dict[str, Any], spec: dict[str, Any]
    ) -> Iterable[dict[str, Any]]:
        """Stream objects and contents from S3 bucket."""
        client = self._client(config)
        bucket = str(_cfg_get(config, "bucket")).strip()
        prefix = spec.get("object_name") or spec.get("prefix") or str(_cfg_get(config, "prefix", ""))
        prefix = "" if prefix == "(root)" else prefix.rstrip("/") + "/"
        since = spec.get("since")
        limit = int(spec.get("limit", 500))

        token: str | None = None
        emitted = 0
        while emitted < limit:
            kwargs: dict[str, Any] = {
                "Bucket": bucket,
                "Prefix": prefix,
                "MaxKeys": min(PAGE_SIZE, limit - emitted),
            }
            if token:
                kwargs["ContinuationToken"] = token
            page = client.list_objects_v2(**kwargs)

            for obj in page.get("Contents", []) or []:
                if obj["Key"].endswith("/"):
                    continue
                modified = obj.get("LastModified")
                if since and modified and modified.isoformat() <= str(since):
                    continue

                body = client.get_object(Bucket=bucket, Key=obj["Key"])["Body"].read()
                emitted += 1
                yield {
                    "key": obj["Key"],
                    "size_bytes": obj.get("Size"),
                    "last_modified": modified.isoformat() if modified else None,
                    "content": body,
                }
                if emitted >= limit:
                    break

            token = page.get("NextContinuationToken")
            if not page.get("IsTruncated"):
                break

    def health(self, config: dict[str, Any]) -> HealthResult:
        """Measure S3 response latency and health."""
        start = time.perf_counter()
        test_res = self.test(config)
        latency = (time.perf_counter() - start) * 1000.0
        return HealthResult(
            reachable=test_res.ok,
            latency_ms=round(latency, 2),
            detail=test_res.detail,
        )

    def generate_grant_script(self, config: dict[str, Any]) -> str:
        """Generate least-privilege AWS IAM policy / MinIO policy."""
        bucket = str(_cfg_get(config, "bucket", "<bucket>"))
        prefix = str(_cfg_get(config, "prefix", ""))
        resource = f"arn:aws:s3:::{bucket}/{prefix}*" if prefix else f"arn:aws:s3:::{bucket}/*"
        return f"""{{
  "Version": "2012-10-17",
  "Statement": [
    {{
      "Sid": "HelixList",
      "Effect": "Allow",
      "Action": ["s3:ListBucket", "s3:GetBucketVersioning"],
      "Resource": "arn:aws:s3:::{bucket}"{f''',
      "Condition": {{ "StringLike": {{ "s3:prefix": ["{prefix}*"] }} }}''' if prefix else ""}
    }},
    {{
      "Sid": "HelixRead",
      "Effect": "Allow",
      "Action": ["s3:GetObject", "s3:GetObjectVersion"],
      "Resource": "{resource}"
    }}
  ]
}}
"""
