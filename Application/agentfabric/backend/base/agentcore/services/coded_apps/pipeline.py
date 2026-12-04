"""From an uploaded snapshot to a running app (plan sections 2.3-2.6).

    unpack + re-validate -> build each service in the registry -> deploy each service
    (health-gated) -> deploy the entry point (router + sign-in) -> smoke-check the URL

THE HEALTH GATE IS AZURE'S OWN. Apps run in single-revision mode: a new revision takes
traffic only once its readiness probe passes, and until then the previous one keeps
serving. Measured on the sandbox (2026-10-22): a revision whose probe never passes sits
in `Activating` and turns `ActivationFailed` after ~4.5 min while the old one answers
200 throughout. On failure we re-apply the previous configuration, so what is
deployed always matches what is serving.
"""
from __future__ import annotations

import asyncio
import io
import os
import re
import secrets as pysecrets
import tarfile
import tempfile
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from uuid import UUID

import httpx
from loguru import logger
from sqlmodel import select

from . import azure, signin
from .azure import AzureError

ENVIRONMENTS = ("dev", "uat")          # deployable directly; PROD only through an approved promotion (plan 4.1)
SIZES = {"S": (0.5, "1Gi"), "M": (1.0, "2Gi"), "L": (2.0, "4Gi")}
MAX_UPLOAD = 200 * 1024 * 1024         # same limit `helix validate` checks
MAX_UNPACKED = 1024 * 1024 * 1024
MAX_FILES = 50_000
GATE_SECONDS = 600
MAX_IMAGE = int(os.getenv("CODED_APPS_MAX_IMAGE_MB", "2048")) * 2**20   # compressed, in the registry (D9)
MAX_REPLICAS = {"dev": 10, "uat": 10, "prod": 30}   # per service (decision D9); higher asks are capped
DOCKER_CLI = "docker:27-cli"
TRIVY = "aquasec/trivy:0.58.1"         # the PROD vulnerability gate (plan 4.3)
EDGE_PORT = 8080
EDGE_IMAGE = "helix/edge:1.27"         # nginx-unprivileged, imported into the registry by setup.ps1
DONE = {"Succeeded", "Failed", "Canceled", "Error", "Timeout"}
ANSI = re.compile(r"\x1b\[[0-9;]*m")   # docker colours stderr lines

_events: dict[UUID, list[str]] = {}
_tasks: dict[UUID, asyncio.Task] = {}


class Failed(Exception):
    """A deploy stopped for a reason the developer can act on; the message says what to do."""


def events(deployment_id: UUID, after: int = 0) -> list[str]:
    return _events.get(deployment_id, [])[after:]


def in_progress(deployment_id: UUID) -> bool:
    task = _tasks.get(deployment_id)
    return task is not None and not task.done()


def start(deployment_id: UUID) -> None:
    # ponytail: in-process task; a backend restart ends it (the API then reports it interrupted).
    # Move to the job queue when deploys must survive restarts.
    _events[deployment_id] = []
    _tasks[deployment_id] = asyncio.create_task(_run(deployment_id))


# ----------------------------------------------------------------------------- names
def app_identity_name(app_id: UUID, env: str) -> str:
    return f"id-ca-{app_id.hex}-{env}"


def vault_secret_name(app_id: UUID, env: str, name: str) -> str:
    return f"ca-{app_id.hex}-{env}-{name}"


def _tags(app, env: str) -> dict[str, str]:
    return {"helix-app": app.name, "helix-app-id": str(app.id), "helix-env": env, "helix-org": str(app.org_id)}


# ----------------------------------------------------------------------------- source
def unpack(archive: Path, dest: Path) -> None:
    """Extract an uploaded archive, refusing anything that could escape `dest` or balloon."""
    with tarfile.open(archive, "r:gz") as tar:
        members = tar.getmembers()
        files = [m for m in members if m.isfile()]
        if len(files) > MAX_FILES or sum(m.size for m in files) > MAX_UNPACKED:
            raise ValueError(f"the archive unpacks to more than {MAX_FILES} files or {MAX_UNPACKED >> 20} MB")
        tar.extractall(dest, members=members, filter="data")  # rejects absolute paths, '..', devices, outside links


def is_zip(path: Path) -> bool:
    with path.open("rb") as fh:
        return fh.read(4) == b"PK\x03\x04"


def unpack_zip(archive: Path, dest: Path) -> Path:
    """Extract a zip uploaded from the UI; returns the folder holding helix.yaml.

    A GitHub "Download ZIP" wraps the repo in one top folder (repo-main/), so that is looked into.
    """
    with zipfile.ZipFile(archive) as zf:
        files = [i for i in zf.infolist() if not i.is_dir()]
        if len(files) > MAX_FILES or sum(i.file_size for i in files) > MAX_UNPACKED:
            raise ValueError(f"the zip unpacks to more than {MAX_FILES} files or {MAX_UNPACKED >> 20} MB")
        for info in files:
            parts = PurePosixPath(info.filename.replace("\\", "/")).parts
            if not parts or parts[0] in ("/", "") or ":" in parts[0] or ".." in parts:
                raise ValueError(f"refused zip entry {info.filename!r}: only plain paths inside the repo")
        zf.extractall(dest)
    if (dest / "helix.yaml").is_file():
        return dest
    inner = list(dest.iterdir())
    if len(inner) == 1 and inner[0].is_dir() and (inner[0] / "helix.yaml").is_file():
        return inner[0]
    raise ValueError("the zip has no helix.yaml at its top level (or inside its single top folder)")


def pack_source(root: Path, out: Path) -> None:
    """Store a zip upload exactly as `helix deploy` would have uploaded the same folder."""
    from agenthelix.client import pack

    out.write_bytes(pack(root))


def read_manifest(root: Path):
    from agenthelix.spec import load

    return load(root)


def check(root: Path, env: str) -> list[str]:
    """Server-side `helix validate`: the CLI's verdict is never trusted on its own."""
    from agenthelix.validate import check as validate

    _, findings = validate(root, env=env)
    return [f"{f.where}: {f.message}" + (f" (fix: {f.fix})" if f.fix else "")
            for f in findings if f.level == "error"]


def _pack(folder: Path, out: Path, extra: dict[str, str]) -> None:
    with tarfile.open(out, "w:gz") as tar:
        for path in sorted(folder.rglob("*")):
            if path.is_file():
                tar.add(path, arcname=path.relative_to(folder).as_posix())
        for name, text in extra.items():
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size, info.mtime = len(data), int(time.time())
            tar.addfile(info, io.BytesIO(data))


def build_context(root: Path, manifest, name: str, out: Path) -> str:
    """Pack one part's build context (service, job or release step); returns the Dockerfile path inside it."""
    from agenthelix.dockerfile import DOCKERIGNORE, render, resolve

    _, svc = resolve(manifest, name)
    context = (root / (svc.context or svc.path)).resolve()
    own = (root / svc.path / (svc.dockerfile or "Dockerfile")).resolve()
    extra = {} if (context / ".dockerignore").is_file() else {".dockerignore": DOCKERIGNORE}
    if own.is_file():
        dockerfile = own.relative_to(context).as_posix()
    else:
        dockerfile = ".helix.Dockerfile"
        extra[dockerfile] = render(root, manifest, name)
    _pack(context, out, extra)
    return dockerfile


