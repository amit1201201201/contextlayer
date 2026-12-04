"""Helix Workers — heavy jobs. Port 8102, health only.

*"No endpoint"* means no **business** endpoint, not no socket. This binds a
health port because a container platform needs a liveness probe, and a portless
worker cannot be distinguished from one wedged on a poisoned message.

Work is **leased** with ``SKIP LOCKED`` rather than pushed, so a worker that
dies mid-job releases its lease instead of losing the work. That is now true —
`app/jobs/dispatch.py` and `app/jobs/worker.py` implement it. It was aspirational
prose in this docstring for as long as the file existed, which is why the list
below is stated as what this process runs TODAY rather than what it is for:

* **runs**: product builds (`kind='build'`).
* **not yet**: derivation, embedding refresh, SLA sweeps, quality snapshots,
  staleness sweeps and certification expiry. Each needs a `kind` and a handler
  entry in `worker._handlers`; none has one, and a claimed job with no handler
  dead-letters by name rather than being silently dropped.
"""
from __future__ import annotations

import sys
from pathlib import Path

# `parents[2]`, not `[1]`: this file now sits at
# `contextlayer/services/<name>/service.py`, so core is two levels up
# rather than one. The unit was moved under `services/` to mirror
# agentfabric — one `core` and one `services` per product.
CORE = Path(__file__).resolve().parents[2] / "core"
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))

import contextlib  # noqa: E402
import logging  # noqa: E402
import os  # noqa: E402
import threading  # noqa: E402

from fastapi import FastAPI  # noqa: E402

log = logging.getLogger("helix.workers")

#: The draining thread, so /health can report whether this process is actually
#: doing its job rather than merely answering.
_worker = None
_thread: threading.Thread | None = None


@contextlib.asynccontextmanager
async def _lifespan(_api: FastAPI):
    """Start draining on boot; stop claiming on shutdown.

    A thread rather than an asyncio task because the work is synchronous SQL
    from end to end — `run_build` and every stage under it are blocking — and
    running that on the event loop would stall the health endpoint for the
    duration of a build, which is precisely when a probe most needs an answer.

    `HELIX_WORKER_DISABLED=1` leaves the process as health+metrics only, for
    running several replicas where one should serve and none should drain.
    """
    global _worker, _thread  # noqa: PLW0603

    if os.environ.get("HELIX_WORKER_DISABLED") == "1":
        log.info("worker loop disabled by HELIX_WORKER_DISABLED")
        yield
        return

    from app.jobs.worker import Worker  # noqa: PLC0415

    kinds = os.environ.get("HELIX_WORKER_KINDS")
    _worker = Worker(kinds=kinds.split(",") if kinds else None)
    _thread = threading.Thread(target=_worker.run_forever, name="helix-worker",
                              daemon=True)
    _thread.start()
    log.info("worker loop started: %s", _worker.id)
    try:
        yield
    finally:
        if _worker is not None:
            _worker.request_stop()
        if _thread is not None:
            # Bounded: a build in flight keeps its lease, and the reaper returns
            # it to the queue. Waiting for it here would make every deploy as
            # slow as the slowest job.
            _thread.join(timeout=10)


api = FastAPI(title="Context Helix · Workers", version="0.1.0", lifespan=_lifespan)


@api.get("/health", tags=["ops"])
def health() -> dict:
    """Liveness AND whether this process is draining.

    A worker that answers /health while its loop has died is the failure mode a
    health check exists to catch, so `draining` is reported separately from
    `status` rather than being assumed from the process being up.
    """
    import time

    last = getattr(_worker, "last_tick_at", None)
    since = round(time.monotonic() - last, 1) if last else None
    alive = bool(_thread and _thread.is_alive())
    return {
        "status": "ok",
        "unit": "helix-workers",
        # Alive AND moving. `is_alive()` alone was true for exactly as long as
        # it took a threaded loop to die on its first statement, and this
        # endpoint reported a healthy drainer during that window.
        "draining": alive and last is not None,
        "thread_alive": alive,
        "seconds_since_last_tick": since,
        "worker_id": getattr(_worker, "id", None),
    }


@api.get("/metrics", tags=["ops"])
def metrics() -> dict:
    """Queue depth and **lease age**, read from the claim surface.

    Lease age is the number that matters. A rising oldest-lease means a worker
    died holding work, and a queue-depth graph alone will not show that — depth
    can look healthy while the same job is stuck being re-leased forever.

    **This used to query `helix_jobs` with no tenant context.** That is a
    tenant-owned table whose policy calls `helix_current_org()`, which RAISES
    SQLSTATE 28000 when `app.org_id` is unset — verified live, not inferred. So
    in production, as the non-superuser application role, this endpoint returned
    `{"error": "tenant context not set…"}` with HTTP 200. A monitoring system
    scraping it would have seen a healthy response containing no metrics, which
    is the worst of both: nothing alerts, and nothing is measured.

    It works locally only because the local DSN is the `postgres` superuser,
    which bypasses RLS unconditionally.

    `helix_job_dispatch` is the surface for exactly this: allowlisted for
    "cross-org fair scheduling without a tenant session", carrying no content.
    """
    from app.db.session import get_engine
    from app.jobs import dispatch

    try:
        with get_engine().connect() as c:
            counts = dispatch.depth(c)
    except Exception as exc:  # noqa: BLE001
        # Still caught — a metrics endpoint must not 500 and take the liveness
        # probe with it — but no longer PRETENDING to be a reading. The error is
        # named, and `healthy: false` is the field a scrape can alert on.
        return {
            "healthy": False,
            "error_class": type(exc).__name__,
            "error": str(exc)[:200],
        }

    return {
        "healthy": True,
        "jobs": counts["by_state"],
        "queued": counts["queued"],
        "dead_lettered": counts["dead_lettered"],
        "oldest_expired_lease_seconds": counts["oldest_expired_lease_seconds"],
    }
