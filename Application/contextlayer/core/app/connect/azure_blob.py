"""Azure Blob Storage and Azure Data Lake Storage Gen2 (ADLS) connector.

Supports Azure Blob Storage, ADLS Gen2, and Azurite local emulation.
"""

from __future__ import annotations

import atexit
import contextlib
import logging
import os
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

# THE SAME KIND VOCABULARY THE FILES CONNECTOR USES, IMPORTED NOT RESTATED.
#
# The planner selects documents by object kind -- `DOCUMENT_KINDS` in
# autopilot/compose.py is `{document, text, spreadsheet}` -- and this connector
# used to report one `prefix` object per folder instead. A folder is not any of
# those kinds, so a container of policy PDFs was planned as neither a document
# nor a table, and the compile skipped it with "not mapped by the approved
# plan". Six readable documents, discovered correctly, and never compiled.
#
# Restating the extension sets here is how they would drift, so they come from
# the connector that already owns them.
from .files import DOC_EXTS, MAX_BYTES, TABULAR_EXTS, TEXT_EXTS  # noqa: E402

SUPPORTED_EXTS = TEXT_EXTS | TABULAR_EXTS | DOC_EXTS


#: Temp files handed to a caller and not yet safe to remove. See `_reap`.
_PENDING_TEMP: list[str] = []


def _reap_temp_files() -> None:
    """Remove the temp files handed out by the PREVIOUS `read()` call.

    THE FILE HAS TO OUTLIVE THE GENERATOR, and getting that wrong is what made
    every .docx in a container report "listed by discovery and is now gone".

    `graph/compile_stages.py` reads one row and then `break`s::

        for row in connector.read(...):
            source_path = row.get("path")
            break
        if source_path:
            conversion = _documents.convert(source_path, ...)   # <- AFTER

    A `break` closes the generator, which raises `GeneratorExit` at the yield
    and runs any `finally`. Cleaning up there deleted the file microseconds
    before the converter was handed its path — so the download succeeded, the
    path was real, and the document was still unreadable. The PDFs appeared to
    survive only because the bogus cp1252 decode gave them "text" that needed
    no file at all.

    Deferring to the next call is what makes it safe: by then the caller has
    finished with the previous path, and at most one download sits on disk.
    `atexit` covers the last one.
    """
    while _PENDING_TEMP:
        with contextlib.suppress(OSError):
            os.unlink(_PENDING_TEMP.pop())


atexit.register(_reap_temp_files)


def _kind_for(ext: str) -> str:
    """The object kind for a blob, by extension — the files connector's rule."""
    if ext in DOC_EXTS:
        return "document"
    if ext in TABULAR_EXTS:
        return "spreadsheet"
    if ext in TEXT_EXTS:
        return "text"
    return "unsupported"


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


