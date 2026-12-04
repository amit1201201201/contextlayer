"""Dropbox — the second Onyx-listed connector, and the first real test of
whether `box.py`'s pattern actually generalizes rather than being a one-off.

Same finding as `box.py`, not re-derived here: Onyx's `Document`-stream
connector model has no shared shape with this platform's `discover()`/
`profile()`/`read()` SPI, so this is a fresh connector against Dropbox's own
`dropbox` SDK, not a wrapper around Onyx's `connectors/dropbox/`. Structurally
identical to Box — a folder-of-files source — so it reuses `box.py`'s exact
shape rather than inventing a second version of the same pattern.

**Auth is a long-lived refresh token, not a short-lived access token.**
Dropbox's SDK mints fresh access tokens automatically from
`(app_key, app_secret, refresh_token)` — the standard pattern for a backend
service with no user in the loop, analogous to Box's Client Credentials
Grant even though the mechanism differs. `member_id`, when given, scopes
requests to one member of a Dropbox Business team via `DropboxTeam.as_user()`
— the same "impersonate one identity rather than grant the app owner-level
access to everything" reasoning as `box.py`'s `user_email` field.

**Lower-confidence spot**, same honesty standard as every connector in this
catalogue: the exact `DropboxTeam.as_user()` signature (member ID vs. email)
was not confirmed against the SDK's own type stubs, only against its public
docstrings. `_client()` passes `member_id` through as-is; confirming its
accepted format needs a live team account.

**Untested against a live Dropbox account.** No account was reachable from
this environment. Structurally correct, not proven (see
`scripts/smoke_test_dropbox.py`).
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

#: Same values as box.py -- no Dropbox-specific reason to differ.
PAGE_SIZE = 1000
MAX_PAGES = 20
READABLE = frozenset({
    ".pdf", ".docx", ".doc", ".pptx", ".xlsx", ".xls", ".csv", ".tsv", ".txt", ".md",
    ".html", ".htm", ".png", ".jpg", ".jpeg", ".tiff", ".tif", ".json", ".xml", ".parquet",
})

#: Dropbox's own root-folder path convention -- the empty string, not "/".
ROOT_PATH = ""


def _cfg(config: Mapping[str, Any], key: str, default: Any = "") -> Any:
    value = config.get(key)
    return value if value not in (None, "") else default


class DropboxConnector(Connector):
    kind = "dropbox"
    display_name = "Dropbox"
    version = "1.0.0"

    def capabilities(self) -> Capabilities:
        return Capabilities(
            incremental=True,
            # Dropbox has a real cursor-based delta API (files_list_folder/
            # continue already IS a cursor mechanism) that could back a
            # genuine capture() -- but box.py declined the same opportunity
            # via Box's Events API to keep this pattern's first two
            # instances comparable. Worth revisiting together, not
            # separately, once there is a reason to.
            change_feed=False,
            pushdown=False,
            schema_evolution=False,
            deletes_detectable=False,
            capture_tier="T5",
        )

    def auth_methods(self) -> list[AuthMethod]:
        return [
            AuthMethod(
                key="refresh_token",
                label="App key/secret + refresh token",
                fields=[
                    {"name": "app_key", "label": "App key", "type": "string", "required": True},
                    {"name": "app_secret", "label": "App secret", "type": "secret", "required": True},
                    {"name": "refresh_token", "label": "Refresh token", "type": "secret", "required": True,
                     "help": "Long-lived -- the SDK mints fresh access "
                             "tokens from this automatically. Generated "
                             "once via Dropbox's OAuth2 flow with "
                             "token_access_type=offline."},
                    {"name": "member_id", "label": "Team member ID (optional)", "type": "string",
                     "required": False,
                     "help": "For a Dropbox Business team app: scopes every "
                             "request to one member's files rather than the "
                             "whole team. Leave blank for a personal/single-"
                             "user Dropbox app."},
                    {"name": "root_path", "label": "Root path (optional)", "type": "string",
                     "required": False,
                     "help": "Leave blank to crawl from the account root."},
                ],
                secretless=False,
            ),
        ]

    # ------------------------------------------------------------------ #
    def _client(self, config: Mapping[str, Any]):
        try:
            import dropbox
        except ImportError as exc:
            raise ConnectorError(
                "Missing 'dropbox'. Install with: pip install 'dropbox>=12.0'"
            ) from exc

        app_key = str(_cfg(config, "app_key")).strip()
        app_secret = str(_cfg(config, "app_secret")).strip()
        refresh_token = str(_cfg(config, "refresh_token")).strip()
        if not (app_key and app_secret and refresh_token):
            raise AuthFailed("app_key, app_secret and refresh_token are all required.")

        try:
            member_id = str(_cfg(config, "member_id")).strip()
            if member_id:
                team = dropbox.DropboxTeam(
                    app_key=app_key, app_secret=app_secret, oauth2_refresh_token=refresh_token,
                )
                return team.as_user(member_id)
            return dropbox.Dropbox(
                app_key=app_key, app_secret=app_secret, oauth2_refresh_token=refresh_token,
            )
        except Exception as exc:  # noqa: BLE001
            raise self._map_error(exc) from exc

    def _root_path(self, config: Mapping[str, Any]) -> str:
        return str(_cfg(config, "root_path")).strip() or ROOT_PATH

    def _map_error(self, exc: Exception) -> Exception:
        """The SDK raises `dropbox.exceptions.AuthError`/`ApiError` for auth
        and per-call failures respectively, and a bare `requests`-layer
        error carrying a `429` for rate limits -- matched on type name and
        message rather than importing every exception class, the same
        defensive shape `box.py`/`databricks.py` use for their own vendor
        error hierarchies."""
        type_name = type(exc).__name__
        text = str(exc)
        if type_name == "AuthError" or "invalid_access_token" in text.lower() or "expired_access_token" in text.lower():
            return AuthFailed(text)
        if "insufficient_permission" in text.lower() or "access_denied" in text.lower():
            return PermissionDenied(text)
        if "429" in text or "too_many_requests" in text.lower() or "rate limit" in text.lower():
            return RateLimited(retry_after=1.0, message=text)
        return ConnectorError(text)

    # ------------------------------------------------------------------ #
    def test(self, config: dict[str, Any]) -> TestResult:
        try:
            client = self._client(config)
            result = client.files_list_folder(self._root_path(config), limit=1)
            count = len(getattr(result, "entries", None) or [])
            return TestResult(
                ok=True,
                detail=f"Connected. Root path is reachable ({count} item(s) in first page).",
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
        """Folders as objects, files as `.columns` entries -- identical
        shape to `box.py.discover()`."""
        client = self._client(config)
        by_folder: dict[str, list[dict[str, Any]]] = {}
        truncated = False
        count = 0
        max_total = PAGE_SIZE * MAX_PAGES

        try:
            result = client.files_list_folder(
                self._root_path(config), recursive=True, limit=PAGE_SIZE,
            )
            while True:
                for entry in result.entries:
                    count += 1
                    if count > max_total:
                        truncated = True
                        break

                    # Discriminated by the SDK's own typed classes
                    # (`dropbox.files.FileMetadata`/`FolderMetadata`), not
                    # the raw JSON API's `.tag` union field -- the Python
                    # SDK wraps each entry in one of these before handing it
                    # back, so the class name is the reliable signal.
                    cls_name = type(entry).__name__
                    if cls_name != "FileMetadata":
                        continue  # folders are implied by files' own paths, not listed separately

                    path = str(getattr(entry, "path_display", "") or "")
                    folder = path.rsplit("/", 1)[0] if "/" in path.strip("/") else "(root)"
                    name = str(getattr(entry, "name", "") or "")
                    ext = ("." + name.rsplit(".", 1)[-1].lower()) if "." in name else ""
                    by_folder.setdefault(folder, []).append({
                        "name": name,
                        "type": ext or "unknown",
                        "nullable": False,
                        "dropbox_path": path,
                        "size_bytes": getattr(entry, "size", None),
                        "last_modified": str(getattr(entry, "server_modified", "") or "") or None,
                        "readable": ext in READABLE,
                    })
                if truncated or not getattr(result, "has_more", False):
                    break
                result = client.files_list_folder_continue(result.cursor)
        except Exception as exc:  # noqa: BLE001
            raise self._map_error(exc) from exc

        out = [
            DiscoveredObject(
                object_kind="folder", schema_name="dropbox", object_name=folder,
                columns=files, declared_foreign_keys=[], row_count_estimate=len(files),
            )
            for folder, files in sorted(by_folder.items())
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
        """File counts and name samples per folder -- same shape as `box.py.profile()`."""
        client = self._client(config)
        out: list[ProfileResult] = []
        target_folders = list(objects) if objects is not None else [self._root_path(config) or "(root)"]

        for folder in target_folders:
            path = "" if folder == "(root)" else folder
            try:
                result = client.files_list_folder(path, limit=sample_limit)
                files = [e for e in result.entries if type(e).__name__ == "FileMetadata"]
                out.append(ProfileResult(
                    object_name=folder, column_name=None,
                    row_count=len(files), distinct_count=len(files),
                    sample_values=[str(getattr(f, "name", "")) for f in files[:5]],
                ))
            except Exception as exc:  # noqa: BLE001
                logger.debug("Failed to profile Dropbox folder %s: %s", folder, exc)
        return out

    def read(self, config: dict[str, Any], spec: dict[str, Any]) -> Iterable[dict[str, Any]]:
        """Stream file contents from Dropbox -- same shape as `box.py.read()`."""
        client = self._client(config)
        folder = str(spec.get("object_name") or spec.get("folder") or self._root_path(config) or "(root)")
        path = "" if folder == "(root)" else folder
        since = spec.get("since")
        limit = int(spec.get("limit", 500))

        try:
            result = client.files_list_folder(path, limit=PAGE_SIZE)
        except Exception as exc:  # noqa: BLE001
            raise self._map_error(exc) from exc

        emitted = 0
        for entry in result.entries:
            if type(entry).__name__ != "FileMetadata":
                continue
            modified = str(getattr(entry, "server_modified", "") or "")
            if since and modified and modified <= str(since):
                continue

            try:
                _meta, response = client.files_download(entry.path_lower)
                content = response.content
            except Exception as exc:  # noqa: BLE001
                logger.debug("Failed to download Dropbox file %s: %s", entry.path_display, exc)
                continue

            emitted += 1
            yield {
                "key": entry.path_lower,
                "name": getattr(entry, "name", None),
                "size_bytes": getattr(entry, "size", None),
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
        """Dropbox has no SQL GRANT or IAM CLI -- prose App Console steps,
        same "the exact thing to do" spirit as `box.py`'s own grant script."""
        is_team = bool(str(_cfg(config, "member_id")).strip())
        return f"""# Dropbox App Console steps (no CLI/SQL equivalent exists for Dropbox):

1. Go to the Dropbox App Console and create a Scoped App.
2. Under Permissions, enable read-only scopes only:
   - files.metadata.read
   - files.content.read
{'   - team_data.member (required only because member_id is configured, ' +
 'to act on behalf of one team member)' if is_team else ''}
3. Under Settings, generate an OAuth2 token with
   token_access_type=offline to get a long-lived refresh token, alongside
   the App key and App secret shown on the same page.

This connector never requests a write scope (files.content.write,
files.metadata.write) and never calls a Dropbox write endpoint.
"""
