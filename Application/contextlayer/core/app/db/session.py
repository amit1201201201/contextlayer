"""Engines, and the tenant-scoped session.

`Doc 02 §3.3` builds isolation from five independent layers so that one bug is
not a breach. Two of them live here, and **they are different mechanisms
guarding different boundaries**:

* **Layer 2 — org isolation is a database guarantee.** Row-level security with
  ``FORCE``, evaluated against ``helix_current_org()``, which raises SQLSTATE
  ``28000`` when no tenant context is set. Missing context pages someone; it
  never looks like "no data".

* **Layer 3 — workspace, lake and product scoping is an authorization
  decision**, evaluated as an ltree ``scope_path`` prefix predicate and pushed
  into the query by :func:`visible_scopes`. RLS alone would let a Finance
  creator read an HR lake **inside the same org**, because both rows carry the
  same ``org_id`` and RLS has no opinion beyond that.

Both are mandatory. Neither substitutes for the other.

``TenantSession`` exists in **two forms**, because most of this platform's work
is not request-shaped:

* a **request form**, owning one transaction for the life of one HTTP request;
* a **job form**, for compiles, promotions, index builds and Pulse ingestion,
  which re-establishes the tenant context per *unit of work inside* the job.

The job form matters more than it looks. A compile can run for minutes across
thousands of concepts; holding one transaction open for that is a lock-holding
disaster, and setting the tenant context once at the top means a pooled
connection returning between units carries no context on the next one. An
endpoint-shaped test suite would never catch that, which is why the isolation
fixture covers the job path explicitly.
"""
from __future__ import annotations

import contextlib
import logging
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker

from ..config import get_settings

_settings = get_settings()
log = logging.getLogger("helix.db.session")


class TenantContextError(RuntimeError):
    """Raised when a scoped operation is attempted with no tenant context."""


# --------------------------------------------------------------------------- #
#  Engines
# --------------------------------------------------------------------------- #
def _make_engine(url: str, *, application_name: str) -> Engine:
    if not url:
        raise RuntimeError(
            "No database URL configured. Helix requires PostgreSQL 16+; set "
            "HELIX_DATABASE_URL (and HELIX_MIGRATION_DATABASE_URL) in .env."
        )
    engine = create_engine(
        url,
        future=True,
        pool_pre_ping=True,
        pool_size=_settings.db_pool_size,
        max_overflow=_settings.db_max_overflow,
        connect_args={
            "application_name": application_name,
            # Bounded. A serverless Postgres that has scaled to zero accepts the
            # TCP connection and then answers nothing — indistinguishable from a
            # healthy-but-slow server until you put a limit on the wait.
            "connect_timeout": _settings.db_connect_timeout_s,
        },
    )

    @event.listens_for(engine, "connect")
    def _set_timeouts(dbapi_conn, _record):  # pragma: no cover - driver level
        # ONE execute, not two. These cannot be passed as startup parameters —
        # the Neon pooler rejects them — so they run per new connection, and two
        # separate statements is two round trips on a path that already pays for
        # a TLS handshake.
        with dbapi_conn.cursor() as cur:
            cur.execute(
                f"SET statement_timeout = {_settings.db_statement_timeout_ms};"
                f"SET lock_timeout = {_settings.db_lock_timeout_ms}"
            )

    return engine


_app_engine: Engine | None = None


def get_engine() -> Engine:
    """The application engine — helix_app_rw, NOBYPASSRLS, non-owning."""
    global _app_engine
    if _app_engine is None:
        _app_engine = _make_engine(_settings.database_url, application_name="helix-core")
    return _app_engine


def get_migration_engine() -> Engine:
    """The owner engine. Migrations only — it must never serve a request."""
    url = _settings.migration_database_url or _settings.database_url
    return _make_engine(url, application_name="helix-migrate")


SessionFactory = sessionmaker(bind=None, autoflush=False, autocommit=False, future=True)


# --------------------------------------------------------------------------- #
#  Scope resolution — layer 3
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Principal:
    """Who is acting, and what they can see.

    ``scope_paths`` are ltree prefixes resolved from the caller's role bindings
    through the control plane. They are **not** derived from a thread owner, a
    resource owner, or anything stored alongside the data — deriving authority
    from a stored owner is how a resident conversation re-entered months later
    by a different person silently acts with the first person's authority.
    """

    user_id: UUID | None
    org_id: UUID
    scope_paths: tuple[str, ...] = ()
    actor_kind: str = "user"  # user | service_account | autopilot | system
    on_behalf_of_user_id: UUID | None = None

    @property
    def is_synthetic(self) -> bool:
        """The all-zeros principal AgentCore mints for `root`.

        An identity with no row in the person directory cannot be
        dual-attributed, so it may not act through a delegate at all.
        """
        return self.user_id is not None and int(self.user_id) == 0


