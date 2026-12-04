"""Helix core — the FastAPI entrypoint. Port 8100.

Run::

    uvicorn app.main:app --port 8100

Three things happen at import that are worth stating, because each is a rule
rather than a convenience:

* **The typed error envelope is installed as the exception handler**, so every
  refusal in the product comes out the same shape. No bare 403, no stack trace,
  no 500 that a caller has to guess at.
* **The lineage is applied at boot, by alembic.** `HELIX_MANAGE_SCHEMA_ON_BOOT`
  defaults on, matching the control plane and AgentCore, so bringing the
  platform up is one procedure rather than "start everything, then remember
  that one of the three also needs a migration".
  This is NOT `create_all()`. That is what the warning here used to be about,
  and it still stands: building today's models and stamping the lineage marks
  every revision done without running any of them. What runs is the real chain,
  in order, before the first request -- and the result is then verified rather
  than assumed.
* **The database is verified, not assumed.** Startup checks it is reachable and
  that the lineage has been applied, and says so plainly rather than failing on
  the first request with a confusing error.
"""
from __future__ import annotations

import asyncio
import logging
import re

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text as sqltext

from . import __version__
from .api.deps import (
    consumer_denied_handler,
    helix_error_handler,
    unhandled_error_handler,
)
from .api.auth_routes import router as auth_router
from .api.build_routes import router as build_router
from .api.compile_routes import router as compile_router
from .api.finops_routes import router as finops_router
from .api.model_routes import router as model_router
from .api.context_routes import router as context_router
from .api.playground_routes import router as playground_router
from .api.catalogue_routes import router as catalogue_router
from .api.ontology_profile_routes import router as ontology_profile_router
from .api.ontology_routes import router as ontology_router
from .api.reconcile_routes import router as reconcile_router
from .api.induct_routes import router as induct_router
from .api.pulse_routes import router as pulse_router
from .api.rule_routes import router as rule_router
from .api.rdf_routes import router as rdf_router
from .api.gateway_routes import router as gateway_router
from .api.gw_routes import router as gw_router
from .api.consumer_routes import router as consumer_router
from .api.app_grant_routes import router as app_grant_router
from .api.share_routes import router as share_router
from .api.mcp_routes import router as mcp_v2_router
from .api.mcp_transport import router as mcp_streamable_router
from .api.mcp_transport import well_known as mcp_well_known_router
from .api.upload_routes import router as upload_router
from .api.steward_surfaces import router as steward_surfaces_router
from .api.work_routes import router as work_router
from .api.editor_routes import router as editor_router
from .api.graph_build_routes import router as graph_build_router
from .api.product_routes import router as product_router
from .api.release_routes import router as release_router
from .api.product_deletion_routes import router as product_deletion_router
from .api.lake_deletion_routes import router as lake_deletion_router
from .api.person_removal_routes import router as person_removal_router
from .api.workspace_deletion_routes import router as workspace_deletion_router
from .api.approval_routes import router as approval_router
from .api.notification_routes import router as notification_router
from .api.admin_routes import router as admin_router
from .api.steward_routes import router as steward_router
from .api.platform_routes import router as platform_router
from .api.routes import router
from .config import get_settings
from .db.session import get_engine
from .errors import HelixError
from .gateway.identity import ConsumerDenied

settings = get_settings()

# Boot diagnostics go through logging, NOT `print`. Under `uvicorn --reload`
# the reloader runs the app in a subprocess whose stdout is buffered and can be
# lost outright, which is how a failing migration in this file's `lifespan`
# presented as a silent hang with no error for an entire debugging session.
# `logging` routes to stderr through uvicorn's own handlers, the same way
# AgentCore's startup failures surface.
logger = logging.getLogger("helix.main")


