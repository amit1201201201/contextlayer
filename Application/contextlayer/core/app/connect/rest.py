"""Generic REST / OpenAPI Connector — connects any REST API or OpenAPI/Swagger spec.

Enterprise APIs range from modern OpenAPI 3.1 services to legacy REST endpoints
with API keys or Basic Auth. This connector provides a pluggable, production-ready
bridge to any REST source:

* **Authentication**: None, API Key (Header / Query), Bearer Token, Basic Auth,
  OAuth2 Client Credentials, and Custom Headers.
* **OpenAPI & Swagger Autodiscovery**: Parses OpenAPI 3.0/3.1 and Swagger 2.0 specs
  to automatically discover endpoints, operations, and response schema properties.
* **Pluggable Pagination**: Page number, Offset/Limit, Cursor token, and RFC 5988 Link headers.
* **Rate-Limit & Error Resilience**: Automatically handles HTTP 429 and parses
  `Retry-After` headers, mapping errors to typed ConnectorError subclasses.
"""

from __future__ import annotations

import base64
import json
import logging
import re
import time
from typing import Any, Iterable, Mapping
from urllib.parse import parse_qs, urljoin, urlparse

import httpx
import yaml

from .errors import (
    AuthFailed,
    ConnectorError,
    NotSupported,
    PermissionDenied,
    RateLimited,
    Unreachable,
)
from .spi import (
    AuthMethod,
    Capabilities,
    Connector,
    DiscoveredObject,
    HealthResult,
    ProfileResult,
    TestResult,
)

logger = logging.getLogger("helix.connect.rest")

# Default HTTP timeout in seconds
DEFAULT_TIMEOUT = 30.0
# Maximum retry attempts on transient failures / rate limits
MAX_RETRIES = 3


def _type_from_schema(prop: dict[str, Any]) -> str:
    """Map OpenAPI/JSONSchema property types to canonical Helix types."""
    schema_type = prop.get("type")
    schema_format = prop.get("format", "")

    if schema_type == "integer":
        return "integer"
    if schema_type == "number":
        return "numeric"
    if schema_type == "boolean":
        return "boolean"
    if schema_type == "string":
        if schema_format in ("date-time", "timestamp"):
            return "timestamp"
        if schema_format == "date":
            return "date"
        return "text"
    if schema_type in ("array", "object"):
        return "json"
    return "text"


def _extract_by_json_path(data: Any, path: str | None) -> Any:
    """Extract nested data using simple dot-notation (e.g. 'data.items' or 'results')."""
    if not path or path in (".", ""):
        return data
    current = data
    for part in path.strip(".").split("."):
        if isinstance(current, dict):
            current = current.get(part)
        elif isinstance(current, list) and part.isdigit():
            idx = int(part)
            current = current[idx] if idx < len(current) else None
        else:
            return None
        if current is None:
            break
    return current


def _parse_retry_after(response: httpx.Response, default: float = 5.0) -> float:
    """Extract retry-after seconds from response headers."""
    raw = response.headers.get("retry-after", "").strip()
    if not raw:
        return default
    try:
        return max(1.0, float(raw))
    except ValueError:
        return default


def _extract_link_next(link_header: str | None) -> str | None:
    """Extract next URL from RFC 5988 Link header."""
    if not link_header:
        return None
    # Link: <https://api.example.com/items?page=2>; rel="next"
    match = re.search(r'<([^>]+)>;\s*rel=["\']?next["\']?', link_header, re.IGNORECASE)
    if match:
        return match.group(1)
    return None


# In-memory OAuth2 token cache: cache_key -> (access_token, expiry_timestamp)
_OAUTH2_TOKEN_CACHE: dict[str, tuple[str, float]] = {}


_COMMON_REST_FIELDS: list[dict[str, Any]] = [
    {"name": "base_url", "label": "Base URL", "type": "string", "required": True},
    {"name": "test_path", "label": "Test / Ping Path", "type": "string", "default": "/", "required": False},
    {"name": "openapi_spec_url", "label": "OpenAPI / Swagger Spec URL", "type": "string", "required": False},
    {"name": "data_path", "label": "Response Data Path (JSONPath)", "type": "string", "required": False},
]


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


