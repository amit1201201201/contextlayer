"""The loop: claim across tenants, then work inside one.

The shape is two sessions on purpose, and the boundary between them is the
security property:

    unscoped connection  ->  claim()  ->  (job_id, org_id)
                                             |
    Principal(org_id) + unit_of_work  <------+  everything else

The first touches only `helix_job_dispatch`, which the control-plane allowlist
sanctions for exactly this. The second is an ordinary tenant session, identical
to the one an HTTP request would have opened — which is why the work itself
needs no worker-specific code path and cannot drift from what a request does.

**This does not replace `run_build`; it re-points its caller.** `run_build(*,
org_id, user_id, job_id)` was written as the seam, and its signature is the
entire contract between the API's `BackgroundTasks` and this loop. Nothing in
`app/build/stages.py` changes.
"""

from __future__ import annotations

import logging
import os
import signal
import socket
import threading
import time
import uuid
from typing import Any, Callable

from ..db.session import get_engine
from . import dispatch

log = logging.getLogger("helix.worker")


def _is_schema_missing(exc: BaseException) -> bool:
    """Is this "helix core has not applied the lineage yet" rather than a fault?

    THE DIFFERENCE IS THE OPERATOR'S TIME. The worker and helix core start
    together, helix core applies eighty-odd revisions before it serves, and for
    the whole of that window every table this loop touches is genuinely absent.
    Treated as an unexpected error it printed a full SQLAlchemy traceback every
    two seconds -- hundreds of identical stack frames that read like a broken
    deployment and buried anything real. It is not broken; it is early.

    Matched on `psycopg.errors.UndefinedTable` through the whole `__cause__` /
    `__context__` chain, because SQLAlchemy wraps it in `ProgrammingError`.
    """
    from psycopg import errors as pg_errors

    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if isinstance(cur, pg_errors.UndefinedTable):
            return True
        cur = cur.__cause__ or cur.__context__
    return False

#: How long to wait when the queue is empty. Polling rather than LISTEN/NOTIFY
#: because a poll that misses costs one interval, while a missed notification
#: costs the job — and the load of one indexed query per second per worker is
#: not the constraint here.
IDLE_SLEEP_SECONDS = 2.0

#: Extend the lease well inside `LEASE_SECONDS`, so one slow query does not
#: cost a worker its own job.
HEARTBEAT_SECONDS = 60

#: How often to drain Pulse. Far slower than the job poll on purpose: a build is
#: claimed the moment somebody presses a button, while a change event is drained
#: when convenient. Sweeping every two seconds would run an indexed query per
#: tenant per second to find nothing almost always.
SWEEP_SECONDS = 60


def worker_id() -> str:
    """Identifies the process holding a lease, for an operator reading a row."""
    return f"{socket.gethostname()}/{os.getpid()}"


def _handlers() -> dict[str, Callable[..., Any]]:
    """Job kind -> the function that runs it.

    A dict rather than a dispatch chain so an unknown kind is a *reported*
    failure with a name, not a job silently claimed and dropped. That mattered
    the moment `helix_jobs.kind` gained values (`compile`, `build`) that predate
    this loop.

    Both entries take `(*, org_id, user_id, job_id)`. One shape for every kind
    is what keeps this table a table rather than a branch.

    Import failures are caught rather than left to crash the whole process at
    construction time. `build`/`synthesis` are one job KIND this worker also
    drains — the periodic Pulse sweep (`sweep_lake`/`capture_due`, see
    `run_forever` below) is a completely separate concern that shares nothing
    with them but the process, and a missing or broken `app.build` module must
    not take Pulse down with it. A kind whose import failed still gets an
    entry here, so a queued job of that kind is reported with the real import
    error instead of the worker never starting and every kind going silent.
    """
    handlers: dict[str, Callable[..., Any]] = {}
    try:
        from ..build import run_build  # noqa: PLC0415

        handlers["build"] = run_build
    except ImportError as exc:
        log.error("'build' jobs unavailable: %s", exc)
        handlers["build"] = _broken_handler("build", exc)
    try:
        from ..build.synthesis_job import run_synthesis  # noqa: PLC0415

        handlers["synthesis"] = run_synthesis
    except ImportError as exc:
        log.error("'synthesis' jobs unavailable: %s", exc)
        handlers["synthesis"] = _broken_handler("synthesis", exc)
    try:
        # The product-level refresh. It DRIVES `build` and `synthesis` inline
        # rather than enqueuing them, because the three layers have to run in
        # dependency order — meaning reads the technical layer, context binds to
        # both — and two queued jobs have no ordering between them.
        from ..pulse.refresh import run_pulse_refresh  # noqa: PLC0415

        handlers["pulse_refresh"] = run_pulse_refresh
    except ImportError as exc:
        log.error("'pulse_refresh' jobs unavailable: %s", exc)
        handlers["pulse_refresh"] = _broken_handler("pulse_refresh", exc)
    try:
        from ..graph.graph_build_job import run_graph_build  # noqa: PLC0415

        handlers["graph_build"] = run_graph_build
    except ImportError as exc:
        # The Neo4j driver is an optional extra, so a deployment that never
        # installed it reaches here. Reported by name rather than left to fail
        # at claim time, which is the whole reason this table catches imports.
        log.error("'graph_build' jobs unavailable: %s", exc)
        handlers["graph_build"] = _broken_handler("graph_build", exc)
    return handlers