def visible_scopes(principal: Principal) -> Sequence[str]:
    """The ltree prefixes this principal may read.

    Pushed into the query by the repository layer, never applied afterwards in
    Python — filtering after the fact means the database already returned rows
    the caller may not see, and any bug between the two is a leak.
    """
    return principal.scope_paths


def scope_clause(principal: Principal, column: str = "scope_path") -> tuple[str, dict]:
    """A SQL predicate narrowing `column` to what this principal may read.

    LAYER 3, AND IT WAS NOT THERE. This module's own docstring calls workspace
    scoping mandatory and warns that "RLS alone would let a Finance creator
    read an HR lake **inside the same org**, because both rows carry the same
    ``org_id`` and RLS has no opinion beyond that."

    `visible_scopes` was written to supply that predicate and **had zero
    callers** — not one query in the product filtered on it. Org isolation
    (layer 2) was real and doing all the work; the layer above it was a
    function nobody called. HELIX-RBAC-PLAN Part 5, Phase 3 item 10, which
    predicted exactly this: "role tests pass trivially when everything is
    org-scoped".

    ANCESTRY IS THE WHOLE POINT of using ltree here. `org.pwc` is a prefix of
    `org.pwc.default.finance`, so an org-scoped binding keeps seeing everything
    beneath it without a special case, and a `super_admin` needs no exemption.
    A workspace binding at `org.acme.finance.fin_ops` matches nothing under
    `org.pwc`, which is the narrowing.

    AN EMPTY SCOPE SET DOES NOT NARROW, and that is a compatibility decision
    rather than the safe default. Fail-closed would be correct — and it would
    return zero rows to every principal whose binding carries no path, which
    includes the dev header path and any control-plane answer that omits
    `scope_paths`. Turning a silent absence of a control into a silent absence
    of data is how a security fix gets reverted rather than kept. The test
    `test_scope_narrowing.py` pins BOTH halves so the compatibility branch is
    visible rather than assumed, and closing it is a deliberate second step.
    """
    scopes = [s for s in (visible_scopes(principal) or ()) if s]
    if not scopes:
        return "TRUE", {}
    return (f"{column} <@ ANY(CAST(:_scopes AS ltree[]))",
            {"_scopes": "{" + ",".join(scopes) + "}"})


# --------------------------------------------------------------------------- #
#  TenantSession
# --------------------------------------------------------------------------- #
class TenantSession:
    """A session already scoped to one tenant.

    Hands out a connection on which ``app.org_id`` is set **transaction-local
    and parameterised**::

        SELECT set_config('app.org_id', $1, true)

    Session-level ``SET`` is prohibited: transaction pooling is the reference
    deployment, and session state survives a connection returning to the pool,
    which is a cross-tenant read every other control still reports as correct.
    Literal ``SET LOCAL`` is prohibited too — it forces string interpolation on
    the single statement that defines the tenancy boundary.
    """

    def __init__(self, session: Session, principal: Principal) -> None:
        self._session = session
        self.principal = principal

    @property
    def session(self) -> Session:
        return self._session

    @property
    def org_id(self) -> UUID:
        return self.principal.org_id

    def visible_scopes(self) -> Sequence[str]:
        return visible_scopes(self.principal)

    def _apply_context(self) -> None:
        self._session.execute(
            text("SELECT set_config('app.org_id', :org, true)"),
            {"org": str(self.principal.org_id)},
        )
        actor = self.principal.on_behalf_of_user_id or self.principal.user_id
        self._session.execute(
            text("SELECT set_config('app.actor_id', :actor, true)"),
            {"actor": str(actor) if actor else ""},
        )

    def renew_context(self) -> None:
        """Re-establish tenant context after a commit.

        ``set_config(..., true)`` is **transaction-local** — deliberately, so a
        pooled connection returning to the pool cannot carry one tenant's
        identity into another's request. The consequence is that committing
        mid-flow drops the context, and the very next statement fails with
        *"tenant context not set"* from ``helix_current_org()``.

        That failure is the tenancy model working, not a bug to route around:
        the alternative — a session-level ``SET`` that survives the commit — is
        precisely the cross-tenant leak this design exists to prevent. So any
        multi-transaction operation (a compile, a promotion, a Pulse sweep)
        calls this immediately after each commit, which is the documented job
        form made explicit at the call site rather than left as folklore.
        """
        self._apply_context()


#: The tenant of somebody who is in no tenant.
#:
#: A real UUID that belongs to no organisation, so the RLS policy
#: `org_id = app_current_org()` matches NOTHING and every read returns empty.
#: That is the whole trick: a person not yet placed sees the product with zero
#: of everything, exactly as an AgentCore consumer with a NULL org does, rather
#: than a refusal on every panel.
#:
#: It is NOT a back door. Nothing is stored under it, because the session that
#: uses it is READ ONLY at the database -- see below.
EMPTY_TENANT = UUID("00000000-0000-0000-0000-000000000000")