class AzureBlobConnector(Connector):
    """Universal Azure Blob Storage & ADLS Gen2 Connector."""

    kind = "azure_blob"
    display_name = "Azure Blob / ADLS"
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
                "name": "container",
                "label": "Container Name",
                "type": "string",
                "required": True,
                "placeholder": "raw-data",
                "help": "Name of the Azure Blob container",
            },
            {
                "name": "prefix",
                "label": "Virtual Directory / Prefix Filter",
                "type": "string",
                "required": False,
                "placeholder": "finance/inbound/",
                "help": "Optional folder prefix to restrict discovery",
            },
            {
                "name": "endpoint_url",
                "label": "Custom Endpoint URL (Azurite / Custom Domain)",
                "type": "string",
                "required": False,
                "placeholder": "http://127.0.0.1:10000/devstoreaccount1",
                "help": "Leave blank for standard Azure. Required for local Azurite.",
            },
        ]

        return [
            AuthMethod(
                key="account_key",
                label="Account Key (Standard / Azurite)",
                fields=[
                    *common_fields,
                    {
                        "name": "account_name",
                        "label": "Storage Account Name",
                        "type": "string",
                        "required": True,
                        "placeholder": "mystorageaccount",
                    },
                    {
                        "name": "account_key",
                        "label": "Storage Account Key",
                        "type": "secret",
                        "required": True,
                    },
                ],
                secretless=False,
            ),
            AuthMethod(
                key="connection_string",
                label="Connection String",
                fields=[
                    *common_fields,
                    {
                        "name": "connection_string",
                        "label": "Azure Storage Connection String",
                        "type": "secret",
                        "required": True,
                        "placeholder": "DefaultEndpointsProtocol=https;AccountName=...;AccountKey=...;EndpointSuffix=core.windows.net",
                    },
                ],
                secretless=False,
            ),
            AuthMethod(
                key="sas_token",
                label="Shared Access Signature (SAS Token)",
                fields=[
                    *common_fields,
                    {
                        "name": "account_name",
                        "label": "Storage Account Name",
                        "type": "string",
                        "required": True,
                        "placeholder": "mystorageaccount",
                    },
                    {
                        "name": "sas_token",
                        "label": "SAS Token",
                        "type": "secret",
                        "required": True,
                        "placeholder": "sp=r&st=2026-01-01T...&sig=...",
                    },
                ],
                secretless=False,
            ),
            AuthMethod(
                key="managed_identity",
                label="Microsoft Entra Managed Identity (Secretless)",
                fields=[
                    *common_fields,
                    {
                        "name": "account_name",
                        "label": "Storage Account Name",
                        "type": "string",
                        "required": True,
                        "placeholder": "mystorageaccount",
                    },
                    {
                        "name": "client_id",
                        "label": "User-Assigned Managed Identity Client ID (Optional)",
                        "type": "string",
                        "required": False,
                    },
                ],
                secretless=True,
            ),
        ]

    def _client(self, config: Mapping[str, Any]):
        """Build Azure BlobServiceClient from configuration."""
        try:
            from azure.storage.blob import BlobServiceClient
        except ImportError as exc:
            raise ConnectorError(
                "Missing 'azure-storage-blob' library. Install with: pip install 'azure-storage-blob>=12.19'"
            ) from exc

        auth_method = str(_cfg_get(config, "auth_method", "account_key"))
        custom_endpoint = str(_cfg_get(config, "endpoint_url")).strip()
        account_name = str(_cfg_get(config, "account_name")).strip()

        if auth_method == "connection_string":
            conn_str = str(_cfg_get(config, "connection_string")).strip()
            if not conn_str:
                raise AuthFailed("Missing Azure connection_string")
            return BlobServiceClient.from_connection_string(conn_str)

        if auth_method == "managed_identity":
            try:
                from azure.identity import DefaultAzureCredential
            except ImportError as exc:
                raise ConnectorError(
                    "Missing 'azure-identity' library for Managed Identity. Install with: pip install 'azure-identity>=1.17'"
                ) from exc

            client_id = str(_cfg_get(config, "client_id")).strip() or None
            credential = DefaultAzureCredential(managed_identity_client_id=client_id)
            account_url = custom_endpoint or f"https://{account_name}.blob.core.windows.net"
            return BlobServiceClient(account_url=account_url, credential=credential)

        if auth_method == "sas_token":
            sas_token = str(_cfg_get(config, "sas_token")).strip().lstrip("?")
            if not sas_token:
                raise AuthFailed("Missing Azure sas_token")
            account_url = custom_endpoint or f"https://{account_name}.blob.core.windows.net"
            return BlobServiceClient(account_url=f"{account_url}?{sas_token}")

        # Account Key
        account_key = str(_cfg_get(config, "account_key")).strip()
        if not account_key:
            raise AuthFailed("Missing Azure account_key")
        account_url = custom_endpoint or f"https://{account_name}.blob.core.windows.net"
        return BlobServiceClient(account_url=account_url, credential=account_key)

    def test(self, config: dict[str, Any]) -> TestResult:
        """Test container reachability and access permissions."""
        container_name = str(_cfg_get(config, "container")).strip()
        if not container_name:
            return TestResult(ok=False, detail="Missing 'container' name in configuration")

        prefix = str(_cfg_get(config, "prefix")).strip() or None

        try:
            service = self._client(config)
            container_client = service.get_container_client(container_name)
            if not container_client.exists():
                return TestResult(
                    ok=False,
                    detail=f"Container '{container_name}' does not exist on storage account.",
                )

            # Test listing first blob
            blobs_iter = container_client.list_blobs(name_starts_with=prefix)
            first_blob = next(iter(blobs_iter), None)
            found = bool(first_blob)

            writable = self._probe_write(container_client)

            return TestResult(
                ok=True,
                read_only_verified=not writable,
                permitted_operations=["get_blob", "list_blobs"],
                detail=(
                    f"Connected to container '{container_name}'. "
                    + (f"Found matching objects under prefix '{prefix}'." if found else "Container is accessible.")
                ),
                grant_script=self.generate_grant_script(config),
            )
        except AuthFailed as exc:
            return TestResult(ok=False, detail=str(exc))
        except Exception as exc:
            err_msg = str(exc)
            if "AuthenticationFailed" in err_msg or "403" in err_msg or "AuthorizationPermissionMismatch" in err_msg:
                return TestResult(
                    ok=False,
                    detail=f"Azure authentication or permission failed: {err_msg[:200]}",
                )
            if "ContainerNotFound" in err_msg or "404" in err_msg:
                return TestResult(
                    ok=False,
                    detail=f"Container '{container_name}' not found.",
                )
            return TestResult(ok=False, detail=f"Connection failed: {err_msg[:200]}")

    @staticmethod
    def _probe_write(container_client) -> bool:
        """Probe write permissions without modifying data."""
        probe = f"__helix_write_probe__/{uuid.uuid4()}"
        try:
            blob_client = container_client.get_blob_client(probe)
            blob_client.get_blob_properties()
            return True
        except Exception as exc:
            err_str = str(exc)
            return "403" not in err_str and "AuthorizationPermissionMismatch" not in err_str

    def discover(self, config: dict[str, Any]) -> list[DiscoveredObject]:
        """One discovered object per BLOB, not one per virtual directory.

        This grouped by prefix and emitted a single `prefix` object per folder,
        carrying the files as `columns`. Two things followed, and the second is
        the one that mattered:

        * a container of six files reported "1 object", because a folder is one
          row however many files it holds;
        * the planner selects documents by object KIND (`document`, `text`,
          `spreadsheet` — see autopilot/compose.py), and `prefix` is none of
          them, so blob documents were planned as neither documents nor tables
          and the compile skipped every one with "not mapped by the approved
          plan". Azure Blob documents have never reached the graph.

        Emitting per blob, with the same kinds and the same metadata-as-columns
        shape the `files` connector uses, puts them on the ordinary document
        path: converted, split into passages, citable clause by clause.
        """
        container_name = str(_cfg_get(config, "container")).strip()
        prefix = str(_cfg_get(config, "prefix")).strip() or None

        service = self._client(config)
        container_client = service.get_container_client(container_name)

        out: list[DiscoveredObject] = []
        count = 0
        truncated = False
        max_total = PAGE_SIZE * MAX_PAGES

        for blob in container_client.list_blobs(name_starts_with=prefix):
            count += 1
            if count > max_total:
                truncated = True
                break

            name = blob.name
            if name.endswith("/"):
                continue

            folder = name.rsplit("/", 1)[0] if "/" in name else "(root)"
            base = name.rsplit("/", 1)[-1]
            ext = ("." + base.rsplit(".", 1)[-1].lower()) if "." in base else ""
            size = int(getattr(blob, "size", 0) or 0)
            modified = getattr(blob, "last_modified", None)

            obj = DiscoveredObject(
                object_kind=_kind_for(ext),
                # The FOLDER, because the read path matches on (folder, name):
                # two `policy.pdf` in different prefixes are two documents, and
                # basename alone would convert whichever the listing reached
                # first under both concepts.
                schema_name=folder,
                object_name=base,
                columns=[],
                declared_foreign_keys=[],
                row_count_estimate=0,
            )
            # A file has no columns; its "shape" is its metadata. Modelled as
            # columns so the same classification rules run over documents and
            # tables without a second code path — the files connector's
            # convention, kept identical here on purpose.
            obj.columns = [
                {"name": "filename", "type": "text", "value_sample": base},
                {"name": "extension", "type": "text", "value_sample": ext},
                {"name": "size_bytes", "type": "bigint", "value_sample": size},
                {"name": "relative_path", "type": "text", "value_sample": name},
            ]
            # The change signal. Azure returns an ETag that already changes with
            # the content, so unlike the local walk there is nothing to compute:
            # the checkpoint in compile_stages keys on this to avoid re-reading
            # (and re-OCRing) a corpus that has not moved.
            etag = str(getattr(blob, "etag", "") or "").strip('"')
            obj.content_hash = etag or (
                f"{size}:{modified.isoformat()}" if modified else None
            )

            if ext not in SUPPORTED_EXTS:
                # Listed, not hidden. A container of 400 files quietly becoming
                # 12 is how a lake ends up missing the thing somebody asked
                # about. The planner reads this marker and declines the file in
                # `will_not_do` rather than promising what it cannot deliver.
                obj.columns.append({
                    "name": "_unsupported", "type": "text",
                    "value_sample": f"{ext or 'no extension'} is not extractable",
                })
            if size > MAX_BYTES:
                obj.columns.append({
                    "name": "_oversize", "type": "text",
                    "value_sample": (
                        f"{size // 1024 // 1024} MB exceeds the "
                        f"{MAX_BYTES // 1024 // 1024} MB read cap"
                    ),
                })
            out.append(obj)

        if truncated and out:
            out[0].columns.insert(0, {
                "name": f"__TRUNCATED__ listing stopped after {MAX_PAGES * PAGE_SIZE:,} blobs",
                "type": "notice",
                "nullable": True,
                "readable": False,
            })

        return sorted(out, key=lambda o: (o.schema_name or "", o.object_name))

    def profile(
        self,
        config: dict[str, Any],
        *,
        objects: Iterable[str] | None = None,
        sample_limit: int = 20,
    ) -> list[ProfileResult]:
        """Profile blob counts and sample names in containers."""
        container_name = str(_cfg_get(config, "container")).strip()
        service = self._client(config)
        container_client = service.get_container_client(container_name)

        out: list[ProfileResult] = []
        target_objects = list(objects) if objects is not None else ["(root)"]

        for obj in target_objects:
            prefix = "" if obj == "(root)" else obj.rstrip("/") + "/"
            try:
                blobs = list(
                    container_client.list_blobs(
                        name_starts_with=prefix or None, results_per_page=sample_limit
                    )
                )
                out.append(
                    ProfileResult(
                        object_name=obj,
                        column_name=None,
                        row_count=len(blobs),
                        distinct_count=len(blobs),
                        sample_values=[b.name for b in blobs[:5]],
                    )
                )
            except Exception as exc:
                logger.debug("Failed to profile Azure Blob prefix %s: %s", obj, exc)

        return out

    def read(
        self, config: dict[str, Any], spec: dict[str, Any]
    ) -> Iterable[dict[str, Any]]:
        """Read ONE named blob, and yield it in the shape the ingest expects.

        **This is the contract, and it was not being met.** The document path in
        `graph/compile_stages.py` does:

            for row in connector.read(config, {object_name, schema_name}):
                source_path = row.get("path")
                text        = row.get("text")

        This method yielded `{key, size_bytes, last_modified, content}` — no
        `path`, no `text` — so even a blob the planner HAD selected would have
        produced an empty string and been written as a "could not be read"
        Document. It also ignored `object_name` as a file and treated it as a
        prefix, streaming the whole container for any single request.

        The blob is written to a temporary file rather than decoded here,
        because the structured converter works on a PATH: that is what OCRs a
        scan, keeps a table bound to its headers, and attaches headings to
        passages so a clause under "4.2 Exclusions" cannot be retrieved as
        though it were coverage. `text` is the plain-decode fallback for a
        deployment without the converter, matching the files connector.
        """
        import tempfile

        # Previous call's download is safe to remove now: the caller has been
        # through its convert step. Done first so an early return still reaps.
        _reap_temp_files()

        container_name = str(_cfg_get(config, "container")).strip()
        name = str(spec.get("object_name") or "").strip()
        folder = str(spec.get("schema_name") or "").strip()

        if not name:
            # A read with no object is a caller error, not an empty corpus.
            # Yielding nothing here is indistinguishable from "the file is
            # empty", which is the failure this connector already had.
            yield {
                "object_name": "", "path": "", "text": "", "chars": 0,
                "extraction": "no object requested",
                "error": "read() needs an object_name; it reads one blob, not a container.",
            }
            return

        # `(root)` is the discovery placeholder for "no folder", not a path.
        key = name if folder in ("", "(root)") else f"{folder.rstrip('/')}/{name}"

        service = self._client(config)
        container_client = service.get_container_client(container_name)
        blob_client = container_client.get_blob_client(key)

        try:
            props = blob_client.get_blob_properties()
            size = int(props.size or 0)
            if size > MAX_BYTES:
                yield {
                    "object_name": name, "path": "", "text": "", "chars": 0,
                    "extraction": "oversize",
                    "error": (
                        f"{size // 1024 // 1024} MB exceeds the "
                        f"{MAX_BYTES // 1024 // 1024} MB read cap"
                    ),
                }
                return
            payload = blob_client.download_blob().readall()
        except Exception as exc:  # noqa: BLE001
            # Named, never swallowed: a compile that quietly skips a document
            # the plan promised reads as success.
            yield {
                "object_name": name, "path": "", "text": "", "chars": 0,
                "extraction": "failed",
                "error": f"{type(exc).__name__} reading {key!r}: {exc}",
            }
            return

        suffix = ("." + name.rsplit(".", 1)[-1].lower()) if "." in name else ""
        tmp = tempfile.NamedTemporaryFile(suffix=suffix, delete=False)
        tmp.write(payload)
        tmp.close()
        # HANDED TO THE CALLER, NOT CLEANED UP HERE. See `_reap_temp_files`.
        _PENDING_TEMP.append(tmp.name)

        # NO ENCODING FALLBACK — the same rule files.py states and for the same
        # reason: "turning bytes into characters that were never characters
        # produces confident nonsense."
        #
        # This decoded every payload, falling back to cp1252 when UTF-8 failed.
        # cp1252 maps almost every byte, so it never raised — it just succeeded
        # on a PDF and returned its container syntax as prose. Three policy PDFs
        # were ingested as `%PDF-1.4 %Œ·ž ReportLab Generated PDF document...`,
        # 19,414 "characters" that are the file's byte count, and written into
        # the bundle as the document's text.
        #
        # Only genuinely textual formats are decoded. For everything else the
        # converter is the ONLY source of text, which is what it is for.
        ext = suffix
        text = ""
        note = "downloaded"
        if ext in TEXT_EXTS:
            try:
                text = payload.decode("utf-8", errors="strict")
                note = "utf-8"
            except UnicodeDecodeError as exc:
                note = f"not valid UTF-8 ({exc.reason})"

        yield {
            "object_name": name,
            "path": tmp.name,
            "text": text,
            "chars": len(text),
            "extraction": note,
            "size_bytes": size,
            # Reported, and routinely cleared: the connector says what IT could
            # extract, and for a PDF that is nothing. `compile_stages` resets
            # `failure` when the converter succeeds, so this is a fallback
            # diagnosis rather than a verdict.
            "error": None if text.strip() else "no text layer; the converter reads this format",
        }

    def health(self, config: dict[str, Any]) -> HealthResult:
        """Measure Azure Blob container response latency."""
        start = time.perf_counter()
        test_res = self.test(config)
        latency = (time.perf_counter() - start) * 1000.0
        return HealthResult(
            reachable=test_res.ok,
            latency_ms=round(latency, 2),
            detail=test_res.detail,
        )

    def generate_grant_script(self, config: dict[str, Any]) -> str:
        """Generate Azure RBAC role assignment command."""
        account = str(_cfg_get(config, "account_name", "<storage-account>"))
        container = str(_cfg_get(config, "container", "<container>"))
        return f"""# Azure CLI command to grant read-only access (Storage Blob Data Reader):
az role assignment create \\
    --role "Storage Blob Data Reader" \\
    --assignee "<MANAGED_IDENTITY_OR_USER_PRINCIPAL_ID>" \\
    --scope "/subscriptions/<SUBSCRIPTION_ID>/resourceGroups/<RESOURCE_GROUP>/providers/Microsoft.Storage/storageAccounts/{account}/blobServices/default/containers/{container}"
"""