# ----------------------------------------------------------------------------- registry runs
async def _follow(kind: str, run: dict, say) -> dict:
    """Stream a registry run's log until it ends; returns its final properties."""
    cfg = azure.config()
    registry = f"{cfg.rg}/providers/Microsoft.ContainerRegistry/registries/{cfg.registry}"
    run_id = run.get("properties", {}).get("runId") or run.get("name")
    if not run_id:
        raise Failed(f"the registry accepted the {kind} but returned no run id")
    say(f"{kind} {run_id} queued in the registry (Azure may queue it for several minutes)")
    status, link, offset, last = "", None, 0, ""
    async with httpx.AsyncClient(timeout=60) as client:
        while True:
            props = (await azure.arm("GET", f"{registry}/runs/{run_id}", azure.API_ACR_TASKS))["properties"]
            status = props["status"]
            if status != last:
                say(f"{kind} {status.lower()}")
                last = status
            if status != "Queued" and link is None:
                link = (await azure.arm("POST", f"{registry}/runs/{run_id}/listLogSasUrl",
                                        azure.API_ACR_TASKS))["logLink"]
            if link:
                r = await client.get(link, headers={"Range": f"bytes={offset}-"})
                if r.status_code in (200, 206) and r.content:
                    offset += len(r.content)
                    text = ANSI.sub("", r.content.decode("utf-8", "replace"))
                    for line in text.splitlines():
                        if line.strip():
                            say("  " + line.rstrip())
            if status in DONE:
                return props
            await asyncio.sleep(4)


def _registry() -> str:
    cfg = azure.config()
    return f"{cfg.rg}/providers/Microsoft.ContainerRegistry/registries/{cfg.registry}"


async def build(source_url: str, dockerfile: str, image: str, say) -> str:
    """Build and push one image with an ACR run, streaming its log. Returns the image digest.

    An app that depends on `agenthelix` gets it from the platform's private SDK feed, through the package gateway:
    PIP_INDEX_URL / UV_INDEX_URL carry an hour-long build pass (secret build arguments, kept out of the log). The
    generated Dockerfile declares both; an app's own Dockerfile adds `ARG PIP_INDEX_URL` (and `ARG UV_INDEX_URL`)."""
    from agentcore.api.sdk_packages import build_index_url

    index = build_index_url()
    arguments = [{"name": name, "value": index, "isSecret": True} for name in ("PIP_INDEX_URL", "UV_INDEX_URL")]
    run = await azure.arm("POST", f"{_registry()}/scheduleRun", azure.API_ACR_TASKS, {
        "type": "DockerBuildRequest", "imageNames": [image], "isPushEnabled": True,
        "sourceLocation": source_url, "dockerFilePath": dockerfile,
        "arguments": arguments if index else [],
        "platform": {"os": "Linux", "architecture": "amd64"}, "timeout": 3600})
    props = await _follow("build", run, say)
    if props["status"] != "Succeeded":
        raise Failed(f"the image build {props['status'].lower()}: see the build log above")
    digests = [o.get("digest") for o in props.get("outputImages") or [] if o.get("digest")]
    if not digests:
        raise Failed("the build succeeded but pushed no image")
    return digests[0]


async def scan(image: str, say) -> list[str]:
    """CRITICAL vulnerabilities that have a fix, in one image: Trivy run as a registry task beside the image
    (the task is already signed in to its registry, so no credential leaves Azure). Returns the findings."""
    import base64

    ref = image.split("/", 1)[1]   # <repository>@sha256:..., in the task's own registry
    task = ("version: v1.1.0\nsteps:\n"
            f"  - cmd: {DOCKER_CLI} pull {{{{.Run.Registry}}}}/{ref}\n"
            f"  - cmd: {TRIVY} image --quiet --no-progress --scanners vuln --severity CRITICAL --ignore-unfixed "
            f"--exit-code 3 --image-src docker {{{{.Run.Registry}}}}/{ref}\n")
    lines: list[str] = []

    def keep(line: str) -> None:
        lines.append(line)
        say(line)

    run = await azure.arm("POST", f"{_registry()}/scheduleRun", azure.API_ACR_TASKS, {
        "type": "EncodedTaskRunRequest", "encodedTaskContent": base64.b64encode(task.encode()).decode(),
        "platform": {"os": "Linux", "architecture": "amd64"}, "timeout": 1800})
    props = await _follow("scan", run, keep)
    findings, package = [], ""
    for line in lines:   # Trivy's table: package │ CVE │ severity │ status │ installed │ fixed │ title
        cells = [c.strip() for c in line.strip().strip("│").split("│")]
        if len(cells) >= 6 and cells[2] == "CRITICAL":
            package = cells[0] or package   # a package's later rows leave its name blank
            findings.append(f"{package} {cells[1]} (fixed in {cells[5]})")
    if props["status"] == "Succeeded":
        return []
    if not findings and not any("exit status 3" in line for line in lines):
        raise Failed("the vulnerability scan could not run: see its log above")
    return findings or ["critical vulnerabilities found: see the scan log"]


# ----------------------------------------------------------------------------- deploy
def _env_vars(env: dict[str, str], secret_refs: dict[str, str]) -> list[dict]:
    from agenthelix.spec import SECRET_REF

    out = []
    for key, value in env.items():
        refs = SECRET_REF.findall(value)
        if not refs:
            out.append({"name": key, "value": value})
        elif value == f"${{secret:{refs[0]}}}":
            out.append({"name": key, "secretRef": refs[0]})
        else:
            raise Failed(f"env {key}: a secret must be the whole value (\"${{secret:{refs[0]}}}\"); "
                         "store the full connection string as the secret")
    return out


