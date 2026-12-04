"""Every Azure call coded apps make, with Agent Fabric's own identity.

ARM is called over REST, not the management SDKs: azure-mgmt-containerregistry 15
dropped the build APIs (Phase 0 finding) and the backend image ships no azure-mgmt-*.
Locally the identity is your `az login`; in Azure it is the deployer managed identity
(coded-apps/phase0/infra/main.bicep grants it exactly these calls).
"""
from __future__ import annotations

import asyncio
import os
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import httpx

ARM = "https://management.azure.com"
GRAPH = "https://graph.microsoft.com/v1.0"
API_APPS = "2024-03-01"
API_ACR_TASKS = "2019-06-01-preview"
API_MSI = "2023-01-31"
API_RBAC = "2022-04-01"
API_JOBS = "2025-07-01"      # jobs and queue-scaled apps: scale rules that sign in with the app's identity
API_STORAGE = "2023-05-01"
QUEUE_CONTRIBUTOR_ROLE = "974c5e8b-45b9-4653-ba55-5f855dd0fb88"   # Storage Queue Data Contributor
SECRETS_USER_ROLE = "4633458b-17de-408a-b874-0445c86b69e6"   # Key Vault Secrets User
SOURCE_CONTAINER = "coded-app-sources"


class AzureError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.status, self.code, self.message = status, code, message


def enabled() -> bool:
    return os.getenv("CODED_APPS_ENABLED", "false").strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Config:
    subscription_id: str
    tenant_id: str
    resource_group: str
    registry: str
    environment: str
    key_vault: str
    storage_account: str
    pull_identity_id: str
    sso_client_id: str

    @property
    def rg(self) -> str:
        return f"/subscriptions/{self.subscription_id}/resourceGroups/{self.resource_group}"

    @property
    def login_server(self) -> str:
        return f"{self.registry}.azurecr.io"

    @property
    def vault_url(self) -> str:
        return f"https://{self.key_vault}.vault.azure.net"


def config() -> Config:
    """Read from CODED_APPS_* (printed by coded-apps/phase0/infra/setup.ps1)."""
    values = {f: os.getenv(f"CODED_APPS_{f.upper()}", "").strip().strip("'\"") for f in Config.__dataclass_fields__}
    missing = [f"CODED_APPS_{f.upper()}" for f, v in values.items() if not v]
    if missing:
        raise RuntimeError(f"coded apps are switched on but not configured: set {', '.join(missing)}")
    return Config(**values)


_credential = None


def credential():
    global _credential
    if _credential is None:
        from azure.identity.aio import DefaultAzureCredential

        # Same chain as Blob storage and Key Vault elsewhere in the backend.
        _credential = DefaultAzureCredential(exclude_environment_credential=True,
                                             exclude_interactive_browser_credential=True)
    return _credential


async def _token(scope: str) -> str:
    return (await credential().get_token(scope)).token


async def _call(method: str, url: str, scope: str, body: dict | None = None,
                headers: dict | None = None) -> dict:
    async with httpx.AsyncClient(timeout=60) as client:
        auth = {"Authorization": f"Bearer {await _token(scope)}"}
        r = await client.request(method, url, json=body, headers={**auth, **(headers or {})})
        # Accepted with no body (e.g. a registry run): follow the operation until it has one.
        while r.status_code == 202 and not r.content and (poll := r.headers.get("location")):
            await asyncio.sleep(int(r.headers.get("retry-after", "3")))
            r = await client.get(poll, headers=auth)
    if r.status_code >= 400:
        try:
            err = r.json().get("error", {})
        except ValueError:
            err = {}
        raise AzureError(r.status_code, err.get("code", str(r.status_code)), err.get("message", r.text[:500]))
    return r.json() if r.content else {}


async def arm(method: str, path: str, api: str = API_APPS, body: dict | None = None) -> dict:
    sep = "&" if "?" in path else "?"
    return await _call(method, f"{ARM}{path}{sep}api-version={api}", "https://management.azure.com/.default", body)


