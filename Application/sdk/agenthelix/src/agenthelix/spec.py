"""`helix.yaml` v1: the contract between a developer's repo and Agent Helix.

The models below ARE the spec. `helix schema` prints the JSON schema generated
from them, which editors use for autocomplete, so the documentation, the
validator and the editor hints can never disagree.

YAML keys use hyphens (`min-replicas`); Python attributes use underscores.
"""
from __future__ import annotations

import difflib
import re
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

MANIFEST = "helix.yaml"
NAME = r"^[a-z]([a-z0-9-]*[a-z0-9])?$"
#: Container Apps names are at most 32 characters and we deploy `<app>-<service>-<env>`
#: with env at most 4 characters (dev/uat/prod), so app + service must fit in 26.
MAX_APP_PLUS_SERVICE = 26
SECRET_REF = re.compile(r"\$\{secret:([^}]*)\}")
SECRET_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
ENV_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
CRON = re.compile(r"^\S+(\s+\S+){4}$")


class SpecError(Exception):
    """`helix.yaml` could not be read or does not match the spec."""

    def __init__(self, problems: list[tuple[str, str]]):
        self.problems = problems  # (location, message)
        super().__init__("; ".join(f"{loc}: {msg}" for loc, msg in problems))


class _Model(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        populate_by_name=True,
        alias_generator=lambda name: name.replace("_", "-"),
    )


def _route(value: str | None) -> str | None:
    if value is None:
        return None
    if not value.startswith("/"):
        raise ValueError("must start with '/', e.g. '/api'")
    if value != "/" and value.endswith("/"):
        raise ValueError("must not end with '/' (use '/api', not '/api/')")
    return value


def _scale_on(value: str | None) -> str | None:
    if value is None or value in ("http", "cpu") or re.fullmatch(r"queue:[a-z0-9][a-z0-9-]*", value):
        return value
    raise ValueError("must be 'http', 'cpu' or 'queue:<queue-name>'")


def _env(env: dict[str, str]) -> dict[str, str]:
    for key in env:
        if not ENV_KEY.match(key):
            raise ValueError(f"'{key}' is not a valid environment variable name")
    return env


class Build(_Model):
    """How to build a service that has no Dockerfile."""

    type: Literal["auto", "python", "node", "nextjs", "static"] = Field(
        "auto", description="Stack; 'auto' detects it from the project files.")
    command: str | None = Field(None, description="Build command, e.g. 'npm ci && npm run build'.")
    output: str | None = Field(None, description="Static sites: folder the build produces, e.g. 'dist'.")


class _Buildable(_Model):
    path: str = Field(description="Folder of this part, relative to the repo root.")
    context: str | None = Field(
        None, description="Build context relative to the repo root (default: path). "
                          "Use '.' when the code imports shared folders such as packages/.")
    dockerfile: str | None = Field(
        None, description="Dockerfile relative to path. If absent, AgentHelix builds from a template.")
    build: Build = Field(default_factory=Build)
    size: Literal["S", "M", "L"] = Field("S", description="S = 0.5 vCPU/1 GiB, M = 1/2, L = 2/4.")
    env: dict[str, str] = Field(default_factory=dict,
                                description="Variables. Secrets as \"${secret:name}\", never literal.")
    python: str | None = Field(None, description="Python version, e.g. '3.12'.")
    node: str | None = Field(None, description="Node version, e.g. '22'.")
    system_packages: list[str] = Field(default_factory=list,
                                       description="Extra OS packages for template builds, e.g. ffmpeg.")

    _check_env = field_validator("env")(classmethod(lambda cls, v: _env(v)))