def manage_schema_on_boot() -> bool:
    """Should this process apply the Helix lineage before serving?

    DEFAULT TRUE, to match the other two. The control plane's
    `PLATFORM_MANAGE_SCHEMA_ON_BOOT` and AgentCore's
    `agentcore_manage_schema_on_boot` both default on, and Helix defaulting off
    made bringing the platform up two procedures instead of one -- start
    everything, then remember that exactly one of the three also needs an
    alembic command, and watch every Helix page answer INTERNAL.UNHANDLED
    until you do. That error is `UndefinedTable`; nothing about it says
    "you skipped a step".

    THE ORIGINAL DECISION IS PRESERVED, NOT REVERSED. The docstring at the top
    of this module warns that "a process that creates tables while serving
    traffic is how a boot sequence ends up marking migrations done without
    running them" -- and it is right. That failure comes from `create_all()`,
    which builds today's models and stamps the lineage as though every
    revision had run. This runs `alembic upgrade head`: the real chain, every
    revision in order, BEFORE the first request is accepted. The check below
    still verifies the result rather than trusting it.

    `HELIX_MANAGE_SCHEMA_ON_BOOT=false` turns it off, which is what a
    deployment with an init container or a separate migrate step wants: with
    several replicas starting together they would otherwise race, and the
    advisory lock in `alembic/env.py` is what makes that safe rather than this
    flag.
    """
    import os

    raw = os.getenv("HELIX_MANAGE_SCHEMA_ON_BOOT", "").strip().lower()
    return raw not in {"0", "false", "no", "off"}


def _upgrade_schema() -> None:
    """`alembic upgrade head` for the Helix lineage. Synchronous, by design.

    IT CANNOT USE THE SERVICE'S OWN CONNECTION. Helix serves as `helix_app_rw`,
    which owns nothing and is NOBYPASSRLS on purpose, so it cannot run DDL at
    all. `HELIX_MIGRATION_DATABASE_URL` is the owner DSN the lineage's own
    `env.py` already reads for exactly this; it falls back to
    `HELIX_DATABASE_URL`, which is what makes the single-DSN local setup
    behave like AgentCore's.
    """
    import os
    from pathlib import Path

    from alembic import command
    from alembic.config import Config

    # SETTINGS FIRST, THEN THE RAW ENVIRONMENT -- because a .env is not in the
    # environment.
    #
    # `Settings` is pydantic-settings with `env_file`, and that reads the file
    # into the SETTINGS OBJECT; it never exports anything to os.environ. So a
    # deployment that configures Helix the documented way -- values in
    # contextlayer/core/.env, nothing exported -- left `os.getenv` empty here
    # and this raised "neither is set" while the very same values were sitting
    # in the file the application had already read and connected with.
    #
    # os.getenv still wins where it is set, matching every other service: an
    # explicit variable on the command line overrides the file.
    admin_dsn = (os.getenv("HELIX_MIGRATION_DATABASE_URL", "").strip()
                 or os.getenv("HELIX_DATABASE_URL", "").strip()
                 or (settings.migration_database_url or "").strip()
                 or (settings.database_url or "").strip())
    if not admin_dsn:
        msg = ("HELIX_MANAGE_SCHEMA_ON_BOOT is on but no database URL is "
               "configured. Set HELIX_MIGRATION_DATABASE_URL (or "
               "HELIX_DATABASE_URL) in the environment or in "
               "contextlayer/core/.env.")
        raise RuntimeError(msg)

    ini = Path(__file__).resolve().parent.parent / "alembic.ini"
    if not ini.is_file():
        msg = f"alembic.ini not found at {ini}"
        raise RuntimeError(msg)

    cfg = Config(str(ini))
    cfg.set_main_option("script_location", str(ini.parent / "alembic"))
    # env.py reads HELIX_MIGRATION_DATABASE_URL first, so point it at the admin
    # DSN for the duration and restore it after -- the serving engine is built
    # from the app's own DSN and must stay that way.
    previous = os.environ.get("HELIX_MIGRATION_DATABASE_URL")
    os.environ["HELIX_MIGRATION_DATABASE_URL"] = admin_dsn
    try:
        command.upgrade(cfg, "head")
    except Exception as exc:
        if "permission denied" in str(exc).lower():
            msg = ("The role used for migrations cannot create objects: "
                   f"{type(exc).__name__}. Helix serves as helix_app_rw, which "
                   "owns nothing by design, so set "
                   "HELIX_MIGRATION_DATABASE_URL to a role that can run DDL -- "
                   "or set HELIX_MANAGE_SCHEMA_ON_BOOT=false and migrate as a "
                   "separate step.")
            raise RuntimeError(msg) from exc
        raise
    finally:
        if previous is None:
            os.environ.pop("HELIX_MIGRATION_DATABASE_URL", None)
        else:
            os.environ["HELIX_MIGRATION_DATABASE_URL"] = previous