def _broken_handler(kind: str, exc: ImportError) -> Callable[..., Any]:
    def _raise(*, org_id: uuid.UUID, user_id: uuid.UUID, job_id: uuid.UUID) -> None:
        raise RuntimeError(f"'{kind}' jobs are unavailable in this deployment: {exc}")

    return _raise


class Worker:
    """One process draining the queue. Stops cleanly on SIGTERM."""

    def __init__(self, *, kinds: list[str] | None = None, poll: float = IDLE_SLEEP_SECONDS):
        self.id = worker_id()
        self.kinds = kinds
        self.poll = poll
        self._stop = False
        self._handlers = _handlers()
        #: Monotonic timestamp of the last completed loop iteration.
        #:
        #: `Thread.is_alive()` is not enough to answer "is this worker working".
        #: It was true for exactly as long as it took the loop to die on its
        #: first statement, and /health reported a healthy drainer to a probe
        #: during that window. A timestamp cannot lie the same way: it stops
        #: moving.
        self.last_tick_at: float | None = None
        self._last_sweep: float | None = None

    def request_stop(self, *_a) -> None:
        """SIGTERM: finish the job in hand, then stop.

        Not an immediate exit. A worker killed mid-job leaves a lease that a
        reaper must expire, which turns a routine deploy into a five-minute
        delay for whoever was waiting — so the graceful path is to stop
        claiming, not to stop working.
        """
        log.info("worker %s asked to stop; finishing current job", self.id)
        self._stop = True

    # ----------------------------------------------------------------- loop
    def run_forever(self) -> None:
        # Signals ONLY from the main thread — `signal.signal` raises
        # ValueError anywhere else, and the deployed shape runs this loop in a
        # thread beside the health server. Unguarded, the loop died on its first
        # line while /health cheerfully reported `draining: true`, because the
        # thread was alive just long enough to be observed. The lifespan calls
        # `request_stop` directly, so the threaded case loses nothing.
        if threading.current_thread() is threading.main_thread():
            signal.signal(signal.SIGTERM, self.request_stop)
            signal.signal(signal.SIGINT, self.request_stop)
        log.info("worker %s started (kinds=%s)", self.id, self.kinds or "all")

        # Rate-limit for the "schema not applied yet" notice below. Local to the
        # loop rather than on `self`: it is a property of this run, and nothing
        # outside `run_forever` has any use for it.
        schema_warned_at = -1e9

        while not self._stop:
            try:
                did_work = self.tick()
                self.last_tick_at = time.monotonic()
                self.maybe_sweep()
                if not did_work:
                    time.sleep(self.poll)
            except Exception as exc:  # noqa: BLE001
                # The LOOP must not die. A claim that fails because the database
                # went away is a transient the next iteration retries; letting
                # it propagate would take the whole worker down and leave every
                # queued job unclaimed until something restarted the process.
                if _is_schema_missing(exc):
                    # ONE LINE, RATE-LIMITED, NO TRACEBACK. See the note on
                    # `_is_schema_missing`: this is the normal boot window while
                    # helix core applies the lineage, and a stack trace every
                    # two seconds says "broken" about something that is merely
                    # not ready. If it never clears, the message names the two
                    # things actually worth checking.
                    now = time.monotonic()
                    if now - schema_warned_at > 30:
                        schema_warned_at = now
                        log.warning(
                            "worker %s: the Helix schema is not present yet - waiting. "
                            "This is expected while helix core applies the lineage at "
                            "boot. If it persists, check that helix core is running and "
                            "that HELIX_MANAGE_SCHEMA_ON_BOOT is not set to false.",
                            self.id,
                        )
                else:
                    log.exception("worker %s: claim loop error", self.id)
                time.sleep(self.poll)

        log.info("worker %s stopped", self.id)

    def tick(self) -> bool:
        """One claim-and-run. Returns False when there was nothing to do."""
        engine = get_engine()

        # --- 1 · cross-tenant, and ONLY this ------------------------------- #
        with engine.begin() as conn:
            reaped = dispatch.reap_expired(conn)
            claimed = dispatch.claim(conn, worker_id=self.id, kinds=self.kinds)

        # A lease that expired with every attempt already spent is a terminal
        # failure the handler never got to record — it stopped reporting. The
        # dispatch row is `dead`; its `helix_jobs` mirror is still `running`.
        # Reconcile it outside the cross-tenant block, one tenant scope each.
        for row in reaped:
            if row.state == "dead":
                self._mark_job_failed(
                    engine, job_id=row.job_id, org_id=row.org_id,
                    error_class="lease_expired",
                    message=(
                        "Abandoned: the worker holding this job stopped "
                        "reporting and its lease expired after every attempt."
                    ),
                )

        if claimed is None:
            return False

        job_id, org_id, kind = claimed["job_id"], claimed["org_id"], claimed["kind"]
        log.info("worker %s claimed %s job %s (attempt %s/%s)",
                 self.id, kind, job_id, claimed["attempts"], claimed["max_attempts"])

        handler = self._handlers.get(kind)
        if handler is None:
            # Named, not swallowed, and terminal on the first attempt: a kind
            # with no handler will not grow one between retries, so burning
            # three claims to rediscover that would delay healthy work and tell
            # an operator nothing they did not know at the first.
            with engine.begin() as conn:
                dispatch.dead_letter(conn, job_id=job_id, error_class="no_handler")
            self._mark_job_failed(
                engine, job_id=job_id, org_id=org_id, error_class="no_handler",
                message=f"No worker in this deployment handles job kind {kind!r}.",
            )
            log.error("worker %s: no handler for kind %r; dead-lettered %s",
                      self.id, kind, job_id)
            return True

        # --- 2 · tenant scope, for everything else ------------------------- #
        #
        # THE LEASE MUST BE HELD WHILE THE HANDLER RUNS.
        #
        # `HEARTBEAT_SECONDS` was declared and `dispatch.heartbeat()` was
        # implemented, and nothing ever called it. The lease is 300 seconds;
        # measured builds in this codebase take 1000-1400. So a claimed build
        # lost its lease roughly a quarter of the way through, `reap_expired`
        # returned it to the queue, and a second worker started the SAME build
        # while the first was still running it — duplicate model calls, two
        # writers on one product's layer, and a race nobody would diagnose from
        # the symptoms.
        #
        # A thread, because the handlers are ordinary blocking calls: there is
        # no await point to hang a periodic task on, and rewriting the build to
        # be async to service a heartbeat would be the tail wagging the dog.
        # It is a daemon so a crashed tick cannot leave the process alive, and
        # it uses its OWN short-lived connection per beat rather than borrowing
        # the handler's session, which belongs to another thread.
        stop_beating = threading.Event()

        def _keep_lease() -> None:
            while not stop_beating.wait(HEARTBEAT_SECONDS):
                try:
                    with engine.begin() as conn:
                        held = dispatch.heartbeat(
                            conn, job_id=job_id, worker_id=self.id
                        )
                    if not held:
                        # Somebody else owns it now. Stop extending — beating on
                        # a lease we lost would steal it back mid-flight from
                        # the worker that legitimately holds it.
                        log.warning(
                            "worker %s: lost the lease on job %s; stopping the "
                            "heartbeat", self.id, job_id,
                        )
                        return
                except Exception:  # noqa: BLE001
                    # One failed beat is not a reason to abandon the job. The
                    # lease has 300 seconds of slack and the next beat is 60
                    # away, so a transient database blip is survivable.
                    log.exception("worker %s: heartbeat failed for %s",
                                  self.id, job_id)

        beat = threading.Thread(
            target=_keep_lease, name=f"helix-heartbeat-{job_id}", daemon=True,
        )
        beat.start()

        try:
            acting_user = self._acting_user(engine, job_id=job_id, org_id=org_id)
            handler(org_id=org_id, user_id=acting_user, job_id=job_id)
        except Exception as exc:  # noqa: BLE001
            with engine.begin() as conn:
                state = dispatch.fail(
                    conn, job_id=job_id, error_class=type(exc).__name__
                )
            if state == "dead":
                # The dispatch row is terminal, but the handler may have raised
                # before marking its own job row — a broken import, or a crash
                # between `state='running'` and the handler's `except`. Left
                # alone the `helix_jobs` row stays `running`/`queued`: the
                # product page spins on it and `enqueue_for`'s dedupe treats
                # the job as still pending, so the retry does nothing. A retry
                # that is still coming (`state == 'queued'`) is left as-is.
                self._mark_job_failed(
                    engine, job_id=job_id, org_id=org_id,
                    error_class=type(exc).__name__, message=str(exc),
                )
            log.exception("worker %s: job %s failed -> %s", self.id, job_id, state)
            return True
        finally:
            # In `finally`, so a handler that raises still releases the beat.
            # A heartbeat outliving its job would hold a lease over work that
            # already failed, and the retry would wait a full lease to start.
            stop_beating.set()
            beat.join(timeout=5)

        with engine.begin() as conn:
            dispatch.complete(conn, job_id=job_id)
        log.info("worker %s completed job %s", self.id, job_id)
        return True

    # ---------------------------------------------------------------- sweep
    def maybe_sweep(self) -> dict[str, Any] | None:
        """Drain Pulse on a slower cadence than the job queue.

        Separate from `tick` and much less frequent, because the two answer
        different questions. A build is claimed the instant somebody presses a
        button; a change event is drained when it is convenient, and draining
        every two seconds would run an indexed query per tenant per second to
        find nothing almost always.

        Failures here are logged and swallowed **deliberately**. Pulse is the
        background half; a lake with a poisoned event must not stop this process
        claiming builds, because the visible product would then break for a
        reason nobody could see.
        """
        now = time.monotonic()
        if self._last_sweep is not None and now - self._last_sweep < SWEEP_SECONDS:
            return None
        self._last_sweep = now

        try:
            return self.sweep_all_tenants()
        except Exception:  # noqa: BLE001
            log.exception("worker %s: pulse sweep failed", self.id)
            return None

    def sweep_all_tenants(self) -> dict[str, Any]:
        """Every org with pending work, each inside its own tenant session.

        **The org list comes from two claim-surface-adjacent tables, not from a
        tenant table.** Both `helix_job_dispatch` and `helix_connections` are
        allowlisted to be read without a session, and both carry `org_id` — so
        "which tenants exist" is answerable without the cross-tenant read of a
        tenant-owned table that `helix_current_org()` would refuse anyway.

        Both, not just dispatch history: an org that has connected a source and
        declared a Pulse interval has work for `capture_due` to check —
        re-discovery and row capture — from the moment that connection goes
        live, regardless of whether anyone has ever dispatched a build. Reading
        only `helix_job_dispatch` meant a brand-new tenant's very first
        connection was never swept until *something else* happened to submit an
        unrelated build job first, which is a silent, permanent gap for anyone
        who connects a source without also compiling a lake.
        """
        from ..db.session import Principal, get_engine, unit_of_work  # noqa: PLC0415
        from ..pulse import sweep  # noqa: PLC0415
        from ..pulse import refresh as pulse_refresh  # noqa: PLC0415
        from sqlalchemy import text as sqltext  # noqa: PLC0415

        with get_engine().connect() as conn:
            orgs = conn.execute(
                sqltext(
                    "SELECT org_id FROM (SELECT DISTINCT org_id FROM helix_job_dispatch "
                    "UNION "
                    "SELECT DISTINCT org_id FROM helix_connections) x "
                    # a deleted organisation's sources are not read, its products not refreshed (plan U3)
                    "WHERE org_id NOT IN (SELECT id FROM platform_organizations "
                    "                      WHERE status NOT IN ('active', 'provisioning'))"
                )
            ).scalars().all()

        totals = {"orgs": 0, "lakes": 0, "planned": 0, "jobs": 0, "embedded": 0,
                  "sources_read": 0, "sources_failed": 0, "drift_events": 0,
                  "pulse_runs": 0}
        for org_id in orgs:
            with unit_of_work(Principal(user_id=None, org_id=org_id)) as scoped:
                # CAPTURE FIRST, and unconditionally.
                #
                # It must not sit behind `lakes_with_pending_work`, because
                # capture is what *creates* pending work. Gating it on there
                # already being work is a deadlock with a plausible shape: an org
                # whose queue drains has no pending work, so its sources are
                # never re-read, so no new events are raised, so it has no
                # pending work — permanently, and silently, while the worker log
                # reports healthy empty sweeps.
                #
                # Ordering it first also means events raised by this pass are
                # planned by this pass rather than a tick later.
                cap = sweep.capture_due(scoped)
                totals["sources_read"] += cap["checked"]
                totals["sources_failed"] += cap["failed"]
                totals["drift_events"] += cap["events"]

                # PRODUCT-LEVEL REFRESHES, after capture and before the
                # per-lake derivation pass.
                #
                # After capture, because a refresh's first act is to ask what
                # changed and capture is what puts the answer in the table —
                # running it first would make every scheduled refresh see the
                # estate as it was one sweep ago.
                #
                # Its own try/except rather than the outer one: a product whose
                # policy points at a deleted lake must not stop the derivation
                # sweep for the other products in the same org.
                try:
                    due = pulse_refresh.sweep_due(scoped)
                    totals["pulse_runs"] += due["count"]
                except Exception:  # noqa: BLE001
                    log.exception(
                        "worker %s: product pulse sweep failed for org %s",
                        self.id, org_id,
                    )

                pending = sweep.lakes_with_pending_work(scoped)
                if not pending and not cap["checked"] and not totals["pulse_runs"]:
                    continue
                totals["orgs"] += 1
                for lake_id, product_id in pending:
                    out = sweep.sweep_lake(
                        scoped, lake_id=lake_id, product_id=product_id
                    )
                    totals["lakes"] += 1
                    totals["planned"] += out.get("planned", 0)
                    totals["jobs"] += out.get("jobs", 0)
                    totals["embedded"] += out.get("embedded", 0)

        if (totals["lakes"] or totals["sources_read"]
                or totals["sources_failed"] or totals["pulse_runs"]):
            log.info("worker %s swept: %s", self.id, totals)
        return totals

    def _mark_job_failed(
        self,
        engine,
        *,
        job_id: uuid.UUID,
        org_id: uuid.UUID,
        error_class: str,
        message: str,
    ) -> None:
        """Reconcile `helix_jobs` when the WORKER, not the handler, ends a job.

        `dispatch.fail` / `.dead_letter` / `.reap_expired` move the claim row to
        `dead` by themselves and — by this package's discipline — touch nothing
        else. `helix_jobs` is tenant-owned and behind RLS, reachable only inside
        a `Principal(org_id=…)` scope. A handler that reaches its own `except`
        writes `state='failed'` there itself; one that raised before it could (a
        broken import, a crash mid-stage) or a lease that merely expired leaves
        the job row at `running`/`queued`. That is not cosmetic: the product
        page polls that row and spins on it, and `synthesis_job.enqueue_for`
        dedupes on `state IN ('queued','leased','running','blocked')`, so the
        job looks pending for ever and the retry enqueues nothing.

        Guarded to `state NOT IN ('completed','failed','blocked')`, so a handler
        that already recorded its outcome — a deliberate `blocked` included —
        keeps it. Best-effort: the dispatch row is already terminal, so a
        failure to tidy the mirror must not crash the loop or bury the original
        error.
        """
        from ..db.session import Principal, unit_of_work  # noqa: PLC0415
        from sqlalchemy import text as sqltext  # noqa: PLC0415

        try:
            with unit_of_work(Principal(user_id=None, org_id=org_id)) as scoped:
                scoped.session.execute(
                    sqltext(
                        "UPDATE helix_jobs "
                        "   SET state = 'failed', finished_at = now(), "
                        "       error = :e, error_class = :c "
                        " WHERE id = :j "
                        "   AND state NOT IN ('completed', 'failed', 'blocked')"
                    ),
                    {"j": job_id, "e": message[:400], "c": error_class[:120]},
                )
        except Exception:  # noqa: BLE001
            log.exception(
                "worker %s: could not reconcile helix_jobs for failed job %s",
                self.id, job_id,
            )

    def _acting_user(self, engine, *, job_id: uuid.UUID, org_id: uuid.UUID):
        """Who the job runs as — read INSIDE tenant scope, never from dispatch.

        `acting_user_id` is a tenant fact and has no business on the claim
        surface. It is also the field `stages.plan` refuses without: a build
        with no acting user cannot open an Autopilot thread, and that refusal is
        by name rather than a NOT NULL violation three stages in.
        """
        from ..db.session import Principal, unit_of_work  # noqa: PLC0415
        from sqlalchemy import text as sqltext  # noqa: PLC0415

        with unit_of_work(Principal(user_id=None, org_id=org_id)) as scoped:
            return scoped.session.execute(
                sqltext("SELECT acting_user_id FROM helix_jobs WHERE id = :j"),
                {"j": job_id},
            ).scalar()


def main() -> None:  # pragma: no cover - process entrypoint
    logging.basicConfig(
        level=os.environ.get("HELIX_LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    kinds = os.environ.get("HELIX_WORKER_KINDS")
    Worker(kinds=kinds.split(",") if kinds else None).run_forever()


if __name__ == "__main__":  # pragma: no cover
    main()