class RestConnector(Connector):
    """Universal REST & OpenAPI 2.0 / 3.x connector."""

    display_name = "Generic REST / OpenAPI"
    version = "1.0.0"
    package_type = "connector"

    def capabilities(self) -> Capabilities:
        return Capabilities(
            incremental=True,
            change_feed=False,
            pushdown=True,
            schema_evolution=True,
            deletes_detectable=False,
            capture_tier="T4",
        )

    def auth_methods(self) -> list[AuthMethod]:
        return [
            AuthMethod(
                key="none",
                label="No Authentication (Public API)",
                fields=[*_COMMON_REST_FIELDS],
                secretless=True,
            ),
            AuthMethod(
                key="api_key_header",
                label="API Key (Header)",
                fields=[
                    *_COMMON_REST_FIELDS,
                    {"name": "header_name", "label": "Header Name", "type": "string", "default": "X-API-Key", "required": True},
                    {"name": "api_key", "label": "API Key", "type": "secret", "required": True},
                    {"name": "header_prefix", "label": "Header Prefix (e.g. Bearer, Token)", "type": "string", "required": False},
                ],
            ),
            AuthMethod(
                key="api_key_query",
                label="API Key (Query Parameter)",
                fields=[
                    *_COMMON_REST_FIELDS,
                    {"name": "query_param", "label": "Query Parameter Name", "type": "string", "default": "api_key", "required": True},
                    {"name": "api_key", "label": "API Key", "type": "secret", "required": True},
                ],
            ),
            AuthMethod(
                key="bearer_token",
                label="Bearer Token",
                fields=[
                    *_COMMON_REST_FIELDS,
                    {"name": "token", "label": "Bearer Token", "type": "secret", "required": True},
                ],
            ),
            AuthMethod(
                key="basic",
                label="Basic Authentication",
                fields=[
                    *_COMMON_REST_FIELDS,
                    {"name": "username", "label": "Username", "type": "string", "required": True},
                    {"name": "password", "label": "Password", "type": "secret", "required": True},
                ],
            ),
            AuthMethod(
                key="oauth2_client_credentials",
                label="OAuth 2.0 Client Credentials",
                fields=[
                    *_COMMON_REST_FIELDS,
                    {"name": "token_url", "label": "Token URL", "type": "string", "required": True},
                    {"name": "client_id", "label": "Client ID", "type": "string", "required": True},
                    {"name": "client_secret", "label": "Client Secret", "type": "secret", "required": True},
                    {"name": "scope", "label": "Scope", "type": "string", "required": False},
                    {"name": "audience", "label": "Audience", "type": "string", "required": False},
                ],
            ),
            AuthMethod(
                key="custom_headers",
                label="Custom Headers (JSON Object)",
                fields=[
                    *_COMMON_REST_FIELDS,
                    {"name": "headers_json", "label": "Headers JSON (key-value map)", "type": "secret", "required": True},
                ],
            ),
        ]

    def _get_auth_headers_and_params(self, config: Mapping[str, Any]) -> tuple[dict[str, str], dict[str, str]]:
        """Resolve auth headers and query parameters from connection config."""
        auth_method = config.get("auth_method", "none")
        creds = config.get("credentials", {}) or config
        headers: dict[str, str] = {"Accept": "application/json"}
        params: dict[str, str] = {}

        if auth_method == "api_key_header":
            header_name = creds.get("header_name", "X-API-Key")
            api_key = creds.get("api_key", "")
            prefix = creds.get("header_prefix", "").strip()
            headers[header_name] = f"{prefix} {api_key}".strip() if prefix else api_key

        elif auth_method == "api_key_query":
            param_name = creds.get("query_param", "api_key")
            params[param_name] = creds.get("api_key", "")

        elif auth_method == "bearer_token":
            token = creds.get("token", "")
            headers["Authorization"] = f"Bearer {token}"

        elif auth_method == "basic":
            user = creds.get("username", "")
            pw = creds.get("password", "")
            encoded = base64.b64encode(f"{user}:{pw}".encode()).decode()
            headers["Authorization"] = f"Basic {encoded}"

        elif auth_method == "oauth2_client_credentials":
            token = self._fetch_oauth2_token(creds)
            headers["Authorization"] = f"Bearer {token}"

        elif auth_method == "custom_headers":
            raw_headers = creds.get("headers_json", {})
            if isinstance(raw_headers, str):
                try:
                    raw_headers = json.loads(raw_headers)
                except Exception:
                    raw_headers = {}
            if isinstance(raw_headers, dict):
                for k, v in raw_headers.items():
                    headers[str(k)] = str(v)

        return headers, params

    def _fetch_oauth2_token(self, creds: Mapping[str, Any]) -> str:
        """Fetch OAuth2 M2M access token using Client Credentials grant with caching."""
        token_url = creds.get("token_url", "")
        if not token_url:
            raise AuthFailed("Missing OAuth2 token_url in credentials")

        client_id = creds.get("client_id", "")
        scope = creds.get("scope", "")
        cache_key = f"{token_url}:{client_id}:{scope}"

        now = time.time()
        if cache_key in _OAUTH2_TOKEN_CACHE:
            cached_token, expires_at = _OAUTH2_TOKEN_CACHE[cache_key]
            if now < expires_at - 30.0:
                return cached_token

        payload: dict[str, str] = {
            "grant_type": "client_credentials",
            "client_id": client_id,
            "client_secret": creds.get("client_secret", ""),
        }
        if scope:
            payload["scope"] = scope
        if creds.get("audience"):
            payload["audience"] = creds["audience"]

        try:
            with httpx.Client(timeout=15.0) as client:
                resp = client.post(token_url, data=payload)
                if resp.status_code in (400, 401, 403):
                    raise AuthFailed(f"OAuth2 client credentials rejected ({resp.status_code}): {resp.text}")
                resp.raise_for_status()
                token_data = resp.json()
                access_token = token_data.get("access_token")
                if not access_token:
                    raise AuthFailed("OAuth2 token response missing access_token")

                expires_in = float(token_data.get("expires_in") or 3600.0)
                _OAUTH2_TOKEN_CACHE[cache_key] = (access_token, now + expires_in)
                return access_token
        except httpx.RequestError as exc:
            raise Unreachable(f"Failed to reach OAuth2 token endpoint: {exc}") from exc

    def _request_with_retry(
        self,
        client: httpx.Client,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> httpx.Response:
        """Execute HTTP request with backoff on 429 and 5xx."""
        for attempt in range(MAX_RETRIES):
            try:
                resp = client.request(method, url, headers=headers, params=params, timeout=timeout)
                if resp.status_code == 429:
                    retry_after = _parse_retry_after(resp)
                    if attempt < MAX_RETRIES - 1:
                        time.sleep(min(retry_after, 10.0))
                        continue
                    raise RateLimited(retry_after=retry_after, message=f"Rate limited by {url}")
                if resp.status_code in (401,):
                    raise AuthFailed(f"Authentication failed ({resp.status_code}) on {url}: {resp.text[:200]}")
                if resp.status_code in (403,):
                    raise PermissionDenied(f"Permission denied ({resp.status_code}) on {url}: {resp.text[:200]}")
                if resp.status_code >= 500:
                    if attempt < MAX_RETRIES - 1:
                        time.sleep(1.0 * (attempt + 1))
                        continue
                    raise Unreachable(f"Remote server error ({resp.status_code}) on {url}")
                return resp
            except (httpx.ConnectError, httpx.TimeoutException, httpx.NetworkError) as exc:
                if attempt < MAX_RETRIES - 1:
                    time.sleep(1.0 * (attempt + 1))
                    continue
                raise Unreachable(f"Failed to connect to {url}: {exc}") from exc

        raise Unreachable(f"Max retries exhausted for {url}")

    def test(self, config: dict[str, Any]) -> TestResult:
        """Verify API reachability and authentication."""
        base_url = str(_cfg_get(config, "base_url")).strip()
        if not base_url:
            return TestResult(ok=False, detail="Missing 'base_url' in configuration")

        test_path = str(_cfg_get(config, "test_path", "/")).strip()
        target_url = urljoin(base_url.rstrip("/") + "/", test_path.lstrip("/")) if test_path else base_url

        try:
            headers, params = self._get_auth_headers_and_params(config)
            with httpx.Client(follow_redirects=True) as client:
                resp = self._request_with_retry(client, "GET", target_url, headers=headers, params=params, timeout=10.0)
                return TestResult(
                    ok=True,
                    detail=f"Connected successfully (HTTP {resp.status_code})",
                    read_only_verified=True,
                    permitted_operations=["GET"],
                )
        except AuthFailed as exc:
            return TestResult(ok=False, detail=str(exc))
        except PermissionDenied as exc:
            return TestResult(ok=False, detail=str(exc))
        except RateLimited as exc:
            return TestResult(ok=False, detail=str(exc))
        except Unreachable as exc:
            return TestResult(ok=False, detail=str(exc))
        except Exception as exc:
            return TestResult(ok=False, detail=f"Unexpected error: {exc}")

    def _fetch_or_parse_spec(self, config: dict[str, Any]) -> dict[str, Any] | None:
        """Fetch OpenAPI/Swagger specification from URL or inline configuration."""
        raw_spec = _cfg_get(config, "openapi_spec", None)
        if isinstance(raw_spec, dict):
            return raw_spec
        if isinstance(raw_spec, str) and raw_spec.strip():
            try:
                return json.loads(raw_spec)
            except Exception:
                try:
                    return yaml.safe_load(raw_spec)
                except Exception:
                    pass

        spec_url = str(_cfg_get(config, "openapi_spec_url")).strip()
        if spec_url:
            headers, params = self._get_auth_headers_and_params(config)
            try:
                with httpx.Client(follow_redirects=True, timeout=15.0) as client:
                    resp = client.get(spec_url, headers=headers, params=params)
                    resp.raise_for_status()
                    try:
                        return resp.json()
                    except Exception:
                        return yaml.safe_load(resp.text)
            except Exception as exc:
                logger.warning("Failed to fetch OpenAPI spec from %s: %s", spec_url, exc)
        return None

    def discover(self, config: dict[str, Any]) -> list[DiscoveredObject]:
        """Discover available API resources and response schemas."""
        base_url = str(_cfg_get(config, "base_url")).strip()
        spec = self._fetch_or_parse_spec(config)
        objects: list[DiscoveredObject] = []

        if spec and isinstance(spec, dict) and "paths" in spec:
            paths = spec.get("paths", {})
            components_schemas = spec.get("components", {}).get("schemas", {}) or spec.get("definitions", {})

            for path, methods in paths.items():
                if not isinstance(methods, dict):
                    continue
                get_op = methods.get("get")
                if not get_op or not isinstance(get_op, dict):
                    continue

                operation_id = get_op.get("operationId")
                summary = get_op.get("summary") or path.strip("/").replace("/", "_")
                object_name = operation_id or summary or path

                # Try to extract schema columns from 200/201 response definition
                columns: list[dict[str, Any]] = []
                responses = get_op.get("responses", {})
                ok_resp = responses.get("200") or responses.get(200) or responses.get("201") or responses.get(201) or responses.get("default")

                if isinstance(ok_resp, dict):
                    schema = (
                        ok_resp.get("content", {})
                        .get("application/json", {})
                        .get("schema")
                        or ok_resp.get("schema")
                        or {}
                    )
                    # Resolve ref if top-level
                    if "$ref" in schema:
                        ref_name = schema["$ref"].split("/")[-1]
                        schema = components_schemas.get(ref_name, {})

                    # If schema is an array of objects
                    if schema.get("type") == "array" and "items" in schema:
                        item_schema = schema["items"]
                        if "$ref" in item_schema:
                            ref_name = item_schema["$ref"].split("/")[-1]
                            item_schema = components_schemas.get(ref_name, {})
                        schema = item_schema
                    elif schema.get("type") == "object" and "properties" in schema:
                        # Check if it wraps an items/data array, e.g. { properties: { items: { type: array, items: {...} } } }
                        props = schema["properties"]
                        for wrap_key in ("items", "data", "results", "records", "rows"):
                            if wrap_key in props and props[wrap_key].get("type") == "array":
                                item_schema = props[wrap_key].get("items", {})
                                if "$ref" in item_schema:
                                    ref_name = item_schema["$ref"].split("/")[-1]
                                    item_schema = components_schemas.get(ref_name, {})
                                schema = item_schema
                                break

                    properties = schema.get("properties", {})
                    for prop_name, prop_def in properties.items():
                        if isinstance(prop_def, dict):
                            columns.append({
                                "name": prop_name,
                                "type": _type_from_schema(prop_def),
                                "nullable": prop_def.get("nullable", True),
                                "description": prop_def.get("description"),
                            })

                objects.append(
                    DiscoveredObject(
                        object_kind="endpoint",
                        object_name=object_name,
                        schema_name=path,
                        columns=columns,
                    )
                )

        # Fallback: manually configured endpoints
        manual_endpoints = config.get("endpoints", [])
        if isinstance(manual_endpoints, list):
            for ep in manual_endpoints:
                if isinstance(ep, str):
                    path = ep
                    name = path.strip("/").replace("/", "_") or "root"
                    objects.append(DiscoveredObject(object_kind="endpoint", object_name=name, schema_name=path))
                elif isinstance(ep, dict) and "path" in ep:
                    objects.append(
                        DiscoveredObject(
                            object_kind="endpoint",
                            object_name=ep.get("name", ep["path"].strip("/").replace("/", "_") or "root"),
                            schema_name=ep["path"],
                            columns=ep.get("columns", []),
                        )
                    )

        # Default object if none discovered
        if not objects and base_url:
            default_path = config.get("test_path", "")
            objects.append(
                DiscoveredObject(
                    object_kind="endpoint",
                    object_name="default",
                    schema_name=default_path or "/",
                )
            )

        return objects

    def profile(
        self,
        config: dict[str, Any],
        *,
        objects: list[str] | None = None,
        sample_limit: int = 20,
    ) -> list[ProfileResult]:
        """Profile sample records from discovered endpoints."""
        discovered = self.discover(config)
        results: list[ProfileResult] = []
        base_url = str(_cfg_get(config, "base_url")).rstrip("/")
        headers, params = self._get_auth_headers_and_params(config)

        with httpx.Client(follow_redirects=True) as client:
            for obj in discovered:
                if objects and obj.object_name not in objects:
                    continue

                endpoint_url = urljoin(base_url + "/", obj.schema_name.lstrip("/") if obj.schema_name else "")
                try:
                    sample_params = dict(params)
                    sample_params["limit"] = str(sample_limit)
                    resp = self._request_with_retry(client, "GET", endpoint_url, headers=headers, params=sample_params, timeout=10.0)
                    data = resp.json()
                    records = _extract_by_json_path(data, _cfg_get(config, "data_path", None))
                    if isinstance(records, dict):
                        records = [records]
                    elif not isinstance(records, list):
                        records = []

                    samples = records[:sample_limit]
                    results.append(
                        ProfileResult(
                            object_name=obj.object_name,
                            column_name=None,
                            row_count=len(records),
                            distinct_count=len(records),
                            sample_values=[str(s) for s in samples[:5]],
                        )
                    )
                except Exception as exc:
                    logger.debug("Failed to profile %s: %s", obj.object_name, exc)

        return results

    def read(
        self,
        config: dict[str, Any],
        spec: dict[str, Any],
    ) -> Iterable[dict[str, Any]]:
        """Paginate and stream JSON rows from the specified REST endpoint."""
        base_url = str(_cfg_get(config, "base_url")).rstrip("/")
        path = spec.get("path") or spec.get("schema_name") or str(_cfg_get(config, "default_path", ""))
        endpoint_url = urljoin(base_url + "/", path.lstrip("/"))

        pagination_type = str(_cfg_get(config, "pagination_type", "page_number"))  # page_number, offset_limit, cursor, link_header, none
        page_param = str(_cfg_get(config, "page_param", "page"))
        size_param = str(_cfg_get(config, "size_param", "page_size"))
        page_size = int(spec.get("limit") or _cfg_get(config, "page_size", 100))
        data_path = _cfg_get(config, "data_path", "items")
        cursor_param = str(_cfg_get(config, "cursor_param", "cursor"))
        cursor_path = str(_cfg_get(config, "cursor_path", "next_cursor"))

        headers, base_params = self._get_auth_headers_and_params(config)

        current_page = 1
        current_offset = 0
        next_cursor = spec.get("cursor") or config.get("initial_cursor")
        next_link_url: str | None = None

        with httpx.Client(follow_redirects=True) as client:
            while True:
                req_params = dict(base_params)
                target_url = endpoint_url

                if pagination_type == "page_number":
                    req_params[page_param] = str(current_page)
                    req_params[size_param] = str(page_size)
                elif pagination_type == "offset_limit":
                    req_params[page_param] = str(current_offset)
                    req_params[size_param] = str(page_size)
                elif pagination_type == "cursor":
                    if next_cursor:
                        req_params[cursor_param] = str(next_cursor)
                    req_params[size_param] = str(page_size)
                elif pagination_type == "link_header":
                    if next_link_url:
                        target_url = next_link_url
                    else:
                        req_params[size_param] = str(page_size)

                resp = self._request_with_retry(client, "GET", target_url, headers=headers, params=req_params)
                try:
                    payload = resp.json()
                except Exception as exc:
                    raise ConnectorError(f"Remote API at {target_url} returned non-JSON payload: {resp.text[:200]}") from exc

                # Extract items array
                items = _extract_by_json_path(payload, data_path)
                if items is None and isinstance(payload, list):
                    items = payload
                elif items is None and isinstance(payload, dict):
                    # Try common data keys if user didn't configure data_path
                    for candidate in ("data", "results", "items", "records", "rows"):
                        if isinstance(payload.get(candidate), list):
                            items = payload[candidate]
                            break
                    if items is None:
                        items = [payload]

                if not isinstance(items, list) or not items:
                    break

                for row in items:
                    if isinstance(row, dict):
                        yield row
                    else:
                        yield {"value": row}

                if len(items) < page_size and pagination_type in ("page_number", "offset_limit"):
                    break

                # Advance pagination
                if pagination_type == "page_number":
                    current_page += 1
                elif pagination_type == "offset_limit":
                    current_offset += len(items)
                elif pagination_type == "cursor":
                    extracted_cursor = _extract_by_json_path(payload, cursor_path)
                    if not extracted_cursor or extracted_cursor == next_cursor:
                        break
                    next_cursor = str(extracted_cursor)
                elif pagination_type == "link_header":
                    next_link_url = _extract_link_next(resp.headers.get("link"))
                    if not next_link_url:
                        break
                elif pagination_type == "none":
                    break

    def health(self, config: dict[str, Any]) -> HealthResult:
        """Measure API health and response latency."""
        start = time.perf_counter()
        test_res = self.test(config)
        latency = (time.perf_counter() - start) * 1000.0
        return HealthResult(
            reachable=test_res.ok,
            latency_ms=round(latency, 2),
            detail=test_res.detail,
        )

