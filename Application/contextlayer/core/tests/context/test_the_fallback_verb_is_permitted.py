"""A fallback that is itself refused is not a fallback.

The context sync writes an edge from every published artifact to what it binds.
When the registry refuses the sync agent's verb it retries with a fallback — and
the fallback was the constant `constrains`, chosen because it "accepts any
target type". The check it actually fails is on the SOURCE type, and
`constrains` accepts only `Business Rule`, `Anti-Pattern`, `Policy` and
`Guardrail`.

Six of the nine context kinds land on `Policy` or `Guardrail`, so it worked
everywhere it was tried. `procedure` becomes a `Process` and `terminology` a
`Glossary Term`, and for those the retry re-sent the verb that had just been
refused and was refused identically. The first real publish reported
`110 concepts, 344 edges` and dropped 78 relationships:

    A 'constrains' edge cannot start at a 'Process'
    A 'constrains' edge cannot start at a 'Glossary Term'

`_verb_for` asks the registry which verbs the SOURCE type may emit. These tests
run against the real registry, because a fixture asserting what the schema
permits would be asserting its own fixture.
"""
from __future__ import annotations

import pytest

from app.context.sync import (
    LAST_RESORT, NODE_TYPE, PREFERRED, TARGET_PREFERRED, VERBS, _permitted,
    _verb_for,
)


@pytest.fixture()
def permitted(scoped_session):
    out = _permitted(scoped_session)
    if not out:
        pytest.skip("No edge type registry in this database.")
    return out


def test_every_context_kind_gets_a_verb_it_may_actually_use(permitted):
    """The whole point: no context kind may be left without an edge."""
    for kind, node_type in NODE_TYPE.items():
        verb = _verb_for(node_type, "Entity", None, permitted)
        assert verb is not None, f"{kind} ({node_type}) has no permitted verb"
        sources, _targets = permitted[verb]
        assert sources is None or node_type in sources, (
            f"{kind} ({node_type}) was given {verb!r}, which the registry "
            f"refuses from that source"
        )


def test_a_refused_choice_is_replaced_rather_than_repeated(permitted):
    """`constrains` from a Glossary Term must not come back as `constrains`."""
    verb = _verb_for("Glossary Term", "Entity", "constrains", permitted)
    assert verb != "constrains", "the refused verb was handed back unchanged"
    assert verb is not None
    sources, _targets = permitted[verb]
    assert sources is None or "Glossary Term" in sources


def test_a_permitted_choice_is_left_alone(permitted):
    """The agent's reading wins wherever the schema allows it."""
    assert _verb_for("Policy", "Entity", "governs", permitted) == "governs"
    assert _verb_for("Guardrail", "Entity", "constrains", permitted) == "constrains"


def test_terminology_asserts_a_synonym_rather_than_a_constraint(permitted):
    """A glossary term names things; it governs nothing.

    Fixed with a truer verb instead of by widening `governs` to accept a
    Glossary Term — a constraint widened to fit a bad choice stops meaning
    anything.
    """
    assert _verb_for("Glossary Term", "Entity", None, permitted) == "synonym_of"


def test_a_procedure_governs_what_it_operates_on(permitted):
    """Migration 0052. "A payslip is not released without payslip_lines" is a
    constraint on `payslips` in every sense this edge means."""
    assert _verb_for("Process", "Entity", None, permitted) == "governs"


def test_the_preference_order_only_offers_real_verbs():
    """A typo in PREFERRED would silently fall through to LAST_RESORT."""
    known = set(VERBS) | set(LAST_RESORT) | {"grounded_in"}
    for table in (PREFERRED, TARGET_PREFERRED):
        for node_type, verbs in table.items():
            unknown = [v for v in verbs if v not in known]
            assert not unknown, f"{node_type} prefers unknown verb(s) {unknown}"


# --------------------------------------------------------------------------- #
#  The TARGET end — where fixing the source side moved the failure to.
# --------------------------------------------------------------------------- #

def test_a_policy_reaches_the_physical_table_it_is_about(permitted):
    """`governs` does not accept a `Source Table` as a target.

    Fixing only the source side turned 78 refusals into 105 of these, over
    exactly the tables a data policy exists to govern — `payslips`,
    `employees`. `constrains` accepts any target, so the schema always had a
    way to say it.
    """
    verb = _verb_for("Policy", "Source Table", None, permitted)
    assert verb is not None, "a policy could not reach the table it is about"
    sources, targets = permitted[verb]
    assert sources is None or "Policy" in sources
    assert targets is None or "Source Table" in targets


def test_a_policy_is_grounded_in_its_document_rather_than_constraining_it(permitted):
    """A policy does not limit the standard it was quoted from."""
    assert _verb_for("Policy", "Document", None, permitted) == "grounded_in"


def test_every_kind_can_reach_every_node_type_present(permitted):
    """No context kind may be left unable to point at anything real.

    Runs the full cross product of what sync writes against what this product
    actually holds. A gap here is an artifact the Atlas draws floating.
    """
    targets = ["Entity", "Source Table", "Document", "Glossary Term",
               "Business Rule", "Metric", "Process"]
    missing = [
        (kind, node_type, target)
        for kind, node_type in NODE_TYPE.items()
        for target in targets
        if _verb_for(node_type, target, None, permitted) is None
    ]
    assert not missing, f"no permitted verb for {missing}"
