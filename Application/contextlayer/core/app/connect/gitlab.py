"""GitLab code repository & DevSecOps connector.

Connects to GitLab.com (SaaS) or Self-Managed GitLab instances (CE/EE). Discovers projects,
streams issues, merge requests (MRs), discussion threads, and documentation/code files with
watermarks, line permalinks, and automatic rate-limit backoff.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Iterable, Mapping
from urllib.parse import quote_plus

import httpx

from .errors import AuthFailed, ConnectorError, RateLimited, Unreachable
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

DEFAULT_API_URL = "https://gitlab.com/api/v4"
DEFAULT_PAGE_SIZE = 100
MAX_DISCOVERY_PAGES = 10
DEFAULT_EXTENSIONS = ".md,.rst,.txt,.py,.ts,.tsx,.js,.json,.yaml,.yml,.go,.java,.cpp,.sql,.sh,.rb"
MAX_FILE_SIZE_BYTES = 500_000  # 500 KB limit for inline file reads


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


class GitLabConnector(Connector):
    """Universal GitLab SaaS and Self-Managed Instance Connector."""

    kind = "gitlab"
    display_name = "GitLab"
    version = "1.0.0"
    package_type = "connector"

    def capabilities(self) -> Capabilities:
        return Capabilities(
            incremental=True,
            change_feed=True,
            pushdown=False,
            schema_evolution=False,
            deletes_detectable=False,
            capture_tier="T4",
        )

    def auth_methods(self) -> list[AuthMethod]:
        common_fields = [
            {
                "name": "api_url",
                "label": "API Base URL (Leave default for gitlab.com)",
                "type": "string",
                "default": DEFAULT_API_URL,
                "required": False,
                "placeholder": "https://gitlab.com/api/v4 or https://gitlab.company.internal/api/v4",
            },
            {
                "name": "group_path",
                "label": "Group / Subgroup Path Filter (Optional)",
                "type": "string",
                "required": False,
                "placeholder": "my-org or my-org/subgroup",
            },
            {
                "name": "projects_filter",
                "label": "Project Whitelist (Comma-separated project IDs or paths)",
                "type": "string",
                "required": False,
                "placeholder": "group/project-a, group/project-b or 1234567, 8901234",
            },
            {
                "name": "include_issues",
                "label": "Ingest Issues & Discussion Notes",
                "type": "boolean",
                "default": True,
            },
            {
                "name": "include_merge_requests",
                "label": "Ingest Merge Requests & Reviews",
                "type": "boolean",
                "default": True,
            },
            {
                "name": "include_code_files",
                "label": "Ingest Repository Documentation & Code Files",
                "type": "boolean",
                "default": True,
            },
            {
                "name": "file_extensions",
                "label": "Target File Extensions (Comma-separated)",
                "type": "string",
                "default": DEFAULT_EXTENSIONS,
                "required": False,
            },
        ]

        return [
            AuthMethod(
                key="personal_access_token",
                label="Personal / Project / Group Access Token (PAT)",
                fields=[
                    {
                        "name": "token",
                        "label": "GitLab Access Token (glpat-...)",
                        "type": "password",
                        "required": True,
                        "placeholder": "glpat-xxxxxxxxxxxxxxxxxxxx",
                    },
                    *common_fields,
                ],
            ),
            AuthMethod(
                key="oauth2",
                label="GitLab OAuth2 App / Bearer Token",
                fields=[
                    {
                        "name": "access_token",
                        "label": "OAuth2 Bearer Token",
                        "type": "password",
                        "required": True,
                    },
                    *common_fields,
                ],
            ),
        ]

    def _build_client_and_headers(self, config: Mapping[str, Any]) -> tuple[str, dict[str, str]]:
        """Construct base API URL and standard authentication headers."""
        raw_url = str(_cfg_get(config, "api_url", DEFAULT_API_URL)).strip().rstrip("/")
        if not raw_url:
            raw_url = DEFAULT_API_URL
        if not raw_url.endswith("/api/v4"):
            if "/api/" not in raw_url:
                raw_url = f"{raw_url}/api/v4"

        auth_method = _cfg_get(config, "auth_method", "personal_access_token")
        headers = {
            "Accept": "application/json",
            "User-Agent": "ContextHelix-Connector/1.0",
        }

        if auth_method == "oauth2":
            token = _cfg_get(config, "access_token", "")
            if not token:
                token = _cfg_get(config, "token", "")
            if not token:
                raise AuthFailed("GitLab OAuth2 access_token is required.")
            headers["Authorization"] = f"Bearer {token}"
        else:
            token = _cfg_get(config, "token", "")
            if not token:
                raise AuthFailed("GitLab Access Token (glpat-...) is required.")
            headers["PRIVATE-TOKEN"] = str(token).strip()

        return raw_url, headers

    def _request_with_backoff(
        self,
        client: httpx.Client,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        params: dict[str, Any] | None = None,
        max_retries: int = 3,
    ) -> httpx.Response:
        """Execute HTTP request with automated rate-limit exponential backoff."""
        for attempt in range(max_retries + 1):
            try:
                resp = client.request(method, url, headers=headers, params=params, timeout=30.0)
            except httpx.RequestError as exc:
                if attempt >= max_retries:
                    raise Unreachable(f"Failed to connect to GitLab API at {url}: {exc}") from exc
                time.sleep(1.0 * (2**attempt))
                continue

            if resp.status_code == 401:
                raise AuthFailed("GitLab authentication failed: Invalid or expired access token.")
            if resp.status_code == 403:
                # Check for rate-limiting or permission refusal
                if "rate limit" in resp.text.lower():
                    retry_after = resp.headers.get("Retry-After")
                    reset_time = resp.headers.get("RateLimit-Reset")
                    wait_sec = float(retry_after) if retry_after else (float(reset_time) - time.time() if reset_time else 60.0)
                    wait_sec = max(1.0, min(wait_sec, 120.0))
                    if attempt < max_retries:
                        logger.warning("GitLab rate limit encountered, backing off for %.1f seconds", wait_sec)
                        time.sleep(wait_sec)
                        continue
                    raise RateLimited(f"GitLab API rate limit exceeded: {resp.text}")
                raise AuthFailed(f"GitLab access forbidden (403): {resp.text}")

            if resp.status_code == 429:
                retry_after = resp.headers.get("Retry-After")
                wait_sec = float(retry_after) if retry_after else 2.0 * (2**attempt)
                wait_sec = max(1.0, min(wait_sec, 60.0))
                if attempt < max_retries:
                    logger.warning("GitLab HTTP 429 rate limit hit, backing off for %.1f seconds", wait_sec)
                    time.sleep(wait_sec)
                    continue
                raise RateLimited("GitLab API rate limit exceeded (HTTP 429).")

            if resp.status_code >= 500:
                if attempt < max_retries:
                    time.sleep(1.5 * (2**attempt))
                    continue
                raise ConnectorError(f"GitLab server error {resp.status_code}: {resp.text}")

            return resp

        raise ConnectorError(f"Exceeded max retries for GitLab request to {url}")

    def test(self, config: Mapping[str, Any]) -> TestResult:
        """Validate credentials and test connection to GitLab instance."""
        try:
            base_url, headers = self._build_client_and_headers(config)
        except Exception as exc:
            return TestResult(ok=False, detail=str(exc))

        try:
            with httpx.Client() as client:
                user_resp = self._request_with_backoff(client, "GET", f"{base_url}/user", headers=headers)
                if user_resp.status_code != 200:
                    return TestResult(
                        ok=False,
                        detail=f"GitLab /user endpoint returned status {user_resp.status_code}: {user_resp.text}",
                    )
                user_data = user_resp.json()
                username = user_data.get("username", "unknown")
                name = user_data.get("name", username)

                # Fetch instance version
                version_str = "GitLab SaaS"
                try:
                    ver_resp = self._request_with_backoff(client, "GET", f"{base_url}/version", headers=headers)
                    if ver_resp.status_code == 200:
                        ver_data = ver_resp.json()
                        version_str = f"GitLab v{ver_data.get('version', 'unknown')} ({ver_data.get('revision', '')})"
                except Exception:
                    pass

                return TestResult(
                    ok=True,
                    detail=f"Connected successfully as @{username} ({name}) to {version_str} at {base_url}",
                )
        except AuthFailed as exc:
            return TestResult(ok=False, detail=f"Authentication failed: {exc}")
        except Exception as exc:
            return TestResult(ok=False, detail=f"Connection test failed: {exc}")

    def health(self, config: Mapping[str, Any]) -> HealthResult:
        """Inspect health, token validity, and rate limit status."""
        test_res = self.test(config)
        if not test_res.ok:
            return HealthResult(ok=False, detail=test_res.detail, metrics={})

        try:
            base_url, headers = self._build_client_and_headers(config)
            with httpx.Client() as client:
                resp = self._request_with_backoff(client, "GET", f"{base_url}/user", headers=headers)
                metrics = {
                    "rate_limit_remaining": resp.headers.get("RateLimit-Remaining"),
                    "rate_limit_reset": resp.headers.get("RateLimit-Reset"),
                }
                return HealthResult(ok=True, detail="GitLab API healthy and responsive", metrics=metrics)
        except Exception as exc:
            return HealthResult(ok=False, detail=f"Health check failed: {exc}", metrics={})

    def _get_project_filter_set(self, config: Mapping[str, Any]) -> set[str]:
        """Extract set of project IDs or full path names for filtering."""
        raw = str(_cfg_get(config, "projects_filter", "")).strip()
        if not raw:
            return set()
        return {item.strip().lower() for item in raw.split(",") if item.strip()}

    def discover(self, config: Mapping[str, Any]) -> list[DiscoveredObject]:
        """Enumerate accessible projects / repositories in GitLab."""
        base_url, headers = self._build_client_and_headers(config)
        filter_set = self._get_project_filter_set(config)
        group_path = str(_cfg_get(config, "group_path", "")).strip()

        discovered: list[DiscoveredObject] = []
        page = 1

        with httpx.Client() as client:
            while page <= MAX_DISCOVERY_PAGES:
                if group_path:
                    encoded_group = quote_plus(group_path)
                    url = f"{base_url}/groups/{encoded_group}/projects"
                    params: dict[str, Any] = {
                        "per_page": DEFAULT_PAGE_SIZE,
                        "page": page,
                        "include_subgroups": "true",
                        "order_by": "last_activity_at",
                    }
                else:
                    url = f"{base_url}/projects"
                    params = {
                        "per_page": DEFAULT_PAGE_SIZE,
                        "page": page,
                        "membership": "true",
                        "order_by": "last_activity_at",
                    }

                resp = self._request_with_backoff(client, "GET", url, headers=headers, params=params)
                if resp.status_code != 200:
                    break

                projects = resp.json()
                if not isinstance(projects, list) or not projects:
                    break

                for proj in projects:
                    proj_id = str(proj.get("id"))
                    path_with_namespace = proj.get("path_with_namespace", "").lower()

                    if filter_set:
                        if proj_id not in filter_set and path_with_namespace not in filter_set:
                            continue

                    columns = [
                        {"name": "project_id", "type": "integer", "nullable": False, "value": proj.get("id")},
                        {"name": "path_with_namespace", "type": "string", "nullable": False, "value": proj.get("path_with_namespace")},
                        {"name": "name", "type": "string", "nullable": False, "value": proj.get("name")},
                        {"name": "default_branch", "type": "string", "nullable": False, "value": proj.get("default_branch", "main")},
                        {"name": "visibility", "type": "string", "nullable": False, "value": proj.get("visibility")},
                        {"name": "web_url", "type": "string", "nullable": False, "value": proj.get("web_url")},
                        {"name": "star_count", "type": "integer", "nullable": False, "value": proj.get("star_count", 0)},
                        {"name": "open_issues_count", "type": "integer", "nullable": False, "value": proj.get("open_issues_count", 0)},
                    ]

                    group_name = path_with_namespace.split("/")[0] if "/" in path_with_namespace else "GitLab"

                    discovered.append(
                        DiscoveredObject(
                            object_kind="project",
                            schema_name=group_name,
                            object_name=proj.get("path_with_namespace", f"project-{proj_id}"),
                            columns=columns,
                            declared_foreign_keys=[],
                            row_count_estimate=proj.get("open_issues_count", 0),
                        )
                    )

                next_page = resp.headers.get("X-Next-Page")
                if not next_page:
                    break
                try:
                    page = int(next_page)
                except ValueError:
                    page += 1

        return discovered

    def read(
        self,
        config: Mapping[str, Any],
        spec: Mapping[str, Any] | None = None,
    ) -> Iterable[dict[str, Any]]:
        """Stream issues, MRs, notes, and repository files from selected projects."""
        base_url, headers = self._build_client_and_headers(config)
        spec = spec or {}

        include_issues = bool(_cfg_get(config, "include_issues", True))
        include_mrs = bool(_cfg_get(config, "include_merge_requests", True))
        include_code = bool(_cfg_get(config, "include_code_files", True))
        target_exts = [
            ext.strip().lower()
            for ext in str(_cfg_get(config, "file_extensions", DEFAULT_EXTENSIONS)).split(",")
            if ext.strip()
        ]

        since = spec.get("since") or spec.get("watermark")
        target_objects = set(spec.get("objects", [])) if spec.get("objects") else None

        all_projects = self.discover(config)
        selected_projects = [
            p for p in all_projects
            if not target_objects or p.object_name in target_objects
        ]

        with httpx.Client() as client:
            for proj_obj in selected_projects:
                col_map = {c["name"]: c.get("value") for c in proj_obj.columns}
                proj_id = col_map.get("project_id")
                proj_name = proj_obj.object_name
                default_branch = str(col_map.get("default_branch") or "main")
                proj_web_url = str(col_map.get("web_url") or f"{base_url.replace('/api/v4', '')}/{proj_name}")

                # 1. Ingest Issues & Discussion Notes
                if include_issues:
                    issue_page = 1
                    while issue_page <= 5:
                        params = {"per_page": 50, "page": issue_page, "order_by": "updated_at"}
                        if since:
                            params["updated_after"] = str(since)

                        i_resp = self._request_with_backoff(
                            client, "GET", f"{base_url}/projects/{proj_id}/issues", headers=headers, params=params
                        )
                        if i_resp.status_code != 200:
                            break
                        issues = i_resp.json()
                        if not isinstance(issues, list) or not issues:
                            break

                        for issue in issues:
                            iid = issue.get("iid")
                            issue_web_url = issue.get("web_url") or f"{proj_web_url}/-/issues/{iid}"

                            # Fetch discussion notes
                            comments: list[dict[str, Any]] = []
                            try:
                                n_resp = self._request_with_backoff(
                                    client, "GET", f"{base_url}/projects/{proj_id}/issues/{iid}/notes", headers=headers
                                )
                                if n_resp.status_code == 200:
                                    for note in n_resp.json():
                                        if not note.get("system", False):  # Skip automated system activity
                                            comments.append({
                                                "author": note.get("author", {}).get("username"),
                                                "body": note.get("body"),
                                                "created_at": note.get("created_at"),
                                            })
                            except Exception as note_err:
                                logger.debug("Failed fetching notes for issue %s: %s", iid, note_err)

                            yield {
                                "source_kind": "gitlab_issue",
                                "project": proj_name,
                                "project_id": proj_id,
                                "id": issue.get("id"),
                                "iid": iid,
                                "title": issue.get("title"),
                                "state": issue.get("state"),
                                "author": issue.get("author", {}).get("username"),
                                "labels": issue.get("labels", []),
                                "created_at": issue.get("created_at"),
                                "updated_at": issue.get("updated_at"),
                                "closed_at": issue.get("closed_at"),
                                "web_url": issue_web_url,
                                "description": issue.get("description"),
                                "comments_count": len(comments),
                                "comments": comments,
                            }

                        next_page = i_resp.headers.get("X-Next-Page")
                        if not next_page:
                            break
                        issue_page += 1

                # 2. Ingest Merge Requests & Reviews
                if include_mrs:
                    mr_page = 1
                    while mr_page <= 5:
                        params = {"per_page": 50, "page": mr_page, "order_by": "updated_at"}
                        if since:
                            params["updated_after"] = str(since)

                        mr_resp = self._request_with_backoff(
                            client, "GET", f"{base_url}/projects/{proj_id}/merge_requests", headers=headers, params=params
                        )
                        if mr_resp.status_code != 200:
                            break
                        mrs = mr_resp.json()
                        if not isinstance(mrs, list) or not mrs:
                            break

                        for mr in mrs:
                            iid = mr.get("iid")
                            mr_web_url = mr.get("web_url") or f"{proj_web_url}/-/merge_requests/{iid}"

                            yield {
                                "source_kind": "gitlab_merge_request",
                                "project": proj_name,
                                "project_id": proj_id,
                                "id": mr.get("id"),
                                "iid": iid,
                                "title": mr.get("title"),
                                "state": mr.get("state"),
                                "author": mr.get("author", {}).get("username"),
                                "source_branch": mr.get("source_branch"),
                                "target_branch": mr.get("target_branch"),
                                "created_at": mr.get("created_at"),
                                "updated_at": mr.get("updated_at"),
                                "merged_at": mr.get("merged_at"),
                                "web_url": mr_web_url,
                                "description": mr.get("description"),
                                "draft": mr.get("draft", False),
                            }

                        next_page = mr_resp.headers.get("X-Next-Page")
                        if not next_page:
                            break
                        mr_page += 1

                # 3. Ingest Repository Documentation & Code Files
                if include_code:
                    tree_page = 1
                    file_count = 0
                    while tree_page <= 10 and file_count < 1000:
                        t_resp = self._request_with_backoff(
                            client,
                            "GET",
                            f"{base_url}/projects/{proj_id}/repository/tree",
                            headers=headers,
                            params={"recursive": "true", "per_page": 100, "page": tree_page, "ref": default_branch},
                        )
                        if t_resp.status_code != 200:
                            break
                        tree = t_resp.json()
                        if not isinstance(tree, list) or not tree:
                            break

                        for node in tree:
                            if node.get("type") != "blob":
                                continue
                            file_path = node.get("path", "")
                            if target_exts and not any(file_path.lower().endswith(ext) for ext in target_exts):
                                continue

                            encoded_file_path = quote_plus(file_path)
                            raw_resp = self._request_with_backoff(
                                client,
                                "GET",
                                f"{base_url}/projects/{proj_id}/repository/files/{encoded_file_path}/raw",
                                headers=headers,
                                params={"ref": default_branch},
                            )
                            if raw_resp.status_code == 200:
                                content_bytes = raw_resp.content[:MAX_FILE_SIZE_BYTES]
                                text_content = content_bytes.decode("utf-8", errors="replace")
                                line_count = len(text_content.splitlines())
                                permalink = f"{proj_web_url}/-/blob/{default_branch}/{file_path}#L1-L{max(1, line_count)}"

                                file_count += 1
                                yield {
                                    "source_kind": "gitlab_file",
                                    "project": proj_name,
                                    "project_id": proj_id,
                                    "path": file_path,
                                    "ref": default_branch,
                                    "size_bytes": len(content_bytes),
                                    "line_count": line_count,
                                    "permalink": permalink,
                                    "content": text_content,
                                }

                        next_page = t_resp.headers.get("X-Next-Page")
                        if not next_page:
                            break
                        tree_page += 1

    def profile(
        self,
        config: dict[str, Any],
        *,
        objects: Iterable[str] | None = None,
        sample_limit: int = 20,
    ) -> list[ProfileResult]:
        """Profile issue volume and repository activity in selected projects."""
        discovered = self.discover(config)
        out: list[ProfileResult] = []
        target_objects = set(objects) if objects is not None else None

        for obj in discovered:
            if target_objects and obj.object_name not in target_objects:
                continue
            out.append(
                ProfileResult(
                    object_name=obj.object_name,
                    column_name=None,
                    row_count=obj.row_count_estimate or 0,
                    distinct_count=obj.row_count_estimate or 0,
                )
            )
        return out

    def generate_grant_script(self, config: Mapping[str, Any]) -> str:
        """Generate GitLab Access Token creation guide with required scopes."""
        return (
            "# ====================================================================\n"
            "# Context Helix — GitLab Access Token Creation Guide\n"
            "# ====================================================================\n"
            "# 1. Sign in to your GitLab instance.\n"
            "# 2. Navigate to User Settings -> Access Tokens (or Project/Group Settings -> Access Tokens).\n"
            "# 3. Click 'Add new token' and configure:\n"
            "#    - Token Name: context-helix-reader\n"
            "#    - Expiration Date: Select desired policy duration (e.g. 1 year)\n"
            "#    - Scopes (Select both):\n"
            "#      [x] read_api        (Grants read access to REST API projects, issues, MRs)\n"
            "#      [x] read_repository (Grants read access to Git repositories and code files)\n"
            "# 4. Click 'Create personal access token' and copy the token (starts with glpat-).\n"
            "# 5. Paste the token into Context Helix GitLab Connector configuration.\n"
        )
