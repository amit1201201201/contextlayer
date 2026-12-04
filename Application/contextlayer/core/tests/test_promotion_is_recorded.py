"""Promotion to Prod, routed through the one approval record. Phase D, surface 1.

    contextlayer/core/.venv/Scripts/python -m pytest \
        contextlayer/core/tests/test_promotion_is_recorded.py -q

HELIX-RBAC-PLAN.md PART 6.3/6.5. `promote_to_prod` is the first of the nine
surfaces to move onto `helix_approval_request`, and it is first because it is
the most dangerous: it is the only route that puts something in front of
customers.

TWO THINGS CHANGED, and they are independent:

  the GATE   -- `self_approved` was written whenever the promoter happened to
                be the freezer, gated by nothing. It is now the approver tier
                only, so a `creator` cannot bless their own release. The case
                migration 0045 exists for survives: a solo operator holds
                `workspace_admin`.
  the RECORD -- the promotion is written to `helix_approval_request` as an
                already-decided request. It is the only place the freezer and
                the promoter appear together, and it is what lets one query
                answer "what skipped review" across all nine surfaces.

These are source-level and structural checks. The route needs a live tenant
session, a frozen version and a control plane to exercise for real; what can be
pinned without all three is that the gate is CALLED, that it is called with the
ACTING role rather than something that does not carry one, and that the record
is written with the shape the constraints demand.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

CORE = pathlib.Path(__file__).resolve().parents[1]
ROUTES = CORE / "app" / "api" / "release_routes.py"


def _src() -> str:
    return ROUTES.read_text(encoding="utf-8-sig")


def _fn(name: str) -> ast.AST:
    for node in ast.walk(ast.parse(_src())):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return node
    raise AssertionError(f"{name} is gone from release_routes.py")


def test_every_door_onto_prod_goes_through_one_function() -> None:
    """TWO WAYS IN, and they must not be two implementations.

    The Prod approval gate used to promote nothing — it closed the request and
    told the approver, in a field no screen rendered, to go and press Move. The
    stated reason was that a copy of the four-eyes compare here would be "a
    second door onto Prod, and the weaker of the two". Right about the risk;
    the answer is one function, not one caller.
    """
    src = _src()
    for door in ("promote_to_prod", "approve_release_request"):
        assert "_land_at_prod(" in ast.unparse(_fn(door)), (
            f"{door} reaches Prod without going through `_land_at_prod` — "
            f"either it promotes nothing, or it is a second implementation"
        )


def test_the_promotion_route_gates_self_approval() -> None:
    """Without this, any role that can freeze can bless its own release."""
    body = ast.unparse(_fn("_land_at_prod"))
    assert "refuse_self_approval" in body, (
        "the promotion no longer gates self-approval; `self_approved` is "
        "back to being writable by anyone who can freeze a version")


def test_the_gate_is_given_the_acting_role_not_the_principal() -> None:
    """`Principal` HAS NO `role`, and this is the trap.

    `scoped.principal.role` reads as obviously correct and is `AttributeError`
    at runtime -- the role lives on `ActingPrincipal`, which only
    `governance.resolve()` produces. A gate that raises AttributeError instead
    of refusing is a gate that fails open in the handler above it.
    """
    body = ast.unparse(_fn("_land_at_prod"))
    assert "governance.resolve" in body, (
        "the acting role is not resolved; refuse_self_approval cannot be "
        "given a role")
    assert "principal.role" not in body.replace("acting.role", ""), (
        "the gate reads .role off a Principal, which does not have one")


def test_the_gate_runs_before_the_promotion_is_written() -> None:
    """Refusing after the UPDATE would leave a promoted version behind."""
    body = ast.unparse(_fn("_land_at_prod"))
    gate = body.find("refuse_self_approval")
    write = body.find("stage = 'prod'")
    assert gate != -1 and write != -1
    assert gate < write, (
        "the self-approval gate runs AFTER the promotion is written; a refused "
        "promotion would already be in prod")


def test_the_promotion_is_written_to_the_one_record() -> None:
    """Through the SHARED recorder, not a copy of one.

    This route had its own `_record_promotion_approval` while it was the only
    wired surface. When the second and third arrived it was replaced by
    `approval_record.record_decision` -- four copies of a recorder is four
    places to fix a defect, which this session has already paid for twice.
    """
    body = ast.unparse(_fn("promote_to_prod"))
    assert "record_decision" in body, (
        "promotion no longer writes helix_approval_request")
    assert "'product_version'" in body, (
        "the subject_type must be one the CHECK allows")


def test_the_recorded_request_satisfies_its_own_constraints() -> None:
    """The row is written already-decided, so two CHECKs apply at once.

    `ck_decided_has_reviewer` needs reviewed_by AND reviewed_at whenever the
    decision is not pending; `ck_four_eyes` needs self_approved whenever
    request_to equals requested_by. This route sets request_to = reviewed_by =
    the promoter, so when the promoter froze it too, both are load-bearing.
    """
    from app.api import approval_record

    rec = pathlib.Path(approval_record.__file__).read_text(encoding="utf-8-sig")
    # Quote-agnostic: the recorder spells it `decision: str = "approved"`, and
    # an assertion that only matches one quote style fails on a reformat.
    assert 'decision' in rec and 'approved' in rec, (
        "the recorder does not default to a decided row")
    assert "reviewed_at" in rec and "now()" in rec, (
        "a decided request must carry reviewed_at or the CHECK refuses it")
    assert "self_approved" in rec, (
        "self_approved is not carried onto the record, so a self-promotion "
        "would violate the four-eyes CHECK")

    # The recorder stays in `promote_to_prod` and NOT in `_land_at_prod`: this
    # route raises and decides in one call, so it writes a decided row. The
    # approval gate arrives with a request that already exists and UPDATEs it —
    # recording there too would insert a second row and leave one pending in
    # everybody's queue beside its own approval. So the flag travels out of the
    # shared landing function rather than being recomputed here.
    body = ast.unparse(_fn("promote_to_prod"))
    assert "self_approved=out['self_approved']" in body, (
        "the promotion does not pass its self-approval state to the recorder")


def test_the_version_row_keeps_its_own_promoted_by() -> None:
    """The record routes and audits; the row keeps the result.

    Dropping `promoted_by` in favour of the request would move a fact before
    anything read it from its new home -- the mistake the membership tables
    already taught, and the reason mb1bindings01 projected before it cut over.
    """
    # `_land_at_prod`, where the UPDATE is. Pointed at `promote_to_prod` this
    # kept passing after the statement moved out of it — matched by the
    # docstring's own mention of `promoted_by`. A control satisfied by prose is
    # not a control.
    body = ast.unparse(_fn("_land_at_prod"))
    assert "promoted_by = :by" in body, (
        "the version row no longer records who promoted it")


def test_a_failed_record_does_not_lose_the_promotion() -> None:
    """Deliberately best-effort, and the asymmetry is the point.

    The promotion is the thing that matters and is already written. Failing the
    call because the audit row could not be written would lose a good promotion
    to protect a record of it; the reverse is replayable from the version row.

    This is the OPPOSITE judgement from AgentCore's `grant_department_admin`,
    which fails its whole transaction -- because there, the record is the only
    place the fact exists.
    """
    from app.api import approval_record

    rec = pathlib.Path(approval_record.__file__).read_text(encoding="utf-8-sig")
    assert "try:" in rec and "except Exception" in rec, (
        "the recorder is no longer best-effort; a failed audit write now "
        "rolls back a completed decision")


@pytest.mark.parametrize("role,allowed", [
    ("workspace_admin", True), ("super_admin", True), ("reviewer", True),
    ("creator", False), ("consumer", False),
])
def test_the_gate_the_route_calls_has_the_right_answer(role, allowed) -> None:
    """The route delegates; this is the answer it delegates to."""
    from app.autopilot.governance import can_self_approve

    assert can_self_approve(role) is allowed