@contextlib.contextmanager
def request_session(principal: Principal, *, read_only: bool = False) -> Iterator[TenantSession]:
    """The **request form** — one transaction for the life of one request.

    `read_only` is for a person the platform knows who holds no binding
    anywhere. They get a session over `EMPTY_TENANT`, which owns nothing, so
    every query returns empty and the product renders its own empty states.

    READ ONLY IS ENFORCED BY POSTGRES, not by auditing call sites. Every write
    route is supposed to sit behind `requires(...)` on an action the consumer
    floor does not hold -- but "supposed to" is exactly the assumption that
    puts rows in the wrong tenant when one route is added without a guard.
    `SET TRANSACTION READ ONLY` makes an INSERT, UPDATE or DELETE fail in the
    database, whatever the route forgot.
    """
    session = SessionFactory(bind=get_engine())
    scoped = TenantSession(session, principal)
    try:
        scoped._apply_context()
        if read_only:
            session.execute(text("SET TRANSACTION READ ONLY"))
        yield scoped
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


@contextlib.contextmanager
def unit_of_work(principal: Principal) -> Iterator[TenantSession]:
    """The **job form** — one transaction per unit of work *inside* a job.

    Compiles, promotions, index builds and Pulse ingestion call this once per
    unit, not once per job. Two reasons, and the second is the one that bites:

    * a compile can run for minutes across thousands of concepts, and holding a
      single transaction open for that is a lock-holding disaster;
    * a pooled connection handed back between units carries no tenant context
      into the next one, so context must be re-established per unit or the
      second unit raises ``28000`` — which is the fail-closed behaviour working
      as designed, but only if the job re-establishes rather than assuming.

    No job may span placements: if resolved placement disagrees with the queue
    envelope, the **job** fails, not the unit.
    """
    session = SessionFactory(bind=get_engine())
    scoped = TenantSession(session, principal)
    try:
        scoped._apply_context()
        yield scoped
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


@contextlib.contextmanager
def keep_going(scoped: "TenantSession", *, what: str) -> Iterator[None]:
    """Let ONE item in a loop fail without poisoning the rest of the pass.

    The bare ``except: continue`` that reads as resilience is, on PostgreSQL, the
    opposite. A statement that raises inside a transaction aborts the whole
    transaction — every subsequent statement returns ``InFailedSqlTransaction``
    until a rollback. So a sweep that catches one connection's error and carries
    on does not process the remaining nine: it reports all nine as failures, and
    any write it *thinks* succeeded after that point silently did not. That is
    worse than crashing, because the pass returns a plausible summary.

    A SAVEPOINT gives the loop what it was reaching for: this item rolls back,
    the transaction survives, the next item runs for real.

    **The body is allowed to commit.** Several callers here are route functions
    that own their transaction and commit before returning — reusing them is
    deliberate, because two implementations of "what changed" is how a scheduled
    sweep and a manual refresh come to disagree. A commit ends the savepoint, so
    this cannot assume the savepoint is still there on the way out; it checks.

    **Tenant context is re-established after any transaction boundary.**
    ``set_config(..., true)`` is transaction-local by design, so a commit or a
    rollback drops ``app.org_id`` and the next statement raises ``28000``. That
    refusal is the tenancy model working; ``renew_context()`` is the sanctioned
    answer to it, and forgetting it here would turn one item's failure into every
    later item's failure with a misleading error.

    The exception is logged with `what` and swallowed — the caller gets a count,
    not a traceback. Do NOT use this to hide an error that should fail the job;
    ``exc_info`` is on for that reason.
    """
    sp = scoped.session.begin_nested()
    try:
        yield
    except Exception:
        if sp.is_active:
            sp.rollback()
        else:
            # The body committed and then failed, or the failure itself closed
            # the savepoint. Either way this session may be holding an aborted
            # transaction, and only a rollback clears it.
            scoped.session.rollback()
        scoped.renew_context()
        log.warning("continuing past a failed %s", what, exc_info=True)
    else:
        if sp.is_active:
            sp.commit()
        else:
            # The body committed its own work; there is nothing left to release.
            # The context it dropped still has to come back.
            scoped.renew_context()


@contextlib.contextmanager
def unscoped_session() -> Iterator[Session]:
    """A session with **no** tenant context.

    Legal only for the handful of relations on the control-plane allowlist —
    worker inventory, cross-org fair scheduling, deletion certificates that must
    outlive what they erased. Any read of a tenant-owned table through this will
    raise SQLSTATE ``28000``, which is the point.
    """
    session = SessionFactory(bind=get_engine())
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