async def graph(method: str, path: str, body: dict | None = None, headers: dict | None = None) -> dict:
    return await _call(method, f"{GRAPH}{path}", "https://graph.microsoft.com/.default", body, headers)


# ----------------------------------------------------------------------------- blob
def _blobs():
    from azure.storage.blob.aio import BlobServiceClient

    return BlobServiceClient(f"https://{config().storage_account}.blob.core.windows.net", credential=credential())


async def upload_blob(name: str, path: str) -> None:
    async with _blobs() as svc:
        with open(path, "rb") as fh:
            await svc.get_blob_client(SOURCE_CONTAINER, name).upload_blob(fh, overwrite=True)


async def download_blob(name: str, path: str) -> None:
    async with _blobs() as svc:
        stream = await svc.get_blob_client(SOURCE_CONTAINER, name).download_blob()
        with open(path, "wb") as fh:
            await stream.readinto(fh)


async def read_url(name: str, minutes: int = 120) -> str:
    """A read-only URL for one blob, signed with a user-delegation key (the account has no shared keys)."""
    from azure.storage.blob import BlobSasPermissions, generate_blob_sas

    start = datetime.now(timezone.utc) - timedelta(minutes=5)
    expiry = start + timedelta(minutes=minutes)
    account = config().storage_account
    async with _blobs() as svc:
        key = await svc.get_user_delegation_key(start, expiry)
    sas = generate_blob_sas(account, SOURCE_CONTAINER, name, user_delegation_key=key,
                            permission=BlobSasPermissions(read=True), start=start, expiry=expiry)
    return f"https://{account}.blob.core.windows.net/{SOURCE_CONTAINER}/{name}?{sas}"


# ----------------------------------------------------------------------------- key vault
def _vault():
    from azure.keyvault.secrets.aio import SecretClient

    return SecretClient(config().vault_url, credential())


async def set_secret(name: str, value: str) -> None:
    from azure.core.exceptions import ResourceExistsError

    async with _vault() as kv:
        try:
            await kv.set_secret(name, value)
        except ResourceExistsError:  # deleted earlier and still in soft-delete: bring it back, then overwrite
            await kv.recover_deleted_secret(name)   # the async client waits for the recovery itself
            await kv.set_secret(name, value)


async def get_secret(name: str) -> str:
    async with _vault() as kv:
        return (await kv.get_secret(name)).value


async def delete_secret(name: str) -> None:
    from azure.core.exceptions import ResourceNotFoundError

    async with _vault() as kv:
        try:
            await kv.delete_secret(name)   # the async client waits for the deletion and returns it (no poller)
        except ResourceNotFoundError:
            pass


# ----------------------------------------------------------------------------- identities
async def ensure_identity(name: str, tags: dict[str, str]) -> dict:
    """A user-assigned identity for one app in one environment: id and principalId."""
    cfg = config()
    env = await arm("GET", f"{cfg.rg}/providers/Microsoft.App/managedEnvironments/{cfg.environment}")
    found = await arm("PUT", f"{cfg.rg}/providers/Microsoft.ManagedIdentity/userAssignedIdentities/{name}",
                      API_MSI, {"location": env["location"], "tags": tags})
    return {"id": found["id"], "principalId": found["properties"]["principalId"],
            "clientId": found["properties"]["clientId"]}


async def grant_secret_read(principal_id: str, secret_name: str) -> None:
    """Key Vault Secrets User on ONE secret: the app can read its own secrets and nobody else's."""
    cfg = config()
    await _grant(f"{cfg.rg}/providers/Microsoft.KeyVault/vaults/{cfg.key_vault}/secrets/{secret_name}",
                 SECRETS_USER_ROLE, principal_id)


