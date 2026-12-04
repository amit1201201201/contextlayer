"""DEFECT-12: the orchestrator served, and ran, other organisations' models.

    agentfabric/backend/.venv/Scripts/python -m pytest agentfabric/tests -q

`fetch_registry_models_async()` takes provider, environment, model_type and
active_only. It does not take a tenant. `/api/orchestrator/models` filtered the
rows it returned on approval status and `show_in` alone, and
`/api/orchestrator/chat` never checked `body.model_id` against the caller at
all -- so a user in one organisation could list a model belonging to another
and then invoke it, spending someone else's provider credential and quota.

Measured 2026-08-13 against a live stack: a super_admin in "Org Alpha" listed
and successfully called a model registered in "Smoke Org 3379b3".

These tests are deliberately about the PREDICATE and the CALL SITES rather than
about a live HTTP round trip: the exploit was not that the filter was wrong, it
was that at the point of use there was no filter at all. A test that only
exercised the listing would have gone green while the invocation stayed open.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

ORCH = (Path(__file__).resolve().parents[1] / "backend" / "base" / "agentcore"
        / "api" / "orchestrator.py")


def _fn(name: str) -> ast.AST:
    tree = ast.parse(ORCH.read_text(encoding="utf-8-sig"))
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return node
    raise AssertionError(f"{name} is gone from {ORCH.name} -- if it was renamed, "
                         f"this test must follow it rather than be deleted")


def test_the_predicate_fails_closed_on_an_unowned_row():
    """A row with no org must not be visible to a scoped caller.

    "Belongs to nobody" is the state a half-finished registration leaves
    behind, and it must not read as "belongs to everybody".
    """
    import sys
    sys.path.insert(0, str(ORCH.parents[3]))
    from agentcore.api.orchestrator import _row_org_visible

    allowed = {"11111111-1111-4111-8111-111111111111"}
    assert _row_org_visible({"org_id": "11111111-1111-4111-8111-111111111111"}, allowed)
    assert not _row_org_visible({"org_id": "22222222-2222-4222-8222-222222222222"}, allowed)
    assert not _row_org_visible({"org_id": None}, allowed)
    assert not _row_org_visible({}, allowed)
    # None means "unscoped caller" -- root -- and only then is everything visible.
    assert _row_org_visible({"org_id": None}, None)


@pytest.mark.parametrize("handler", ["orch_chat", "orch_chat_stream"])
def test_both_invocation_paths_authorise_the_model_id(handler):
    """The guard runs where the model is USED, not only where it is listed.

    `body.model_id` comes from the client. Hiding a row from the picker does
    nothing to a caller who types its id, which is the entire exploit. Both
    `/chat` and `/chat/stream` take the same body and reach the same
    providers, so guarding one and not the other would leave it open one
    endpoint away.
    """
    node = _fn(handler)
    calls = [n for n in ast.walk(node)
             if isinstance(n, ast.Call)
             and getattr(n.func, "id", None) == "_assert_model_invocable"]
    assert calls, (
        f"{handler} does not call _assert_model_invocable, so a model_id from "
        f"another organisation is accepted and run")


@pytest.mark.parametrize("handler", ["orch_chat", "orch_chat_stream"])
def test_the_check_precedes_the_routing(handler):
    """Ordering matters: routing loads provider credentials.

    A check that ran after `_route_request` would already have resolved the
    victim's model and its key by the time it refused.
    """
    node = _fn(handler)

    def line_of(pred) -> int | None:
        return next((n.lineno for n in ast.walk(node)
                     if isinstance(n, ast.Call) and pred(n)), None)

    guard = line_of(lambda n: getattr(n.func, "id", None) == "_assert_model_invocable")
    route = line_of(lambda n: getattr(n.func, "id", None) == "_route_request")
    assert guard is not None and route is not None
    assert guard < route, (
        f"in {handler} the tenant check runs at line {guard}, after routing at "
        f"{route} -- by then the other organisation's model and credential are "
        f"already resolved")


def test_the_model_guard_still_applies_the_visibility_predicate():
    """`_row_org_visible` is still consulted before a model may be invoked.

    THIS TEST USED TO GUARD A DIFFERENT FUNCTION. It asserted that
    `list_orch_models` applied `_row_org_visible` in BOTH of its branches -- the
    model-service path and the local-DB fallback -- because filtering only the
    first would have leaked the whole catalogue exactly when the model service
    was unreachable.

    `list_orch_models` no longer exists. It was removed with MiBuddy (cb975231,
    434 lines), and its two-branch shape went with it, so the assertion was
    demanding a function nobody had deleted by mistake.

    The concern behind it did NOT go away, and that is why this is retargeted
    rather than deleted: `_row_org_visible` survives and is what stands between
    a caller and another tenant's model. It is applied in exactly one place now,
    `_assert_model_invocable`, and one place is easy to lose in a refactor with
    nothing failing. So this pins the predicate as USED -- if the last call
    goes, the tenancy filter has silently disappeared and this says so.
    """
    src = ORCH.read_text(encoding="utf-8-sig")
    tree = ast.parse(src)

    guard = _fn("_assert_model_invocable")
    uses = [n for n in ast.walk(guard)
            if isinstance(n, ast.Call)
            and getattr(n.func, "id", None) == "_row_org_visible"]
    assert uses, (
        "_assert_model_invocable no longer calls _row_org_visible -- a caller "
        "can invoke a model belonging to another organisation")

    # And the predicate itself must still be a real function, not a stub that
    # was hollowed out while its call sites were left in place.
    pred = _fn("_row_org_visible")
    assert any(isinstance(n, ast.Return) for n in ast.walk(pred)), (
        "_row_org_visible returns nothing -- it cannot be filtering anything")
