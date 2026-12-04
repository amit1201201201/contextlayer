"""The SDK's package gateway: developers install `agenthelix` with their Agent Helix account, never Azure credentials.

    pip install agenthelix --index-url https://<platform>/api/sdk/pypi/simple/   (asks: Agent Helix email, password)
    helix auth                                                                   (signs the CLI in, same account)

The packages live on the private Azure Artifacts feed (`agenthelix-sdk`). The platform reaches it with ONE read-only
token from Key Vault (AGENTCORE_KEY_VAULT_SDK_FEED_PAT_SECRET_NAME) that no developer ever sees, however many there
are. Every active Agent Helix account may download (user decision, 2026-11-05).

Credentials are HTTP Basic, as pip sends them:
- `email:password`, checked by the control plane's own sign-in, so a deactivated account is refused there;
- `__token__:<platform access token>`, what `helix upgrade` sends (minutes-long, no password);
- `__build__:<build pass>`, what the platform's own image builds send (`build_index_url`): signed here, an hour long,
  good for nothing but package downloads, so it does no harm in an image's build history.

Every package pip asks for goes through here, dependencies included (the feed passes PyPI through), so one index URL
is enough and nothing is fetched from an index a squatter could publish `agenthelix` to.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import os
import re
import time
from html import escape
from urllib.parse import urljoin

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, StreamingResponse
from loguru import logger

router = APIRouter(prefix="/sdk", tags=["SDK packages"])

FEED = os.getenv("AGENTCORE_SDK_FEED_URL",
                 "https://pkgs.dev.azure.com/agenthelix/agenthelix/_packaging/agenthelix-sdk").rstrip("/")
#: Only the feed's own organisation may be fetched through a download link: the link carries the upstream URL.
FEED_ORIGIN = "/".join(FEED.split("/")[:4]) + "/"          # https://pkgs.dev.azure.com/agenthelix/
REALM = 'Basic realm="Agent Helix SDK"'
PASSWORD_OK_SECONDS = 600
_password_ok: dict[str, float] = {}      # sha256(email:password) -> until; pip makes dozens of requests per install


def _ask(message: str = "Sign in with your Agent Helix email and password.") -> HTTPException:
    return HTTPException(status_code=401, detail=message, headers={"WWW-Authenticate": REALM})


def _control_plane() -> str:
    return (os.getenv("PLATFORM_CONTROL_PLANE_URL") or os.getenv("PLATFORM_BASE_URL")
            or "http://localhost:8007").rstrip("/")


async def authorized(request: Request) -> None:
    """Any active Agent Helix account, as `email:password` or `__token__:<access token>`; 401 + Basic otherwise."""
    raw = request.headers.get("authorization", "")
    if not raw[:6].lower() == "basic ":
        raise _ask()
    try:
        user, _, secret = base64.b64decode(raw[6:].strip(), validate=True).decode("utf-8").partition(":")
    except (binascii.Error, UnicodeDecodeError):
        raise _ask() from None
    if not secret:
        raise _ask()
    if user == "__build__":
        if not _build_pass_ok(secret):
            raise _ask("That build pass has expired.")
        return
    if user == "__token__":
        from agentcore.services.auth.platform_identity import verify_platform_token

        try:
            await verify_platform_token(secret)
        except HTTPException:
            raise _ask("That sign-in has expired: run `helix login` (or the installer) again.") from None
        return
    key = hashlib.sha256(f"{user.strip().lower()}:{secret}".encode()).hexdigest()
    if _password_ok.get(key, 0) > time.monotonic():
        return
    from agentcore.services import http_client

    r = await http_client.client().post(f"{_control_plane()}/platform/v1/auth/login",
                                        json={"email": user.strip(), "password": secret}, timeout=20)
    if r.status_code != 200:
        try:
            message = (r.json().get("error") or {}).get("message") or ""
        except ValueError:
            message = ""
        raise _ask(message or "Agent Helix did not accept that email and password.")
    _password_ok[key] = time.monotonic() + PASSWORD_OK_SECONDS


BUILD_PASS_SECONDS = 3600


def _build_key() -> bytes:
    key = os.getenv("AGENTCORE_INTERNAL_SECRET", "")
    if not key:
        raise HTTPException(status_code=503, detail="Build passes are not configured (AGENTCORE_INTERNAL_SECRET).")
    return hashlib.sha256(b"agenthelix-sdk-build-pass:" + key.encode()).digest()


def build_pass(now: float | None = None) -> str:
    """An hour-long pass for one image build to install the SDK from this gateway (and nothing else)."""
    until = int((now or time.time()) + BUILD_PASS_SECONDS)
    return f"{until}.{hmac.new(_build_key(), str(until).encode(), hashlib.sha256).hexdigest()}"


def _build_pass_ok(token: str) -> bool:
    until, _, sig = token.partition(".")
    if not until.isdigit() or int(until) < time.time():
        return False
    return hmac.compare_digest(sig, hmac.new(_build_key(), until.encode(), hashlib.sha256).hexdigest())


def build_index_url() -> str | None:
    """The index an image build installs from (`PIP_INDEX_URL` / `UV_INDEX_URL`), or None when the gateway has no
    address Azure can reach (CODED_APPS_SDK_INDEX_URL unset: a laptop platform). Builds run in Azure, outside the apps'
    environment, so this is the platform's PUBLIC address."""
    base = os.getenv("CODED_APPS_SDK_INDEX_URL", "").strip().rstrip("/")
    if not base:
        return None
    scheme, _, rest = base.partition("://")
    return f"{scheme}://__build__:{build_pass()}@{rest}/"


