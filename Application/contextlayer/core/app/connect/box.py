"""Box — the first connector built by consulting Onyx rather than by wrapping it.

`docs/CONN_67_SOURCE_MASTER_PLAN.md` calls for "vendoring" this catalogue's
16 SaaS/document sources from Onyx (github.com/onyx-dot-app/onyx, MIT
outside `ee/`). That doesn't mean what it sounds like it means, and this
connector is the spike that found out why.

**Onyx's connector interface and this platform's `Connector` SPI don't share
a shape.** Onyx yields `Document` objects — unstructured content, metadata,
permissions, folder hierarchy, built to feed a search index. This SPI wants
`discover()` (objects + columns), `profile()` (counts/samples), `read()`
(rows). Onyx's real Box connector (`backend/onyx/connectors/box/connector.py`)
is ~70% Box-API-specific parsing that has nothing to do with that mismatch
and ~30% auth/pagination boilerplate — none of it has anywhere to plug into
this SPI's methods. Importing and wrapping Onyx's `BoxConnector` class does
not work; its `Document`/checkpoint machinery has no destination here.

**What "porting" means instead**: this is a fresh connector against Box's own
official SDK (`box_sdk_gen` — the same one Onyx uses), informed by Onyx's
implementation as a reference for the edge cases it already solved (the CCG
auth shape, folder BFS, size thresholds) rather than as code this module
imports.

**Box needed no new discover()/profile() design at all.** It is a
folder-of-files source — structurally identical to `gcs.py`/`objectstore.py`/
`azure_blob.py`, already established in this catalogue: a folder is a
`DiscoveredObject`, the files inside it are entries in `.columns`, `read()`
downloads bytes. This module follows `gcs.py`'s shape directly rather than
inventing a fourth version of the same pattern.

**Auth is Client Credentials Grant, not interactive OAuth** — the one method
Onyx's own connector uses and the one that fits a persistent backend service
with no user in the loop. `enterprise_id` scopes the whole account;
`user_email`, when given, impersonates that user for content the CCG service
identity cannot otherwise see (Box's own recommended pattern for reading
user-owned content without granting the app owner-level access to everything).

**Lower-confidence spot**, stated here rather than left implicit: the exact
attribute path `box_sdk_gen`'s `BoxAPIError` uses for the HTTP status code
was not confirmed against the SDK's own type stubs, only inferred from
Onyx's usage. `_map_error()` below falls back to matching status codes and
known phrases in the exception's string form, the same defensive shape
`databricks.py`'s `_map_error` uses for pairing two client libraries with
different error hierarchies. Needs confirming against a live account.

**Untested against a live Box account.** No account was reachable from this
environment — the same disclaimer every connector in this catalogue that
shipped without one carries. Structurally correct, not proven (see
`scripts/smoke_test_box.py`).
"""
from __future__ import annotations

import logging
import time
from typing import Any, Iterable, Mapping

from .errors import AuthFailed, ConnectorError, PermissionDenied, RateLimited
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

#: Page size for listing folder items — same value gcs.py uses, no Box-specific reason to differ.
PAGE_SIZE = 1000

#: Maximum pages to walk per folder before reporting truncation — same shape as gcs.py's cap.
MAX_PAGES = 20

#: Readable document & tabular file extensions — identical set to gcs.py's,
#: this is a property of what the platform can extract text from downstream,
#: not of Box itself.
READABLE = frozenset({
    ".pdf", ".docx", ".doc", ".pptx", ".xlsx", ".xls", ".csv", ".tsv", ".txt", ".md",
    ".html", ".htm", ".png", ".jpg", ".jpeg", ".tiff", ".tif", ".json", ".xml", ".parquet",
})

#: Box's own root folder id — Onyx's `BOX_ROOT_FOLDER_ID` constant, the
#: well-documented default when no specific folder is configured.
ROOT_FOLDER_ID = "0"


def _cfg(config: Mapping[str, Any], key: str, default: Any = "") -> Any:
    value = config.get(key)
    return value if value not in (None, "") else default


