"""Business Rules, Glossary Terms and Documents must not be written edgeless.

`ontology_engine.engine.accept` had three edge loops — entities and metrics for
`grounded_in`, metrics for `measures`/`sliced_by`, and declared relationships —
and rules and glossary terms appeared in none of them. They were created by the
concept loop and then never linked, so a lake could hold 32 Business Rules and
11 Glossary Terms with a combined degree of ZERO: real concepts, present in the
bundle, unreachable from anything and unable to reach anything.

Documents were the other half of the same hole. Passages carry
`document_concept_id`, but nothing turned that into an edge, so the document a
rule was read out of had no link to the rule. Filtering the graph to "Document"
or "Business Rule" drew a field of isolated dots — which was an accurate
picture.

Both edges written here are already-made claims recorded, not new inferences:
`document` is the citation the proposal already carries, and `applies_to` is a
field the extractor populated. Anything that does not resolve to an accepted
concept is skipped and reported rather than guessed at.
"""
from __future__ import annotations

import inspect

from app.graph.ontology_engine import engine


def _body(fn) -> str:
    return inspect.getsource(fn)


class TestTheDraftedConceptsAreLinked:
    def test_rules_and_terms_are_collected_for_the_edge_pass(self) -> None:
        """`created` drops the citation, so the proposal has to be kept."""
        body = _body(engine.accept)
        assert "drafted.append(" in body
        assert "for node_type, title, d in drafted:" in body

    def test_a_drafted_concept_is_grounded_in_the_document_it_came_from(self) -> None:
        body = _body(engine.accept)
        i = body.index("for node_type, title, d in drafted:")
        tail = body[i:]
        assert 'lookup("Document"' in tail, "the citation must resolve to the Document concept"
        assert '"grounded_in"' in tail

    def test_a_rule_governs_what_it_applies_to(self) -> None:
        body = _body(engine.accept)
        i = body.index("for node_type, title, d in drafted:")
        tail = body[i:]
        assert '"governs"' in tail
        # ASSERTED AGAINST THE REGISTRY, not against two string literals.
        #
        # This used to require `lookup("Entity"` and `lookup("Metric"` verbatim,
        # which pinned the SPELLING of the lookup and, worse, pinned it to two
        # of the five target types `governs` actually admits. 30 of the
        # reference product's rules named a Glossary Term, resolved to nothing
        # and lost their edge in silence — the registry allowed the edge and the
        # code declined to look for it, with a green test either side.
        from app.graph import registry_seed

        spec = next(e for e in registry_seed.BUILTIN_EDGE_TYPES if e["key"] == "governs")
        for kind in spec.get("allowed_target_types") or []:
            if kind == "Process":
                continue  # not a node type this engine writes
            assert f'"{kind}"' in tail, (
                f"`governs` admits {kind} as a target and the accept path never "
                f"looks for one, so a rule naming it loses its edge silently"
            )

    def test_governs_never_targets_a_source_table(self) -> None:
        """REGRESSION, found by running the code rather than reading it.

        The first version of this loop fell back to `lookup("Source Table", ...)`.
        `write_edge` refused every one of them - `graph.edge.direction_invalid:
        A 'governs' edge from a 'Business Rule' cannot point at a 'Source
        Table'. Valid targets: Metric, Entity, Process.' - so what looked like
        an edge quietly became a skip. A rule whose `applies_to` names a
        physical table is describing where the meaning is stored, which is a
        different claim from governing it.
        """
        body = _body(engine.accept)
        i = body.index("for node_type, title, d in drafted:")
        tail = body[i:]
        assert 'lookup("Source Table"' not in tail

    def test_an_unresolvable_endpoint_is_reported_not_invented(self) -> None:
        """A rule about a table this product does not model is a fact worth
        surfacing; silently dropping it is how a gap becomes invisible."""
        body = _body(engine.accept)
        i = body.index("for node_type, title, d in drafted:")
        tail = body[i:]
        assert tail.count("skipped.append(") >= 2


class TestAppliesToAcceptsEitherShape:
    """`applies_to` is a string for one target and a list for several. Both
    shapes are already in the stored data, so the reader must take both."""

    def test_a_single_string(self) -> None:
        assert engine._as_list("Employee") == ["Employee"]

    def test_a_list(self) -> None:
        assert engine._as_list(["Employee", "Payslip"]) == ["Employee", "Payslip"]

    def test_absent(self) -> None:
        assert engine._as_list(None) == []

    def test_a_string_is_never_exploded_into_characters(self) -> None:
        """The bug this shape exists to prevent: iterating a `str` yields
        letters, and `lookup` would then be asked for a concept called "E"."""
        assert engine._as_list("Pay") == ["Pay"]
