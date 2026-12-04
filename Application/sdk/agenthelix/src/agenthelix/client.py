"""Talking to Agent Fabric: sign-in, the source archive, and the coded-apps API. Standard library only."""
from __future__ import annotations

import io
import json
import os
import tarfile
import urllib.error
import urllib.request
from http.cookies import SimpleCookie
from pathlib import Path

from .files import upload_files

HOME = Path(os.environ.get("HELIX_HOME") or Path.home() / ".helix")
CREDENTIALS = HOME / "credentials.json"
# The control plane sends both tokens ONLY as cookies, never in the body (platform app/api/auth.py, AuthOut).
ACCESS_COOKIE = "access_token_ag"
REFRESH_COOKIE = "refresh_token_ag"


def _message(detail) -> str:
    if not isinstance(detail, dict):
        return str(detail)
    if isinstance(detail.get("error"), dict):  # the control plane's shape
        return detail["error"].get("message") or json.dumps(detail)
    extra = [f"  {x}" for x in detail.get("errors", []) + detail.get("organisations", [])]
    return "\n".join([detail.get("message", ""), *extra]).strip() or json.dumps(detail)


class ApiError(Exception):
    def __init__(self, status: int, detail):
        super().__init__(_message(detail))
        self.status = status


def _http(method: str, url: str, body=None, *, data: bytes | None = None, headers: dict | None = None,
          timeout: int = 300):
    hdrs = {"Accept": "application/json", **(headers or {})}
    if body is not None:
        data, hdrs["Content-Type"] = json.dumps(body).encode(), "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            payload = r.read()
            return (json.loads(payload) if payload else {}), r.headers
    except urllib.error.HTTPError as exc:
        payload = exc.read()
        try:
            detail = json.loads(payload).get("detail", payload.decode())
        except ValueError:
            detail = payload.decode("utf-8", "replace")[:500] or exc.reason
        raise ApiError(exc.code, detail) from None
    except urllib.error.URLError as exc:
        raise ApiError(0, f"cannot reach {url}: {exc.reason}") from None


def _cookie(headers, name: str) -> str | None:
    for raw in headers.get_all("Set-Cookie") or []:
        jar = SimpleCookie()
        jar.load(raw)
        if name in jar:
            return jar[name].value
    return None