def _is_unreachable(exc: BaseException | None) -> bool:
    """"The database is down", as opposed to "the migration failed".

    A broken migration must stop the process -- serving a half-applied schema
    is the thing the check below exists to prevent. An unreachable database is
    not that: nothing is half-applied, and refusing to start turns a
    diagnosable "cannot connect" into a crash loop.

    Walks the cause chain because the same connectivity failure surfaces as
    psycopg.OperationalError, SQLAlchemy's wrapper, or a plain OSError
    depending on who noticed first.
    """
    import psycopg
    import sqlalchemy.exc

    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if isinstance(exc, (psycopg.OperationalError, OSError)):
            return True
        if isinstance(exc, (sqlalchemy.exc.OperationalError,
                            sqlalchemy.exc.InterfaceError)):
            return True
        exc = exc.__cause__ or exc.__context__
    return False


@asynccontextmanager
async def lifespan(app: FastAPI):
    # The platform console's Packages page: Helix reports what it has installed (app/package_report.py). The URL and
    # service key are the ones the admin pages already use, which may come from Key Vault rather than the environment.
    try:
        from .api.admin_routes import _base_url, _service_key
        from .package_report import report_in_background

        report_in_background("helix", "core", base=_base_url(), key=_service_key())
    except Exception as exc:  # noqa: BLE001 -- never stops Helix from starting
        logger.warning("could not start the package report: %s", exc)
    # BEFORE the first request, and before the verification below -- which now
    # checks the RESULT of this rather than telling the operator to go and do
    # it themselves.
    if manage_schema_on_boot():
        logger.info(
            "HELIX_MANAGE_SCHEMA_ON_BOOT is on - applying the Helix lineage before serving."
        )
        try:
            # alembic is synchronous and opens its own connection; off the
            # loop so it cannot interleave with anything async.
            await asyncio.to_thread(_upgrade_schema)
        except Exception as exc:  # noqa: BLE001
            if not _is_unreachable(exc):
                # LOG THE CAUSE BEFORE RE-RAISING. This used to raise bare, and
                # under `uvicorn --reload` the reloader subprocess swallowed the
                # traceback -- so a real migration failure (a DuplicateColumn on
                # a fresh database, say) presented as a silent hang with no
                # error anywhere, and the only way to see it was to call
                # `_upgrade_schema()` by hand. AgentCore logs the exception and
                # exits; this now does the same, so the reason is on stderr
                # before anything can lose it.
                logger.exception(
                    "The Helix lineage could not be applied - refusing to serve. "
                    "The failing migration is named in the traceback above."
                )
                raise
            logger.error(
                "Could not reach the database to migrate (%s: %s). Starting anyway; "
                "the check below will report what is missing.",
                type(exc).__name__,
                exc,
            )

    # Verify rather than assume. A clear message at boot beats a confusing one
    # on the first request.
    try:
        with get_engine().connect() as conn:
            applied = conn.execute(
                sqltext("SELECT to_regclass('public.alembic_version_helix') IS NOT NULL")
            ).scalar_one()
            if not applied:
                logger.error(
                    "The Helix lineage has not been applied to this database. "
                    "Run:  cd contextlayer/core && alembic upgrade head . "
                    "If HELIX_MANAGE_SCHEMA_ON_BOOT was on, it did not succeed -- "
                    "the reason is logged above."
                )
            else:
                head = conn.execute(
                    sqltext("SELECT version_num FROM alembic_version_helix")
                ).scalar_one_or_none()
                logger.info("Helix lineage at %s", head)
    except Exception as exc:  # noqa: BLE001
        logger.error(
            "Cannot reach PostgreSQL: %s. Helix has no SQLite fallback: the tenancy "
            "model is built from PostgreSQL features SQLite does not have.",
            exc,
        )
    yield


app = FastAPI(
    title="Context Helix · core",
    version=__version__,
    description=(
        "The governed semantic core: typed graph, OKF v0.2 with attestation, "
        "seed-and-edge-walk retrieval with constraint completeness, the Atlas "
        "stewardship surfaces, and the Autopilot."
    ),
    lifespan=lifespan,
)

app.add_exception_handler(HelixError, helix_error_handler)
# A consumption refusal is an ordinary outcome with a reason, not a crash.
# Without this it escapes as a 500 and sends a developer hunting an outage
# instead of reading the sentence that says which scope they are missing.
app.add_exception_handler(ConsumerDenied, consumer_denied_handler)
# The catch-all, registered so an unhandled error is still an HTTP response
# that passes back through CORS. Without it the browser blocks the reply and
# the UI reports the API as unreachable while it is answering fine.
app.add_exception_handler(Exception, unhandled_error_handler)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