async def _grant(scope: str, role: str, principal_id: str) -> None:
    """One role on one resource for one identity; idempotent, and patient with a brand-new identity."""
    cfg = config()
    assignment = uuid.uuid5(uuid.NAMESPACE_URL, f"{scope}|{principal_id}")
    body = {"properties": {
        "roleDefinitionId": f"/subscriptions/{cfg.subscription_id}/providers/Microsoft.Authorization/roleDefinitions/{role}",
        "principalId": principal_id, "principalType": "ServicePrincipal"}}
    for attempt in range(12):  # a new identity takes a little while to reach Entra
        try:
            await arm("PUT", f"{scope}/providers/Microsoft.Authorization/roleAssignments/{assignment}", API_RBAC, body)
            return
        except AzureError as exc:
            if exc.code == "RoleAssignmentExists":
                return
            if exc.code != "PrincipalNotFound" or attempt == 11:
                raise
            await asyncio.sleep(10)


# ----------------------------------------------------------------------------- queues (plan 6.1)
def _queue_path(name: str) -> str:
    cfg = config()
    return f"{cfg.rg}/providers/Microsoft.Storage/storageAccounts/{cfg.storage_account}/queueServices/default/queues/{name}"


async def ensure_queue(name: str, app_id: str) -> str:
    """A Storage queue for one app (marked with its id, so deleting the app finds it); returns its URL."""
    await arm("PUT", _queue_path(name), API_STORAGE, {"properties": {"metadata": {"helixappid": app_id.replace("-", "")}}})
    return f"https://{config().storage_account}.queue.core.windows.net/{name}"


async def grant_queue_access(principal_id: str, name: str) -> None:
    """Send, read and delete messages on ONE queue: the app's own."""
    await _grant(_queue_path(name), QUEUE_CONTRIBUTOR_ROLE, principal_id)


async def queues(app_id: str) -> list[str]:
    cfg = config()
    listing = await arm("GET", f"{cfg.rg}/providers/Microsoft.Storage/storageAccounts/{cfg.storage_account}"
                               f"/queueServices/default/queues", API_STORAGE)
    mark = app_id.replace("-", "")
    return [q["name"] for q in listing.get("value", [])
            if ((q.get("properties") or {}).get("metadata") or {}).get("helixappid") == mark]


async def delete_queue(name: str) -> None:
    try:
        await arm("DELETE", _queue_path(name), API_STORAGE)
    except AzureError as exc:
        if exc.status != 404:
            raise


# ----------------------------------------------------------------------------- state and logs
def _app(name: str) -> str:
    return f"{config().rg}/providers/Microsoft.App/containerApps/{name}"


async def revision_state(name: str) -> dict:
    """What the serving revision of a container app is doing: runningState and replica count."""
    try:
        live = await arm("GET", _app(name))
    except AzureError as exc:
        if exc.status == 404:
            return {"state": "NotDeployed", "replicas": 0}
        raise
    revision = live["properties"].get("latestReadyRevisionName")
    if not revision:
        return {"state": "NoHealthyRevision", "replicas": 0}
    props = (await arm("GET", f"{_app(name)}/revisions/{revision}"))["properties"]
    return {"state": props.get("runningState", ""), "replicas": props.get("replicas", 0), "revision": revision}


async def log_tail(name: str, container: str, lines: int) -> list[str] | None:
    """The last lines from a running replica, live; None when the app has scaled to zero."""
    live = await arm("GET", _app(name))
    revision = live["properties"].get("latestReadyRevisionName")
    replicas = (await arm("GET", f"{_app(name)}/revisions/{revision}/replicas"))["value"] if revision else []
    if not replicas:
        return None
    token = (await arm("POST", f"{_app(name)}/getAuthToken"))["properties"]["token"]
    base = live["properties"]["eventStreamEndpoint"].rsplit("/eventstream", 1)[0]
    url = f"{base}/revisions/{revision}/replicas/{replicas[0]['name']}/containers/{container}/logstream"
    async with httpx.AsyncClient(timeout=30) as client:
        r = await client.get(url, params={"tailLines": lines, "follow": "false"},
                             headers={"Authorization": f"Bearer {token}"})
    if r.status_code >= 400:
        raise AzureError(r.status_code, "LogStream", r.text[:300])
    banner = ("Connecting to the container", "Successfully Connected to container")
    return [line for line in r.text.splitlines() if line.strip() and not any(b in line for b in banner)]


