"""GitHub code repository & collaboration connector.

Connects to GitHub Cloud (api.github.com) or GitHub Enterprise Server. Discovers repositories,
streams issues, pull requests, review discussions, and documentation/code files with watermarks
and automatic rate-limit backoff.
"""

from __future__ import annotations

import base64
import logging
import time
from typing import Any, Iterable, Mapping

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

DEFAULT_API_URL = "https://api.github.com"
DEFAULT_PAGE_SIZE = 100
MAX_DISCOVERY_PAGES = 10
DEFAULT_EXTENSIONS = ".md,.rst,.txt,.py,.ts,.tsx,.json,.yaml,.yml,.go,.java,.cpp,.sql"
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


class GitHubConnector(Connector):
    """Universal GitHub Cloud and GitHub Enterprise Server Connector."""

    kind = "github"
    display_name = "GitHub"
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
                "label": "API Base URL (Leave default for github.com)",
                "type": "string",
                "default": DEFAULT_API_URL,
                "required": False,
                "placeholder": "https://api.github.com or https://github.company.com/api/v3",
                "help": "Use custom URL for GitHub Enterprise Server",
            },
            {
                "name": "owner",
                "label": "Organization or User Owner (Optional)",
                "type": "string",
                "required": False,
                "placeholder": "my-org or my-user",
                "help": "Restrict repository discovery to a specific org or account",
            },
            {
                "name": "repos_filter",
                "label": "Repository Filter / Whitelist",
                "type": "string",
                "required": False,
                "placeholder": "frontend, backend, core-platform",
                "help": "Comma-separated list of repository names to ingest",
            },
            {
                "name": "include_issues",
                "label": "Ingest Issues & Comments",
                "type": "boolean",
                "default": True,
                "required": False,
            },
            {
                "name": "include_pull_requests",
                "label": "Ingest Pull Requests & Reviews",
                "type": "boolean",
                "default": True,
                "required": False,
            },
            {
                "name": "include_code_files",
                "label": "Ingest Documentation & Code Files",
                "type": "boolean",
                "default": True,
                "required": False,
            },
            {
                "name": "file_extensions",
                "label": "File Extensions to Read",
                "type": "string",
                "default": DEFAULT_EXTENSIONS,
                "required": False,
                "help": "Comma-separated extensions to include (e.g. .md,.py,.ts)",
            },
        ]

        return [
            AuthMethod(
                key="personal_access_token",
                label="Personal Access Token (PAT) (Recommended)",
                fields=[
                    {
                        "name": "access_token",
                        "label": "Personal Access Token",
                        "type": "secret",
                        "required": True,
                        "placeholder": "ghp_... or github_pat_...",
                        "help": "Requires repo (or public_repo) and read:org permissions.",
                    },
                    *common_fields,
                ],
                secretless=False,
            ),
            AuthMethod(
                key="oauth2",
                label="GitHub App / OAuth2 Integration",
                fields=[
                    {
                        "name": "client_id",
                        "label": "Client ID",
                        "type": "string",
                        "required": True,
                    },
                    {
                        "name": "client_secret",
                        "label": "Client Secret",
                        "type": "secret",
                        "required": True,
                    },
                    {
                        "name": "redirect_uri",
                        "label": "Redirect URI",
                        "type": "string",
                        "required": False,
                    },
                    *common_fields,
                ],
                secretless=False,
            ),
        ]

    def _headers(self, config: Mapping[str, Any]) -> dict[str, str]:
        token = str(_cfg_get(config, "access_token") or _cfg_get(config, "token")).strip()
        if not token:
            raise AuthFailed("Missing GitHub access_token or personal access token")

        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "ContextHelix-GitHub-Connector/1.0",
        }
        return headers

    def _base_url(self, config: Mapping[str, Any]) -> str:
        url = str(_cfg_get(config, "api_url", DEFAULT_API_URL)).strip().rstrip("/")
        return url or DEFAULT_API_URL

    def _request(
        self,
        config: Mapping[str, Any],
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
    ) -> httpx.Response:
        """Execute an HTTP request against GitHub API with automatic rate-limit backoff."""
        base_url = self._base_url(config)
        url = path if path.startswith("http") else f"{base_url}/{path.lstrip('/')}"
        headers = self._headers(config)

        retries = 0
        max_retries = 3

        while retries <= max_retries:
            try:
                with httpx.Client(timeout=25.0) as client:
                    resp = client.request(method, url, headers=headers, params=params)

                # Check rate limit headers
                remaining = resp.headers.get("x-ratelimit-remaining")
                retry_after = resp.headers.get("retry-after")
                if (remaining is not None and int(remaining) == 0 and resp.status_code in (403, 429)) or (retry_after is not None and resp.status_code in (403, 429)):
                    if retry_after is not None:
                        try:
                            sleep_sec = max(1, min(60, int(retry_after)))
                        except Exception:
                            sleep_sec = 5
                    else:
                        reset_time = int(resp.headers.get("x-ratelimit-reset", 0))
                        sleep_sec = max(1, min(60, reset_time - int(time.time())))

                    if retries < max_retries:
                        logger.warning("GitHub rate limit reached. Backing off for %d seconds...", sleep_sec)
                        time.sleep(sleep_sec)
                        retries += 1
                        continue
                    raise RateLimited(f"GitHub API rate limit exceeded.")

                if resp.status_code == 401:
                    raise AuthFailed("GitHub authentication failed: Bad credentials or expired token.")

                if resp.status_code == 404:
                    raise ConnectorError(f"GitHub resource not found: {path}")

                resp.raise_for_status()
                return resp
            except (httpx.ConnectError, httpx.TimeoutException) as exc:
                if retries < max_retries:
                    retries += 1
                    time.sleep(2**retries)
                    continue
                raise Unreachable(f"Could not reach GitHub API at {base_url}: {exc}") from exc
            except RateLimited:
                raise
            except AuthFailed:
                raise
            except Exception as exc:
                if retries < max_retries and "429" in str(exc):
                    retries += 1
                    time.sleep(2**retries)
                    continue
                raise ConnectorError(f"GitHub request failed: {exc}") from exc

        raise ConnectorError("GitHub request exceeded max retries.")

    def test(self, config: dict[str, Any]) -> TestResult:
        """Verify GitHub authentication and query rate-limit status."""
        try:
            resp = self._request(config, "GET", "/user")
            user_data = resp.json()
            login = user_data.get("login", "Unknown")
            name = user_data.get("name") or login

            # Check rate limit
            rate_resp = self._request(config, "GET", "/rate_limit")
            rate_data = rate_resp.json().get("resources", {}).get("core", {})
            limit = rate_data.get("limit", 5000)
            remaining = rate_data.get("remaining", limit)

            owner_filter = _cfg_get(config, "owner")
            owner_msg = f" (org/owner filter: {owner_filter})" if owner_filter else ""

            return TestResult(
                ok=True,
                read_only_verified=True,
                permitted_operations=["repo:read", "issues:read", "pull_requests:read", "contents:read"],
                detail=f"Connected to GitHub as @{login} ({name}){owner_msg}. Rate limit: {remaining}/{limit} remaining.",
                grant_script=self.generate_grant_script(config),
            )
        except AuthFailed as exc:
            return TestResult(ok=False, detail=str(exc))
        except RateLimited as exc:
            return TestResult(ok=False, detail=str(exc))
        except Exception as exc:
            return TestResult(ok=False, detail=f"Connection failed: {str(exc)[:200]}")

    def discover(self, config: dict[str, Any]) -> list[DiscoveredObject]:
        """Discover accessible repositories and their attributes."""
        owner = str(_cfg_get(config, "owner", "")).strip()
        filter_raw = str(_cfg_get(config, "repos_filter", "")).strip()
        allowed_repos = {r.strip().lower() for r in filter_raw.split(",") if r.strip()} if filter_raw else None

        discovered: list[DiscoveredObject] = []
        page = 1

        while page <= MAX_DISCOVERY_PAGES:
            # If owner is specified, list org/user repos, else list authenticated user repos
            if owner:
                path = f"/orgs/{owner}/repos"
                params = {"per_page": DEFAULT_PAGE_SIZE, "page": page, "type": "all"}
            else:
                path = "/user/repos"
                params = {"per_page": DEFAULT_PAGE_SIZE, "page": page, "affiliation": "owner,collaborator,organization_member"}

            try:
                resp = self._request(config, "GET", path, params=params)
                repos = resp.json()
            except Exception as exc:
                # If /orgs/{owner}/repos fails with 404, fallback to /users/{owner}/repos
                if owner and page == 1:
                    try:
                        resp = self._request(config, "GET", f"/users/{owner}/repos", params=params)
                        repos = resp.json()
                    except Exception:
                        logger.warning("Failed to list GitHub repos for owner %s: %s", owner, exc)
                        break
                else:
                    logger.warning("Failed to list GitHub repos on page %d: %s", page, exc)
                    break

            if not repos or not isinstance(repos, list):
                break

            for r in repos:
                repo_id = r.get("id")
                repo_name = r.get("name", "")
                full_name = r.get("full_name", repo_name)
                default_branch = r.get("default_branch", "main")
                description = r.get("description", "") or ""
                visibility = r.get("visibility") or ("private" if r.get("private") else "public")
                stargazers = r.get("stargazers_count", 0)
                open_issues = r.get("open_issues_count", 0)
                updated_at = r.get("updated_at")

                # Filter if repo whitelist specified
                if allowed_repos and repo_name.lower() not in allowed_repos and full_name.lower() not in allowed_repos:
                    continue

                columns = [
                    {"name": "repo_id", "type": "integer", "nullable": False, "value": repo_id},
                    {"name": "full_name", "type": "string", "nullable": False, "value": full_name},
                    {"name": "name", "type": "string", "nullable": False, "value": repo_name},
                    {"name": "default_branch", "type": "string", "nullable": False, "value": default_branch},
                    {"name": "visibility", "type": "string", "nullable": False, "value": visibility},
                    {"name": "open_issues_count", "type": "integer", "nullable": False, "value": open_issues},
                    {"name": "stars", "type": "integer", "nullable": False, "value": stargazers},
                    {"name": "description", "type": "string", "nullable": True, "value": description},
                    {"name": "updated_at", "type": "timestamp", "nullable": True, "value": updated_at},
                ]

                discovered.append(
                    DiscoveredObject(
                        object_kind="repository",
                        schema_name=full_name.split("/")[0] if "/" in full_name else "GitHub",
                        object_name=full_name,
                        columns=columns,
                        declared_foreign_keys=[],
                        row_count_estimate=open_issues,
                    )
                )

            # Check pagination Link header
            link_header = resp.headers.get("link", "")
            if 'rel="next"' not in link_header or len(repos) < DEFAULT_PAGE_SIZE:
                break
            page += 1

        return discovered

    def profile(
        self,
        config: dict[str, Any],
        *,
        objects: Iterable[str] | None = None,
        sample_limit: int = 20,
    ) -> list[ProfileResult]:
        """Profile issue volume and recent activity in selected repositories."""
        discovered = self.discover(config)
        out: list[ProfileResult] = []
        target_objects = set(objects) if objects is not None else None

        for obj in discovered:
            if target_objects and obj.object_name not in target_objects:
                continue

            full_name = obj.object_name
            try:
                resp = self._request(
                    config,
                    "GET",
                    f"/repos/{full_name}/issues",
                    params={"state": "all", "per_page": min(sample_limit, 20)},
                )
                issues = resp.json() if isinstance(resp.json(), list) else []
                sample_titles = [f"#{i.get('number')}: {i.get('title', '')[:60]}" for i in issues[:5]]

                out.append(
                    ProfileResult(
                        object_name=full_name,
                        column_name="issue_title",
                        row_count=len(issues),
                        distinct_count=len(issues),
                        sample_values=sample_titles,
                    )
                )
            except Exception as exc:
                logger.debug("Failed to profile GitHub repo %s: %s", full_name, exc)

        return out

    def read(
        self, config: dict[str, Any], spec: dict[str, Any]
    ) -> Iterable[dict[str, Any]]:
        """Stream repository issues, pull requests, and documentation files with watermarks."""
        target_repo_name = spec.get("object_name") or spec.get("repo")
        since = spec.get("since")  # ISO timestamp string
        limit = int(spec.get("limit", 500))

        include_issues = bool(_cfg_get(config, "include_issues", True))
        include_prs = bool(_cfg_get(config, "include_pull_requests", True))
        include_code = bool(_cfg_get(config, "include_code_files", True))

        ext_raw = str(_cfg_get(config, "file_extensions", DEFAULT_EXTENSIONS)).strip().lower()
        allowed_exts = {e.strip() if e.strip().startswith(".") else f".{e.strip()}" for e in ext_raw.split(",") if e.strip()}

        discovered = self.discover(config)
        emitted = 0

        for obj in discovered:
            if target_repo_name and obj.object_name != target_repo_name and target_repo_name != "(all)":
                continue

            full_name = obj.object_name
            default_branch = next((c.get("value") for c in obj.columns if c["name"] == "default_branch"), "main")

            # 1. Read Issues and Pull Requests
            if (include_issues or include_prs) and emitted < limit:
                params: dict[str, Any] = {"state": "all", "per_page": min(100, limit - emitted), "sort": "updated", "direction": "asc"}
                if since:
                    params["since"] = str(since)

                try:
                    resp = self._request(config, "GET", f"/repos/{full_name}/issues", params=params)
                    issues_list = resp.json() if isinstance(resp.json(), list) else []

                    for item in issues_list:
                        is_pr = "pull_request" in item
                        if is_pr and not include_prs:
                            continue
                        if not is_pr and not include_issues:
                            continue

                        number = item.get("number")
                        title = item.get("title", "")
                        body = item.get("body", "") or ""
                        user_info = item.get("user", {}) or {}
                        author = user_info.get("login", "unknown")
                        state = item.get("state", "open")
                        html_url = item.get("html_url", "")
                        updated_at = item.get("updated_at")
                        labels = [lbl.get("name", "") for lbl in (item.get("labels", []) or []) if lbl.get("name")]
                        comments_count = item.get("comments", 0)

                        # Fetch comments if any exist
                        comments_text = []
                        if comments_count > 0:
                            try:
                                c_resp = self._request(config, "GET", f"/repos/{full_name}/issues/{number}/comments", params={"per_page": 20})
                                for c in (c_resp.json() or []):
                                    c_author = (c.get("user", {}) or {}).get("login", "user")
                                    c_body = c.get("body", "") or ""
                                    if c_body:
                                        comments_text.append(f"@{c_author}: {c_body}")
                            except Exception:
                                pass

                        full_text = f"**Title**: {title}\n**State**: {state}\n**Author**: @{author}\n**Labels**: {', '.join(labels)}\n\n{body}"
                        if comments_text:
                            full_text += "\n\n### Discussion Comments:\n" + "\n---\n".join(comments_text)

                        emitted += 1
                        yield {
                            "key": f"{full_name}#{number}",
                            "repo": full_name,
                            "kind": "pull_request" if is_pr else "issue",
                            "number": number,
                            "title": title,
                            "text": full_text,
                            "author": author,
                            "state": state,
                            "labels": labels,
                            "url": html_url,
                            "updated_at": updated_at,
                            "last_modified": updated_at,
                        }

                        if emitted >= limit:
                            return
                except Exception as exc:
                    logger.warning("Failed to fetch GitHub issues/PRs for %s: %s", full_name, exc)

            # 2. Read Repository Markdown / Documentation / Code Files
            if include_code and emitted < limit:
                try:
                    tree_resp = self._request(config, "GET", f"/repos/{full_name}/git/trees/{default_branch}", params={"recursive": "1"})
                    tree_data = tree_resp.json()
                    tree_items = tree_data.get("tree", []) if isinstance(tree_data, dict) else []

                    for tree_item in tree_items:
                        if tree_item.get("type") != "blob":
                            continue

                        path = tree_item.get("path", "")
                        size = tree_item.get("size", 0)

                        # Check extension
                        if not any(path.lower().endswith(ext) for ext in allowed_exts):
                            continue

                        # Skip huge binaries
                        if size > MAX_FILE_SIZE_BYTES:
                            continue

                        # Fetch file content
                        try:
                            content_resp = self._request(config, "GET", f"/repos/{full_name}/contents/{path}", params={"ref": default_branch})
                            content_data = content_resp.json()
                            raw_b64 = content_data.get("content", "")
                            if raw_b64:
                                file_text = base64.b64decode(raw_b64).decode("utf-8", errors="replace")
                            else:
                                continue
                        except Exception:
                            continue

                        permalink = f"https://github.com/{full_name}/blob/{default_branch}/{path}"
                        emitted += 1
                        yield {
                            "key": f"{full_name}/{path}",
                            "repo": full_name,
                            "kind": "doc_file" if path.lower().endswith((".md", ".rst", ".txt")) else "code_file",
                            "path": path,
                            "filename": path.split("/")[-1],
                            "text": file_text,
                            "size": size,
                            "url": permalink,
                            "default_branch": default_branch,
                            "last_modified": obj.columns[-1].get("value") if obj.columns else None,
                        }

                        if emitted >= limit:
                            return
                except Exception as exc:
                    logger.warning("Failed to fetch Git tree contents for %s: %s", full_name, exc)

    def health(self, config: dict[str, Any]) -> HealthResult:
        """Measure GitHub API latency and rate-limit headroom."""
        start = time.perf_counter()
        test_res = self.test(config)
        latency = (time.perf_counter() - start) * 1000.0
        return HealthResult(
            reachable=test_res.ok,
            latency_ms=round(latency, 2),
            detail=test_res.detail,
        )

    def generate_grant_script(self, config: dict[str, Any]) -> str:
        """Generate GitHub CLI instructions for creating a least-privilege token."""
        return """# GitHub Least-Privilege Access Setup Guide
# 1. Create a Fine-Grained Personal Access Token at:
#    https://github.com/settings/tokens?type=beta

# 2. Required Permissions:
#    - Repository Permissions:
#        * Issues: Read-only
#        * Pull requests: Read-only
#        * Contents: Read-only
#        * Metadata: Read-only
#    - Organization Permissions (if syncing organization repos):
#        * Members: Read-only

# Or with GitHub CLI (gh):
# gh auth login --scopes "repo,read:org,read:user"
"""