#: `/helix/api/v1/lakes/<uuid>/…` and `/helix/api/v1/products/<uuid>/…`.
#:
#: Read from the raw path rather than from `request.path_params`, because a
#: Starlette middleware runs BEFORE routing and the path params do not exist
#: yet. Matching the two prefixes the whole API is built from is exact enough:
#: there is no other route shape that puts a uuid after `lakes` or `products`.
_SCOPE_RE = re.compile(
    r"/(lakes|products)/([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12})"
)


@app.middleware("http")
async def _model_scope(request, call_next):
    """Which model this request reasons with, resolved in one place.

    Two independent inputs, both set here so that every model-assisted step
    below — four levels down, in functions that only take a session — resolves
    the same answer without any of them being handed a lake id:

    * **`X-Helix-Model`** — point-of-use choice. Names a catalogue registration
      and applies to this request alone.
    * **The scope in the path.** A request under a lake resolves that lake's
      chosen models; a request under a product resolves the product's choice
      and falls back to its lake's.

    `eval.judge` honours neither — the person requesting a promotion must not
    pick the model that grades it. That carve-out lives in `selection` so it
    cannot be lost by editing this middleware.
    """
    from .model import selection

    lake = product = None
    for kind, ident in _SCOPE_RE.findall(request.url.path):
        if kind == "lakes":
            lake = ident
        else:
            product = ident

    tokens = [
        (selection.preferred_model, selection.preferred_model.set(
            request.headers.get("x-helix-model") or None)),
        (selection.active_lake, selection.active_lake.set(lake)),
        (selection.active_product, selection.active_product.set(product)),
    ]
    try:
        return await call_next(request)
    finally:
        for var, token in tokens:
            var.reset(token)

