"""Ask a person to decide (plan 6.6), in the same HITL Approvals inbox canvas agents' Human Approval node uses.

    from agenthelix import approvals

    decision = approvals.ask("Send this offer letter to Priya?", context=draft)   # waits for the person
    if decision.approved:
        send(draft)

The request goes to the app's department admin (else the organisation's super admin), with a notification. With
`wait=False` it returns at once (status "pending"); `approvals.get(decision.id)` reads the decision later.
"""
from __future__ import annotations

import time
from dataclasses import dataclass

from agenthelix import _gateway

__all__ = ["Decision", "ask", "get"]


@dataclass
class Decision:
    id: str
    status: str                   # pending | approved | rejected | edited | cancelled
    action: str | None = None     # the button the person pressed
    feedback: str = ""
    edited_value: str = ""

    @property
    def approved(self) -> bool:
        return self.status == "approved"


def _decision(body: dict) -> Decision:
    d = body.get("decision") or {}
    return Decision(id=body["id"], status=body["status"], action=d.get("action"), feedback=d.get("feedback") or "",
                    edited_value=d.get("edited_value") or "")


def get(approval_id: str) -> Decision:
    return _decision(_gateway.request("GET", f"/approvals/{approval_id}"))


def ask(question: str, *, context: str | None = None, actions: tuple[str, ...] = ("Approve", "Reject"),
        session_id: str | None = None, wait: bool = True, timeout: float = 24 * 3600) -> Decision:
    """Raise the request; with `wait`, check every few seconds (up to 30 s apart) until someone decides or
    `timeout` seconds pass, then return the decision (still "pending" after a timeout)."""
    body = {"question": question, "context": context, "actions": list(actions), "session_id": session_id}
    decision = _decision(_gateway.request("POST", "/approvals", body))
    deadline, pause = time.monotonic() + timeout, 2.0
    while wait and decision.status == "pending" and time.monotonic() < deadline:
        time.sleep(min(pause, max(0.0, deadline - time.monotonic())))
        pause = min(pause * 1.5, 30.0)
        decision = get(decision.id)
    return decision
