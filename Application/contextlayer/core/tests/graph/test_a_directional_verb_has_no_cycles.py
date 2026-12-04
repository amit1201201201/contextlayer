"""`A owned_by B, B owned_by C, C owned_by A` says an impossible thing.

The pairwise guard catches `A owned_by B` beside `B owned_by A`. It cannot see
the same contradiction with a step in between, and in that longer form no single
edge looks wrong -- each one is well-formed, well-typed and separately
plausible. Only the closure is absurd.

A relation with a direction cannot come back to where it started. That is a
property of the relation, not of any domain: an ownership cycle is as wrong for
ledgers as for committees.

Three things are deliberately NOT cycles:

  * a self-loop -- `Department has_parent_department Department` is a
    self-referencing TYPE, the ordinary shape of a hierarchy, and says nothing
    about an instance owning itself;
  * a cycle across DIFFERENT verbs -- `A part_of B` and `B owned_by A` are two
    claims and may both hold;
  * anything on a symmetric verb -- `a same_as b` and `b same_as a` are one
    statement, so every symmetric relation is a cycle by construction.
"""
from __future__ import annotations

import importlib
import uuid

import pytest

verify_mod = importlib.import_module("app.graph.ontology_engine.verify")

pytestmark = pytest.mark.graph

NODES = ["Alpha", "Beta", "Gamma", "Delta"]


def _profile():
    from app.graph.ontology_engine.profile import EstateProfile
    return EstateProfile(lake_id=uuid.uuid4(), product_id=uuid.uuid4())


def _rel(frm, verb, to, via=None):
    # Distinct `via` per edge, so the evidence-collapse rule does not fire and
    # this file tests cycles rather than that.
    return {"from": frm, "verb": verb, "to": to, "evidence": "foreign_key",
            "via": via or [f"src.{frm}.{to}_id".lower()]}


def _run(rels, symmetric=None):
    return verify_mod.verify(
        _profile(), entities=[], relationships=rels, metrics=[],
        allowed_verbs={"owned_by", "part_of", "same_as"}, inverses={},
        symmetric=symmetric or set(), builtins={"part_of"},
        extra_endpoints=NODES,
    )


def _kept(v):
    return [(r["from"], r["verb"], r["to"]) for r in v.relationships]


def test_a_three_step_cycle_is_broken():
    """THE REGRESSION."""
    v = _run([_rel("Alpha", "owned_by", "Beta"),
              _rel("Beta", "owned_by", "Gamma"),
              _rel("Gamma", "owned_by", "Alpha")])
    assert len(v.relationships) == 2, _kept(v)
    assert any("closes a cycle" in r.why for r in v.rejected)


def test_the_longest_consistent_chain_survives():
    """The edge that CLOSES the cycle is the one dropped, so the chain stays."""
    v = _run([_rel("Alpha", "owned_by", "Beta"),
              _rel("Beta", "owned_by", "Gamma"),
              _rel("Gamma", "owned_by", "Alpha")])
    assert _kept(v) == [("Alpha", "owned_by", "Beta"),
                        ("Beta", "owned_by", "Gamma")]


def test_a_long_chain_with_no_cycle_is_untouched():
    v = _run([_rel("Alpha", "owned_by", "Beta"),
              _rel("Beta", "owned_by", "Gamma"),
              _rel("Gamma", "owned_by", "Delta")])
    assert len(v.relationships) == 3, _kept(v)


def test_a_self_loop_is_not_treated_as_a_cycle():
    """A self-referencing hierarchy is the ordinary shape of a hierarchy.

    It is refused here for a DIFFERENT and pre-existing reason -- a
    self-relation must bind the column that carries it, and this profile has no
    columns -- so what is asserted is that the CYCLE rule kept its hands off.
    Asserting it survives would test the fixture, not the rule.
    """
    v = _run([_rel("Alpha", "owned_by", "Alpha",
                   via=["src.alpha.parent_id"])])
    assert not any("closes a cycle" in r.why for r in v.rejected), (
        [r.why for r in v.rejected]
    )


def test_a_cycle_across_two_verbs_is_not_a_cycle():
    """`A part_of B` and `B owned_by A` are two claims, not one contradiction."""
    v = _run([_rel("Alpha", "part_of", "Beta"),
              _rel("Beta", "owned_by", "Alpha")])
    assert len(v.relationships) == 2, [r.why for r in v.rejected]


def test_a_symmetric_verb_is_exempt():
    """Every symmetric relation is a cycle by construction."""
    v = _run([_rel("Alpha", "same_as", "Beta"),
              _rel("Beta", "same_as", "Alpha")], symmetric={"same_as"})
    assert len(v.relationships) == 2, [r.why for r in v.rejected]


def test_a_deep_chain_does_not_recurse_to_death():
    """Reachability is iterative; a long hierarchy must not blow the stack."""
    names = [f"N{i}" for i in range(400)]
    rels = [_rel(names[i], "owned_by", names[i + 1],
                 via=[f"src.n{i}.id"]) for i in range(len(names) - 1)]
    rels.append(_rel(names[-1], "owned_by", names[0], via=["src.close.id"]))
    v = verify_mod.verify(
        _profile(), entities=[], relationships=rels, metrics=[],
        allowed_verbs={"owned_by"}, inverses={}, symmetric=set(),
        builtins=set(), extra_endpoints=names,
    )
    assert len(v.relationships) == len(names) - 1
    assert any("closes a cycle" in r.why for r in v.rejected)
