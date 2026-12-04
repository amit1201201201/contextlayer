"""What a consumer is handed, and the gate that decides whether they are handed it.

Publishing is where a graph product stops being private to Neo4j and becomes
something the release machinery can freeze and MCP can serve. Two things must
hold: nothing reaches a consumer before a human agreed it, and what does reach
them says only what the ontology actually claims.

The edge-type test below is the one with history. This module's first version
fell back to `part_of` when nothing better was registered, which asserted
CONTAINMENT on every relationship in the product — `Customer part_of Order` —
and would have shipped inside a release manifest looking exactly as authoritative
as a declared foreign key.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.graph import graph_publish as gp


class _Registry:
    """A session reporting registered edge types AND their direction rules.

    Direction is not a detail here. `joins_via` is declared
    `Source Table -> Source Table`, so on a graph product — whose concepts are
    all `Entity` — it EXISTS and is unusable. A fake that returned bare keys
    could not express that, and so could not have caught the bug where a
    registered-but-inapplicable type was chosen and every write refused.

    A key given as a plain string is unconstrained; a tuple carries its
    allowed source and target types.
    """

    def __init__(self, keys):
        self._rows = []
        for k in keys:
            if isinstance(k, tuple):
                key, src, tgt = k
            else:
                key, src, tgt = k, None, None
            self._rows.append(
                {"key": key, "allowed_source_types": src, "allowed_target_types": tgt}
            )
        self.session = self

    def execute(self, *_a, **_k):
        # Both shapes: `_node_type_for` reads rows by attribute, while
        # `_edge_type_for` needs the direction columns and reads mappings.
        rows = self._rows
        return SimpleNamespace(
            all=lambda: [SimpleNamespace(**r) for r in rows],
            mappings=lambda: SimpleNamespace(all=lambda: rows),
        )


class TestEdgeType:
    def test_a_join_is_recorded_as_a_join(self) -> None:
        got = gp._edge_type_for(_Registry({"joins_via", "part_of", "related_to"}), {})
        assert got == "joins_via"

    def test_containment_is_never_asserted_as_a_fallback(self) -> None:
        """The regression this test exists for.

        `part_of` is registered in every deployment, so a fallback chain that
        included it would always succeed and always be wrong. Refusing is the
        correct outcome: the concepts still carry their grounding and the graph
        still carries the real edges, so nothing is lost — whereas a wrong claim
        in a manifest cannot be un-shipped.
        """
        with pytest.raises(LookupError):
            gp._edge_type_for(_Registry({"part_of", "contains", "derived_from"}), {})

    def test_a_neutral_type_under_another_name_is_accepted(self) -> None:
        """Registries are seeded per deployment; a narrower one still works."""
        got = gp._edge_type_for(_Registry({"part_of", "related_to"}), {})
        assert got == "related_to"


class TestNodeType:
    def test_the_natural_type_is_preferred(self) -> None:
        assert gp._node_type_for(_Registry({"Entity", "Concept"}), "Entity") == "Entity"

    def test_a_narrower_registry_still_publishes(self) -> None:
        """Failing a whole publish over a vocabulary choice nobody made
        deliberately would be the wrong trade."""
        assert gp._node_type_for(_Registry({"Concept"}), "Entity") == "Concept"


class TestConceptBody:
    """What `get_concept` returns to an agent."""

    def test_grounding_is_the_part_that_makes_it_a_context_layer(self) -> None:
        body = gp._body(
            {"key": "Customer", "description": "a buyer",
             "grounding": [{"schema": "sales", "table": "customers",
                            "columns": ["id", "email"]}]},
            {},
        )
        assert "sales.customers" in body
        assert "`id`" in body and "`email`" in body

    def test_a_caveat_travels_with_the_table_it_is_about(self) -> None:
        """A caveat separated from its table is trivia. Attached, it is the
        difference between a correct query and a plausible wrong one."""
        body = gp._body(
            {"key": "Customer",
             "grounding": [{"schema": "sales", "table": "customers"}]},
            {"sales.customers": {"purpose": "One row per signup.",
                                 "caveats": ["Soft-deleted rows are retained."]}},
        )
        assert "Soft-deleted rows are retained." in body
        assert "One row per signup." in body

    def test_an_ungrounded_entity_says_so_rather_than_going_quiet(self) -> None:
        """Silence would read as 'grounding unknown'. It is knowable, and the
        answer is that documents have no schema to point at."""
        body = gp._body({"key": "Risk", "description": "a stated risk"}, {})
        assert "documents" in body.lower()

    def test_the_body_carries_no_records(self) -> None:
        """Concepts describe TYPES. A published concept that quoted a row would
        put estate data into the artifact release ships and MCP serves."""
        body = gp._body(
            {"key": "Customer",
             "properties": [{"name": "email", "type": "string"}],
             "grounding": [{"schema": "sales", "table": "customers",
                            "columns": ["email"]}]},
            {"sales.customers": {"purpose": "One row per signup."}},
        )
        assert "@" not in body


class TestTheHumanGate:
    def test_a_draft_ontology_publishes_nothing(self, monkeypatch) -> None:
        """The gate the user asked for: agreed first, then built and shipped.

        Publishing a draft would put a schema nobody accepted in front of every
        consumer of this product — and, once frozen into a version, it would
        stay there under the authority of a release.
        """
        from app.graph import graph_ontology as go

        monkeypatch.setattr(
            go, "live",
            lambda *_a, **_k: {"state": "draft", "graph_id": "g",
                               "entities": [{"key": "Customer"}], "relationships": []},
        )
        out = gp.publish(object(), lake_id=None, product_id=None, actor=None)
        assert out["published"] == 0

    def test_no_ontology_at_all_publishes_nothing(self, monkeypatch) -> None:
        from app.graph import graph_ontology as go

        monkeypatch.setattr(go, "live", lambda *_a, **_k: None)
        out = gp.publish(object(), lake_id=None, product_id=None, actor=None)
        assert out["published"] == 0


class TestRegisteredIsNotApplicable:
    """The bug that shipped, and the reason it stayed invisible.

    `joins_via` is registered `Source Table -> Source Table`. A graph product's
    concepts are all `Entity`, so it exists, was chosen, and every write was
    then refused by the registry:

        graph.edge.direction_invalid: A 'joins_via' edge cannot start at a
        'Entity'. Valid sources: Source Table.

    The caller swallowed each refusal and reported `edges: 0` — which reads as
    "this ontology has no relationships" when it had seventeen.
    """

    def test_a_type_that_cannot_accept_these_nodes_is_not_chosen(self) -> None:
        with pytest.raises(LookupError):
            gp._edge_type_for(
                _Registry([("joins_via", ["Source Table"], ["Source Table"])]),
                {},
                "Entity",
            )

    def test_an_unconstrained_type_is_still_chosen(self) -> None:
        """An empty allow-list means unconstrained, not forbidden."""
        assert gp._edge_type_for(_Registry(["joins_via"]), {}, "Entity") == "joins_via"

    def test_it_matches_on_the_node_type_it_was_given(self) -> None:
        reg = _Registry([("joins_via", ["Source Table"], ["Source Table"])])
        assert gp._edge_type_for(reg, {}, "Source Table") == "joins_via"

    def test_the_publish_reports_why_no_edge_was_written(self) -> None:
        """`edges: 0` alone is indistinguishable from having none to write."""
        import inspect

        src = inspect.getsource(gp.publish)
        assert "edges_note" in src
        assert "edge_problem" in src


class TestARelationshipCanBeExpressedAtAll:
    """`relates_to` exists because nothing else could carry an ontology edge.

    `joins_via` is declared `Source Table -> Source Table`, so it can never join
    two entity TYPES. `part_of` asserts containment, which is not a weaker claim
    than a relationship but a different and wrong one. Without a neutral type a
    context graph published its concepts and silently dropped every relationship
    between them — six concepts, zero edges, and nothing saying why.
    """

    def test_a_neutral_type_is_registered(self) -> None:
        from app.graph.registry_seed import BUILTIN_EDGE_TYPES

        spec = next((e for e in BUILTIN_EDGE_TYPES if e["key"] == "relates_to"), None)
        assert spec is not None, "no neutral relationship type is seeded"

    def test_it_is_unconstrained_so_it_can_join_entity_types(self) -> None:
        from app.graph.registry_seed import BUILTIN_EDGE_TYPES

        spec = next(e for e in BUILTIN_EDGE_TYPES if e["key"] == "relates_to")
        assert not spec["allowed_source_types"]
        assert not spec["allowed_target_types"]

    def test_joins_via_keeps_its_constraint(self) -> None:
        """The OKF type must not be widened to make the graph work. Its
        constraint is what makes it safe: it is a source-local join the system
        declares, not an inference."""
        from app.graph.registry_seed import BUILTIN_EDGE_TYPES

        spec = next(e for e in BUILTIN_EDGE_TYPES if e["key"] == "joins_via")
        assert spec["allowed_source_types"] == ["Source Table"]
        assert spec["allowed_target_types"] == ["Source Table"]

    def test_it_is_preferred_over_containment(self) -> None:
        """`part_of` is unconstrained and would be chosen by a naive fallback.
        Asserting containment on every relationship in a product is the failure
        this ordering exists to prevent."""
        chosen = gp._edge_type_for(
            _Registry([
                ("joins_via", ["Source Table"], ["Source Table"]),
                "part_of",
                "relates_to",
            ]),
            {},
            "Entity",
        )
        assert chosen == "relates_to"
