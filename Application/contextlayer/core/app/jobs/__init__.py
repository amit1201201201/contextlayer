"""Durable job execution: the claim surface and the worker that drains it.

`app/build/` knows how to run a build. This package knows how to make one
*survive a restart* — which until now nothing did, because both compiles and
builds ran in FastAPI `BackgroundTasks` and a process restart stranded them in
`running` with nothing to reclaim them.
"""

from .dispatch import claim, complete, enqueue, fail, heartbeat, reap_expired

__all__ = ["claim", "complete", "enqueue", "fail", "heartbeat", "reap_expired"]