class Service(_Buildable):
    """A long-running part that answers requests: UI, API, agent, worker."""

    start: str | None = Field(None, description="Start command (template builds), e.g. "
                                                "'uvicorn app.main:app --host 0.0.0.0 --port 8000'.")
    dev: str | None = Field(None, description="Command used by `helix dev` (defaults to start, with reload).")
    port: int | None = Field(None, ge=1, le=65535, description="Port the service listens on.")
    route: str | None = Field(None, description="Path on the app URL served by this service, e.g. '/' "
                                                "or '/api'. Services without a route are private.")
    public_paths: list[str] = Field(default_factory=list,
                                    description="Paths under the route that skip sign-in (webhooks).")
    health: str | None = Field(None, description="Health check path (default '/health'; static sites '/').")
    min_replicas: int = Field(0, ge=0, le=30, description="0 = scale to zero when idle.")
    max_replicas: int = Field(3, ge=1, le=30)
    scale_on: str = Field("http", description="'http', 'cpu' or 'queue:<name>'.")
    concurrency: int | None = Field(None, ge=1, le=1000, description="Requests or connections per replica.")
    agent: bool = Field(False, description="Agent contract: exposes /invoke, /stream, /health.")
    websocket: bool = Field(False, description="Keeps long-lived connections (e.g. voice).")

    _check_route = field_validator("route")(classmethod(lambda cls, v: _route(v)))
    _check_scale = field_validator("scale_on")(classmethod(lambda cls, v: _scale_on(v)))

    @field_validator("health")
    @classmethod
    def _health(cls, v: str | None) -> str | None:
        if v is not None and not v.startswith("/"):
            raise ValueError("must start with '/'")
        return v

    @model_validator(mode="after")
    def _consistent(self) -> "Service":
        if self.min_replicas > self.max_replicas:
            raise ValueError("min-replicas cannot exceed max-replicas")
        for p in self.public_paths:
            if not self.route or not p.startswith(self.route):
                raise ValueError(f"public path '{p}' must be under this service's route")
        if self.build.type == "static" and self.build.command and not self.build.output:
            raise ValueError("a static build with a command needs build.output (e.g. 'dist')")
        return self


class Job(_Buildable):
    """Runs to completion: on a schedule, from a queue, or on demand."""

    command: str | None = Field(None, description="Command to run (template builds).")
    schedule: str | None = Field(None, description="Cron in UTC, e.g. '0 10 * * 1-5'.")
    scale_on: str | None = Field(None, description="'queue:<name>' to run once per queue message batch.")

    _check_scale = field_validator("scale_on")(classmethod(lambda cls, v: _scale_on(v)))

    @field_validator("schedule")
    @classmethod
    def _cron(cls, v: str | None) -> str | None:
        if v is not None and not CRON.match(v.strip()):
            raise ValueError("must be a 5-field cron expression, e.g. '0 2 * * *'")
        return v


class Release(_Buildable):
    """Runs once before each deploy (e.g. database migrations). A failure stops the deploy."""

    command: str = Field(description="Command to run, e.g. 'alembic upgrade head'.")


class Evals(_Buildable):
    """Evaluations of the running app (plan 6.5): their own folder and a command that exits non-zero when they fail.
    They reach the app through HELIX_SERVICE_<NAME>_URL and HELIX_API_KEY (the agent contract)."""

    path: str = Field("evals", description="Folder of the evals, relative to the repo root (default: evals).")
    command: str = Field(description="Command that exits non-zero when evaluations fail.")
    required_for: list[Literal["uat", "prod"]] = Field(default_factory=lambda: ["prod"])

    @field_validator("required_for", mode="before")
    @classmethod
    def _one_or_many(cls, v: Any) -> Any:
        return [v] if isinstance(v, str) else v


class EmailTrigger(_Model):
    """New emails in a mailbox linked to an Outlook connector in Agent Helix."""

    connector: str = Field(description="Name of the Outlook connector (Agent Helix > Connectors) with the mailbox.")
    account: str | None = Field(None, description="Which linked mailbox, when the connector has several "
                                                  "(default: the first).")
    folder: str = Field("inbox", description="Mail folder to watch.")
    from_: str | None = Field(None, alias="from", description="Only emails from this sender.")
    subject: str | None = Field(None, description="Only emails whose subject contains this.")
    unread_only: bool = True
    mark_as_read: bool = Field(True, description="Mark each email read once it has been handed over.")
    attachments: bool = Field(True, description="Include the attachments' text.")


