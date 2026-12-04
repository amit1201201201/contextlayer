"""An approved identity question survives the next write to its concepts.

A proposal stores `left_concept_id` as it stood when the question was raised.
Concepts are bitemporal, so ANY later write -- a re-compile, a steward's edit,
profiling a column's values -- supersedes that row. `write_edge` then refuses
both endpoints with "do not exist in this lake", `promote_to_join_key` swallows
it into a log line, and the product ends up with eight approved identity
questions and no cross-source edges. Nothing on screen says why, and the
decisions look settled because they are.

A concept's identity is its PATH within a layer; the id is one revision of it.
Asserted on the AST because the failure is a lookup that reads perfectly
sensibly in a diff.
"""

from __future__ import annotations

import ast
import inspect
import textwrap

from app.graph import reconcile


def _source() -> str:
    return textwrap.dedent(inspect.getsource(reconcile.promote_to_join_key))


def test_the_endpoints_are_resolved_not_taken_from_the_proposal() -> None:
    """`write_edge` must be handed a LIVE revision, not the stored id."""
    tree = ast.parse(_source())
    calls = [
        n for n in ast.walk(tree)
        if isinstance(n, ast.Call) and getattr(n.func, "attr", None) == "write_edge"
    ]
    assert calls, "the promotion no longer writes an edge"

    for call in calls:
        for arg in ("from_id", "to_id"):
            passed = next((k.value for k in call.keywords if k.arg == arg), None)
            assert passed is not None, f"write_edge is called without {arg}"
            # A stale id reaches write_edge as `row["left_concept_id"]`. A
            # resolved one reaches it as a plain name.
            assert isinstance(passed, ast.Name), (
                f"{arg} is passed straight from the proposal row. Any write to "
                "that concept supersedes the revision it names, and the edge is "
                "then refused with 'endpoints do not exist in this lake'."
            )


def test_a_concept_with_no_live_revision_is_reported_not_promoted() -> None:
    """Deleted or retired concepts must decline, never write a dangling edge."""
    src = _source()
    assert "no live revision" in src, (
        "there is no path that reports an unresolvable endpoint -- a promotion "
        "that cannot find its concepts must say so rather than fail silently"
    )


def test_only_linking_decisions_promote() -> None:
    """`keep_distinct` is an approval of an ANSWER, and the answer was no."""
    assert reconcile._LINKING == {
        "map", "accept_synonym", "add_mapping_rule", "set_system_of_record",
    }, (
        "the linking set has drifted. `keep_distinct` or `reject` in here turns "
        "a steward saying 'these are not the same' into a join key."
    )
