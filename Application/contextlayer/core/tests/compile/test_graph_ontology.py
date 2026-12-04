"""The ontology is a SCHEMA, and these are the properties that keep it one.

An ontology reaches the build after a human has agreed it, and the build asserts
whatever it says. So the guarantees worth testing are the ones whose failure is
silent: a relationship pointing at an entity somebody deleted, a key that cannot
be a Neo4j label, a freeze that records no name, records leaking into a document
that is supposed to hold only types.

None of these need a database or a model. They are pure shape.
"""

from __future__ import annotations

import pytest

from app.graph import graph_ontology as go


class TestNormalisation:
    """A model answers differently on different days. The store must not."""

    def test_accepts_the_field_names_models_actually_use(self) -> None:
        ents, rels = go.normalise(
            [{"name": "Customer", "definition": "a buyer"}],
            [{"verb": "places", "source": "Customer", "target": "Customer"}],
        )
        assert ents[0]["key"] == "Customer"
        assert ents[0]["description"] == "a buyer"
        assert rels[0]["key"] == "PLACES"
        assert rels[0]["from"] == "Customer"

    def test_keys_are_deterministic(self) -> None:
        """Re-proposing the same corpus must not rename everything.

        A diff between two proposals should be about MEANING. If keys moved on
        every run, every diff would be noise and nobody would read them.
        """
        first, _ = go.normalise([{"label": "Order Line"}], [])
        second, _ = go.normalise([{"label": "Order Line"}], [])
        assert first[0]["key"] == second[0]["key"]

    def test_a_label_that_is_not_an_identifier_still_produces_a_safe_key(self) -> None:
        ents, _ = go.normalise([{"label": "Customer / Account (legacy)"}], [])
        from app.compile.neo4j_store import node_label

        # Must survive the guard the graph applies at write time, or the
        # ontology would validate here and fail hours later during a build.
        assert node_label(ents[0]["key"])

    def test_duplicate_entities_collapse(self) -> None:
        ents, _ = go.normalise(
            [{"label": "Customer"}, {"label": "Customer"}], []
        )
        assert len(ents) == 1

    def test_records_never_enter_the_schema_through_properties(self) -> None:
        """A property is a NAME, not a value.

        A model that answers `{"name": "email", "value": "a@b.com"}` is offering
        a record inside a type definition. Keeping the value would put one
        customer's email address into the schema every consumer reads.
        """
        ents, _ = go.normalise(
            [{"label": "Customer",
              "properties": [{"name": "email", "value": "a@b.com"}]}],
            [],
        )
        prop = ents[0]["properties"][0]
        assert prop["name"] == "email"
        assert "value" not in prop


class TestGrounding:
    """Where an entity lives — the difference between a context layer and a glossary."""

    def test_dotted_strings_are_read_as_schema_table_column(self) -> None:
        ents, _ = go.normalise(
            [{"label": "Customer", "grounding": ["sales.customers.id"]}], []
        )
        g = ents[0]["grounding"][0]
        assert (g["schema"], g["table"], g["columns"]) == ("sales", "customers", ["id"])

    def test_a_bare_table_is_not_mistaken_for_a_column(self) -> None:
        """`customers` is a table. Guessing a column from it invents one."""
        ents, _ = go.normalise([{"label": "Customer", "grounding": ["customers"]}], [])
        g = ents[0]["grounding"][0]
        assert g["table"] == "customers"
        assert g["columns"] == []

    def test_columns_of_one_table_merge_into_one_grounding(self) -> None:
        """Four columns of one table describe one place, not four."""
        ents, _ = go.normalise(
            [{"label": "Customer",
              "grounding": ["sales.customers.id", "sales.customers.name"]}],
            [],
        )
        assert len(ents[0]["grounding"]) == 1
        assert ents[0]["grounding"][0]["columns"] == ["id", "name"]

    def test_a_declared_join_is_marked_declared(self) -> None:
        """A foreign key is a fact; an inferred join is a suggestion.

        A context layer that marked them alike would make every relationship
        equally trustworthy, which is to say equally untrustworthy.
        """
        _, rels = go.normalise(
            [{"label": "Customer"}, {"label": "Order"}],
            [
                {"label": "places", "from": "Customer", "to": "Order",
                 "join": {"left": "orders.customer_id", "right": "customers.id"}},
                {"label": "mentions", "from": "Customer", "to": "Order"},
            ],
        )
        by_key = {r["key"]: r for r in rels}
        assert by_key["PLACES"]["origin"] == "declared"
        assert by_key["PLACES"]["join"]["left"] == "orders.customer_id"
        assert by_key["MENTIONS"]["origin"] == "inferred"
        assert by_key["MENTIONS"]["join"] is None


class TestValidation:
    """Every refusal here is one the build would otherwise discover too late."""

    def test_a_relationship_cannot_point_at_an_undefined_entity(self) -> None:
        ents, rels = go.normalise(
            [{"label": "Customer"}],
            [{"label": "places", "from": "Customer", "to": "Order"}],
        )
        problems = go.validate(ents, rels)
        assert problems and "Order" in problems[0]

    def test_an_unsafe_key_is_refused(self) -> None:
        problems = go.validate([{"key": "bad key;DROP", "label": "X"}], [])
        assert any("Neo4j label" in p for p in problems)

    def test_every_problem_is_reported_not_just_the_first(self) -> None:
        """An editor that reports one error per save makes fixing five a
        five-round-trip exercise."""
        problems = go.validate(
            [{"key": "1bad", "label": "A"}, {"key": "2bad", "label": "B"}], []
        )
        assert len(problems) >= 2

    def test_an_empty_ontology_is_refused(self) -> None:
        assert go.validate([], []) != []


class TestModelOutput:
    """Models fence JSON, and refusing a good answer for that is our failure."""

    @pytest.mark.parametrize(
        "raw",
        [
            '{"entities":[]}',
            '```json\n{"entities":[]}\n```',
            'Here is the schema:\n{"entities":[]}\nHope that helps.',
        ],
    )
    def test_json_is_recovered_from_however_it_was_wrapped(self, raw: str) -> None:
        assert go.parse_model_json(raw) == {"entities": []}

    def test_genuinely_broken_output_is_refused_with_the_text(self) -> None:
        """A refusal must carry what came back, or nobody can debug the prompt."""
        with pytest.raises(go.OntologyError) as exc:
            go.parse_model_json("I cannot help with that.")
        assert exc.value.problems