_pat_cache: dict[str, tuple[str, float]] = {}


def _feed_auth() -> dict[str, str]:
    """The platform's read-only feed token, from Key Vault, cached five minutes (a rotation lands without restart)."""
    name = os.getenv("AGENTCORE_KEY_VAULT_SDK_FEED_PAT_SECRET_NAME", "agenthelix-ado-feed-read-pat")
    hit = _pat_cache.get(name)
    if not hit or hit[1] < time.monotonic():
        from agentcore.services.settings.key_vault import KeyVaultConfig, KeyVaultSecretStore

        vault = os.getenv("AGENTCORE_KEY_VAULT_URL", "").strip()
        store = KeyVaultSecretStore.from_config(KeyVaultConfig(vault_url=vault)) if vault else None
        pat = store.get_secret(name) if store else None
        if not pat:
            logger.error("SDK feed token {} is missing from Key Vault", name)
            raise HTTPException(status_code=503, detail="The SDK feed is not configured on this platform yet.")
        hit = _pat_cache[name] = (pat, time.monotonic() + 300)
    return {"Authorization": "Basic " + base64.b64encode(f":{hit[0]}".encode()).decode()}


def _ref(url: str) -> str:
    return base64.urlsafe_b64encode(url.encode()).decode().rstrip("=")


def _unref(ref: str) -> str:
    try:
        url = base64.urlsafe_b64decode(ref + "=" * (-len(ref) % 4)).decode()
    except (binascii.Error, UnicodeDecodeError):
        raise HTTPException(status_code=404, detail="No such file.") from None
    if not url.startswith(FEED_ORIGIN):
        raise HTTPException(status_code=404, detail="No such file.")
    return url


def upstream_file(ref: str, filename: str) -> str:
    """The feed URL a download link stands for. pip asks for `<file>.metadata` first when the page advertises it
    (`data-core-metadata`, PEP 658) and checks THAT hash, so the metadata request must fetch the feed's metadata file,
    not the whole wheel."""
    url = _unref(ref)
    if filename.endswith(".metadata") and not url.endswith(".metadata"):
        url += ".metadata"
    return url


_HREF = re.compile(r'href="([^"]+)"')


def rewrite(page: str, page_url: str, prefix: str) -> str:
    """The feed's project page, with every file link sent through this gateway. The link ends with the file's own
    name (pip reads the version and tags from it) and keeps its `#sha256=` fragment (pip checks the download)."""

    def one(m: re.Match) -> str:
        target = urljoin(page_url, m.group(1).replace("&amp;", "&"))
        url, _, fragment = target.partition("#")
        if not url.startswith(FEED_ORIGIN):
            return m.group(0)
        name = url.rsplit("/", 1)[-1].split("?", 1)[0]
        return f'href="{prefix}/download/{_ref(url)}/{escape(name)}{"#" + fragment if fragment else ""}"'

    return _HREF.sub(one, page)


def _prefix(request: Request) -> str:
    """Where this gateway's pypi routes are, as the caller sees them (behind nginx / Vite the path is the same)."""
    return request.url.path.split("/simple", 1)[0]


@router.get("/pypi/simple/", response_class=HTMLResponse)
async def simple_root(request: Request):
    await authorized(request)
    return HTMLResponse('<!DOCTYPE html><html><body><a href="agenthelix/">agenthelix</a></body></html>')


@router.get("/pypi/simple/{project}/", response_class=HTMLResponse)
async def simple_project(project: str, request: Request):
    await authorized(request)
    if not re.fullmatch(r"[A-Za-z0-9._-]+", project):
        raise HTTPException(status_code=404, detail="No such project.")
    page_url = f"{FEED}/pypi/simple/{project}/"
    async with httpx.AsyncClient(timeout=60, follow_redirects=True) as feed:
        r = await feed.get(page_url, headers=_feed_auth() | {"Accept": "text/html"})
    if r.status_code == 404:
        raise HTTPException(status_code=404, detail=f"No project {project} on the SDK feed.")
    if r.status_code in (401, 403):
        logger.error("The SDK feed refused the platform's token ({}): it may have expired", r.status_code)
        raise HTTPException(status_code=502, detail="The platform could not read the SDK feed.")
    r.raise_for_status()
    return HTMLResponse(rewrite(r.text, str(r.url), _prefix(request)))


@router.get("/pypi/download/{ref}/{filename}")
async def download(ref: str, filename: str, request: Request):
    await authorized(request)
    url = upstream_file(ref, filename)
    feed = httpx.AsyncClient(timeout=300, follow_redirects=True)   # a redirect to blob storage drops our auth header
    upstream = await feed.send(feed.build_request("GET", url, headers=_feed_auth()), stream=True)
    if upstream.status_code != 200:
        await upstream.aclose()
        await feed.aclose()
        raise HTTPException(status_code=404 if upstream.status_code == 404 else 502, detail="Download failed.")

    async def body():
        try:
            # The file's own bytes: the feed may send them compressed (Content-Encoding), and passing the raw stream
            # on without that header gave pip a gzip where it expected the wheel -- and a sha256 mismatch.
            async for chunk in upstream.aiter_bytes():
                yield chunk
        finally:
            await upstream.aclose()
            await feed.aclose()

    headers = {"Content-Disposition": f'attachment; filename="{filename}"'}
    if upstream.headers.get("content-length") and not upstream.headers.get("content-encoding"):
        headers["Content-Length"] = upstream.headers["content-length"]
    return StreamingResponse(body(), media_type=upstream.headers.get("content-type", "application/octet-stream"),
                             headers=headers)