def service_body(*, cfg, environment: dict, app, env: str, name: str, svc, stack, image: str, version: int,
                 secret_refs: dict[str, str], identity_id: str | None, domain: str, services: list[str],
                 platform_key: str | None = None, gateway_url: str | None = None,
                 platform_vars: list[dict] = (), queues: dict[str, str] | None = None) -> dict:
    port = svc.port or (stack.port if stack else 8000)
    static = (stack and stack.kind == "static") or svc.build.type == "static"
    health = svc.health or ("/" if static else "/health")
    cpu, memory = SIZES[svc.size]
    used = {ref for ref in secret_refs if any(f"${{secret:{ref}}}" in v for v in svc.env.values())}
    probe = {"httpGet": {"path": health, "port": port}, "periodSeconds": 10, "failureThreshold": 3}
    rules = []
    if svc.scale_on == "http":
        rules = [{"name": "http", "http": {"metadata": {"concurrentRequests": str(svc.concurrency or 50)}}}]
    elif svc.scale_on == "cpu":
        rules = [{"name": "cpu", "custom": {"type": "cpu", "metadata": {"type": "Utilization", "value": "70"}}}]
    elif svc.scale_on.startswith("queue:"):   # plan 6.1: replicas follow the queue, signed in as the app
        rules = [{"name": "queue", "azureQueue": {
            "accountName": cfg.storage_account, "queueName": (queues or {})[svc.scale_on.split(":", 1)[1]],
            "queueLength": svc.concurrency or 5, "identity": identity_id}}]
    peers = {f"HELIX_SERVICE_{other.upper().replace('-', '_')}_URL":
             f"https://{app.name}-{other}-{env}.internal.{domain}" for other in sorted(services)}
    identities = {cfg.pull_identity_id: {}} | ({identity_id: {}} if identity_id else {})
    return {
        "location": environment["location"],
        "tags": _tags(app, env),
        "identity": {"type": "UserAssigned", "userAssignedIdentities": identities},
        "properties": {
            "environmentId": environment["id"],
            "workloadProfileName": "Consumption",
            "configuration": {
                "activeRevisionsMode": "Single",
                # Only the entry point is public; services are reachable inside the environment.
                "ingress": {"external": False, "targetPort": port, "transport": "auto"},
                "registries": [{"server": cfg.login_server, "identity": cfg.pull_identity_id}],
                "secrets": [{"name": ref, "keyVaultUrl": f"{cfg.vault_url}/secrets/{secret_refs[ref]}",
                             "identity": identity_id} for ref in sorted(used)] + (
                    [{"name": PLATFORM_KEY, "keyVaultUrl": f"{cfg.vault_url}/secrets/{platform_key}",
                      "identity": identity_id}] if platform_key else []),
            },
            "template": {
                "revisionSuffix": f"v{version}-{pysecrets.token_hex(2)}",
                "containers": [{
                    "name": name, "image": image,
                    "resources": {"cpu": cpu, "memory": memory},
                    "env": _env_vars(svc.env, secret_refs) + [
                        {"name": "PORT", "value": str(port)}, {"name": "HELIX_APP", "value": app.name},
                        {"name": "HELIX_ENV", "value": env}, {"name": "HELIX_VERSION", "value": str(version)},
                        *({"name": k, "value": v} for k, v in peers.items()),
                        *_platform_env(svc.env, platform_key, gateway_url),
                        *(v for v in platform_vars if v["name"] not in svc.env)],
                    "probes": [{"type": "Readiness", **probe}, {"type": "Liveness", **probe}],
                }],
                "scale": {"minReplicas": min(svc.min_replicas, MAX_REPLICAS[env]),
                          "maxReplicas": min(svc.max_replicas, MAX_REPLICAS[env]), "rules": rules},
            },
        },
    }


PLATFORM_KEY = "helix-api-key"   # container secret holding the app's platform key; `helix-` names are reserved


def gateway() -> str | None:
    """The LLM gateway's URL as apps in Azure reach it: Agent Fabric's public address + /api/llm/v1."""
    base = os.getenv("CODED_APPS_PLATFORM_URL", "").strip().rstrip("/")
    return f"{base}/api/llm/v1" if base else None


def _platform_env(app_env: dict[str, str], platform_key: str | None, gateway_url: str | None) -> list[dict]:
    """HELIX_API_KEY always; with a reachable gateway also HELIX_LLM_BASE_URL, and OPENAI_BASE_URL / OPENAI_API_KEY
    so an unmodified OpenAI-SDK or LangChain app uses it, unless helix.yaml sets its own."""
    if not platform_key:
        return []
    out = [{"name": "HELIX_API_KEY", "secretRef": PLATFORM_KEY}]
    if gateway_url:
        out.append({"name": "HELIX_LLM_BASE_URL", "value": gateway_url})
        if audience := os.getenv("CODED_APPS_TOKEN_AUDIENCE", "").strip():
            # SDK Phase 4: the app trades its managed identity for 15-minute app tokens instead of using the key.
            # The key stays only for OpenAI-compatible clients and the agent contract (the platform's /invoke calls).
            out.append({"name": "HELIX_TOKEN_AUDIENCE", "value": audience})
        if "OPENAI_BASE_URL" not in app_env and "OPENAI_API_KEY" not in app_env:
            out += [{"name": "OPENAI_BASE_URL", "value": gateway_url},
                    {"name": "OPENAI_API_KEY", "secretRef": PLATFORM_KEY}]
    return out


async def ensure_platform_key(app, env: str, principal_id: str, user_id) -> str:
    """The Key Vault secret holding the app's key for `env`: made on the first deploy and then reused (its hash
    is in agentcore_coded_app_api_key), readable only by this app's identity in this environment."""
    import hashlib

    from azure.core.exceptions import ResourceNotFoundError

    from agentcore.api.coded_app_llm import issue_key
    from agentcore.services.database.models.coded_app.model import CodedAppApiKey
    from agentcore.services.deps import session_scope

    name = vault_secret_name(app.id, env, PLATFORM_KEY)
    async with session_scope() as s:
        active = (await s.exec(select(CodedAppApiKey).where(
            CodedAppApiKey.app_id == app.id, CodedAppApiKey.environment == env, CodedAppApiKey.is_active))).first()
    stored = None
    if active:
        try:
            stored = await azure.get_secret(name)
        except ResourceNotFoundError:
            stored = None
    if not active or not stored or hashlib.sha256(stored.encode()).hexdigest() != active.key_hash:
        async with session_scope() as s:
            stored = await issue_key(s, app.id, env, user_id)
            await azure.set_secret(name, stored)   # before the commit: a failed write keeps the old key working
    await azure.grant_secret_read(principal_id, name)
    return name


# ----------------------------------------------------------------------------- jobs (plan 6.1 / 6.3)
JOB_TIMEOUT = 1800
EVALS_TIMEOUT = 600
MANUAL = {"triggerType": "Manual", "manualTriggerConfig": {"parallelism": 1, "replicaCompletionCount": 1}}


def job_trigger(job, cfg, queues: dict[str, str], identity_id: str | None, env: str) -> tuple[dict, str]:
    """When a job runs: on its cron schedule (UTC), once per queue message (zero executions while the queue is
    empty), or on demand (`helix run`). Returns the trigger and a sentence for the deploy log."""
    once = {"parallelism": 1, "replicaCompletionCount": 1}
    if job.schedule:
        return ({"triggerType": "Schedule", "scheduleTriggerConfig": {"cronExpression": job.schedule.strip(), **once}},
                f"runs on schedule '{job.schedule.strip()}' (UTC)")
    if job.scale_on:
        queue = queues[job.scale_on.split(":", 1)[1]]
        rule = {"name": "queue", "type": "azure-queue", "identity": identity_id,
                "metadata": {"accountName": cfg.storage_account, "queueName": queue, "queueLength": "1"}}
        return ({"triggerType": "Event", "eventTriggerConfig": {**once, "scale": {
                    "minExecutions": 0, "maxExecutions": MAX_REPLICAS[env], "pollingInterval": 15, "rules": [rule]}}},
                f"runs per message on queue {queue} (none while it is empty)")
    return MANUAL, "runs on demand (helix run)"


def built_parts(manifest) -> list[str]:
    """Every part a deploy builds an image for, and so every image a PROD promotion pins."""
    return [*manifest.services, *manifest.release, *manifest.jobs, *(["evals"] if manifest.evals else [])]


def _peer_env(app, env: str, domain: str, services: list[str]) -> list[dict]:
    return [{"name": f"HELIX_SERVICE_{other.upper().replace('-', '_')}_URL",
             "value": f"https://{app.name}-{other}-{env}.internal.{domain}"} for other in sorted(services)]


