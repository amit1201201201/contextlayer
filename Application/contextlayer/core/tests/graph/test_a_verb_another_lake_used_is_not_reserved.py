"""Scoping decides what is OFFERED. Legality decides what may be REGISTERED.

`predicates.shape` refuses a proposed verb that is "already a registered verb
that cannot run between two entities" -- `applies_to` starts at a Skill,
`measures` at a Metric, so proposing either between two entities has to be
caught before write time. That guard is right.

What fed it was not. `reserved` is `reserved_verbs - existing_verbs`;
`existing_verbs` comes from `_allowed_verbs`, which is deliberately LAKE-SCOPED
so one product's vocabulary does not enlarge another's prompt. `reserved_verbs`
was every registered key ORG-WIDE. Subtracting a lake-scoped set from an
org-wide one leaves every verb some OTHER lake registered -- approved, and
declared ["Entity"] -> ["Entity"] -- sitting in `reserved`, each refused with a
sentence that is false about it.

Measured on HR Transform: `manages`, `based_at`, `assigned_to`, `issued_to`,
`graded_as`, `contains_line`, `reviews` and `certifies` were all refused this
way. Ten relationships survived and every one was spelled `part_of` -- the
generic builtin winning by elimination, which is the pathology
`test_the_generic_verb_is_not_offered` exists to prevent, reached from the
opposite direction.
"""
from __future__ import annotations

import pytest

from app.graph.ontology_engine import predicates as pred_mod

pytestmark = pytest.mark.graph


def _gap(verb: str, frm: str = "employee", to: str = "department"):
    return {
        "verb": verb, "from": frm, "to": to,
        "why": f"{frm} {verb} {to}",
        "cardinality": "many_to_one",
        "examples": [f"{frm} {verb} {to}"],
    }


ENTITIES = {"employee", "department"}


def test_a_verb_legal_between_entities_is_shaped_not_refused():
    """The regression. `graded_as` is approved and declared Entity->Entity.

    It is absent from THIS lake's `existing_verbs` only because this lake has
    not used it yet, which is a scoping fact and not a legality one.
    """
    proposals, rejected = pred_mod.shape(
        [_gap("graded_as")],
        existing_verbs=set(),          # this lake has not used it
        known_entities=ENTITIES,
        reserved_verbs=set(),          # and it is NOT entity-illegal
    )
    assert not rejected, f"a legal verb was refused: {rejected}"
    assert [p["verb"] for p in proposals] == ["graded_as"]


def test_a_verb_that_truly_cannot_run_between_entities_is_still_refused():
    """The guard must survive the fix.

    `applies_to` may only start at a Skill. Accepting it here would hand back a
    key that already exists as success and let every relationship waiting on it
    fail at write time with a direction error the reviewer never saw.
    """
    proposals, rejected = pred_mod.shape(
        [_gap("applies_to")],
        existing_verbs=set(),
        known_entities=ENTITIES,
        reserved_verbs={"applies_to"},   # genuinely not Entity->Entity
    )
    assert not proposals
    assert rejected and "cannot run between two entities" in rejected[0][1]


def test_the_two_sets_are_not_interchangeable():
    """Both verbs at once: one shaped, one refused, from one call.

    Pinned together because the failure was a SUBTRACTION between two sets that
    each looked correct alone.
    """
    proposals, rejected = pred_mod.shape(
        [_gap("graded_as"), _gap("applies_to")],
        existing_verbs=set(),
        known_entities=ENTITIES,
        reserved_verbs={"applies_to"},
    )
    assert [p["verb"] for p in proposals] == ["graded_as"]
    assert len(rejected) == 1 and "applies_to" in rejected[0][0]


# --------------------------------------------------------------------------- #
#  Against the real registry
# --------------------------------------------------------------------------- #

def test_the_reserved_set_holds_only_verbs_that_are_actually_illegal(scoped_session):
    """The set fed to `shape` must contain no Entity->Entity verb.

    A property over the WHOLE registry rather than a list of names, so it keeps
    holding as verbs are added. It fails on the org-wide query this replaced:
    that returned every key, and most domain keys are declared
    ["Entity"] -> ["Entity"].
    """
    from sqlalchemy import text as T

    from app.graph.ontology_engine.engine import entity_illegal_verbs

    reserved = entity_illegal_verbs(scoped_session)

    legal = {
        str(k) for (k,) in scoped_session.session.execute(
            T(
                """
                SELECT key FROM helix_edge_type_registry
                 WHERE org_id = helix_current_org()
                   AND (allowed_source_types IS NULL
                        OR allowed_source_types @> '"Entity"'::jsonb)
                   AND (allowed_target_types IS NULL
                        OR allowed_target_types @> '"Entity"'::jsonb)
                """
            )
        ).all()
    }
    if not legal:
        pytest.skip("This org registers no Entity->Entity verb to be wronged.")

    overlap = reserved & legal
    assert not overlap, (
        "these verbs are declared Entity->Entity and would be refused as "
        f"'cannot run between two entities': {sorted(overlap)}"
    )


def test_a_verb_constrained_to_another_node_type_is_still_in_the_set(scoped_session):
    """The other half. Dropping everything would 'fix' the test above."""
    from app.graph.ontology_engine.engine import entity_illegal_verbs

    reserved = entity_illegal_verbs(scoped_session)
    # `cites` is Document->Document in the shipped seed.
    if "cites" not in {
        str(k) for (k,) in scoped_session.session.execute(
            __import__("sqlalchemy").text(
                "SELECT key FROM helix_edge_type_registry"
                " WHERE org_id = helix_current_org()")
        ).all()
    }:
        pytest.skip("`cites` is not registered in this org.")
    assert "cites" in reserved, "an entity-illegal verb fell out of the set"