class FolderTrigger(_Model):
    """New or changed files in the folder of an Azure Blob Storage or SharePoint connector in Agent Helix."""

    connector: str = Field(description="Name of the Azure Blob Storage or SharePoint connector.")
    types: list[str] = Field(default_factory=list, description="File extensions, e.g. ['pdf', 'docx'] (default: all).")
    trigger_on: Literal["new", "modified", "both"] = "new"


class Trigger(_Model):
    """The platform watches a mailbox or folder and calls the app's agent (its `agent: true` service) with each
    batch: POST /invoke with `input` = the event as JSON ({"emails": [...]} or {"files": [...]}). UAT and PROD."""

    email: EmailTrigger | None = None
    folder: FolderTrigger | None = None
    every: int = Field(60, ge=30, le=3600, description="Seconds between checks.")

    @model_validator(mode="after")
    def _one(self) -> "Trigger":
        if (self.email is None) == (self.folder is None):
            raise ValueError("give exactly one of 'email' or 'folder'")
        return self


class McpUse(_Model):
    tools: list[str] = Field(default_factory=list, description="Tools the app may call (empty = every tool).")


class ContextUse(_Model):
    scopes: list[str] = Field(default_factory=list,
                              description="Grant scopes, e.g. ['answer:read', 'search:read'] (empty = Helix's default).")


class ConnectorUse(_Model):
    mode: Literal["read", "write"] = Field("read", description="write allows INSERT/UPDATE/DELETE and Outlook send.")


class StoreUse(_Model):
    embedding: str | None = Field(None, description="The embedding model the index or graph was built with.")


class Uses(_Model):
    """Platform resources the app asks to use (`helix bind` writes this). A request: the platform checks each one, binds
    it for local, DEV and UAT at `helix deploy`, and gives it to PROD with the next approved promotion. Models and
    guardrails need no entry: an app uses any its department may."""

    mcp: dict[str, McpUse] = Field(default_factory=dict, description="MCP servers, by name.")
    context_products: dict[str, ContextUse] = Field(default_factory=dict, description="Context Helix products, by name.")
    connectors: dict[str, ConnectorUse] = Field(default_factory=dict, description="Connectors, by name.")
    knowledge_bases: dict[str, StoreUse] = Field(default_factory=dict, description="Knowledge bases, by name.")
    graphs: dict[str, StoreUse] = Field(default_factory=dict, description="Knowledge graphs, by name.")
    agents: dict[str, dict] = Field(default_factory=dict, description="Published canvas agents, by name.")


