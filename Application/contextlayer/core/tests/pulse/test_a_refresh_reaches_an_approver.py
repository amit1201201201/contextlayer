"""A refresh waiting for approval must land on somebody's desk.

WHAT WAS BROKEN. A Pulse run reached `awaiting_approval` and stopped there. The
approval spine was only touched AFTERWARDS — `record_decision` runs when a
person approves — so until they did, `helix_approval_request` held no row at
all. My work reads that table. The refresh therefore waited indefinitely while
the person who could approve it was never told, unless they happened to open
the Pulse tab of that one product and notice.

THE SAME SHAPE AS A RELEASE, deliberately. A Pulse refresh and a version
promotion are the same act from a reviewer's point of view — something changed,
and somebody with the authority has to say it may serve — so they share one
inbox rather than having two mechanisms that drift.
"""

from __future__ import annotations

import inspect

import pytest

pytestmark = pytest.mark.pulse


def test_the_gate_raises_a_request_rather_than_only_recording_a_decision():
    """The defect in one line: the only call into the approval spine happened
    after a human had already decided."""
    from app.pulse import refresh

    src = inspect.getsource(refresh)
    assert "_raise_approval_request(" in src, (
        "nothing raises a pending approval request"
    )
    # It must fire at the gate, not at the decision.
    gate = src.index('_set_state(scoped, run_id, "awaiting_approval"')
    raised = src.index("_raise_approval_request(scoped, run_id=run_id")
    decided = src.index('subject_type="pulse_run"')
    assert gate < raised, "the request is raised before the run reaches the gate"
    assert raised < decided, (
        "the request is still raised after the decision is recorded, which is "
        "the ordering that made it invisible"
    )


def test_the_request_is_pending_and_unapproved():
    """A row written as anything else does not appear in an inbox."""
    from app.pulse import refresh

    src = inspect.getsource(refresh._raise_approval_request)
    assert "'pending'" in src
    assert "false" in src.lower(), "self_approved must be recorded false"
    assert "'pulse_run'" in src, "the subject type must match what the inbox reads"


def test_it_is_never_addressed_to_the_person_who_asked():
    """`resolve_approver` takes `exclude_principal_id` for exactly this: a
    request addressed to its own requester is one nobody independent will see."""
    from app.pulse import refresh

    src = inspect.getsource(refresh._raise_approval_request)
    assert "exclude_principal_id=requester" in src


def test_raising_twice_for_one_run_writes_one_request():
    """A run can reach the gate more than once — a resume, a retry. Two rows for
    one subject means the approver sees one change twice and cannot tell which
    is live."""
    from app.pulse import refresh

    src = inspect.getsource(refresh._raise_approval_request)
    assert "decision = 'pending' LIMIT 1" in src, "the idempotence check is gone"
    assert "if existing:" in src and "return" in src


def test_a_product_whose_workspace_does_not_resolve_still_reaches_somebody():
    """`helix_context_products.workspace_id` can name an org unit that was never
    created — it does on this estate — and the join then yields NULL. Without a
    path no approver can be resolved and the request lands owned by nobody."""
    from app.pulse import refresh

    src = inspect.getsource(refresh._raise_approval_request)
    assert "scope_paths" in src, "there is no fallback when the workspace is absent"
    # The MOST SPECIFIC scope, not the first or the root.
    assert 'count(".")' in src, (
        "the fallback picks an arbitrary scope rather than the narrowest one"
    )


def test_the_subject_type_is_one_the_inbox_already_understands():
    """`pulse_run` must be in the accepted set, or the insert fails a CHECK at
    the end of a transaction that has already written the run state."""
    from app.api import approval_record

    src = inspect.getsource(approval_record)
    assert '"pulse_run"' in src
