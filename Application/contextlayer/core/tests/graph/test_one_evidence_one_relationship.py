"""Four verbs, one foreign key, one fact.

The reference graph said all of these between the same two entities:

    Employee part_of               Department
    Employee belongs_to_department Department
    Employee staff_member_of       Department
    Employee works_under           Department

and every one cited the SAME evidence --
`employees.dept_code -> departments.dept_code`. Nothing caught it: each is a
different verb so the pair key does not match, each is separately well-formed,
and the type system allows all four between two entities.

The rule is about EVIDENCE, not meaning, which is what makes it domain-neutral.
Two verbs resting on the same columns or the same quoted sentence are one
claim; a graph that states it four ways is four times harder to query and no
more true. Where the evidence DIFFERS, both survive -- `Person born_in City`
and `Person lives_in City` are two facts about one pair.
"""
from __future__ import annotations

import importlib
import uuid

import pytest

verify_mod = importlib.import_module("app.graph.ontology_engine.verify")

pytestmark = pytest.mark.graph

FK = ["employees.dept_code", "departments.dept_code"]
QUOTE = "Every colleague belongs to exactly one department at a time."
BUILTINS = {"part_of", "relates_to"}
ALLOWED = {"part_of", "belongs_to_department", "staff_member_of", "works_under",
           "relates_to", "born_in", "lives_in"}


def _profile():
    """Real tables AND a real passage.

    The collapse runs after verification, and verification drops columns it
    cannot resolve -- so a profile with no tables leaves every `via` empty and
    the rule (correctly) declines to collapse anything. Without real columns
    this file would test the fixture.
    """
    from app.graph.ontology_engine.profile import (
        Column, EstateProfile, Passage, Table)
    prof = EstateProfile(lake_id=uuid.uuid4(), product_id=uuid.uuid4())
    prof.tables = [
        Table(id=uuid.uuid4(), name="employees", source="src",
              columns=[Column(name="dept_code"), Column(name="birth_city_id"),
                       Column(name="home_city_id")]),
        Table(id=uuid.uuid4(), name="departments", source="src",
              columns=[Column(name="dept_code")]),
        Table(id=uuid.uuid4(), name="people", source="src",
              columns=[Column(name="birth_city_id"), Column(name="home_city_id")]),
    ]
    prof.passages = [Passage(id="p-1", text=QUOTE, document="policy.docx")]
    return prof


def _rel(verb, frm="Alpha", to="Beta", via=None, evidence="foreign_key", conf=None):
    r = {"from": frm, "verb": verb, "to": to, "evidence": evidence,
         "via": FK if via is None else via}
    if conf is not None:
        r["confidence"] = conf
    return r


def _run(rels):
    return verify_mod.verify(
        _profile(), entities=[], relationships=rels, metrics=[],
        allowed_verbs=ALLOWED, inverses={}, symmetric=set(), builtins=BUILTINS,
        extra_endpoints=["Alpha", "Beta", "Gamma"],
    )


def _kept(v):
    return [(r["from"], r["verb"], r["to"]) for r in v.relationships]


def test_the_regression_four_verbs_on_one_key_become_one():
    v = _run([_rel("part_of"), _rel("belongs_to_department"),
              _rel("staff_member_of"), _rel("works_under")])
    assert len(v.relationships) == 1, _kept(v)
    assert any("one fact keeps one verb" in r.why for r in v.rejected)


def test_a_domain_verb_beats_a_builtin():
    """`part_of` fits anything and says almost nothing; the specific verb is
    the information."""
    v = _run([_rel("part_of"), _rel("belongs_to_department")])
    assert _kept(v) == [("Alpha", "belongs_to_department", "Beta")]


def test_different_evidence_keeps_both():
    """Two facts about one pair, evidenced differently, are two facts."""
    v = _run([
        _rel("born_in", via=["people.birth_city_id"]),
        _rel("lives_in", via=["people.home_city_id"]),
    ])
    assert len(v.relationships) == 2, _kept(v)


def test_a_documented_claim_collapses_on_its_passage():
    """The same rule for prose evidence: one sentence, one relationship."""
    v = _run([
        dict(_rel("belongs_to_department", evidence="passage", via=["p-1"]), quote=QUOTE),
        dict(_rel("staff_member_of", evidence="passage", via=["p-1"]), quote=QUOTE),
    ])
    assert len(v.relationships) == 1, _kept(v)


def test_the_outcome_does_not_depend_on_emission_order():
    """Without a deterministic tie-break the graph changes shape between two
    runs that found exactly the same facts."""
    a = _run([_rel("staff_member_of"), _rel("works_under")])
    b = _run([_rel("works_under"), _rel("staff_member_of")])
    assert _kept(a) == _kept(b), (_kept(a), _kept(b))


def test_confidence_outranks_the_alphabet():
    v = _run([_rel("staff_member_of", conf=0.4), _rel("works_under", conf=0.9)])
    assert _kept(v) == [("Alpha", "works_under", "Beta")]


def test_a_different_pair_is_untouched():
    v = _run([_rel("belongs_to_department"),
              _rel("belongs_to_department", to="Gamma")])
    assert len(v.relationships) == 2, _kept(v)


def test_the_losers_are_reported_not_silently_dropped():
    """A collapse nobody can see is indistinguishable from a fact never found."""
    v = _run([_rel("part_of"), _rel("staff_member_of"), _rel("works_under")])
    assert len(v.rejected) == 2, [r.why for r in v.rejected]
    assert all("restates" in r.why for r in v.rejected)


def test_two_unevidenced_relationships_are_not_collapsed():
    """No evidence, no claim of restatement.

    The collapse runs after verification, and verification drops columns it
    cannot resolve -- demoting the evidence to `domain` with an empty `via`. Two
    relationships that cited DIFFERENT unresolvable columns then arrive
    indistinguishable, and collapsing them would be a guess about meaning
    wearing the rule's clothes.
    """
    v = _run([
        _rel("born_in", via=[], evidence="domain"),
        _rel("lives_in", via=[], evidence="domain"),
    ])
    assert len(v.relationships) == 2, _kept(v)
    assert not any("one fact keeps one verb" in r.why for r in v.rejected)