async def log_history(name: str, lines: int, *, job: bool = False, execution: str | None = None) -> list[str]:
    """Stored console logs from Log Analytics: there even when scaled to zero, a few minutes behind.
    For a job, `name` is the job and `execution` narrows it to one run."""
    cfg = config()
    env = await arm("GET", f"{cfg.rg}/providers/Microsoft.App/managedEnvironments/{cfg.environment}")
    workspace = env["properties"]["appLogsConfiguration"]["logAnalyticsConfiguration"]["customerId"]
    column = "ContainerJobName_s" if job else "ContainerAppName_s"   # names are built from validated parts
    run = f"| where ContainerGroupName_s startswith '{execution}' " if execution else ""
    query = (f"ContainerAppConsoleLogs_CL | where {column} == '{name}' {run}"
             f"| project TimeGenerated, Log_s | order by TimeGenerated desc | take {int(lines)}")
    try:
        found = await _call("POST", f"https://api.loganalytics.io/v1/workspaces/{workspace}/query",
                            "https://api.loganalytics.io/.default", {"query": query, "timespan": "P7D"})
    except AzureError as exc:
        if "ContainerAppConsoleLogs_CL" in exc.message:  # the table appears with the first log line
            return []
        raise
    return [f"{when}  {text}" for when, text in reversed(found["tables"][0]["rows"])]


# ----------------------------------------------------------------------------- entra
async def find_user(email: str) -> str | None:
    """Entra object id for an email: a member's UPN or mail, or a guest's original address."""
    email = email.replace("'", "''")
    for flt, advanced in ((f"userPrincipalName eq '{email}' or mail eq '{email}'", False),
                          (f"otherMails/any(m:m eq '{email}')", True)):
        found = await graph("GET", f"/users?$filter={flt}&$select=id" + ("&$count=true" if advanced else ""),
                            headers={"ConsistencyLevel": "eventual"} if advanced else None)
        if found.get("value"):
            return found["value"][0]["id"]
    return None


async def add_redirect_uri(uri: str) -> None:
    """Register an app's sign-in callback on the shared sign-in app registration."""
    app = await graph("GET", f"/applications(appId='{config().sso_client_id}')?$select=id,web")
    uris = app.get("web", {}).get("redirectUris", [])
    if uri not in uris:
        await graph("PATCH", f"/applications/{app['id']}", {"web": {"redirectUris": [*uris, uri]}})


async def remove_redirect_uris(prefixes: list[str]) -> list[str]:
    """Take a deleted app's sign-in callbacks off the shared sign-in app registration; returns those removed."""
    app = await graph("GET", f"/applications(appId='{config().sso_client_id}')?$select=id,web")
    uris = app.get("web", {}).get("redirectUris", [])
    gone = [u for u in uris if any(u.startswith(p) for p in prefixes)]
    if gone:
        await graph("PATCH", f"/applications/{app['id']}", {"web": {"redirectUris": [u for u in uris if u not in gone]}})
    return gone


# ----------------------------------------------------------------------------- removal (plan 4.2)
async def container_apps(app_id: str, env: str | None = None) -> list[dict]:
    """An app's container apps (its services and entry points), found by their helix tags.

    ponytail: one page of the listing (100 apps); follow nextLink when the sandbox outgrows it."""
    listing = await arm("GET", f"{config().rg}/providers/Microsoft.App/containerApps")
    return [ca for ca in listing.get("value", []) if (ca.get("tags") or {}).get("helix-app-id") == app_id
            and (env is None or ca["tags"].get("helix-env") == env)]


async def jobs(app_id: str, env: str | None = None) -> list[dict]:
    """An app's Container Apps jobs (release steps, scheduled and queue jobs), found by their helix tags."""
    listing = await arm("GET", f"{config().rg}/providers/Microsoft.App/jobs")
    return [j for j in listing.get("value", []) if (j.get("tags") or {}).get("helix-app-id") == app_id
            and (env is None or j["tags"].get("helix-env") == env)]


async def delete_job(name: str) -> None:
    try:
        await arm("DELETE", f"{config().rg}/providers/Microsoft.App/jobs/{name}")
    except AzureError as exc:
        if exc.status != 404:
            raise