def job_body(*, cfg, environment: dict, app, env: str, name: str, part, image: str, version: int,
             secret_refs: dict[str, str], identity_id: str | None, domain: str, services: list[str],
             platform_key: str | None, gateway_url: str | None, trigger: dict, timeout: int = JOB_TIMEOUT,
             platform_vars: list[dict] = ()) -> dict:
    """A Container Apps job for a release step or a job: the same image, variables, secrets and identity a service
    gets, run to completion. `trigger` says when: on demand (release steps), on a schedule, or per queue message."""
    cpu, memory = SIZES[part.size]
    used = {ref for ref in secret_refs if any(f"${{secret:{ref}}}" in v for v in part.env.values())}
    container = {"name": name, "image": image, "resources": {"cpu": cpu, "memory": memory},
                 "env": _env_vars(part.env, secret_refs) + [
                     {"name": "HELIX_APP", "value": app.name}, {"name": "HELIX_ENV", "value": env},
                     {"name": "HELIX_VERSION", "value": str(version)}, {"name": "HELIX_PART", "value": name},
                     *_peer_env(app, env, domain, services), *_platform_env(part.env, platform_key, gateway_url),
                     *(v for v in platform_vars if v["name"] not in part.env)]}
    if part.command:   # the template image runs it already; an own Dockerfile may not
        container["command"] = ["sh", "-c", f"exec {part.command}"]
    secrets = [{"name": ref, "keyVaultUrl": f"{cfg.vault_url}/secrets/{secret_refs[ref]}", "identity": identity_id}
               for ref in sorted(used)]
    if platform_key:
        secrets.append({"name": PLATFORM_KEY, "keyVaultUrl": f"{cfg.vault_url}/secrets/{platform_key}",
                        "identity": identity_id})
    identities = {cfg.pull_identity_id: {}} | ({identity_id: {}} if identity_id else {})
    return {
        "location": environment["location"], "tags": _tags(app, env),
        "identity": {"type": "UserAssigned", "userAssignedIdentities": identities},
        "properties": {
            "environmentId": environment["id"], "workloadProfileName": "Consumption",
            "configuration": {**trigger, "replicaTimeout": timeout, "replicaRetryLimit": 0,
                              "registries": [{"server": cfg.login_server, "identity": cfg.pull_identity_id}],
                              "secrets": secrets},
            "template": {"containers": [container]},
        },
    }


def _job_path(name: str) -> str:
    return f"{azure.config().rg}/providers/Microsoft.App/jobs/{name}"


async def _put_job(name: str, body: dict, app) -> None:
    """Create or update a job; refuses one that belongs to another app (names are shared in the environment)."""
    try:
        live = await azure.arm("GET", _job_path(name), azure.API_JOBS)
    except AzureError as exc:
        if exc.status != 404:
            raise
        live = None
    if live and live.get("tags", {}).get("helix-app-id") != str(app.id):
        raise Failed(f"'{name}' already exists and belongs to another app; rename the app or the part")
    await azure.arm("PUT", _job_path(name), azure.API_JOBS, body=body)


async def run_once(name: str, body: dict, app, say) -> None:
    """Create/update a run-once job, start it and wait. Failed (with its last log lines) unless it succeeds."""
    await _put_job(name, body, app)
    await start_and_wait(name, body["properties"]["configuration"]["replicaTimeout"], say)


async def start_and_wait(name: str, limit: int, say) -> None:
    """Start one run of an existing job and wait for it. Failed (with its last log lines) unless it succeeds."""
    started = await azure.arm("POST", f"{_job_path(name)}/start", azure.API_JOBS, body={})
    execution = started.get("name") or str(started.get("id", "")).rsplit("/", 1)[-1]
    say(f"  {name}: execution {execution} started")
    deadline, last = time.monotonic() + limit + 120, ""
    while time.monotonic() < deadline:
        await asyncio.sleep(5)
        state = (await azure.arm("GET", f"{_job_path(name)}/executions/{execution}", azure.API_JOBS))[
            "properties"].get("status", "")
        if state != last:
            say(f"  {name}: {state}")
            last = state
        if state == "Succeeded":
            return
        if state in ("Failed", "Stopped", "Degraded"):
            tail = await job_logs(name, execution)
            shown = (":\n    " + "\n    ".join(tail)) if tail else " (its output reaches the logs a few minutes later)"
            raise Failed(f"{name} {state.lower()}{shown}")
    raise Failed(f"{name} did not finish within {limit // 60} minutes")


async def job_logs(name: str, execution: str, lines: int = 20, wait: int = 75) -> list[str]:
    """The last console lines of one job execution, from Log Analytics (they arrive a little late)."""
    deadline = time.monotonic() + wait
    while True:
        try:
            found = await azure.log_history(name, lines, job=True, execution=execution)
        except Exception:  # noqa: BLE001 -- the failure is already known; its logs are a courtesy
            found = []
        if found or time.monotonic() > deadline:
            return found
        await asyncio.sleep(15)


def full_scale_vcpu(manifest, env: str) -> float:
    """vCPU an app's services may use in one environment at full scale: what the organisation quota counts."""
    return sum(SIZES[s.size][0] * min(s.max_replicas, MAX_REPLICAS[env]) for s in manifest.services.values())


LONG_LIVED_SECONDS = 3600   # websocket services (voice, live sessions): an hour of quiet before the edge hangs up


def edge_conf(upstreams: dict[str, str], routes: list[tuple[str, str]], health: dict[str, str],
              long_lived: set[str] = frozenset()) -> str:
    """nginx for the entry point: route prefixes to services, plus unauthenticated health checks. Services in
    `long_lived` (websocket: true) keep quiet connections for an hour instead of five minutes (plan 6.2)."""
    def proxy(host: str, path: str = "", seconds: int = 300) -> str:
        return (f"proxy_pass https://{host}{path}; proxy_ssl_server_name on; proxy_ssl_name {host}; "
                f"proxy_set_header Host {host}; proxy_http_version 1.1; "
                "proxy_set_header Upgrade $http_upgrade; proxy_set_header Connection $connection_upgrade; "
                "proxy_set_header X-Forwarded-Host $host; proxy_set_header X-Forwarded-Proto https; "
                f"proxy_buffering off; proxy_read_timeout {seconds}s; proxy_send_timeout {seconds}s;")

    lines = ["map $http_upgrade $connection_upgrade { default upgrade; '' close; }",
             f"server {{ listen {EDGE_PORT}; client_max_body_size 50m;",
             "  location = /healthz { access_log off; default_type text/plain; return 200 'ok'; }"]
    for name, path in sorted(health.items()):
        lines.append(f"  location = /.helix/health/{name} {{ {proxy(upstreams[name], path)} }}")
    for prefix, name in sorted(routes, key=lambda r: len(r[0]), reverse=True):
        seconds = LONG_LIVED_SECONDS if name in long_lived else 300
        if prefix == "/":
            lines.append(f"  location / {{ {proxy(upstreams[name], seconds=seconds)} }}")
        else:  # whole path segments only: /api and /api/..., never /apix
            lines.append(f"  location = {prefix} {{ {proxy(upstreams[name], seconds=seconds)} }}")
            lines.append(f"  location {prefix}/ {{ {proxy(upstreams[name], seconds=seconds)} }}")
    lines.append("}")
    return "\n".join(lines) + "\n"


