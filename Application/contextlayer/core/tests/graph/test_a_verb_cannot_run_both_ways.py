"""Only one of these can be true, and the reference graph held both.

    Executive Committee            owned_by  Talent and Performance Council
    Talent and Performance Council owned_by  Executive Committee

Nothing refused the second. The registry declares `owned_by` as
Entity -> Entity and both ends are entities, so the type system was content. The
existing inverse check collapses two DIFFERENT verbs registered as each other's
inverse (`part_of` / `has_part`); one verb reversed is not an inverse pair.

Refused rather than collapsed, because this is a CONTRADICTION and not a
restatement: silently keeping either one picks a winner by emission order.

Symmetry is DECLARED, not inferred. `same_as`, `contradicts` and `duplicates`
carry no `inverse_label` because they are mutual; `feeds` carries none because
nobody filled it in, and `feeds` has a direction. Absence of an inverse is
missing data, not a claim -- hence the column added in 0076.

Nothing here is domain-specific: a finance estate asserting
`Ledger owned_by Entity` and `Entity owned_by Ledger` is wrong for the same
reason.
"""
from __future__ import annotations

import pytest

# The package re-exports the `verify` FUNCTION, which shadows the submodule
# of the same name -- both `from ... import verify` and
# `import app...verify as m` hand back the function. importlib does not.
import importlib

verify_mod = importlib.import_module("app.graph.ontology_engine.verify")

pytestmark = pytest.mark.graph


def _profile():
    """The real dataclass, empty. A hand-rolled stub kept growing attributes
    (`existing`, `modelled`, ...) as `verify` reached for them, which tests the
    stub rather than the code."""
    import uuid

    from app.graph.ontology_engine.profile import EstateProfile
    return EstateProfile(lake_id=uuid.uuid4(), product_id=uuid.uuid4())


def _run(rels, symmetric=None):
    return verify_mod.verify(
        _profile(),
        entities=[],
        relationships=rels,
        metrics=[],
        allowed_verbs={"owned_by", "same_as"},
        inverses={},
        symmetric=symmetric or set(),
        extra_endpoints=["Alpha", "Beta", "Gamma", "Delta"],
    )


def _pair(verb):
    return [
        {"from": "Alpha", "verb": verb, "to": "Beta", "evidence": "domain",
         "why": "first"},
        {"from": "Beta", "verb": verb, "to": "Alpha", "evidence": "domain",
         "why": "the contradiction"},
    ]


def test_the_reverse_of_an_asymmetric_verb_is_refused():
    """THE REGRESSION."""
    v = _run(_pair("owned_by"))
    kept = [(r["from"], r["verb"], r["to"]) for r in v.relationships]
    assert kept == [("Alpha", "owned_by", "Beta")], kept
    assert any("reverse is already asserted" in r.why for r in v.rejected), (
        f"the contradiction was not reported: {[r.why for r in v.rejected]}"
    )


def test_a_symmetric_verb_keeps_both_readings():
    """`same_as` means the same read either way; refusing the reverse would
    refuse the point of it."""
    v = _run(_pair("same_as"), symmetric={"same_as"})
    kept = {(r["from"], r["verb"], r["to"]) for r in v.relationships}
    assert ("Alpha", "same_as", "Beta") in kept
    assert not any("reverse is already asserted" in r.why for r in v.rejected)


def test_symmetry_is_read_from_the_declaration_not_guessed():
    """The same verb, with and without the declaration, behaves differently.

    Pins that the exemption comes from the passed-in set. An implementation
    that hard-coded a list of verb names would pass the two tests above and
    fail this one.
    """
    without = _run(_pair("same_as"), symmetric=set())
    assert len(without.relationships) == 1, "undeclared verb was treated as mutual"

    with_decl = _run(_pair("same_as"), symmetric={"same_as"})
    assert len(with_decl.relationships) == 2, "declaration was ignored"


def test_two_different_pairs_do_not_interfere():
    """A -> B and C -> D share a verb and are not a reversal of each other."""
    v = _run([
        {"from": "Alpha", "verb": "owned_by", "to": "Beta", "evidence": "domain"},
        {"from": "Gamma", "verb": "owned_by", "to": "Delta", "evidence": "domain"},
    ])
    assert len(v.relationships) == 2, [r.why for r in v.rejected]
