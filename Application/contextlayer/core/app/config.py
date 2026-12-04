"""Helix core settings.

Everything is overridable by environment or a repo-root ``.env``. Two rules
shape this file:

* **No SQLite.** ``TECH_STACK.md`` §1 — *"SQLite cannot be the production
  database… Choosing SQLite doesn't weaken the tenancy model, it removes it."*
  The isolation model rests on ``set_config('app.org_id',$1,true)``,
  ``FORCE ROW LEVEL SECURITY``, a non-owning ``NOBYPASSRLS`` role,
  ``security_invoker`` views and pgvector — none of which SQLite has. A
  non-PostgreSQL URL is refused at import time rather than degrading quietly.

* **Nothing calls a cloud SDK directly.** Model inference, storage, queue and
  KMS each sit behind an interface (``TECH_STACK.md`` §7), because the BYO-cloud
  commitment turns every direct call into a future rewrite. The one that bites
  hardest is credentials — without the abstraction, a provider credential object
  ends up in forty files.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from .secrets_bootstrap import resolve_backend_secrets_from_key_vault

# app/ -> core/ -> helix/ -> <repo root>, when this checkout is nested in a
# monorepo. In the built container `core/` is the image root (WORKDIR /app),
# so there is no grandparent to climb to — fall back to CORE_ROOT rather than
# raising IndexError at import time.
CORE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = CORE_ROOT.parents[1] if len(CORE_ROOT.parents) > 1 else CORE_ROOT

# `secrets_bootstrap.py` reads HELIX_KEY_VAULT_URL via plain `os.getenv`,
# because `Settings` does not exist yet -- it is what this is building
# towards. But `Settings.model_config.env_file` below reads `.env` straight
# into pydantic's OWN internal state, never into raw `os.environ`. Loaded
# from this service's own `.env` by its explicit, already-computed path --
# not a directory search -- so this reads exactly one file, deterministically,
# regardless of where the process is launched from.
load_dotenv(str(CORE_ROOT / ".env"))

# MUST run before the first `Settings()` construction anywhere in the
# process, and this module body is the one place guaranteed to execute
# before that: `get_settings()` cannot be called by anyone who has not
# already imported `config`, which means this line has already run. See
# `secrets_bootstrap.py`'s module docstring for why `main.py`'s lifespan is
# NOT early enough (`settings = get_settings()` happens at import time,
# `main.py:83`, ahead of every route module's own possible early read).
resolve_backend_secrets_from_key_vault()


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(str(REPO_ROOT / ".env"), str(CORE_ROOT / ".env")),
        env_file_encoding="utf-8",
        # Every variable is HELIX_-prefixed. Three products share one database
        # and one deployment environment, so a bare DATABASE_URL would be
        # ambiguous at best and would silently pick up AgentCore's at worst.
        env_prefix="HELIX_",
        extra="ignore",
    )

    app_name: str = "Context Helix · core"
    #: FAIL CLOSED. This was `"dev"`, which meant a deployment that forgot one
    #: environment variable accepted `X-Helix-Org` as identity — tenant
    #: impersonation by header, from a default. A missing setting must never be
    #: the permissive one; local development sets `HELIX_APP_ENV=dev` in `.env`
    #: explicitly, which is the right way round.
    app_env: str = "prod"
    port: int = 8100

    # ------------------------------------------------------------------ #
    #  Database — PostgreSQL 16+ only.
    # ------------------------------------------------------------------ #
    #  Two URLs, deliberately.
    #
    #  * `database_url` is the APPLICATION connection. It must resolve to a
    #    non-owning role with NOBYPASSRLS (helix_app_rw). Everything a request
    #    or a job touches goes through it, under a tenant context.
    #
    #  * `migration_database_url` is the OWNER connection. It runs migrations
    #    and nothing else. Separating them is what lets the conformance suite
    #    assert the application role does not own its own tables — the single
    #    most common way a fully-configured tenancy model turns out to have no
    #    tenancy (TECH_STACK.md §4.1).
    database_url: str = Field(
        default="",
        description="helix_app_rw connection. NOBYPASSRLS, non-owning.",
    )
    migration_database_url: str = Field(
        default="",
        description="helix_owner connection. Migrations only; never serves requests.",
    )

    # Transaction-mode pooling is the reference deployment. Session mode is
    # prohibited: it leaks app.org_id across recycled backends, which is a
    # cross-tenant read that every other control would still report as correct.
    db_pool_size: int = 10
    db_max_overflow: int = 5
    #: How long to wait for a TCP+startup handshake before giving up.
    #: **Without this psycopg waits indefinitely**, so a database that accepts
    #: the socket and never answers — a suspended serverless compute, exactly
    #: what a scale-to-zero Postgres does — makes every request hang until the
    #: browser's own timeout fires. The screen then blames the API, which
    #: answered fine; it was waiting on the database.
    #: **Per host, not per attempt.** The Neon pooler resolves to three A
    #: records and psycopg tries each in turn, so the worst case is this × 3.
    #: At 10s that was 30s — exactly the client's own budget, so the browser
    #: gave up at the same moment the server was about to explain itself, and
    #: the user saw a generic timeout instead of the real reason.
    #:
    #: 5s × 3 = 15s: comfortably inside the budget, and still long enough for a
    #: serverless compute that is genuinely waking (a Neon cold start answers
    #: the SSLRequest in well under a second once the compute is up).
    db_connect_timeout_s: int = 5
    db_statement_timeout_ms: int = 30_000
    db_lock_timeout_ms: int = 60_000

    # ------------------------------------------------------------------ #
    #  Cache — Valkey/Redis. PURE CACHE, nothing authoritative.
    # ------------------------------------------------------------------ #
    #  Every key carries a hard product prefix, built in one function with a
    #  test guarding it (infra_decisions.md §6 condition 2). On a shared
    #  instance an unauthenticated flush endpoint elsewhere in the estate can
    #  wipe this cache; that is survivable ONLY because nothing here is
    #  authoritative and everything rebuilds from PostgreSQL.
    redis_url: str = "redis://localhost:6379/0"
    redis_key_prefix: str = "helix:"
    autopilot_hot_ttl_seconds: int = 86_400

    # ------------------------------------------------------------------ #
    #  Redis connection — read here, not from os.environ
    # ------------------------------------------------------------------ #
    #  DECLARED ON Settings BECAUSE `.env` NEVER REACHES `os.environ`.
    #
    #  pydantic-settings reads `env_file` INTO THIS OBJECT and does not export
    #  anything to the process environment, so `os.environ.get("HELIX_REDIS_
    #  HOST")` is None however carefully the variable is written in the file.
    #  redis_support read it that way first, `is_enabled()` was therefore always
    #  False, and the revocation check silently never ran -- a signed-out person
    #  kept working here and nothing anywhere said why.
    #
    #  An EXPORTED variable still wins, because pydantic prefers the real
    #  environment over the file.
    redis_host: str = ""            # empty = Redis off, Helix behaves as before
    redis_port: int = 6379
    redis_db: int = 0
    redis_ssl: bool = False
    redis_password: str = ""
    #: password | entra | none. Only this changes between a laptop and Azure.
    redis_auth_mode: str = "password"
    #: Entra, unused locally.
    redis_entra_scope: str = "https://redis.azure.com/.default"
    redis_entra_object_id: str = ""
    #: True makes an unreachable Redis refuse the request rather than allow it.
    redis_required: bool = False

    # ------------------------------------------------------------------ #
    #  Approval evidence — the file an approver attaches to a decision.
    # ------------------------------------------------------------------ #
    #  DECLARED HERE AND NOT READ FROM `os.environ`, and the difference is not
    #  cosmetic. `.env` is loaded by pydantic into THIS object; nothing in this
    #  process calls `load_dotenv`, so a variable that only appears in `.env`
    #  is invisible to `os.environ.get`. Read that way, a deployment could set
    #  `HELIX_EVIDENCE_AZURE_CONTAINER`, restart, see no error, and go on
    #  writing evidence to local disk — the failure is silent, and the thing it
    #  loses is the proof behind a governance decision.
    #
    #  `extra="ignore"` above is why each one has to be declared: an undeclared
    #  `HELIX_`-prefixed variable is dropped, not surfaced.

    #: Where the bytes land with no object store configured. Empty resolves to
    #: `contextlayer/core/var/approval-evidence` — under the app, because the
    #: system temp directory is swept by the OS while the row citing the file
    #: lives forever.
    evidence_root: str = ""

    #: NAMING THE CONTAINER IS THE SWITCH. Empty means local disk, so a laptop
    #: needs no storage account and there is no code path that only runs in
    #: production.
    evidence_azure_container: str = ""
    #: Everything under one prefix, so a lifecycle rule, an immutability policy
    #: or a legal hold can be written against evidence alone.
    evidence_azure_prefix: str = "helix/approval-evidence"

    #: Passed through to `AzureBlobConnector._client`. Blank auth method is
    #: INFERRED from whichever credential was supplied — the connector defaults
    #: to `account_key`, so a deployment that set only a connection string
    #: would be told "Missing Azure account_key", naming the one thing it
    #: correctly did not configure.
    evidence_azure_auth_method: str = ""
    evidence_azure_account_name: str = ""
    evidence_azure_client_id: str = ""
    evidence_azure_connection_string: str = ""
    evidence_azure_account_key: str = ""
    evidence_azure_sas_token: str = ""
    #: Sovereign clouds and Azurite. Blank means the public cloud endpoint.
    evidence_azure_endpoint_url: str = ""

    # ------------------------------------------------------------------ #
    #  The platform control plane.
    # ------------------------------------------------------------------ #
    #  The stub is gone: :8007 is the real control plane in this repository
    #  (`platform/backend`), and it already serves the /platform/v1 surface
    #  this seam was written against — /me/capabilities, /access:check and
    #  /roles/helix/{key}/actions. The switch was a base-URL change, exactly
    #  as the comment that used to sit here predicted.
    #
    #  The base URL is the ORIGIN. Every path this product asks for carries
    #  its own /platform/v1 prefix, so a base that already ends in it is
    #  normalised rather than doubled -- an existing deployment's value keeps
    #  working instead of producing /platform/v1/platform/v1/me/capabilities,
    #  which answers 404 and reads exactly like "you have no capabilities".
    platform_base_url: str = "http://127.0.0.1:8007"
    platform_contract_version: str = "1"

    #: The URL OTHER SYSTEMS use to reach this deployment.
    #:
    #: Every consumption path is bootstrapped from an address Helix publishes
    #: about itself -- the MCP endpoint in `client-config`, the token URL beside
    #: it -- and those are read by machines, not only pasted by people. They
    #: were a hard-coded `https://helix.pwc.com`, so a laptop told Agent Fabric
    #: to connect to production, and the registration failed on a host that was
    #: never going to answer.
    #:
    #: Blank means "derive it from the incoming request", which is right for a
    #: laptop and for any deployment reached directly. Set it when Helix sits
    #: behind a proxy or gateway whose public name it cannot see, because there
    #: the request's own host is the internal one and publishing that sends
    #: consumers somewhere they cannot route to.
    public_base_url: str = ""

    #: The machine credential for the control plane. `/me/capabilities` is a
    #: SERVICE call -- there is no human session on it -- and the control plane
    #: refuses when `PLATFORM_SERVICE_KEY` is unset rather than treating an
    #: unset key as "anyone may call". Both sides read the same value.
    platform_service_key: str = ""

    #: The key Agent Fabric presents to issue and revoke coded apps' grants (app_grant_routes). Unset: refused.
    app_grant_service_key: str = ""

    #: How long a resolved capability answer is reused, and how long a stale
    #: one may still be served when the control plane is unreachable. Bounded
    #: on purpose: "stale" must never quietly become "forever".
    capabilities_cache_ttl_s: int = 60
    capabilities_stale_max_age_s: int = 900

    # Model access goes through the platform model-service on :8001, never a
    # direct provider SDK.
    model_service_url: str = "http://127.0.0.1:8001"

    # The INBOUND MCP registry -- external servers this organisation consumes --
    # lives in the platform mcp-service on :8002, shared with Agent Fabric.
    #
    # Helix reads it and invokes through it; it never opens an MCP connection
    # itself. That service owns the transport clients, the session pool and the
    # credential resolution, and a second implementation here would be a second
    # answer to the same handshake.
    mcp_service_url: str = "http://127.0.0.1:8002"
    mcp_service_api_key: str = ""

    # ------------------------------------------------------------------ #
    #  The credential vault.
    # ------------------------------------------------------------------ #
    #
    # `azure_key_vault` puts secret MATERIAL in Azure Key Vault and leaves only
    # a pointer in `helix_connection_credentials`, which is what the platform
    # services already do. `local` keeps the Fernet-wrapped envelope in
    # Postgres -- development only, and it says so at every use.
    #
    # NAMED, never inferred from whether a URL happens to be set. A deployment
    # that asked for Key Vault and silently got the local provider because a
    # variable was misspelt is a deployment that believes its secrets are in
    # Azure and finds out otherwise during an audit. An unset URL with this set
    # to `azure_key_vault` is a start-up refusal, not a downgrade.
    vault_provider: str = "local"
    key_vault_url: str = ""
    #: Prefix on every secret name, so one vault can serve several deployments
    #: without their names colliding.
    key_vault_secret_prefix: str = "helix"

    # ------------------------------------------------------------------ #
    #  Object storage and per-lake git.
    # ------------------------------------------------------------------ #
    object_store_endpoint: str = "http://localhost:9000"
    object_store_bucket: str = "helix"

    #: Which backend actually moves the bytes. NEVER inferred from what is
    #: reachable: a store that silently fell back to local disk because S3 was
    #: down would put one replica's releases on one replica's filesystem, and
    #: the failure would surface only when a different replica served the
    #: download.
    #:
    #: `fs` is the honest default — it works with no credentials on a
    #: single-node deployment, which is what a new install is. A multi-replica
    #: deployment must set `s3`.
    object_store_backend: str = "fs"

    #: Where the `fs` backend writes. Relative paths resolve against the working
    #: directory; `store.describe()` reports the resolved location so nobody has
    #: to guess where a release went.
    object_store_root: str = "var/objects"

    #: S3 credentials. Absent by default so the store reports `ready: false`
    #: rather than attempting an unauthenticated write that a public bucket
    #: would silently accept.
    object_store_access_key: str = ""
    object_store_secret_key: str = ""
    object_store_region: str = "us-east-1"
    git_base_url: str = "http://localhost:3300"

    # ------------------------------------------------------------------ #
    #  Retrieval budget — a contract enforced by a test, not an aspiration.
    #  Helix-owned hops only; the model call and the source read belong to
    #  other tracks and are excluded so a slow model never masks a slow walk.
    # ------------------------------------------------------------------ #
    retrieval_budget_ms: int = 450
    retrieval_max_depth: int = 3
    retrieval_max_frontier: int = 400
    retrieval_max_nodes: int = 120
    retrieval_seed_limit: int = 8
    hnsw_ef_search: int = 100

    #: The platform now ships ONE frontend service on :3000 -- shell,
    #: AgentFabric and ContextLayer are three route trees in one Vite app --
    #: so there is one browser origin rather than three. It proxies
    #: `/helix/` to this service, which means CORS does not engage at all in
    #: the normal path; these entries cover a browser pointed straight at
    #: :8100 (the API docs, a hand-run fetch) and the copilot's own origin.
    cors_origins: list[str] = [
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:8104",
    ]

    @field_validator("database_url", "migration_database_url")
    @classmethod
    def _must_be_postgres(cls, v: str, info) -> str:
        if not v:
            return v
        if not v.startswith(("postgresql://", "postgresql+psycopg://", "postgres://")):
            raise ValueError(
                f"{info.field_name} must be a PostgreSQL URL. "
                "SQLite is not a supported backend for Helix at any tier: the "
                "isolation model is built from set_config('app.org_id',...), "
                "FORCE ROW LEVEL SECURITY, a non-owning NOBYPASSRLS role, "
                "security_invoker views and pgvector. Pointing this at SQLite "
                "does not weaken the tenancy model, it removes it."
            )
        # SQLAlchemy needs the driver named explicitly.
        if v.startswith("postgresql://"):
            v = v.replace("postgresql://", "postgresql+psycopg://", 1)
        elif v.startswith("postgres://"):
            v = v.replace("postgres://", "postgresql+psycopg://", 1)
        return v


@lru_cache
def get_settings() -> Settings:
    return Settings()