def edge_body(*, cfg, environment: dict, app, env: str, version: int, conf: str, sso_secret: str | None) -> dict:
    probe = {"httpGet": {"path": "/healthz", "port": EDGE_PORT}, "periodSeconds": 10, "failureThreshold": 3}
    start = 'printf "%s" "$HELIX_EDGE_CONF" > /etc/nginx/conf.d/default.conf && exec nginx -g "daemon off;"'
    return {
        "location": environment["location"],
        "tags": _tags(app, env),
        "identity": {"type": "UserAssigned", "userAssignedIdentities": {cfg.pull_identity_id: {}}},
        "properties": {
            "environmentId": environment["id"],
            "workloadProfileName": "Consumption",
            "configuration": {
                "activeRevisionsMode": "Single",
                "ingress": {"external": True, "targetPort": EDGE_PORT, "transport": "auto"},
                "registries": [{"server": cfg.login_server, "identity": cfg.pull_identity_id}],
                "secrets": [{"name": "sso-client-secret", "value": sso_secret}] if sso_secret else [],
            },
            "template": {
                "revisionSuffix": f"v{version}-{pysecrets.token_hex(2)}",
                "containers": [{
                    "name": "edge", "image": f"{cfg.login_server}/{EDGE_IMAGE}",
                    "command": ["sh", "-c", start],
                    "resources": {"cpu": 0.25, "memory": "0.5Gi"},
                    "env": [{"name": "HELIX_EDGE_CONF", "value": conf}],
                    "probes": [{"type": "Readiness", **probe}, {"type": "Liveness", **probe}],
                }],
                "scale": {"minReplicas": 0, "maxReplicas": 5,
                          "rules": [{"name": "http", "http": {"metadata": {"concurrentRequests": "100"}}}]},
            },
        },
    }


def auth_body(*, cfg, signed_in: bool, allowed: list[str], open_paths: list[str]) -> dict:
    """Entra sign-in in front of the whole app; only listed people get through (empty list = nobody)."""
    if not signed_in:  # `auth: none`: a public app, and no reference to a sign-in secret it does not have
        return {"properties": {"platform": {"enabled": False}}}
    return {"properties": {
        "platform": {"enabled": True},
        "globalValidation": {"unauthenticatedClientAction": "RedirectToLoginPage",
                             "redirectToProvider": "azureactivedirectory", "excludedPaths": open_paths},
        "identityProviders": {"azureActiveDirectory": {
            "enabled": True,
            "registration": {"clientId": cfg.sso_client_id, "clientSecretSettingName": "sso-client-secret",
                             "openIdIssuer": f"https://login.microsoftonline.com/{cfg.tenant_id}/v2.0"},
            "validation": {
                "allowedAudiences": [cfg.sso_client_id, f"api://{cfg.sso_client_id}"],
                # Fail closed: an empty list would mean "anyone in the tenant".
                "defaultAuthorizationPolicy": {"allowedPrincipals": {
                    "identities": allowed or ["00000000-0000-0000-0000-000000000000"]}}},
        }},
        "login": {"preserveUrlFragmentsForLogins": True},
    }}


async def _sso_secret(edge: str) -> str:
    """The entry point's sign-in secret: its own with Agent Helix sign-in, else the shared Entra app's."""
    return await signin.client_secret(edge) if signin.enabled() else await azure.get_secret("helix-sso-client-secret")


def _app_path(name: str) -> str:
    return f"{azure.config().rg}/providers/Microsoft.App/containerApps/{name}"


async def restart_services(app, env: str, services: list[str]) -> list[str]:
    """Restart each service's running revision, which reads its Key Vault secrets again (key rotation). Returns the
    services restarted; one that cannot be is logged and left as it is."""
    done = []
    for name in services:
        path = _app_path(f"{app.name}-{name}-{env}")
        try:
            revision = (await azure.arm("GET", path)).get("properties", {}).get("latestReadyRevisionName")
            if revision:
                await azure.arm("POST", f"{path}/revisions/{revision}/restart")
                done.append(name)
        except AzureError as exc:
            logger.warning("could not restart {} in {}: {}", name, env, exc)
    return done


async def _current(name: str, app) -> dict | None:
    """The live definition of a container app, or None; refuses one that belongs to another app."""
    try:
        live = await azure.arm("GET", _app_path(name))
    except AzureError as exc:
        if exc.status == 404:
            return None
        raise
    if live.get("tags", {}).get("helix-app-id") != str(app.id):
        raise Failed(f"'{name}' already exists in this region and belongs to another app; rename the app or service")
    return live


def _restorable(live: dict) -> dict:
    props = live["properties"]
    config = {k: v for k, v in props["configuration"].items() if k != "secrets"}
    # Secret VALUES are never returned by GET; references and the edge's sign-in secret are re-listed.
    config["secrets"] = [s for s in props["configuration"].get("secrets") or [] if s.get("keyVaultUrl")]
    template = dict(props["template"], revisionSuffix=f"rb-{pysecrets.token_hex(3)}")
    return {"location": live["location"], "tags": live.get("tags"), "identity": live.get("identity"),
            "properties": {"environmentId": props["environmentId"], "workloadProfileName": props.get("workloadProfileName"),
                           "configuration": config, "template": template}}


async def apply(name: str, body: dict, say, api: str = azure.API_APPS) -> None:
    """PUT a container app and wait for its new revision to pass (or fail) the health gate."""
    path = _app_path(name)
    revision = f"{name}--{body['properties']['template']['revisionSuffix']}"
    await azure.arm("PUT", path, api, body=body)
    deadline, last = time.monotonic() + GATE_SECONDS, ""
    while time.monotonic() < deadline:
        await asyncio.sleep(10)
        try:
            props = (await azure.arm("GET", f"{path}/revisions/{revision}"))["properties"]
        except AzureError as exc:
            if exc.status == 404:   # the PUT is still creating it
                continue
            raise
        state = props.get("runningState", "")
        if state != last:
            say(f"{name}: {state or props.get('provisioningState', '')}")
            last = state
        if props.get("provisioningState") == "Failed" or state in ("ActivationFailed", "Failed"):
            raise Failed(f"{name} did not become healthy: {await _why(path, revision) or state}")
        if state in ("Running", "RunningAtMaxScale") and props.get("healthState") == "Healthy":
            return
        restarts, why = await _restarts(path, revision)
        if restarts >= 3:
            raise Failed(f"{name} keeps restarting: {why}")
    raise Failed(f"{name} was not healthy after {GATE_SECONDS // 60} minutes: {await _why(path, revision)}")


async def _restarts(path: str, revision: str) -> tuple[int, str]:
    try:
        replicas = (await azure.arm("GET", f"{path}/revisions/{revision}/replicas"))["value"]
    except AzureError:
        return 0, ""
    worst = max((c for r in replicas for c in r["properties"].get("containers") or []),
                key=lambda c: c.get("restartCount", 0), default={})
    return worst.get("restartCount", 0), worst.get("runningStateDetails", "")


async def _why(path: str, revision: str) -> str:
    try:
        replicas = (await azure.arm("GET", f"{path}/revisions/{revision}/replicas"))["value"]
    except AzureError:
        return ""
    details = [c.get("runningStateDetails") for r in replicas for c in r["properties"].get("containers") or []]
    return "; ".join(d for d in details if d)[:500] or "the health check never passed (check the port and health path)"