class Manifest(_Model):
    """Root of `helix.yaml`."""

    version: Literal[1] = Field(1, description="Spec version.")
    name: str = Field(pattern=NAME, min_length=2, max_length=24,
                      description="App name: lowercase letters, digits and hyphens.")
    auth: Literal["platform-sso", "none"] = Field(
        "platform-sso", description="'platform-sso' puts the platform's sign-in in front of the app.")
    services: dict[str, Service] = Field(default_factory=dict)
    jobs: dict[str, Job] = Field(default_factory=dict)
    release: dict[str, Release] = Field(default_factory=dict)
    secrets: list[str] = Field(default_factory=list, description="Secret names the app uses.")
    evals: Evals | None = None
    triggers: dict[str, Trigger] = Field(default_factory=dict,
                                         description="Email and folder triggers that call the app's agent.")
    uses: Uses = Field(default_factory=Uses, description="MCP servers and context products the app uses (helix bind).")

    @model_validator(mode="after")
    def _whole(self) -> "Manifest":
        if not self.services and not self.jobs:
            raise ValueError("declare at least one service or job")
        for kind, parts in (("service", self.services), ("job", self.jobs), ("release step", self.release)):
            for key in parts:
                if not re.match(NAME, key):
                    raise ValueError(f"{kind} name '{key}' must be lowercase letters, digits and hyphens")
                if len(self.name) + len(key) > MAX_APP_PLUS_SERVICE:
                    raise ValueError(f"'{self.name}' + '{key}' is longer than {MAX_APP_PLUS_SERVICE} "
                                     f"characters; shorten the app or {kind} name")
        routes: dict[str, str] = {}
        for key, svc in self.services.items():
            if svc.route:
                if svc.route in routes:
                    raise ValueError(f"route '{svc.route}' is used by both '{routes[svc.route]}' and '{key}'")
                routes[svc.route] = key
        if self.evals and len(self.name) + len("evals") > MAX_APP_PLUS_SERVICE:
            raise ValueError(f"'{self.name}' is too long for evals: shorten the app name to "
                             f"{MAX_APP_PLUS_SERVICE - len('evals')} characters")
        if self.evals and "evals" in {*self.services, *self.jobs, *self.release}:
            raise ValueError("'evals' is reserved for the evals part: rename that service, job or release step")
        for key in self.triggers:
            if not re.match(NAME, key) or len(key) > 40:
                raise ValueError(f"trigger name '{key}' must be lowercase letters, digits and hyphens (at most 40)")
        if self.triggers and not any(s.agent and s.route for s in self.services.values()):
            raise ValueError("triggers call the app's agent: mark a service that has a route `agent: true`")
        for secret in self.secrets:
            if not SECRET_NAME.match(secret):
                raise ValueError(f"secret name '{secret}' must be lowercase letters, digits and hyphens")
        for where, env in self.envs():
            for key, value in env.items():
                for ref in SECRET_REF.findall(value):
                    if ref not in self.secrets:
                        raise ValueError(f"{where}.env.{key} uses secret '{ref}', which is not listed "
                                         f"under 'secrets:'")
        return self

    def parts(self) -> list[tuple[str, str, _Buildable]]:
        """Every buildable part as (kind, name, model). Evals are the part named 'evals'."""
        return ([("services", k, v) for k, v in self.services.items()]
                + [("jobs", k, v) for k, v in self.jobs.items()]
                + [("release", k, v) for k, v in self.release.items()]
                + ([("evals", "evals", self.evals)] if self.evals else []))

    def envs(self) -> list[tuple[str, dict[str, str]]]:
        return [(f"{kind}.{name}", part.env) for kind, name, part in self.parts()]


def _known_keys(loc: tuple[Any, ...]) -> list[str]:
    """Valid keys at an error location, for 'did you mean' hints."""
    model: type[BaseModel] = Manifest
    for step in loc[:-1]:
        if isinstance(step, int):
            continue
        field = model.model_fields.get(str(step).replace("-", "_"))
        if field is None:
            continue
        ann = field.annotation
        args = getattr(ann, "__args__", ())
        nxt = next((a for a in (ann, *args) if isinstance(a, type) and issubclass(a, BaseModel)), None)
        if nxt is not None:
            model = nxt
    return [name.replace("_", "-") for name in model.model_fields]


def _problems(exc: ValidationError) -> list[tuple[str, str]]:
    out = []
    for err in exc.errors():
        loc = ".".join(str(p) for p in err["loc"]) or "helix.yaml"
        msg = err["msg"].removeprefix("Value error, ")
        if err["type"] == "extra_forbidden":
            hint = difflib.get_close_matches(str(err["loc"][-1]), _known_keys(err["loc"]), n=1)
            msg = "unknown setting" + (f" (did you mean '{hint[0]}'?)" if hint else "")
        out.append((loc, msg))
    return out


def parse(text: str) -> Manifest:
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f"line {mark.line + 1}" if mark else "helix.yaml"
        raise SpecError([(where, f"not valid YAML: {getattr(exc, 'problem', exc)}")]) from None
    if not isinstance(data, dict):
        raise SpecError([("helix.yaml", "must be a YAML mapping (key: value)")])
    try:
        return Manifest.model_validate(data)
    except ValidationError as exc:
        raise SpecError(_problems(exc)) from None


def load(root: Path) -> Manifest:
    path = root / MANIFEST
    if not path.is_file():
        raise SpecError([(MANIFEST, f"not found in {root} (run `helix init`)")])
    return parse(path.read_text(encoding="utf-8"))


def json_schema() -> dict[str, Any]:
    schema = Manifest.model_json_schema(by_alias=True)
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["title"] = "Agent Helix app manifest (helix.yaml) v1"
    return schema