async def delete_container_app(name: str) -> None:
    try:
        await arm("DELETE", _app(name))
    except AzureError as exc:
        if exc.status != 404:
            raise


async def delete_identity(name: str) -> bool:
    """An app identity and every role assignment it holds (left behind they show as 'Unknown')."""
    cfg = config()
    path = f"{cfg.rg}/providers/Microsoft.ManagedIdentity/userAssignedIdentities/{name}"
    try:
        found = await arm("GET", path, API_MSI)
    except AzureError as exc:
        if exc.status == 404:
            return False
        raise
    principal = found["properties"]["principalId"]
    held = await arm("GET", f"/subscriptions/{cfg.subscription_id}/providers/Microsoft.Authorization/roleAssignments"
                            f"?$filter=principalId%20eq%20'{principal}'", API_RBAC)
    for assignment in held.get("value", []):
        await arm("DELETE", assignment["id"], API_RBAC)
    await arm("DELETE", path, API_MSI)
    return True


async def delete_secrets(prefix: str) -> list[str]:
    async with _vault() as kv:
        names = [p.name async for p in kv.list_properties_of_secrets() if p.name.startswith(prefix)]
    for name in names:
        await delete_secret(name)
    return names


async def delete_blobs(prefix: str) -> int:
    async with _blobs() as svc:
        container = svc.get_container_client(SOURCE_CONTAINER)
        names = [b.name async for b in container.list_blobs(name_starts_with=prefix)]
        for name in names:
            await container.delete_blob(name)
    return len(names)


async def _registry_call(client: httpx.AsyncClient, method: str, url: str, **kw) -> httpx.Response:
    r = await client.request(method, url, **kw)
    if r.status_code >= 400 and r.status_code != 404:
        raise AzureError(r.status_code, "Registry", r.text[:300])
    return r


async def _registry_auth(client: httpx.AsyncClient, scope: str) -> dict:
    """A bearer header for the registry's own API (exchange: Entra token -> refresh token -> scoped token)."""
    cfg = config()
    server = cfg.login_server
    refresh = (await _registry_call(client, "POST", f"https://{server}/oauth2/exchange", data={
        "grant_type": "access_token", "service": server, "tenant": cfg.tenant_id,
        "access_token": await _token("https://management.azure.com/.default")})).json()["refresh_token"]
    token = (await _registry_call(client, "POST", f"https://{server}/oauth2/token", data={
        "grant_type": "refresh_token", "service": server, "scope": scope, "refresh_token": refresh})).json()
    return {"Authorization": f"Bearer {token['access_token']}"}


async def image_size(repository: str, digest: str) -> int:
    """An image's compressed size in the registry: its layers plus its config."""
    server = config().login_server
    async with httpx.AsyncClient(timeout=60) as client:
        headers = await _registry_auth(client, f"repository:{repository}:pull")
        manifest = (await _registry_call(client, "GET", f"https://{server}/v2/{repository}/manifests/{digest}", headers={
            **headers, "Accept": "application/vnd.docker.distribution.manifest.v2+json, "
                                 "application/vnd.oci.image.manifest.v1+json"})).json()
    return manifest["config"]["size"] + sum(layer["size"] for layer in manifest["layers"])


async def delete_repositories(prefix: str) -> list[str]:
    """Delete the registry repositories under `prefix` with the registry's own API (ARM has no such call).
    Needs AcrDelete on the registry for the identity Agent Fabric runs as."""
    server = config().login_server
    async with httpx.AsyncClient(timeout=60) as client:
        catalog = await _registry_call(client, "GET", f"https://{server}/acr/v1/_catalog", params={"n": 1000},
                                       headers=await _registry_auth(client, "registry:catalog:*"))
        repos = [r for r in catalog.json().get("repositories") or [] if r.startswith(prefix)]
        for repo in repos:
            await _registry_call(client, "DELETE", f"https://{server}/acr/v1/{repo}",
                                 headers=await _registry_auth(client, f"repository:{repo}:delete"))
    return repos
