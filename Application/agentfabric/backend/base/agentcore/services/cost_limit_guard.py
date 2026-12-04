"""Enforce `action_on_breach = notify_and_block`. The half that never ran.

`CostLimit.action_on_breach` has two values — `notify_only` and
`notify_and_block`. It ships in the migration, the API accepts it on create and
update, and a repo-wide search finds exactly three non-schema reads: two that
store it and one that echoes it back. **Nothing has ever blocked anything.**

So an administrator could set a department's monthly cap to $500, choose
"notify and block", see that choice persisted and rendered — and a runaway agent
loop would spend past it without interruption. The notification fires; the
spending continues. A control that reports itself as enforcing and does not is
worse than no control, because it is the one somebody relies on.

**Why the check reuses the API's own helpers rather than its own query.** The
dashboard's number and the enforcement's number must be the same number. Two
implementations of "what has this scope spent this period" is how a limit comes
to block at a figure no screen ever showed.

**Why it fails OPEN on an infrastructure error.** The cost figure comes from the
observability pipeline, which is a separate system. If it is unreachable, this
cannot tell "spent nothing" from "cannot see spending" — and refusing every
execution in an organisation because a trace store is down converts a
telemetry outage into a total outage. It logs loudly and allows, which is the
same choice `_fetch_cost_for_scope` already makes for the dashboard.

A BREACH, by contrast, is a fact, and it fails closed.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from uuid import UUID

from fastapi import HTTPException
from loguru import logger
from sqlmodel import select

from agentcore.services.database.models.cost_limit.model import CostLimit

#: How long a "this scope is over its limit" decision is trusted before it is
#: recomputed. The underlying cost aggregation is an expensive cross-trace scan,
#: and running it on every single execution would make the guard itself the
#: dominant cost.
#:
#: Short, because the window is also the overspend: at 30 seconds a breached
#: scope can keep executing for at most that long after crossing.
_DECISION_TTL_SECONDS = 30.0

#: (org_id, dept_id) -> (blocked, limit_usd, spent_usd, decided_at)
_decisions: dict[tuple[str, str | None], tuple[bool, float, float, float]] = {}

BLOCK = "notify_and_block"


def clear_cache() -> None:
    """Drop memoised decisions. For tests, and for an admin raising a limit."""
    _decisions.clear()


async def assert_within_cost_limit(
    session,
    user,
    *,
    org_id: UUID,
    dept_id: UUID | None = None,
) -> None:
    """Raise 402 if this scope has breached a limit set to block.

    Called before work that costs money. Returns silently in every other case:
    no limit configured, limit not breached, limit breached but set to
    `notify_only`, or the cost figure being unavailable.
    """
    verdict = await evaluate(session, user, org_id=org_id, dept_id=dept_id)
    if not verdict["blocked"]:
        return

    raise HTTPException(
        status_code=402,  # Payment Required — a spending limit, not a permission
        detail={
            "code": "cost_limit.breached",
            "message": (
                f"This {verdict['scope']} has spent ${verdict['spent_usd']:.2f} "
                f"against a ${verdict['limit_usd']:.2f} limit set to block on "
                f"breach."
            ),
            "remediation": (
                "Raise the limit, change its action to notify-only, or wait for "
                "the next period."
            ),
            "limit_amount_usd": verdict["limit_usd"],
            "current_cost_usd": verdict["spent_usd"],
            "cost_limit_id": verdict["cost_limit_id"],
        },
    )


async def evaluate(
    session,
    user,
    *,
    org_id: UUID,
    dept_id: UUID | None = None,
) -> dict:
    """Whether this scope is currently blocked, and why. Never raises.

    Split from `assert_within_cost_limit` so a surface can SHOW the state
    without being refused by it — a screen that cannot render a blocked banner
    without triggering a 402 is a screen nobody can debug.
    """
    key = (str(org_id), str(dept_id) if dept_id else None)
    cached = _decisions.get(key)
    if cached and (time.monotonic() - cached[3]) < _DECISION_TTL_SECONDS:
        blocked, limit_usd, spent, _ = cached
        return {
            "blocked": blocked, "limit_usd": limit_usd, "spent_usd": spent,
            "scope": "department" if dept_id else "organisation",
            "cost_limit_id": None, "cached": True,
        }

    quiet = {
        "blocked": False, "limit_usd": 0.0, "spent_usd": 0.0,
        "scope": "department" if dept_id else "organisation",
        "cost_limit_id": None, "cached": False,
    }

    try:
        # Only ENABLED limits that are actually set to block. A limit on
        # `notify_only` costs nothing here — it is a reporting preference, and
        # loading the cost for it would make every execution pay for a figure
        # nobody is going to act on.
        stmt = select(CostLimit).where(
            CostLimit.org_id == org_id,
            CostLimit.is_enabled == True,  # noqa: E712 - SQLModel column expression
            CostLimit.action_on_breach == BLOCK,
        )
        limits = list((await session.exec(stmt)).all())
        if not limits:
            _decisions[key] = (False, 0.0, 0.0, time.monotonic())
            return quiet

        # The DEPARTMENT's limit and the ORGANISATION's both apply. A department
        # under its own cap inside an org that has blown its budget is still
        # over budget — checking only the narrowest scope would let the sum of
        # compliant departments exceed the organisation's limit.
        applicable = [
            limit for limit in limits
            if limit.dept_id is None or (dept_id is not None and limit.dept_id == dept_id)
        ]
        if not applicable:
            _decisions[key] = (False, 0.0, 0.0, time.monotonic())
            return quiet

        # THE SAME HELPERS THE DASHBOARD USES. Two implementations of "what has
        # this scope spent" is how a limit comes to block at a figure no screen
        # ever showed.
        from agentcore.api.cost_limits import (  # noqa: PLC0415
            _compute_current_period,
            _fetch_cost_for_scope,
        )

        for limit in applicable:
            period_start, period_end = _compute_current_period(
                str(limit.period_type), limit.period_start_day
            )
            spent = await _fetch_cost_for_scope(
                session, user, limit.org_id, limit.dept_id, period_start, period_end,
            )
            cap = float(limit.limit_amount_usd or 0)
            if cap > 0 and spent >= cap:
                logger.warning(
                    "cost limit breached and BLOCKING: org={} dept={} spent={:.2f} "
                    "limit={:.2f}", limit.org_id, limit.dept_id, spent, cap,
                )
                _decisions[key] = (True, cap, spent, time.monotonic())
                return {
                    "blocked": True, "limit_usd": cap, "spent_usd": spent,
                    "scope": "department" if limit.dept_id else "organisation",
                    "cost_limit_id": str(limit.id), "cached": False,
                }

        _decisions[key] = (False, 0.0, 0.0, time.monotonic())
        return quiet

    except Exception as exc:  # noqa: BLE001
        # FAILS OPEN, LOUDLY. See the module docstring: the cost figure comes
        # from a separate observability system, and refusing every execution in
        # an organisation because a trace store is unreachable turns a telemetry
        # outage into a total outage.
        #
        # NOT cached: a transient failure must not suppress enforcement for the
        # whole TTL.
        logger.error(
            "cost limit check failed for org={} dept={}; ALLOWING execution: {}",
            org_id, dept_id, exc,
        )
        return quiet