def agent_paths(manifest) -> list[str]:
    """/invoke and /stream under each `agent: true` service's route (plan 5.3)."""
    return [f"{s.route.rstrip('/')}/{p}" for s in manifest.services.values() if s.agent and s.route
            for p in ("invoke", "stream")]


async def contract_check(url: str, invoke_paths: list[str], say) -> None:
    """An agent's /invoke exists and refuses a call without the app's key: it skips sign-in, so the key is all
    that guards it. Nothing is asked of the model, so this works before the agent can reach one."""
    async with httpx.AsyncClient(timeout=30) as client:
        for path in invoke_paths:
            status = (await client.post(url + path, json={"input": "ping", "session_id": "helix-check"})).status_code
            if status == 404:
                raise Failed(f"`agent: true` but {path} is missing: serve the agent contract (POST /invoke, /stream)")
            if status < 400:
                raise Failed(f"{path} answered without the app's key: compare `Authorization: Bearer` with "
                             "HELIX_API_KEY (agenthelix.agent.authorized) and refuse anything else")
            say(f"  {path} refuses calls without the app key ({status})")


async def smoke(url: str, paths: list[str], say) -> None:
    """The public URL answers, and every routed service answers its health check through it."""
    deadline = time.monotonic() + 300
    async with httpx.AsyncClient(timeout=30, follow_redirects=False) as client:
        for p in paths:
            while True:
                try:
                    r = await client.get(url + p)
                    if r.status_code == 200:
                        say(f"  {p} -> 200")
                        break
                    status = str(r.status_code)
                except httpx.HTTPError as exc:
                    status = type(exc).__name__
                if time.monotonic() > deadline:
                    raise Failed(f"{url}{p} answered {status}, not 200")
                await asyncio.sleep(5)   # the first request wakes the app from zero



async def owner_access(session, app, env: str, people: list, access_model, audit_model) -> list[str]:
    """The app's owner and whoever deploys it always get in (user decision, 2026-11-05): put on this environment's
    access list as `helix access add` would. With Agent Helix sign-in that is their own account; with Microsoft
    sign-in their email must have an account in the apps' Entra directory, and when it has none the returned note
    says how to invite them. Returns those notes."""
    from agentcore.services.database.models.user.model import User

    listed = {a.email for a in (await session.exec(select(access_model).where(
        access_model.app_id == app.id, access_model.environment == env))).all()}
    notes = []
    for user_id in dict.fromkeys(u for u in people if u):
        user = await session.get(User, user_id)
        email = ((user.email or user.username) if user else "").strip().lower()
        if not email or email in listed:
            continue
        try:
            object_id = str(user_id) if signin.enabled() else await azure.find_user(email)
        except AzureError as exc:
            notes.append(f"could not look up {email} in Entra ({exc}); add them with: helix access add {email} --env {env}")
            continue
        if object_id is None:
            notes.append(f"{email} has no account in the apps' Entra directory, so cannot sign in yet: invite them "
                         f"as a guest, then run: helix access add {email} --env {env}")
            continue
        session.add(access_model(app_id=app.id, environment=env, email=email, object_id=object_id, added_by=user_id))
        session.add(audit_model(app_id=app.id, org_id=app.org_id, environment=env, action="access_added",
                                actor_id=user_id, message=f"{email} (owner or deployer, added by the deploy)"))
        listed.add(email)
    await session.commit()
    return notes


