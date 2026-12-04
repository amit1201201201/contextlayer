"""Durable narration for a long run, written from its own connection.

The orchestration narrates itself as it goes. That narration has to reach a
browser WHILE the run is still going — otherwise the panel shows a spinner for
ninety seconds and then everything at once, and a person who switches tabs comes
back to nothing.

Writing it through the run's own session would be the obvious thing and is the
wrong thing:

    the run's session       holds the concepts, passages and artifacts being
                            written. It commits ONCE, at the end, so a crash
                            halfway leaves no half-registry behind.

    THIS session            commits on every phase. It holds one row's `narration`
                            array and nothing else.

Conflating them would mean either the progress is invisible until the end
(useless), or the artifacts commit in pieces (dangerous). So progress gets its
own short connection, and the two never share a transaction.

**A failure here is swallowed on purpose** — the only place in this subsystem
where that is right. This is telemetry about a run, not part of it. A narration
write that fails must not take down an authoring pass that is otherwise fine,
and the worst case is a progress bar that stops moving while the work completes
normally.
"""
from __future__ import annotations

import json
import logging
import uuid
from typing import Any

from sqlalchemy import text as sqltext

log = logging.getLogger(__name__)

#: Phases past this are dropped from the stored array. A run over a large folder
#: narrates once per agent per batch, and an unbounded array is a jsonb column
#: that grows until an UPDATE rewrites a megabyte on every phase. The UI shows
#: the tail; the counts in `agent_reports` carry the totals either way.
MAX_EVENTS = 400


class Progress:
    """Appends phases to one run row, each in its own committed transaction."""

    def __init__(self, org_id: uuid.UUID, run_id: uuid.UUID) -> None:
        self.org_id = org_id
        self.run_id = run_id
        self._count = 0

    def __call__(self, phase: str, payload: dict[str, Any]) -> None:
        self._count += 1
        if self._count > MAX_EVENTS:
            return
        event = {"phase": phase, "at": self._count, **payload}
        try:
            self._append(event, stage=phase)
        except Exception as exc:  # noqa: BLE001 — see the module docstring
            log.debug("context/progress: %s not recorded: %s", phase, exc)

    def _append(self, event: dict[str, Any], *, stage: str) -> None:
        from ..api.deps import Principal  # noqa: PLC0415
        from ..db.session import request_session  # noqa: PLC0415

        with request_session(Principal(user_id=None, org_id=self.org_id)) as scoped:
            scoped.session.execute(
                sqltext(
                    """
                    UPDATE helix_context_authoring_runs
                       SET narration = coalesce(narration, '[]'::jsonb)
                                       || CAST(:event AS jsonb),
                           stage = :stage
                     WHERE id = :id
                    """
                ),
                {"event": json.dumps([event], default=str), "stage": stage,
                 "id": self.run_id},
            )
            scoped.session.commit()


def read(scoped, run_id: uuid.UUID, *, after: int = 0) -> dict[str, Any]:
    """What a poller needs: the phases it has not seen, and whether it is over.

    `after` is the last `at` the caller already holds, so a poll every second
    costs one row and a slice rather than the whole array each time.
    """
    row = scoped.session.execute(
        sqltext(
            """
            SELECT id, state, stage, narration, documents, agent_reports,
                   artifacts_proposed, skipped, degraded, sync_result,
                   started_at, finished_at
              FROM helix_context_authoring_runs
             WHERE id = :id
            """
        ),
        {"id": run_id},
    ).mappings().first()
    if row is None:
        return {}
    events = [e for e in (row["narration"] or []) if int(e.get("at") or 0) > after]
    return {
        "run_id": str(row["id"]),
        "state": row["state"],
        "stage": row["stage"],
        "events": events,
        "cursor": max([int(e.get("at") or 0) for e in (row["narration"] or [])] or [0]),
        "documents": row["documents"],
        "reports": row["agent_reports"],
        "proposed": row["artifacts_proposed"],
        "skipped": row["skipped"],
        "degraded": row["degraded"],
        "sync": row["sync_result"],
        "started_at": row["started_at"],
        "finished_at": row["finished_at"],
    }
