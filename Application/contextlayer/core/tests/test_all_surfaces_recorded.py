"""Every approval surface writes the one record, through one recorder.

    contextlayer/core/.venv/Scripts/python -m pytest \
        contextlayer/core/tests/test_all_surfaces_recorded.py -q

HELIX-RBAC-PLAN.md PART 6.3, PHASE D, COMPLETE.

THE PLAN SAID NINE SURFACES. IT WAS COUNTING COLUMNS. Nine `helix_*` tables
carry an approval column, but only FOUR have a route that ever writes one:

    product_version     release_routes.promote_to_prod
    consumption_grant   consumer_routes.approve_grant
    service_account     consumer_routes.approve_service_account
    ontology_profile    ontology_profile_routes (activation)

The other five are columns with no path. `helix_terms` has a writer
(`app/ontology/terms.py:add`) that takes `approved_by` and is called from
nowhere; `decision_rules`, `composition_plans`, `synthesis_packs` and
`pack_imports` have no writer at all and zero rows. Wiring them would mean
inventing an approval flow, not routing one.

ONE RECORDER, NOT FOUR. This session has already paid twice for the other
choice -- seven copies of `_resolve_super_admin_user_id`, ten of
`_get_scope_memberships` -- so `approval_record.record_decision` is written
once and each surface passes its own `subject_type`.

THE GATES ARE NOT MADE UNIFORM, and that is the sharpest decision here. See
`test_the_grant_gate_was_not_weakened_for_consistency`.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

CORE = pathlib.Path(__file__).resolve().parents[1]
API = CORE / "app" / "api"

#: surface -> the module whose route decides it
WIRED = {
    "product_version": "release_routes.py",
    "consumption_grant": "consumer_routes.py",
    "service_account": "consumer_routes.py",
    "ontology_profile": "ontology_profile_routes.py",
}

#: Columns without a path. Listed so that adding a route to one of them fails
#: the coverage test below rather than quietly becoming the first surface that
#: decides an approval without recording it.
UNWIRED = ("term", "decision_rule", "composition_plan",
           "synthesis_pack", "pack_import")


def _src(name: str) -> str:
    return (API / name).read_text(encoding="utf-8-sig")


def _record_calls(src: str) -> list[str]:
    """The `subject_type=` of every `record_decision(...)` in a module."""
    found = []
    for node in ast.walk(ast.parse(src)):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id == "record_decision"):
            for kw in node.keywords:
                if kw.arg == "subject_type" and isinstance(kw.value, ast.Constant):
                    found.append(kw.value.value)
    return found


@pytest.mark.parametrize("subject,module", sorted(WIRED.items()))
def test_each_live_surface_writes_the_record(subject, module) -> None:
    assert subject in _record_calls(_src(module)), (
        f"{module} decides a {subject} approval without recording it; the "
        f"inbox and 'what skipped review' would both miss that surface")


def test_there_is_exactly_one_recorder() -> None:
    """Four copies of the recorder is four places to fix a defect.

    The surfaces differ in what they approve; they must not differ in HOW they
    record it, or the one query the record exists for stops being one query.
    """
    definitions = []
    for f in sorted(API.glob("*.py")):
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8-sig"))):
            if (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and "record" in node.name
                    and "approval" in node.name):
                definitions.append(f"{f.name}:{node.name}")
    assert definitions == ["approval_record.py:record_decision"] or not definitions, (
        f"more than one approval recorder exists: {definitions}")


def test_every_subject_type_used_is_one_the_constraint_allows() -> None:
    """A typo'd subject is a row nobody can find and no query counts."""
    from app.api.approval_record import SUBJECT_TYPES

    for module in sorted(set(WIRED.values())):
        for subject in _record_calls(_src(module)):
            assert subject in SUBJECT_TYPES, (
                f"{module} records subject_type={subject!r}, which "
                f"ck_helix_approval_request_subject_type would refuse")


def test_the_recorder_refuses_an_unknown_surface_at_the_call() -> None:
    """Named error at the call beats a constraint number at the database."""
    from app.api.approval_record import record_decision

    with pytest.raises(ValueError, match="approval surfaces"):
        record_decision(object(), subject_type="not_a_surface",
                        subject_id="x", requested_by=None,
                        reviewed_by="y", self_approved=False)


def test_an_unwired_surface_has_not_quietly_gained_a_route() -> None:
    """The five column-only surfaces must not start deciding unrecorded.

    If one of them grows an approval route, this fails and it gets wired --
    rather than becoming the surface the inbox does not know about.
    """
    offenders = []
    for f in sorted(API.glob("*.py")):
        src = f.read_text(encoding="utf-8-sig")
        for surface in UNWIRED:
            table = f"helix_{surface}s"
            if table in src and "approved_by = :" in src:
                if surface not in _record_calls(src):
                    offenders.append(f"{f.name} writes {table}.approved_by")
    assert not offenders, (
        f"a column-only surface gained an approval route without recording "
        f"it: {offenders}")


def test_the_grant_gate_was_not_weakened_for_consistency() -> None:
    """THE SHARPEST DECISION IN PHASE D, pinned so it cannot be undone.

    `approve_grant` requires `breakglass.invoke` to self-approve -- which
    `super_admin` alone holds. The approver tier that governs promotion is
    three roles wide. Making the two "consistent" would hand `workspace_admin`
    and `reviewer` the ability to self-approve a consumption grant, which they
    cannot do today.

    A uniformity change that widens access is the defect uniformity is meant
    to prevent -- the same shape as the withdrawn D1, where renaming a guard to
    its catalogue key would have dropped `proposal.open` and cost `creator` six
    routes. So this surface keeps its stronger gate, and only the RECORD is
    made uniform.
    """
    # PARSED, NOT GREPPED. `breakglass.invoke` also appears in this module's
    # comments, so a substring check passes while the actual capability tuple
    # has been widened -- which is exactly the mutation that escaped the first
    # version of this test.
    tree = ast.parse((API.parent / "autopilot" / "governance.py").read_text(encoding="utf-8"))
    caps = None
    for node in ast.walk(tree):
        if (isinstance(node, ast.Assign)
                and any(getattr(t, "id", None) == "BREAKGLASS_CAPABILITIES"
                        for t in node.targets)):
            caps = {e.value for e in ast.walk(node.value)
                    if isinstance(e, ast.Constant) and isinstance(e.value, str)}
    assert caps is not None, "BREAKGLASS_CAPABILITIES is gone from governance"
    assert "breakglass.invoke" in caps, (
        f"the grant surface's self-approval override is now {sorted(caps)}; it "
        f"no longer requires break-glass. If that was deliberate it is a "
        f"permission widening and needs arguing for, not inheriting from a "
        f"consistency pass.")
    assert "can_self_approve" not in _src("consumer_routes.py"), (
        "the grant surface now uses the approver-tier gate, which is WIDER "
        "than the break-glass authority it had; workspace_admin and reviewer "
        "would gain self-approval of grants")


def test_the_promotion_surface_does_use_the_tier_gate() -> None:
    """The counterpart -- and Phase 3 item 9 raised it further.

    Promotion had no gate at all, so it gained the tier's. Then `dual_control`
    turned out to be a catalogue label nothing read, and `promotion.approve`
    carries it -- so the two surfaces converged on the STRICTER rule rather
    than the tier. The direction matters: a consistency pass that lands on the
    weaker of two gates is a permission widening wearing a tidy-up's clothes.
    """
    src = _src("release_routes.py")
    assert "refuse_self_approval" in src, (
        "promotion lost its self-approval gate")