# ----------------------------------------------------------------------------- the whole deploy
async def _run(deployment_id: UUID) -> None:
    from agentcore.services.database.models.coded_app.model import (
        CodedApp, CodedAppAccess, CodedAppAudit, CodedAppDeployment, CodedAppSecretRef, CodedAppService,
        CodedAppVersion)
    from agentcore.services.deps import session_scope

    lines = _events[deployment_id]

    def say(line: str) -> None:
        lines.append(f"{datetime.now():%H:%M:%S}  {line}")

    async def finish(status: str, detail: str | None = None, url: str | None = None) -> None:
        async with session_scope() as s:
            dep = await s.get(CodedAppDeployment, deployment_id)
            dep.status, dep.detail, dep.finished_at = status, detail, datetime.now(timezone.utc)
            dep.url = url or dep.url
            if status == "running":
                older = (await s.exec(select(CodedAppDeployment).where(
                    CodedAppDeployment.app_id == dep.app_id, CodedAppDeployment.environment == dep.environment,
                    CodedAppDeployment.status.in_(("running", "paused")), CodedAppDeployment.id != dep.id))).all()
                for o in older:
                    o.status = "superseded"
                    s.add(o)
            s.add(dep)
            owner = await s.get(CodedApp, dep.app_id)
            number = (await s.get(CodedAppVersion, dep.version_id)).number
            s.add(CodedAppAudit(app_id=dep.app_id, org_id=owner.org_id, environment=dep.environment,
                                action="deployed" if status == "running" else "deploy_failed", version=number,
                                actor_id=dep.deployed_by, message=detail or dep.url))

    switched: dict[str, dict | None] = {}   # service -> its previous definition, for rollback
    try:
        async with session_scope() as s:
            dep = await s.get(CodedAppDeployment, deployment_id)
            version = await s.get(CodedAppVersion, dep.version_id)
            app = await s.get(CodedApp, dep.app_id)
            env, deployed_by = dep.environment, dep.deployed_by
            for note in await owner_access(s, app, env, [app.created_by, deployed_by], CodedAppAccess, CodedAppAudit):
                say(f"note: {note}")
            refs = {r.name: r.key_vault_secret_name for r in (await s.exec(select(CodedAppSecretRef).where(
                CodedAppSecretRef.app_id == app.id, CodedAppSecretRef.environment == env))).all()}
            allowed = [a.object_id for a in (await s.exec(select(CodedAppAccess).where(
                CodedAppAccess.app_id == app.id, CodedAppAccess.environment == env))).all()]
            built = {b.name: b for b in (await s.exec(select(CodedAppService).where(
                CodedAppService.version_id == version.id, CodedAppService.status == "built"))).all()}
            for row in (app, version):
                s.expunge(row)
        cfg = azure.config()
        say(f"deploying {app.name} v{version.number} to {env.upper()}")

        with tempfile.TemporaryDirectory(prefix="helix-") as tmp:
            root, archive = Path(tmp) / "src", Path(tmp) / "source.tar.gz"
            await azure.download_blob(version.source_ref, str(archive))
            unpack(archive, root)
            manifest = read_manifest(root)
            if errors := check(root, env):
                raise Failed("helix validate found errors:\n  " + "\n  ".join(errors))
            missing = sorted(set(manifest.secrets) - set(refs))
            if missing:
                raise Failed(f"secrets not set for {env.upper()}: {', '.join(missing)}. "
                             f"Run: helix secrets set <name> --env {env}")
            from agentcore.api import coded_agents
            connectors = {}
            if manifest.triggers and env != "dev":   # checked before anything is built or changed
                async with session_scope() as s:
                    connectors = await coded_agents.trigger_connectors(s, app, manifest)

            from agenthelix.detect import detect
            stacks = {n: detect((root / s.path).resolve(), root, s.build.type) for n, s in manifest.services.items()}
            kinds = {n: {"services": "service", "jobs": "job", "release": "release", "evals": "evals"}[k]
                     for k, n, _ in manifest.parts()}
            to_build = built_parts(manifest)

            async def build_one(name: str) -> tuple[str, str]:
                if name in built and built[name].image_digest:
                    say(f"[{name}] reusing image built for v{version.number}")
                    return name, f"{built[name].image.rsplit(':', 1)[0]}@{built[name].image_digest}"
                if env == "prod":   # PROD runs the digest UAT ran, never a fresh build (plan 4.1)
                    raise Failed(f"[{name}] v{version.number} has no image tested in UAT; deploy it to UAT first")
                part_say = lambda line: say(f"[{name}] {line}")
                blob = f"apps/{app.id}/v{version.number}/build/{name}.tar.gz"
                ctx = Path(tmp) / f"{name}.tar.gz"
                dockerfile = build_context(root, manifest, name, ctx)
                await azure.upload_blob(blob, str(ctx))
                repo = f"apps/{app.id.hex[:12]}/{app.name}-{name}"
                tag = f"v{version.number}-{pysecrets.token_hex(3)}"     # never reused: tags are not overwritten
                digest = await build(await azure.read_url(blob), dockerfile, f"{repo}:{tag}", part_say)
                image = f"{cfg.login_server}/{repo}"
                size = await azure.image_size(repo, digest)
                if size > MAX_IMAGE:
                    raise Failed(f"[{name}] the image is {size / 2**20:.0f} MB and the limit is {MAX_IMAGE / 2**20:.0f} MB: "
                                 "use a slim base, a multi-stage build and .dockerignore")
                async with session_scope() as s:
                    s.add(CodedAppService(version_id=version.id, kind=kinds[name], name=name,
                                          image=f"{image}:{tag}", image_digest=digest, status="built"))
                return name, f"{image}@{digest}"

            images: dict[str, str] = {}
            try:
                images = dict(await asyncio.gather(*(build_one(n) for n in to_build)))
            finally:
                async with session_scope() as s:
                    v = await s.get(CodedAppVersion, version.id)
                    v.status = "built" if images else "failed"
                    s.add(v)

        environment = await azure.arm("GET", f"{cfg.rg}/providers/Microsoft.App/managedEnvironments/{cfg.environment}")
        domain = environment["properties"]["defaultDomain"]
        # Every app gets an identity now: it reads the app's own secrets and its platform key (plan 5.1).
        identity = await azure.ensure_identity(app_identity_name(app.id, env), _tags(app, env))
        identity_id = identity["id"]
        platform_key = await ensure_platform_key(app, env, identity["principalId"], deployed_by)
        # Queues the app scales on (plan 6.1): one Storage queue each, only this app's identity may use it.
        queues = {}
        for q in sorted({part.scale_on.split(":", 1)[1] for _, _, part in manifest.parts()
                         if (getattr(part, "scale_on", None) or "").startswith("queue:")}):
            queues[q] = f"{app.name}-{q}-{env}"
            url = await azure.ensure_queue(queues[q], str(app.id))
            await azure.grant_queue_access(identity["principalId"], queues[q])
            say(f"queue {q}: {url}")
        platform_vars = [{"name": "AZURE_CLIENT_ID", "value": identity["clientId"]},   # Azure SDKs use the app's identity
                         *({"name": f"HELIX_QUEUE_{q.upper().replace('-', '_')}_URL",
                            "value": f"https://{cfg.storage_account}.queue.core.windows.net/{real}"}
                           for q, real in queues.items())]
        gateway_url = gateway()
        say(f"LLM gateway: {gateway_url}" if gateway_url else
            "note: the LLM gateway is not reachable from Azure yet (CODED_APPS_PLATFORM_URL is unset); "
            "HELIX_API_KEY is set, OPENAI_BASE_URL is not")

        # Release steps run once, in order, before any service changes (plan 6.3): one that fails stops the
        # deploy here, and the version already live keeps serving untouched.
        for name, step in manifest.release.items():
            say(f"[{name}] running release step: {step.command}")
            await run_once(f"{app.name}-{name}-{env}", job_body(
                cfg=cfg, environment=environment, app=app, env=env, name=name, part=step, image=images[name],
                version=version.number, secret_refs=refs, identity_id=identity_id, domain=domain,
                services=list(manifest.services), platform_key=platform_key, gateway_url=gateway_url,
                trigger=MANUAL, platform_vars=platform_vars), app, say)
            say(f"[{name}] release step succeeded")

        for name, svc in manifest.services.items():
            ca = f"{app.name}-{name}-{env}"
            previous = await _current(ca, app)
            body = service_body(cfg=cfg, environment=environment, app=app, env=env, name=name, svc=svc,
                                stack=stacks[name], image=images[name], version=version.number,
                                secret_refs=refs, identity_id=identity_id, domain=domain,
                                services=list(manifest.services), platform_key=platform_key, gateway_url=gateway_url,
                                platform_vars=platform_vars, queues=queues)
            say(f"[{name}] deploying {ca}")
            switched[ca] = previous
            await apply(ca, body, say, api=azure.API_JOBS if svc.scale_on.startswith("queue:") else azure.API_APPS)
            say(f"[{name}] healthy")

        routes = [(s.route, n) for n, s in manifest.services.items() if s.route]
        url = None
        if routes:
            upstreams = {n: f"{app.name}-{n}-{env}.internal.{domain}" for n in manifest.services}
            health = {n: s.health or ("/" if (stacks[n] and stacks[n].kind == "static") else "/health")
                      for n, s in manifest.services.items() if s.route}
            edge = f"{app.name}-{env}"
            url = f"https://{edge}.{domain}"
            signed_in = manifest.auth == "platform-sso"
            sso_secret = await _sso_secret(edge) if signed_in else None
            switched[edge] = await _current(edge, app)
            say(f"[entry] deploying {edge}")
            await apply(edge, edge_body(cfg=cfg, environment=environment, app=app, env=env, version=version.number,
                                        conf=edge_conf(upstreams, routes, health,
                                                       {n for n, s in manifest.services.items() if s.websocket}),
                                        sso_secret=sso_secret), say)
            contract = agent_paths(manifest)   # the agent contract skips end-user sign-in; the app key guards it
            open_paths = ["/healthz", *(f"/.helix/health/{n}" for n in health),
                          *(p for s in manifest.services.values() for p in s.public_paths), *contract]
            await azure.arm("PUT", f"{_app_path(edge)}/authConfigs/current",
                            body=signin.auth_body(edge, open_paths) if signed_in and signin.enabled()
                            else auth_body(cfg=cfg, signed_in=signed_in, allowed=allowed, open_paths=open_paths))
            if signed_in:
                if not signin.enabled():
                    await azure.add_redirect_uri(f"{url}/.auth/login/aad/callback")
                if not allowed:
                    say(f"note: nobody is on the {env.upper()} access list yet, so sign-in refuses everyone. "
                        f"Run: helix access add <email> --env {env}")
            say("checking the app answers through its URL")
            await smoke(url, ["/healthz", *(f"/.helix/health/{n}" for n in health)], say)
            await contract_check(url, [p for p in contract if p.endswith("/invoke")], say)
        else:
            say("note: no service has a route, so the app has no public URL")

        # Evals (plan 6.5): an on-demand job beside the app, reaching it through its internal URLs and its key.
        # Where helix.yaml requires them for this environment they gate the deploy: a failure rolls it back.
        if manifest.evals:
            evals_job = f"{app.name}-evals-{env}"
            await _put_job(evals_job, job_body(
                cfg=cfg, environment=environment, app=app, env=env, name="evals", part=manifest.evals,
                image=images["evals"], version=version.number, secret_refs=refs, identity_id=identity_id,
                domain=domain, services=list(manifest.services), platform_key=platform_key, gateway_url=gateway_url,
                trigger=MANUAL, timeout=EVALS_TIMEOUT, platform_vars=platform_vars), app)
            if env in manifest.evals.required_for:
                say(f"[evals] required for {env.upper()}: {manifest.evals.command}")
                await start_and_wait(evals_job, EVALS_TIMEOUT, say)
                say("[evals] passed")
            else:
                say(f"[evals] ready ({evals_job}); required for {', '.join(manifest.evals.required_for).upper()}")

        # Jobs (plan 6.1) switch to the new version once it is live: scheduled, per queue message, or on demand.
        for name, job in manifest.jobs.items():
            trigger, when = job_trigger(job, cfg, queues, identity_id, env)
            await _put_job(f"{app.name}-{name}-{env}", job_body(
                cfg=cfg, environment=environment, app=app, env=env, name=name, part=job, image=images[name],
                version=version.number, secret_refs=refs, identity_id=identity_id, domain=domain,
                services=list(manifest.services), platform_key=platform_key, gateway_url=gateway_url,
                trigger=trigger, platform_vars=platform_vars), app)
            say(f"[{name}] job ready: {when}")

        # Triggers (plan 6.6): the platform's email and folder monitors call the app's agent, in UAT and PROD.
        if env != "dev":
            for line in await coded_agents.sync_triggers(app, env, manifest, connectors, deployed_by):
                say(f"[triggers] {line}")
        elif manifest.triggers:
            say("[triggers] run in UAT and PROD only")

        say(f"done: v{version.number} is live in {env.upper()}" + (f" at {url}" if url else ""))
        await finish("running", url=url)
    except Exception as exc:  # noqa: BLE001 -- every failure must land on the deployment record
        if not isinstance(exc, Failed):
            logger.exception("coded app deploy {} failed", deployment_id)
        reason = str(exc) if isinstance(exc, (Failed, AzureError)) else f"internal error: {exc}"
        say(f"FAILED: {reason}")
        await _rollback(switched, say)
        await finish("failed", reason)