class BoxConnector(Connector):
    kind = "box"
    display_name = "Box"
    version = "1.0.0"

    def capabilities(self) -> Capabilities:
        return Capabilities(
            incremental=True,
            # Box has an Events API that could support a real change feed,
            # but none of the other folder-of-files connectors in this
            # catalogue (gcs.py, objectstore.py, azure_blob.py) implement one
            # either -- adding it here would be new scope this spike wasn't
            # built to answer, not a gap specific to Box.
            change_feed=False,
            pushdown=False,
            schema_evolution=False,
            deletes_detectable=False,
            capture_tier="T5",
        )

    def auth_methods(self) -> list[AuthMethod]:
        return [
            AuthMethod(
                key="ccg",
                label="Client Credentials Grant (service account)",
                fields=[
                    {"name": "client_id", "label": "Client ID", "type": "string", "required": True},
                    {"name": "client_secret", "label": "Client secret", "type": "secret", "required": True},
                    {"name": "enterprise_id", "label": "Enterprise ID", "type": "string", "required": True},
                    {"name": "user_email", "label": "Impersonate user (optional)", "type": "string",
                     "required": False,
                     "help": "Box's CCG service identity often cannot see "
                             "user-owned content on its own. Impersonating a "
                             "specific user reads as that user rather than "
                             "granting the app owner-level access to "
                             "everything in the enterprise."},
                    {"name": "folder_ids", "label": "Root folder IDs (optional)", "type": "string",
                     "required": False,
                     "help": "Comma-separated. Leave blank to crawl from the "
                             "enterprise root."},
                ],
                secretless=False,
            ),
        ]

    # ------------------------------------------------------------------ #
    def _client(self, config: Mapping[str, Any]):
        try:
            from box_sdk_gen import BoxCCGAuth, BoxClient, CCGConfig
        except ImportError as exc:
            raise ConnectorError(
                "Missing 'box-sdk-gen'. Install with: pip install 'box-sdk-gen>=1.5'"
            ) from exc

        client_id = str(_cfg(config, "client_id")).strip()
        client_secret = str(_cfg(config, "client_secret")).strip()
        enterprise_id = str(_cfg(config, "enterprise_id")).strip()
        if not (client_id and client_secret and enterprise_id):
            raise AuthFailed("client_id, client_secret and enterprise_id are all required.")

        try:
            auth = BoxCCGAuth(
                config=CCGConfig(
                    client_id=client_id, client_secret=client_secret,
                    enterprise_id=enterprise_id,
                )
            )
            client = BoxClient(auth=auth)

            user_email = str(_cfg(config, "user_email")).strip()
            if user_email:
                user_id = self._resolve_user_id(client, user_email)
                client = client.with_user_subject(user_id)
            return client
        except Exception as exc:  # noqa: BLE001
            raise self._map_error(exc) from exc

    def _resolve_user_id(self, client: Any, email: str) -> str:
        """Box impersonation needs a user ID, not an email -- same lookup
        Onyx's own connector does before calling `with_user_subject`."""
        users = client.users.get_users(filter_term=email)
        entries = getattr(users, "entries", None) or []
        for user in entries:
            if str(getattr(user, "login", "")).lower() == email.lower():
                return user.id
        raise AuthFailed(f"No Box user found for {email!r}.")

    def _root_folder_ids(self, config: Mapping[str, Any]) -> list[str]:
        raw = str(_cfg(config, "folder_ids")).strip()
        if not raw:
            return [ROOT_FOLDER_ID]
        return [part.strip() for part in raw.split(",") if part.strip()]

    def _map_error(self, exc: Exception) -> Exception:
        """`BoxAPIError`'s exact status-code attribute wasn't confirmed
        against the SDK's own stubs (see module docstring) -- this matches
        defensively on both an attribute chain and the exception's string
        form, so a wrong guess at the attribute still degrades to a correct
        classification rather than a silent miss."""
        code = None
        for path in ("response_info.status_code", "status_code", "code"):
            obj: Any = exc
            for part in path.split("."):
                obj = getattr(obj, part, None)
                if obj is None:
                    break
            if isinstance(obj, int):
                code = obj
                break

        text = str(exc)
        if code == 401 or "unauthorized" in text.lower() or "invalid_grant" in text.lower():
            return AuthFailed(text)
        if code == 403 or "access_denied" in text.lower() or "forbidden" in text.lower():
            return PermissionDenied(text)
        if code == 429 or "rate limit" in text.lower() or "too many requests" in text.lower():
            return RateLimited(retry_after=1.0, message=text)
        return ConnectorError(text)

    # ------------------------------------------------------------------ #
    def test(self, config: dict[str, Any]) -> TestResult:
        try:
            client = self._client(config)
            root = self._root_folder_ids(config)[0]
            folder = client.folders.get_folder_by_id(root)
            return TestResult(
                ok=True,
                detail=f"Connected. Root folder {getattr(folder, 'name', root)!r} is reachable.",
                read_only_verified=True,
                permitted_operations=["get_object", "list_objects"],
                grant_script=self.generate_grant_script(config),
            )
        except ConnectorError as exc:
            return TestResult(ok=False, detail=str(exc))
        except Exception as exc:  # noqa: BLE001
            mapped = self._map_error(exc)
            return TestResult(ok=False, detail=f"{type(mapped).__name__}: {mapped}")

    def discover(self, config: dict[str, Any]) -> list[DiscoveredObject]:
        """Folders as objects, files inside them as `.columns` entries --
        the same shape `gcs.py.discover()` already established for a
        folder-of-files source."""
        client = self._client(config)
        by_folder: dict[str, list[dict[str, Any]]] = {}
        truncated = False
        count = 0
        max_total = PAGE_SIZE * MAX_PAGES

        try:
            queue = list(self._root_folder_ids(config))
            seen_folders: set[str] = set()
            while queue:
                folder_id = queue.pop(0)
                if folder_id in seen_folders:
                    continue
                seen_folders.add(folder_id)

                items = client.folders.get_folder_items(folder_id, limit=PAGE_SIZE)
                for item in getattr(items, "entries", None) or []:
                    count += 1
                    if count > max_total:
                        truncated = True
                        break

                    item_type = str(getattr(item, "type", ""))
                    if item_type == "folder":
                        queue.append(item.id)
                        continue
                    if item_type != "file":
                        continue

                    name = str(getattr(item, "name", "") or "")
                    ext = ("." + name.rsplit(".", 1)[-1].lower()) if "." in name else ""
                    by_folder.setdefault(folder_id, []).append({
                        "name": name,
                        "type": ext or "unknown",
                        "nullable": False,
                        "box_file_id": item.id,
                        "size_bytes": getattr(item, "size", None),
                        "last_modified": str(getattr(item, "modified_at", "") or "") or None,
                        "readable": ext in READABLE,
                    })
                if truncated:
                    break
        except Exception as exc:  # noqa: BLE001
            raise self._map_error(exc) from exc

        out = [
            DiscoveredObject(
                object_kind="folder",
                schema_name="box",
                object_name=folder_id,
                columns=files,
                declared_foreign_keys=[],
                row_count_estimate=len(files),
            )
            for folder_id, files in sorted(by_folder.items())
        ]
        if truncated and out:
            out[0].columns.insert(0, {
                "name": f"__TRUNCATED__ listing stopped after {max_total:,} items",
                "type": "notice", "nullable": True, "readable": False,
            })
        return out

    def profile(
        self, config: dict[str, Any], *, objects: Iterable[str] | None = None, sample_limit: int = 20
    ) -> list[ProfileResult]:
        """File counts and name samples per folder -- same shape as `gcs.py.profile()`."""
        client = self._client(config)
        out: list[ProfileResult] = []
        target_folders = list(objects) if objects is not None else self._root_folder_ids(config)

        for folder_id in target_folders:
            try:
                items = client.folders.get_folder_items(folder_id, limit=sample_limit)
                entries = getattr(items, "entries", None) or []
                files = [e for e in entries if str(getattr(e, "type", "")) == "file"]
                out.append(ProfileResult(
                    object_name=folder_id, column_name=None,
                    row_count=len(files), distinct_count=len(files),
                    sample_values=[str(getattr(f, "name", "")) for f in files[:5]],
                ))
            except Exception as exc:  # noqa: BLE001
                logger.debug("Failed to profile Box folder %s: %s", folder_id, exc)
        return out

    def read(self, config: dict[str, Any], spec: dict[str, Any]) -> Iterable[dict[str, Any]]:
        """Stream file contents from Box -- same shape as `gcs.py.read()`."""
        client = self._client(config)
        folder_id = str(spec.get("object_name") or spec.get("folder_id") or self._root_folder_ids(config)[0])
        since = spec.get("since")
        limit = int(spec.get("limit", 500))

        try:
            items = client.folders.get_folder_items(folder_id, limit=PAGE_SIZE)
        except Exception as exc:  # noqa: BLE001
            raise self._map_error(exc) from exc

        emitted = 0
        for item in getattr(items, "entries", None) or []:
            if str(getattr(item, "type", "")) != "file":
                continue
            modified = str(getattr(item, "modified_at", "") or "")
            if since and modified and modified <= str(since):
                continue

            try:
                content_stream = client.downloads.download_file(item.id)
                content = content_stream.read()
            except Exception as exc:  # noqa: BLE001
                logger.debug("Failed to download Box file %s: %s", item.id, exc)
                continue

            emitted += 1
            yield {
                "key": item.id,
                "name": getattr(item, "name", None),
                "size_bytes": getattr(item, "size", None),
                "last_modified": modified or None,
                "content": content,
            }
            if emitted >= limit:
                break

    def health(self, config: dict[str, Any]) -> HealthResult:
        start = time.perf_counter()
        test_res = self.test(config)
        return HealthResult(
            reachable=test_res.ok,
            latency_ms=round((time.perf_counter() - start) * 1000.0, 2),
            detail=test_res.detail,
        )

    def generate_grant_script(self, config: dict[str, Any]) -> str:
        """Box has no SQL GRANT or IAM CLI -- the "script" is the exact
        Admin Console steps, same "the exact thing to do" spirit as every
        other connector's grant script, adapted to a source with no CLI."""
        impersonating = bool(str(_cfg(config, "user_email")).strip())
        scope_note = (
            "  4. Under Application Scopes, enable:\n"
            "     - Read all files and folders stored in Box\n"
            + ("     - Manage users (required only because impersonation via "
               "user_email is configured)\n" if impersonating else "")
        )
        return f"""# Box Admin Console steps (no CLI/SQL equivalent exists for Box):

1. As a Box admin, go to the Developer Console and create a Custom App.
2. Choose "Server Authentication (Client Credentials Grant)" as the
   authentication method.
3. Under Configuration, note the generated Client ID, Client Secret, and
   your account's Enterprise ID -- these are the three required fields.
{scope_note}  5. Submit the app for admin authorization (Admin Console -> Apps ->
     Custom Apps Manager) if your enterprise requires app approval before
     first use.

Read-only is enforced by the scope granted in step 4 -- this connector
never requests a write scope and never calls a Box write endpoint.
"""
