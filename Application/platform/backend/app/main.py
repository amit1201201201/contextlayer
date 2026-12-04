"""Platform Control Plane — the service.

Port 8007. See deploy/ports.yaml; 80xx is the platform band.

WHAT THIS IS AND IS NOT, at this point in the build.
It is the skeleton of Leadership_Build_Plan §6 task 1: "FastAPI app on port
8007 · its own metadata and migration lineage · health and readiness probes ·
container image." Tenancy, identity, RBAC and the approval engine are tasks
2-5 and land on top of this.

The three probes are not interchangeable and the difference matters at deploy
time:

    /healthz          the process is alive. Answers without touching the
                      database, so a database outage does not get the pod
                      killed and restarted into the same outage.
    /readyz           the process can serve. Touches the database, checks the
                      lineage is at head, and fails if it is not -- taking the
                      instance out of the load balancer rather than serving
                      against a half-migrated schema.
    /health/degraded  what still works when the control plane is impaired.
                      07 §9.1 enumerates exactly what fails: control-plane
                      WRITES, RS256 issuance and refresh, approval transitions
                      and secret decryption. Catalogue READS do not, because
                      under one database they come from the authoritative rows.
"""

from __future__ import annotations

import asyncio
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, Request, Response, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

# Read platform/backend/.env, the same way the model-service does, so the
# service can be started with a bare `uvicorn app.main:app` instead of a line
# of environment variables.
#
# load_dotenv does NOT override variables already in the environment, so an
# explicit `PLATFORM_DATABASE_URL=... uvicorn ...` still wins. That ordering
# matters: _dsn() below deliberately has no default and raises rather than
# guessing a database, and a .env must not become a way to smuggle one in
# behind a deployment's own configuration.
load_dotenv()

# MUST run before anything below reads PLATFORM_DATABASE_URL, PLATFORM_SERVICE_KEY,
# PLATFORM_SIGNING_KEY_PEM, PLATFORM_OIDC_CLIENT_SECRET or PLATFORM_REDIS_PASSWORD --
# which is every `app.api.*` router, all imported later in this file
# (`# noqa: E402`, deliberately after app setup). See secrets_bootstrap.py's
# module docstring.
from app.secrets_bootstrap import resolve_backend_secrets_from_key_vault  # noqa: E402

resolve_backend_secrets_from_key_vault()

# The lineage's own head. /readyz compares the database against this rather
# than against "whatever the newest file on disk is", so a pod running an old
# image reports NOT ready instead of quietly serving an older contract.
# Moves with the lineage. /readyz compares the database against THIS
# rather than "the newest file on disk", so a pod running an old image
# reports NOT ready instead of quietly serving an older contract --
# which also means adding a migration and forgetting this line takes
# every instance out of the load balancer.
EXPECTED_HEAD = "0045_every_model_has_helix_key"
VERSION_TABLE = "alembic_version_platform"

_engine: AsyncEngine | None = None


def _dsn() -> str:
    dsn = os.environ.get("PLATFORM_DATABASE_URL", "")
    if not dsn:
        raise RuntimeError(
            "PLATFORM_DATABASE_URL is not set. There is deliberately no "
            "default: a fallback connection string is how a service ends up "
            "pointed at the wrong database and nobody notices."
        )
    # The control plane connects as platform_app_rw, which owns nothing and is
    # NOBYPASSRLS. It is never platform_owner -- that role is NOLOGIN precisely
    # so this cannot happen by accident (decision 009 R5, shared/010_roles.sql).
    return dsn.replace("postgresql://", "postgresql+asyncpg://", 1) \
        if dsn.startswith("postgresql://") else dsn


def _manage_schema_on_boot() -> bool:
    """Should this process apply its own migrations before serving?

    DEFAULT TRUE, to match AgentCore. `agentcore_manage_schema_on_boot` is
    True and AgentCore has always created and migrated its own tables on the
    way up; the control plane now does the same, so bringing the two up is one
    procedure rather than two.

    `PLATFORM_MANAGE_SCHEMA_ON_BOOT=false` turns it off, which is what a
    deployment with an init container or a separate migrate step wants: with
    several replicas starting at once they would otherwise all race to migrate,
    and `/readyz` already refuses to serve a schema that is not at head, so the
    protection does not depend on this.
    """
    raw = os.getenv("PLATFORM_MANAGE_SCHEMA_ON_BOOT", "").strip().lower()
    return raw not in {"0", "false", "no", "off"}