async def _rollback(switched: dict[str, dict | None], say) -> None:
    """Put back the exact previous definition of everything this deploy changed."""
    for name, previous in reversed(list(switched.items())):
        if previous is None:
            continue
        say(f"rolling back {name} to its previous version")
        try:
            body = _restorable(previous)
            if any(s.get("name") == "sso-client-secret" for s in previous["properties"]["configuration"].get("secrets") or []):
                body["properties"]["configuration"]["secrets"].append(
                    {"name": "sso-client-secret", "value": await _sso_secret(name)})
            await apply(name, body, say)
        except Exception as exc:  # noqa: BLE001 -- keep rolling back the rest
            say(f"  rollback of {name} failed: {exc}. The previous version keeps serving until the next deploy.")


# ----------------------------------------------------------------------------- removal (plan 4.2)
async def remove(app, envs: list[str] | None = None) -> list[str]:
    """Take an app out of Azure: every environment and everything it owns (delete), or only the running
    parts of some environments (the dev sandbox expiring). Returns what was removed, for the audit trail."""
    removed = []
    parts = [ca for ca in await azure.container_apps(str(app.id)) if envs is None or ca["tags"].get("helix-env") in envs]
    await asyncio.gather(*(azure.delete_container_app(ca["name"]) for ca in parts))
    removed += [f"container app {ca['name']}" for ca in parts]
    jobs = [j for j in await azure.jobs(str(app.id)) if envs is None or j["tags"].get("helix-env") in envs]
    await asyncio.gather(*(azure.delete_job(j["name"]) for j in jobs))
    removed += [f"job {j['name']}" for j in jobs]
    if envs is not None:
        return removed
    for env in (*ENVIRONMENTS, "prod"):
        if await azure.delete_identity(app_identity_name(app.id, env)):
            removed.append(f"identity {app_identity_name(app.id, env)}")
    removed += [f"secret {n}" for n in await azure.delete_secrets(f"ca-{app.id.hex}-")]
    for queue in await azure.queues(str(app.id)):
        await azure.delete_queue(queue)
        removed.append(f"queue {queue}")
    removed += [f"image repository {r}" for r in await azure.delete_repositories(f"apps/{app.id.hex[:12]}/")]
    removed.append(f"{await azure.delete_blobs(f'apps/{app.id}/')} source files")
    removed += [f"sign-in callback {u}" for u in await azure.remove_redirect_uris(
        [f"https://{app.name}-{env}." for env in (*ENVIRONMENTS, "prod")])]
    return removed


async def expire_dev() -> None:
    """The dev sandbox cleans itself up: dev deployments older than CODED_APPS_DEV_TTL_HOURS (default 72) are
    removed from Azure. Their version, secrets and settings stay, so `helix deploy --env dev` brings it back.
    Runs hourly from the backend's scheduler while coded apps are on."""
    import os
    from datetime import timedelta

    from agentcore.services.database.models.coded_app.model import CodedApp, CodedAppAudit, CodedAppDeployment
    from agentcore.services.deps import session_scope

    hours = int(os.getenv("CODED_APPS_DEV_TTL_HOURS", "72"))
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    async with session_scope() as s:
        due = (await s.exec(select(CodedAppDeployment, CodedApp).join(CodedApp, CodedApp.id == CodedAppDeployment.app_id)
                            .where(CodedAppDeployment.environment == "dev",
                                   CodedAppDeployment.status.in_(("running", "paused")),
                                   CodedAppDeployment.finished_at < cutoff))).all()
        for dep, app in due:   # detached before the commit, so they stay readable afterwards
            s.expunge(dep)
            s.expunge(app)
    for dep, app in due:
        try:
            removed = await remove(app, ["dev"])
        except Exception:  # noqa: BLE001 -- try again next hour
            logger.exception("dev expiry of {} failed", app.name)
            continue
        async with session_scope() as s:
            row = await s.get(CodedAppDeployment, dep.id)
            row.status = "expired"
            s.add(row)
            # G8: the sandbox's key goes with it; the next `helix deploy --env dev` issues a new one.
            from sqlalchemy import update

            from agentcore.services.database.models.coded_app.model import CodedAppApiKey

            await s.execute(update(CodedAppApiKey).where(CodedAppApiKey.app_id == app.id,
                                                         CodedAppApiKey.environment == "dev",
                                                         CodedAppApiKey.is_active).values(is_active=False))
            s.add(CodedAppAudit(app_id=app.id, org_id=app.org_id, environment="dev", action="dev_expired",
                                message=f"older than {hours} h", details={"removed": removed}))
