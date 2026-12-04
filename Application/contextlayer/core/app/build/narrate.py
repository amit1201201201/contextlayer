"""The build job's event vocabulary — and the one word it must never say twice.

`runner.sse_stream` writes the SSE event NAME straight from `JobEvent.kind`,
and the browser treats a fixed set of names as terminal (`lib/sse.ts`
`DEFAULT_TERMINAL_EVENTS`: done, complete, completed, end, closed,
idle_timeout, job.completed, job.failed, job.dead, stream.end). On a terminal
event `HelixEventStream` sets `disposed = true` and stops reconnecting — for
good.

A six-stage job that let any stage say `completed` would therefore finish
correctly on the server while the screen went dark two stages early, and the
user would refresh into a job that looked stalled. So:

**`completed` is emitted exactly once, by the executor, after the last stage.**
Stages use `phase_start`, `progress`, `phase_end`, `failed` and `blocked`, none
of which are terminal.

This module exists so that rule has one home rather than being remembered at
each of a dozen call sites.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession

#: The names a STAGE may emit. Deliberately disjoint from the browser's
#: terminal set — see the module docstring.
STAGE_KINDS = frozenset({"phase_start", "progress", "phase_end", "failed", "blocked"})

#: The one terminal name, and the only function permitted to emit it is
#: `executor.run_build`.
TERMINAL_KIND = "completed"


def emit(
    scoped: "TenantSession",
    job_id: uuid.UUID,
    *,
    phase: str,
    kind: str,
    message: str,
    payload: dict[str, Any] | None = None,
) -> int:
    """One narrated step, through the runner's own writer.

    Deliberately a thin wrapper rather than a second implementation: `_emit`
    allocates `seq` densely under the job row's lock, which is what makes
    `Last-Event-ID` resumable. A parallel writer would produce gaps, and a gap
    in `seq` is indistinguishable from a lost event.
    """
    if kind not in STAGE_KINDS:
        raise ValueError(
            f"{kind!r} is not a stage kind. A stage may emit {sorted(STAGE_KINDS)}; "
            f"{TERMINAL_KIND!r} belongs to the executor alone, because the browser "
            f"treats it as terminal and stops reconnecting."
        )
    from ..autopilot.runner import _emit  # noqa: PLC0415

    return _emit(scoped, job_id, phase=phase, kind=kind, message=message,
                 payload=payload or {})


def emit_completed(
    scoped: "TenantSession",
    job_id: uuid.UUID,
    *,
    message: str,
    payload: dict[str, Any] | None = None,
) -> int:
    """The single terminal event. Called once, by the executor, at the end."""
    from ..autopilot.runner import _emit  # noqa: PLC0415

    return _emit(scoped, job_id, phase="BUILD", kind=TERMINAL_KIND,
                 message=message, payload=payload or {})