def _is_unreachable(exc: BaseException) -> bool:
    """Is this "the database is down", as opposed to "the migration failed"?

    Walks the __cause__/__context__ chain because the same connectivity failure
    surfaces differently depending on who noticed it first: psycopg raises
    OperationalError (ConnectionTimeout and ConnectionFailure are subclasses),
    SQLAlchemy wraps that in its own OperationalError, and a DNS or socket
    failure can arrive as a plain OSError. Matching on only one of the three
    would let the other two kill the process.

    Deliberately NOT a message match. The string for an unreachable host and
    the string for a broken migration are both free text from libpq, and this
    repo has already been bitten once by classifying a database error on a
    substring that turned out to be part of the embedded SQL.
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


def _upgrade_schema() -> None:
    """Run `alembic upgrade head` for this lineage. Synchronous, by design.

    IT CANNOT USE THE SERVICE'S OWN CONNECTION. The control plane connects as
    `platform_app_rw`, which owns nothing and is NOBYPASSRLS -- deliberately,
    decision 009 R5 and shared/010_roles.sql, and `platform_owner` is NOLOGIN
    so this cannot happen by accident. That role cannot run DDL at all:

        CREATE TABLE platform_zz_probe (id int)
        -> ERROR: permission denied for schema public

    So migrating needs a privileged DSN. PLATFORM_ADMIN_DSN is the name the six
    control-plane suites already use for exactly this, and it is preferred when
    set. It falls back to PLATFORM_DATABASE_URL, which is what makes local
    development behave like AgentCore's: point one DSN at the database as a
    role that can create tables and the service brings its own schema up.

    When the fallback is taken and the role cannot run DDL, the permission
    error is caught and re-raised naming both variables -- on its own,
    "permission denied for schema public" reads like a broken migration rather
    than a missing credential.
    """
    from alembic import command
    from alembic.config import Config

    admin_dsn = (os.getenv("PLATFORM_ADMIN_DSN", "").strip()
                 or os.getenv("PLATFORM_DATABASE_URL", "").strip())
    if not admin_dsn:
        msg = (
            "PLATFORM_MANAGE_SCHEMA_ON_BOOT is on but neither "
            "PLATFORM_ADMIN_DSN nor PLATFORM_DATABASE_URL is set."
        )
        raise RuntimeError(msg)

    # BEFORE alembic, because the migrations depend on it. app_current_org()
    # and the nine roles come from the shared conventions, which are not in
    # this lineage and cannot be (roles are cluster-level; three products
    # share them; event triggers need superuser). Idempotent -- one SELECT
    # when there is nothing to do.
    from app.bootstrap import ensure_prepared, prepare_on_boot

    if prepare_on_boot():
        ensure_prepared(admin_dsn)

    ini = Path(__file__).resolve().parent.parent / "alembic.ini"
    if not ini.is_file():
        msg = f"alembic.ini not found at {ini}"
        raise RuntimeError(msg)

    cfg = Config(str(ini))
    cfg.set_main_option("script_location", str(ini.parent / "alembic"))
    # env.py reads PLATFORM_DATABASE_URL and overrides sqlalchemy.url with it,
    # so point that at the ADMIN dsn for the duration and put it back after --
    # the serving engine is built from the app's own DSN, and must stay that
    # way.
    previous = os.environ.get("PLATFORM_DATABASE_URL")
    os.environ["PLATFORM_DATABASE_URL"] = admin_dsn
    try:
        command.upgrade(cfg, "head")
    except Exception as exc:
        if "permission denied" in str(exc).lower():
            msg = (
                "The role used for migrations cannot create objects: "
                f"{type(exc).__name__}. The control plane connects as "
                "platform_app_rw, which owns nothing by design, so set "
                "PLATFORM_ADMIN_DSN to a role that can run DDL -- or set "
                "PLATFORM_MANAGE_SCHEMA_ON_BOOT=false and migrate as a "
                "separate step."
            )
            raise RuntimeError(msg) from exc

        # The other way this fails, and the one that reads as a mystery.
        #
        # Every tenant table defaults org_id to app_current_org(), which lives
        # in the SHARED CONVENTIONS -- app/sql/db-conventions/, not in this
        # lineage. A database that has been recreated, or was never prepared,
        # has the extensions and that function missing, and the baseline dies
        # sixty frames deep in psycopg with "function app_current_org() does
        # not exist". That is a true statement and useless advice.
        if "app_current_org" in str(exc) or "does not exist" in str(exc).lower():
            msg = (
                "This database has not been prepared. The platform lineage "
                "depends on the shared conventions (app_current_org(), the "
                "nine roles, the tenancy helpers) and on the extensions, and "
                "neither lives in these migrations. Load them first:\n"
                "  psql -d <db> -c 'CREATE EXTENSION IF NOT EXISTS pgcrypto; "
                "CREATE EXTENSION IF NOT EXISTS citext; CREATE EXTENSION IF "
                "NOT EXISTS ltree; CREATE EXTENSION IF NOT EXISTS btree_gin; "
                "CREATE EXTENSION IF NOT EXISTS pg_trgm;'\n"
                "  for f in platform/backend/app/sql/db-conventions/*.sql; do "
                "psql -d <db> -v ON_ERROR_STOP=1 -f \"$f\"; done\n"
                "Normally you never run that by hand -- app/bootstrap.py "
                "applies it on boot, before alembic. Seeing this message means "
                "either PLATFORM_MANAGE_SCHEMA_ON_BOOT is false, or the "
                "packaged app/sql/db-conventions/ directory did not survive "
                "the image build.\n"
                f"Underlying error: {exc}"
            )
            raise RuntimeError(msg) from exc
        raise
    finally:
        if previous is None:
            os.environ.pop("PLATFORM_DATABASE_URL", None)
        else:
            os.environ["PLATFORM_DATABASE_URL"] = previous


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _engine

    # BEFORE the serving engine is built, and before the first request. A
    # MIGRATION failure must stop the process: serving against a schema that
    # did not migrate is the thing /readyz exists to prevent.
    #
    # AN UNREACHABLE DATABASE IS NOT THAT, and the difference is the whole
    # reason for the try below. Nothing is half-applied -- the database is
    # simply down -- and /readyz plus /health/degraded exist precisely to say
    # so. Dying here instead turns a diagnosable "not ready, cannot connect"
    # into a pod that crash-loops with its reason only in a log nobody has
    # correlated yet.
    #
    # This regressed when boot-time preparation landed: ensure_prepared()
    # connects before alembic does, so an unreachable database began raising
    # out of startup. It went unnoticed for the same reason the whole class of
    # defect goes unnoticed -- tests/test_health.py section 4 covers exactly
    # this and was silently SKIPPING, because scripts/verify.sh reported `ok`
    # for a suite that printed "SKIP:" and exited 0.
    if _manage_schema_on_boot():
        logging.getLogger(__name__).info(
            "PLATFORM_MANAGE_SCHEMA_ON_BOOT is set - applying the platform "
            "lineage with PLATFORM_ADMIN_DSN before serving.")
        # alembic is synchronous and opens its own connection; off the loop so
        # it cannot interleave with anything async.
        try:
            await asyncio.to_thread(_upgrade_schema)
        except Exception as exc:
            if not _is_unreachable(exc):
                raise
            logging.getLogger(__name__).warning(
                "Could not reach the database to migrate (%s: %s). Starting "
                "anyway; /readyz will report NOT ready until it is reachable.",
                type(exc).__name__, exc)
    # ONE ENGINE BUILDER, in app.db.session. This used to construct its own
    # with `connect_args={"prepared_statement_cache_size": 0}` -- an ASYNCPG
    # option. psycopg does not ignore it, it refuses the connection:
    #
    #   psycopg.ProgrammingError: invalid connection option
    #   "prepared_statement_cache_size"
    #
    # So the service could not start against any postgresql+psycopg DSN, which
    # is what every test and load_schema.sh use. Two copies of the same
    # eight-line function meant fixing session.py left this one broken, and the
    # second failure looked identical to the first.
    from app.db.session import build_engine

    _engine = build_engine(_dsn())
    # Handlers reach the engine through app.state rather than the module
    # global, so a test can substitute one without monkeypatching an import.
    app.state.engine = _engine
    # The control plane's own packages, for the console's Packages page. Written straight into its table -- it cannot
    # post to itself before it is listening -- and never fatal.
    try:
        from app.api.packages import store_own_packages

        await store_own_packages(_engine)
    except Exception as exc:  # noqa: BLE001
        logger.warning("could not record the control plane's packages: %s", exc)
    try:
        yield
    finally:
        await _engine.dispose()
        app.state.engine = None
        _engine = None


app = FastAPI(
    title="Platform Control Plane",
    version="0.1.0",
    lifespan=lifespan,
    # Additive-only within a major version; every response carries the header.
    description="/platform/v1 — see platform/backend/contract/openapi.yaml",
)


#: Field names whose VALUE must never appear in an error body. Matched on the
#: name as a substring, lowercased, so `password`, `new_password` and
#: `password_confirm` are all covered without listing each one.
_SECRET_FIELDS = ("password", "secret", "token", "client_secret", "api_key",
                  "private_key", "credential", "passphrase")


def _redact(value: Any) -> Any:
    """Replace the value of any secret-looking field, at any depth."""
    if isinstance(value, dict):
        return {
            k: ("[redacted]" if any(s in str(k).lower() for s in _SECRET_FIELDS)
                else _redact(v))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_redact(v) for v in value]
    return value


@app.exception_handler(RequestValidationError)
async def _validation_error(request: Request, exc: RequestValidationError):
    """422 without handing the caller's own password back to them.

    FastAPI's default body includes an `input` key holding the SUBMITTED VALUE
    for every failing field -- and for a missing-field error, `input` is the
    WHOLE request body. So `POST /auth/signup` without `first_name` replied
    with the plaintext password, in a response that any proxy log, browser
    devtools capture or error-tracking SDK records verbatim.

    Reproduced 2026-08-22 against a running control plane.

    The validation detail is otherwise unchanged -- which field, why -- because
    that is what makes a 422 actionable. Only the echoed value goes.
    """
    detail = []
    for err in exc.errors():
        e = dict(err)
        if "input" in e:
            e["input"] = _redact(e["input"])
            # A secret submitted as the whole body for a scalar field would
            # slip past `_redact`, which only walks containers. The field name
            # in `loc` is the other half of the answer.
            loc = [str(x).lower() for x in e.get("loc", ())]
            if any(s in part for part in loc for s in _SECRET_FIELDS):
                e["input"] = "[redacted]"
        e.pop("ctx", None)   # carries the offending value again on some errors
        detail.append(e)
    return JSONResponse(status_code=422, content={"detail": jsonable_encoder(detail)})


from app.api.catalogue import router as catalogue_router    # noqa: E402
from app.api.identity import router as identity_router      # noqa: E402
from app.api.oidc import router as oidc_router              # noqa: E402
from app.api.tenancy import router as tenancy_router        # noqa: E402
# Imported last: it depends on identity (the signing keyring) and on
# tenancy (the error envelope), and importing it earlier would drag
# those in before their own dependencies are ready.
from app.api.auth import router as auth_router              # noqa: E402
from app.api.rbac import router as rbac_router              # noqa: E402
from app.api.settings import router as settings_router      # noqa: E402
from app.api.packages import router as packages_router      # noqa: E402
from app.api.releases import router as releases_router      # noqa: E402
from app.api.users import router as users_router            # noqa: E402
from app.api.help import router as help_router              # noqa: E402
from app.api.overview import router as overview_router      # noqa: E402

app.include_router(tenancy_router)
app.include_router(auth_router)
app.include_router(rbac_router)
app.include_router(settings_router)
app.include_router(packages_router)
app.include_router(releases_router)
app.include_router(users_router)
app.include_router(help_router)
app.include_router(overview_router)
app.include_router(identity_router)
# Must follow identity: oidc imports keyring() and _effective_apps from it.
app.include_router(oidc_router)
# DECO-09. The read side of CATALOGUE_SOURCE.
app.include_router(catalogue_router)


#: Origins allowed to make state-changing calls in addition to this service's
#: own. Comma-separated, exact `scheme://host[:port]` matches -- no wildcards
#: and no suffix matching, because "endswith('.example.com')" also accepts
#: "evil-example.com" and that mistake is older than this codebase.
logger = logging.getLogger(__name__)

_TRUSTED_ORIGINS = tuple(
    o.strip().rstrip("/").lower()
    for o in os.environ.get("PLATFORM_TRUSTED_ORIGINS", "").split(",")
    if o.strip()
)

_UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def _origin_is_trusted(request) -> bool:
    """Did this state-changing request come from a page we trust?

    SAME-ORIGIN BY DEFAULT, so this needs no configuration to be correct: the
    three apps are served from one origin through one proxy, so the Origin a
    genuine request carries is the Host it arrives on.
    """
    origin = (request.headers.get("origin") or "").rstrip("/").lower()
    if not origin:
        # NO ORIGIN IS NOT AN ATTACK. Same-origin GETs omit it, and so do
        # server-to-server callers, curl, and health checks -- none of which a
        # browser can be tricked into making on a victim's behalf, because
        # cross-site form posts and fetch() both SET it. Refusing here would
        # break every non-browser client to defend against a shape of request
        # that browsers do not produce.
        return True
    if origin in _TRUSTED_ORIGINS:
        return True

    # THE HOST THE BROWSER ASKED FOR, NOT THE ONE THIS PROCESS ANSWERS ON.
    #
    # This compared Origin against `Host` alone, and that is wrong the moment
    # anything sits in front of the service. A proxy that rewrites Host --
    # which is the default for Vite's dev proxy (`changeOrigin: true`) and
    # normal for a reverse proxy in front of a deployment -- leaves the backend
    # comparing the browser's `http://localhost:3000` against its own
    # `127.0.0.1:8007`. They never match, so every signed-in POST was refused
    # and sign-in was impossible. That is what this guard did on its first day
    # in front of a real browser.
    #
    # `X-Forwarded-Host` is how a proxy states the original host, so it is
    # consulted first and Host is the direct, unproxied case.
    #
    # TRUSTING IT DOES NOT WEAKEN THE CSRF PROPERTY. The attack this defends
    # against is a page on another origin making the browser send a request; a
    # browser will not put a custom header on a cross-site form post at all,
    # and a cross-origin `fetch` that tries needs a CORS preflight it will not
    # be granted. So the one party who cannot forge this header is precisely
    # the attacker it is guarding against. Anyone able to set it directly is
    # already talking to the port without a browser, and CSRF is not their
    # problem.
    forwarded = (request.headers.get("x-forwarded-host") or "").split(",")[0].strip().lower()
    host = (request.headers.get("host") or "").lower()
    origin_host = origin.split("://", 1)[-1]
    if forwarded and origin_host == forwarded:
        return True
    if host and origin_host == host:
        return True
    return False


@app.middleware("http")
async def csrf_origin_guard(request, call_next):
    """Reject cross-site state-changing requests -- F8.

    SameSite=lax was the ONLY defence, and it is one environment variable away
    from nothing: `PLATFORM_COOKIE_SAMESITE` also accepts `none`. It is also
    silent about same-site attackers -- any other application on the parent
    domain, once `PLATFORM_COOKIE_DOMAIN` is set broadly enough to share the
    cookie.

    ONLY WHEN THE CREDENTIAL IS AMBIENT. A request authenticated by a bearer
    token is not vulnerable to this: an attacker's page cannot read the token,
    so it cannot attach one. Cookies are different precisely because the
    browser attaches them without being asked, which is what makes them
    forgeable from another origin and what this check exists for.
    """
    if (request.method in _UNSAFE_METHODS
            and request.cookies
            and not request.headers.get("authorization")
            and not _origin_is_trusted(request)):
        logger.warning(
            "cross-origin %s to %s refused (origin=%r host=%r)",
            request.method, request.url.path,
            request.headers.get("origin"), request.headers.get("host"))
        return JSONResponse(
            status_code=403,
            content={"error": {
                "code": "csrf.origin_rejected",
                "message": "This request did not come from a trusted origin.",
                "remediation": (
                    "Browsers set Origin on every cross-site state-changing "
                    "request. If this is a legitimate front end on another "
                    "origin, add it to PLATFORM_TRUSTED_ORIGINS."),
            }},
        )
    return await call_next(request)


@app.middleware("http")
async def contract_version_header(request, call_next):
    response = await call_next(request)
    response.headers["X-Platform-Contract"] = "1"
    return response


@app.get("/healthz", tags=["health"])
async def healthz() -> dict[str, str]:
    """Liveness. Deliberately does NOT touch the database.

    A liveness probe that fails on a database outage gets the pod killed and
    restarted into the same outage, turning a degradation into a crash loop.
    """
    return {"status": "ok"}


@app.get("/readyz", tags=["health"])
async def readyz(response: Response) -> dict[str, Any]:
    """Readiness. Touches the database AND checks the lineage is at head.

    Reachable-but-unmigrated is the state that serves wrong answers
    confidently, so it is a readiness failure rather than a warning.
    """
    if _engine is None:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"ready": False, "reason": "engine_not_initialised"}
    # TWO FAILURES, TWO REASON CODES. One `except` covered both, and reported
    # every one as `database_unreachable` -- including a missing version table,
    # which is a ProgrammingError from a database that answered perfectly well.
    #
    # Observed: a schema loaded from the SQL pack rather than through the
    # alembic lineage has no alembic_version_platform, and /readyz said the
    # database was unreachable. That sends whoever is on call to the network
    # and the credentials, which are fine, instead of to the lineage, which is
    # not. A readiness probe's reason code IS the first diagnostic step.
    try:
        conn_ctx = _engine.connect()
        conn = await conn_ctx.__aenter__()
    except Exception as exc:  # noqa: BLE001 -- genuinely could not connect
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"ready": False, "reason": "database_unreachable",
                "detail": type(exc).__name__}
    try:
        head = (await conn.execute(
            text(f"SELECT version_num FROM {VERSION_TABLE}")  # noqa: S608
        )).scalar()
    except Exception as exc:  # noqa: BLE001 -- connected; the table is the problem
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"ready": False, "reason": "version_table_unreadable",
                "table": VERSION_TABLE, "detail": type(exc).__name__}
    finally:
        await conn_ctx.__aexit__(None, None, None)

    if head != EXPECTED_HEAD:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"ready": False, "reason": "migration_mismatch",
                "expected": EXPECTED_HEAD, "found": head}
    return {"ready": True, "revision": head}


def _revocation_health() -> dict[str, Any]:
    """Imported HERE, not at module scope.

    `redis_support` builds a client from the environment on first use, and
    `main` is imported by alembic's env.py and by every test that touches the
    app. A module-scope import would drag Redis configuration into contexts
    that have no Redis and no need of one.
    """
    from app import redis_support
    return redis_support.revocation_health()


@app.get("/health/degraded", tags=["health"])
async def health_degraded() -> dict[str, Any]:
    """What still works when the control plane is impaired — 07 §9.1.

    Worth stating positively, because the single-database ruling IMPROVED this
    and the old text under-sold it: with the control-plane SERVICE down,
    catalogue reads are served from the authoritative rows themselves —
    **exact, not stale**. There is no projection lag because there is no
    projection, and no X-Platform-Staleness header because there is nothing
    for it to report.
    """
    return {
        "fails_when_service_is_down": [
            "control_plane_writes",       # the service is the only writer
            "rs256_token_issuance",       # sole issuer; mitigated by refresh-ahead
            "rs256_token_refresh",
            "approval_transitions",       # state machine + maker != checker
            "secret_decryption",          # per-org KEK is held by the service,
                                          # so a directly-read row is ciphertext
        ],
        "survives_because_the_rows_are_local": [
            "catalogue_reads_exact_not_stale",
            "entitlement_reads",
        ],
        "notes": (
            "AgentCore cannot use the direct-read path until it adopts "
            "SELECT set_config('app.org_id', $1, true) per request "
            "transaction (07 Gate 8a). Until then it reads over HTTP and its "
            "degraded behaviour is L0, L1, then unavailable."
        ),
        # DEGRADED, NOT UNREADY, and the distinction is the whole design.
        # Revocation fails OPEN by default: if Redis cannot answer, the request
        # is served rather than refused, because this Redis is a single node and
        # making every authenticated request in three products depend on it is a
        # larger outage than the one it prevents.
        #
        # That trade is defensible and it is not free -- while it is in effect,
        # a signed-out token keeps working. Reporting it HERE rather than in
        # /readyz is the point: failing readiness would cause exactly the outage
        # the trade exists to avoid, while saying nothing leaves the only signal
        # in a log line somebody has to already be grepping for.
        #
        # `unchecked_revocations` is the number to alert on. It is cumulative,
        # so it answers the question that matters after an incident: for how
        # many requests was revocation not actually enforced?
        "revocation": _revocation_health(),
    }