def _load() -> dict:
    try:
        return json.loads(CREDENTIALS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save(creds: dict) -> None:
    HOME.mkdir(parents=True, exist_ok=True)
    CREDENTIALS.write_text(json.dumps(creds, indent=2), encoding="utf-8")
    os.chmod(CREDENTIALS, 0o600)


def _tokens(headers) -> tuple[str, str | None]:
    access = _cookie(headers, ACCESS_COOKIE)
    if not access:
        raise ApiError(502, "the sign-in service answered without a session cookie; check the --platform address")
    return access, _cookie(headers, REFRESH_COOKIE)


def login(api: str, platform: str, email: str, password: str) -> dict:
    _, headers = _http("POST", f"{platform.rstrip('/')}/platform/v1/auth/login",
                       {"email": email, "password": password})
    access, refresh = _tokens(headers)
    creds = {"api": api.rstrip("/"), "platform": platform.rstrip("/"), "email": email,
             "access_token": access, "refresh_token": refresh}
    _save(creds)
    return creds


def device_login(api: str, platform: str, tenant: str, client_id: str, *, show=print,
                 authority: str = "https://login.microsoftonline.com") -> dict:
    """Sign in with a browser on any device (Entra device-code flow; SDK plan, Phase 4).

    The Entra ID token is traded at the control plane's own Azure sign-in (`/auth/sso/azure`), which checks it as
    the web sign-in does. No password ever reaches this machine.
    """
    import time
    from urllib.parse import urlencode

    def form(url: str, fields: dict) -> dict:
        req = urllib.request.Request(url, data=urlencode(fields).encode(), method="POST",
                                     headers={"Content-Type": "application/x-www-form-urlencoded"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:  # noqa: S310 -- Entra
                return json.loads(r.read())
        except urllib.error.HTTPError as exc:
            return json.loads(exc.read() or b"{}")

    base = f"{authority.rstrip('/')}/{tenant}/oauth2/v2.0"
    code = form(f"{base}/devicecode", {"client_id": client_id, "scope": "openid profile email offline_access"})
    if "device_code" not in code:
        raise ApiError(400, code.get("error_description") or "Entra did not start the sign-in")
    show(code.get("message") or f"Open {code['verification_uri']} and enter {code['user_code']}")
    interval, deadline = int(code.get("interval", 5)), time.monotonic() + int(code.get("expires_in", 900))
    while time.monotonic() < deadline:
        time.sleep(interval)
        got = form(f"{base}/token", {"grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                                     "client_id": client_id, "device_code": code["device_code"]})
        if "id_token" in got:
            body, headers = _http("POST", f"{platform.rstrip('/')}/platform/v1/auth/sso/azure",
                                  {"idToken": got["id_token"]})
            access, refresh = _tokens(headers)
            creds = {"api": api.rstrip("/"), "platform": platform.rstrip("/"),
                     "email": (body or {}).get("email") or "", "access_token": access, "refresh_token": refresh}
            _save(creds)
            return creds
        if got.get("error") == "slow_down":
            interval += 5
        elif got.get("error") != "authorization_pending":
            raise ApiError(401, got.get("error_description") or got.get("error") or "sign-in failed")
    raise ApiError(401, "the sign-in code expired: run `helix login --device` again")


def index_url() -> str:
    """Where pip and uv install the SDK from, signed in as you: the platform's package gateway with a fresh access
    token (it lasts minutes, so the address is useless once the install is done). No Azure credentials involved."""
    from urllib.parse import urlsplit

    client = Client()
    if not client.fixed:
        client._refresh()                       # a token with its full lifetime ahead, for a long install
    token = client.fixed or client.creds["access_token"]
    base = urlsplit(client.api)
    return f"{base.scheme}://__token__:{token}@{base.netloc}/api/sdk/pypi/simple/"


class Client:
    """The coded-apps API, signed in as you. HELIX_TOKEN and HELIX_URL override the saved sign-in (CI)."""

    def __init__(self) -> None:
        self.creds = _load()
        self.fixed = os.environ.get("HELIX_TOKEN")
        self.api = (os.environ.get("HELIX_URL") or self.creds.get("api") or "http://localhost:7860").rstrip("/")
        if not (self.fixed or self.creds.get("access_token")):
            raise ApiError(401, "not signed in: run `helix login`")

    def _refresh(self) -> bool:
        if self.fixed or not self.creds.get("refresh_token"):
            return False
        # Refresh tokens are single-use: the new one must be saved, or the next refresh signs you out.
        _, headers = _http("POST", f"{self.creds['platform']}/platform/v1/auth/refresh",
                           headers={"Cookie": f"{REFRESH_COOKIE}={self.creds['refresh_token']}"})
        access, refresh = _tokens(headers)
        self.creds["access_token"], self.creds["refresh_token"] = access, refresh or self.creds["refresh_token"]
        _save(self.creds)
        return True

    def call(self, method: str, path: str, body=None, *, data: bytes | None = None, content_type: str | None = None):
        for first in (True, False):
            token = self.fixed or self.creds["access_token"]
            headers = {"Authorization": f"Bearer {token}"} | ({"Content-Type": content_type} if content_type else {})
            try:
                return _http(method, f"{self.api}/api{path}", body, data=data, headers=headers)[0]
            except ApiError as exc:
                if exc.status == 401 and first:
                    try:
                        if self._refresh():
                            continue
                    except ApiError:
                        pass
                    raise ApiError(401, "your sign-in has expired: run `helix login`") from None
                raise

    def find_app(self, name: str, org: str | None = None) -> dict | None:
        apps = [a for a in self.call("GET", f"/apps?name={name}") if not org or a["org_id"] == org]
        if len(apps) > 1:
            raise ApiError(400, f"'{name}' exists in several organisations; pass --org "
                                + " or --org ".join(a["org_id"] for a in apps))
        return apps[0] if apps else None


def choose_project(projects: list[dict], wanted: str | None) -> dict:
    """The project a new app goes into: --project by name or id, or the only project there is."""
    names = ", ".join(p["name"] for p in projects)
    if wanted:
        hits = [p for p in projects if wanted == p["id"] or wanted.lower() == p["name"].lower()]
        if len(hits) == 1:
            return hits[0]
        raise ApiError(400, f"no single project called '{wanted}'. Your projects: {names or 'none'}")
    if len(projects) == 1:
        return projects[0]
    if not projects:
        raise ApiError(400, "you have no projects yet: create one in Agent Fabric (Projects → Blank project)")
    raise ApiError(400, f"choose the project for this app: helix deploy --project <name>. Your projects: {names}")


def pack(root: Path) -> bytes:
    """The source archive: every file `helix validate` counts, nothing in .helixignore."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for rel, _ in sorted(upload_files(root)):
            tar.add(root / rel, arcname=rel, recursive=False)
    return buf.getvalue()
