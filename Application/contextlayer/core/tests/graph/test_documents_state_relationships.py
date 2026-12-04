"""A policy can state a relationship. A schema cannot.

`Grade -> determines -> Salary Band` is in the compensation policy and nowhere
in the database: no foreign key expresses it, and none ever will. Before this,
the only prompt that could emit a relationship had never read a sentence — it
was handed entity names and a compacted schema — and the document contract had
four record kinds, none of them a relationship. So every one of the reference
product's 25 business relationships cited a column, and not one cited a passage.

Four things had to be true at once for the reviewer's example to survive, and
each was separately missing:

1. the document pass must be ALLOWED to emit a relationship;
2. it must be held to the same citation standard as a rule — the passage exists
   and the quote is verbatim in it;
3. the object may be a concept only a document knows about (`Salary Band` is in
   no table), so a document-derived entity has to count as a legal endpoint
   without being column-verified;
4. and it must survive the gate the schema-derived relationships go through, so
   that a document restating a foreign key collapses into it rather than
   doubling it.
"""
from __future__ import annotations

import importlib
import uuid

import pytest

pytestmark = pytest.mark.graph

docs = importlib.import_module("app.graph.ontology_engine.documents")
verify_mod = importlib.import_module("app.graph.ontology_engine.verify")
profile_mod = importlib.import_module("app.graph.ontology_engine.profile")

QUOTE = "Each grade carries a salary band, reviewed annually."


def _profile():
    """One table and one passage — the smallest estate that can tell the
    schema-evidenced case apart from the document-evidenced one."""
    return profile_mod.EstateProfile(
        lake_id=uuid.uuid4(),
        product_id=None,
        tables=[
            profile_mod.Table(
                id=None, name="pay_grades", source="db",
                columns=[profile_mod.Column(name="grade_code", type="text")],
            )
        ],
        passages=[profile_mod.Passage(id="p1", text=QUOTE, document="comp.pdf")],
        modelled=[],
    )


class TestTheDocumentContract:
    def test_a_relationship_record_is_a_governed_kind(self):
        prof = _profile()
        kept, rejected = docs.verify_records(
            [{"kind": "relationship", "from": "Grade", "verb": "determines",
              "to": "Salary Band", "passage_id": "p1", "quote": QUOTE}],
            prof,
        )
        assert not rejected, rejected
        assert len(kept) == 1
        assert kept[0]["verb"] == "determines"

    def test_it_is_titled_from_its_triple(self):
        """So the citation checks that follow apply to it exactly as they apply
        to a rule, with no special case."""
        prof = _profile()
        kept, _ = docs.verify_records(
            [{"kind": "relationship", "from": "Grade", "verb": "determines",
              "to": "Salary Band", "passage_id": "p1", "quote": QUOTE}],
            prof,
        )
        assert kept[0]["title"] == "Grade determines Salary Band"

    def test_an_uncited_relationship_is_refused(self):
        """The standard that makes the whole layer checkable. "The policy says
        so" must not be the one claim in this pipeline nobody verifies."""
        prof = _profile()
        kept, rejected = docs.verify_records(
            [{"kind": "relationship", "from": "Grade", "verb": "determines",
              "to": "Salary Band", "passage_id": "p1",
              "quote": "Each grade carries a company car."}],
            prof,
        )
        assert not kept
        assert "quote" in " ".join(w for _, w in rejected).lower()


class TestItSurvivesTheGate:
    def _verified(self, extra_endpoints):
        return verify_mod.verify(
            _profile(),
            entities=[{"name": "Pay Grade", "grounded_in": ["pay_grades.grade_code"]}],
            relationships=[{
                "from": "Pay Grade", "verb": "determines", "to": "Salary Band",
                "evidence": "passage", "via": ["p1"], "quote": QUOTE,
                "why": "the compensation policy states it",
            }],
            allowed_verbs={"determines"},
            extra_endpoints=extra_endpoints,
        )

    def test_a_glossary_term_is_a_legal_endpoint(self):
        """Not only `entity`. The registry admits a Glossary Term as the target
        of several verbs, and a policy saying "this rule governs Calibration"
        is an ordinary statement. Refusing it cost 6 of 33 endpoints on the
        reference corpus for no reason the type system supports."""
        v = verify_mod.verify(
            _profile(),
            entities=[{"name": "Pay Grade", "grounded_in": ["pay_grades.grade_code"]}],
            relationships=[{
                "from": "Pay Grade", "verb": "determines", "to": "Calibration",
                "evidence": "passage", "via": ["p1"], "quote": QUOTE,
                "why": "the policy states it",
            }],
            allowed_verbs={"determines"},
            # As `engine.synthesize` now passes them: entities AND glossary
            # terms AND attributes the document pass verified.
            extra_endpoints=["Calibration"],
        )
        assert len(v.relationships) == 1, v.rejected

    def test_a_document_only_endpoint_is_legal(self):
        """`Salary Band` is in no table. Without this it was dropped as an
        unresolvable endpoint — the exact statement the feature exists for,
        refused for having no column."""
        v = self._verified(["Salary Band"])
        assert len(v.relationships) == 1, v.rejected
        r = v.relationships[0]
        assert r["evidence"] == "passage"
        assert r["quote"] == QUOTE
        assert r["via"] == ["p1"]

    def test_without_it_the_relationship_is_dropped(self):
        """The negative half, so the test above cannot pass for the wrong
        reason. An endpoint nobody has heard of is still refused."""
        v = self._verified([])
        assert not v.relationships
        assert v.rejected

    def test_passage_evidence_is_checked_not_taken_on_trust(self):
        """A relationship claiming a passage must survive the same verbatim
        check a rule does — and a fabricated sentence must not pass."""
        v = verify_mod.verify(
            _profile(),
            entities=[{"name": "Pay Grade", "grounded_in": ["pay_grades.grade_code"]}],
            relationships=[{
                "from": "Pay Grade", "verb": "determines", "to": "Salary Band",
                "evidence": "passage", "via": ["p1"],
                "quote": "Each grade carries a company car.",
                "why": "invented",
            }],
            allowed_verbs={"determines"},
            extra_endpoints=["Salary Band"],
        )
        assert not v.relationships
        assert any("quote" in w.lower() for _, w in
                   [(r.what, r.why) for r in v.rejected])

    def test_a_document_restating_a_foreign_key_does_not_double_it(self):
        """Fan-in, not a second path. Both producers reach one gate, so the
        document's restatement of a schema fact collapses into it."""
        v = verify_mod.verify(
            _profile(),
            entities=[{"name": "Pay Grade", "grounded_in": ["pay_grades.grade_code"]},
                      {"name": "Employee", "grounded_in": ["pay_grades.grade_code"]}],
            relationships=[
                {"from": "Employee", "verb": "graded_at", "to": "Pay Grade",
                 "evidence": "foreign_key", "via": ["pay_grades.grade_code"],
                 "why": "fk"},
                {"from": "Employee", "verb": "graded_at", "to": "Pay Grade",
                 "evidence": "passage", "via": ["p1"], "quote": QUOTE,
                 "why": "the policy restates it"},
            ],
            allowed_verbs={"graded_at"},
        )
        assert len(v.relationships) == 1, [r["evidence"] for r in v.relationships]