app.include_router(router)
# The read surface the platform UI is built on.
app.include_router(platform_router)
# The write surface: create a connection, a lake, a context product.
# Sign-in, session and capabilities.
app.include_router(auth_router)
# Document upload, so the file connector is reachable from a browser —
# `root_path` alone is a SERVER path the user cannot know.
#
# **Registered BEFORE build_router deliberately.** Both mount paths under
# `/connections`, and build's `/connections/{connection_id}` takes a UUID. A
# literal like `/connections/upload-limits` reaching that route first does not
# fall through to this one — FastAPI parses `upload-limits` as a UUID, fails,
# and answers 422. Literal paths must therefore be registered ahead of the
# parameterised sibling. `test_route_order.py` holds this.
app.include_router(upload_router)
app.include_router(build_router)
# Staged compile, its narration, and the mediation checkpoint.
app.include_router(compile_router)
app.include_router(finops_router)
# Atlas verification (gate 3) and the Dev release (gate 4).
app.include_router(steward_router)
# Dev -> Test -> Prod, and the four-eyes gate.
app.include_router(release_router)
app.include_router(product_deletion_router)
app.include_router(lake_deletion_router)
app.include_router(person_removal_router)
app.include_router(workspace_deletion_router)
# PHASE E. The inbox the one approval record exists to make possible.
app.include_router(approval_router)
# The bell. What a person was told, and putting it away.
app.include_router(notification_router)
# Who holds which Helix role, and the form that grants one.
app.include_router(admin_router)
# The Playground — ask as a chosen consumer, never as yourself.
app.include_router(playground_router)
#: Context Authoring & Resolution. Registered beside the playground
#: because that is where a product is exercised, and a policy the
#: playground cannot reach is one nobody will notice is wrong.
app.include_router(context_router)
# The Context Product cockpit — product meaning over the lake's shared layer.
app.include_router(product_router)
# The Neo4j graph flow's own surface. Additive: it mounts one route that reads
# documents into passages, and touches nothing any other router serves.
app.include_router(graph_build_router)
# The model catalogue — which models are allowed, and under whose key.
app.include_router(model_router)
# The structured editors. Frontmatter is a storage format, never a UI —
# these serve the per-type form definition AND the one write path that
# keeps 'editing meaning resets certification' true for every field.
app.include_router(editor_router)
# The Catalogue shelves beyond connections and models: MCP servers, the
# governed reference tools behind deterministic arithmetic, governed
# Skills, and the internal product exchange.
app.include_router(catalogue_router)
# The Ontology Hub: browse published packs, preview one against a lake, propose,
# and accept. Only accept writes, and it writes through the normal concept and
# edge path so an imported concept behaves like a hand-authored one afterwards.
app.include_router(ontology_router)
app.include_router(ontology_profile_router)
# Mediation: the conflict queue, one card, and the decision. Deciding and
# applying stay separate — UNIFY refuses while anything is unresolved.
app.include_router(reconcile_router)
# Induction: propose meaning FROM the customer's schemas and documents. The
# schema half costs no model calls, so it works with nothing bound.
app.include_router(induct_router)
# Pulse: capture tiers reported honestly, and the derivation loop that decides
# what flows silently and what stops to ask a person.
app.include_router(pulse_router)
# Decision rules: a Business Rule that can be evaluated, not only read. The
# arithmetic happens here, in Python, never in a model.
app.include_router(rule_router)
# RDF out and a SPARQL door. Projected on demand and discarded — Postgres stays
# the system of record, so there is nothing to fall out of sync.
app.include_router(rdf_router)
# The consumption surface. `/v2` is the door outside agents read through, and
# it is versioned because it is a published contract with people we cannot
# coordinate a change with.
app.include_router(gateway_router)
# `/gw/v1/*` — the same consumption idea in its older, smaller shape. It lived
# in a FastAPI app of its own, on its own port, and therefore in its own pod;
# the routes are the same six either way, so core mounts them and the pod goes
# away, and the wrapper it lived in was deleted. See app/api/gw_routes.py for
# why the "core must never see hostile input" rationale no longer holds:
# `/v2/consume/*` above is already exactly that traffic.
app.include_router(gw_router)
# The other side of that door: registering robots, issuing grants, revoking
# either. Publishing puts a product on the shelf; a grant decides who may read.
app.include_router(consumer_router)
# The same door, reached from the product's own row. Not a second way to mint a
# credential -- the same service account, the same grant, the same maker/checker
# rule -- but one round trip instead of four, and raiseable by the Creator who
# owns the product rather than only by whoever holds `grant.manage`.
app.include_router(share_router)
app.include_router(app_grant_router)   # coded apps' grants, issued to Agent Fabric
# MCP: a second PROTOCOL, never a second policy. Same tokens, same scopes, same
# masking, same metering — a surface that governed differently would be the way
# around the gate rather than a way through it.
app.include_router(mcp_v2_router)
# Streamable HTTP, mounted AFTER the legacy router so the bare
# `POST /v2/mcp/{product_id}` keeps its existing response shape. The new
# verbs live at `/v2/mcp` and `/v2/mcp/{product_id}/rpc`.
app.include_router(mcp_streamable_router)
# Unauthenticated by design (RFC 9728/8414): the client that has not
# authenticated yet is the one that needs to know where to go.
app.include_router(mcp_well_known_router)
# My Work's verbs. `claim` and `resolve` lived in atlas/queue.py and were
# never exposed, which is why every button on that screen did nothing.
app.include_router(work_router)
# The four steward surfaces inside a lake: certification, scorecards,
# bulk operations and time-travel.
app.include_router(steward_surfaces_router)


@app.get("/health", tags=["ops"])
def health() -> dict:
    """Liveness. Deliberately does not touch the database.

    A health check that fails when the database blips takes the process out of
    rotation for a condition restarting it will not fix.
    """
    return {"status": "ok", "unit": "helix-core", "version": __version__}


@app.get("/ready", tags=["ops"])
def ready() -> dict:
    """Readiness. This one *does* check the database, and the lineage."""
    try:
        with get_engine().connect() as conn:
            conn.execute(sqltext("SELECT 1"))
            head = conn.execute(
                sqltext("SELECT version_num FROM alembic_version_helix")
            ).scalar_one_or_none()
        return {"status": "ready", "lineage": head}
    except Exception as exc:  # noqa: BLE001
        return {"status": "not_ready", "detail": str(exc)[:300]}


@app.get("/deployment", tags=["ops"])
def deployment_features() -> dict:
    """What this deployment can actually do, and what it only claims to.

    NOT `/me/capabilities` — that is authorisation, and answers what a person
    may do. This answers what is installed and working here, which is a
    question no principal changes the answer to. See `app/deployment.py` for
    why the two deliberately use different words.

    Alongside `/health` and `/ready` because it is the same kind of question,
    and unauthenticated for the same reason: it describes the process, not an
    organisation. It reports whether an endpoint is configured and never what
    it is.
    """
    from .deployment import feature_matrix  # noqa: PLC0415

    return feature_matrix()
