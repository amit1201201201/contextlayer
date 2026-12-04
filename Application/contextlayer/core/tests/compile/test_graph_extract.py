"""Extracting records under a frozen ontology.

This module decides three things that nothing downstream can undo.

**Identity.** `name_key` decides whether two mentions are one node. Too eager
and two real companies fuse into one — unrecoverable, because the graph no
longer records that there were ever two. Too lax and one company arrives as
four nodes, which a person can at least see and settle. The asymmetry is the
whole design, and these tests pin the line it draws.

**The schema is a constraint, not a suggestion.** A frozen ontology is what a
human agreed the graph may assert. A model that answers with a type nobody
declared, or an edge between the wrong pair, is not making a near miss — and
keeping it would mean the freeze bought nothing.

**Records are values, not structure.** A property that is not a scalar cannot be
a Neo4j property, and discovering that at write time fails a whole batch of
model calls that were otherwise fine.
"""

from __future__ import annotations

import json

from app.graph.graph_build import (
    BATCH_CHARS,
    MAX_BATCHES,
    _batches,
    _extract_batch,
    name_key,
)


class TestIdentity:
    def test_case_and_punctuation_do_not_split_one_entity(self) -> None:
        assert name_key("Apex Analytics") == name_key("APEX Analytics")
        assert name_key("Apex Analytics") == name_key("Apex Analytics.")
        assert name_key("  Apex Analytics  ") == name_key("Apex Analytics")

    def test_accents_fold(self) -> None:
        """A name written with and without its accents is one company."""
        assert name_key("Zoë Ltd") == name_key("Zoe Ltd")

    def test_a_qualifier_keeps_two_entities_apart(self) -> None:
        """`Apex Analytics India` may genuinely be a different company.

        Fusing two real entities is unrecoverable; leaving two visible is
        something a person can settle. So the tie goes to keeping them apart.
        """
        assert name_key("Apex Analytics") != name_key("Apex Analytics India")

    def test_a_title_does_not_change_identity(self) -> None:
        """Only via the type+key pair — `Dr.` normalises to a leading token, so
        these are deliberately NOT equal. The merge loop handles the display
        name instead, which is why this asymmetry is safe."""
        assert name_key("Dr. Meera Sharma") == name_key("dr meera sharma")

    def test_an_empty_or_punctuation_only_name_has_no_identity(self) -> None:
        """Falsy, so the caller skips it. A node keyed on "" would collect
        every unnamed thing the model ever returned into one."""
        assert not name_key("")
        assert not name_key("   ")
        assert not name_key("---")

    def test_the_key_is_stable_across_calls(self) -> None:
        """Two builds of the same corpus must produce the same node, or a
        rebuild doubles the graph instead of replacing it."""
        assert name_key("GreenTech Manufacturing") == name_key("GreenTech Manufacturing")


class TestBatching:
    def _p(self, n: int, chars: int) -> list[dict]:
        return [{"id": f"p{i}", "text": "x" * chars} for i in range(n)]

    def test_small_corpora_cost_one_call(self) -> None:
        """The property the sample corpus relies on: under the budget is one
        model call, which is what keeps a test run inside a free-tier quota."""
        batches, truncated = _batches(self._p(6, 400))
        assert len(batches) == 1
        assert not truncated

    def test_a_batch_stays_within_the_budget(self) -> None:
        batches, _ = _batches(self._p(20, 1_000))
        for b in batches:
            assert sum(len(p["text"]) for p in b) <= BATCH_CHARS

    def test_a_passage_is_never_split_across_calls(self) -> None:
        """A passage is the unit a citation points at. Half in one call and
        half in another produces two entities that trace back to neither."""
        passages = self._p(9, 2_000)
        batches, _ = _batches(passages)
        seen = [p["id"] for b in batches for p in b]
        assert sorted(seen) == sorted(p["id"] for p in passages)
        assert len(seen) == len(set(seen)), "a passage appeared in two batches"

    def test_every_passage_reaches_a_batch(self) -> None:
        """A corpus silently losing its last passage is a graph missing
        whatever only that passage said."""
        passages = self._p(37, 500)
        batches, _ = _batches(passages)
        assert sum(len(b) for b in batches) == 37

    def test_one_oversized_passage_still_gets_read(self) -> None:
        """It cannot be split, so it travels alone rather than being dropped."""
        batches, _ = _batches([{"id": "big", "text": "x" * (BATCH_CHARS * 3)}])
        assert [p["id"] for b in batches for p in b] == ["big"]

    def test_a_runaway_corpus_reports_truncation(self) -> None:
        """Reported, never silent: a partial graph nobody was told about is
        worse than a smaller one they were."""
        batches, truncated = _batches(self._p(MAX_BATCHES + 40, BATCH_CHARS))
        assert truncated is True
        assert len(batches) == MAX_BATCHES

    def test_no_passages_is_no_calls(self) -> None:
        batches, truncated = _batches([])
        assert batches == [] and not truncated


# --------------------------------------------------------------------------- #
#  The frozen ontology, enforced against whatever the model actually returns
# --------------------------------------------------------------------------- #

BATCH = [{"id": "p1", "text": "Apex Analytics partnered with GreenTech Manufacturing."}]
ENTITIES = {"Company", "Person"}
RELS = {"PARTNERED_WITH": ("Company", "Company"), "WORKS_AT": ("Person", "Company")}


def _run(payload: dict):
    """Drive one extraction with a model that returns exactly `payload`."""
    return _extract_batch(
        lambda _prompt: json.dumps(payload),
        batch=BATCH,
        entities_text="Company, Person",
        relationships_text="PARTNERED_WITH, WORKS_AT",
        allowed_entities=ENTITIES,
        allowed_rels=RELS,
    )


class TestTheSchemaIsAConstraint:
    def test_a_type_nobody_declared_is_dropped(self) -> None:
        """A model told to use two types will occasionally return a third.

        Keeping it would put a type in the graph nobody agreed to, that the
        next build very likely would not produce again — so the graph's own
        vocabulary would drift between runs of the same frozen ontology.
        """
        found, _ = _run({"entities": [
            {"type": "Company", "name": "Apex Analytics"},
            {"type": "Spaceship", "name": "Serenity"},
        ]})
        assert [e["entity_type"] for e in found.values()] == ["Company"]

    def test_an_edge_between_the_wrong_pair_is_dropped(self) -> None:
        """`WORKS_AT` is Person -> Company. A Company -> Company instance of it
        is the model ignoring the schema, and keeping it would make the freeze
        a suggestion."""
        found, rels = _run({
            "entities": [
                {"type": "Company", "name": "Apex Analytics"},
                {"type": "Company", "name": "GreenTech Manufacturing"},
            ],
            "relationships": [{
                "type": "WORKS_AT",
                "from_type": "Company", "from_name": "Apex Analytics",
                "to_type": "Company", "to_name": "GreenTech Manufacturing",
            }],
        })
        assert len(found) == 2
        assert rels == []

    def test_a_declared_edge_between_the_right_pair_survives(self) -> None:
        _, rels = _run({
            "entities": [
                {"type": "Company", "name": "Apex Analytics"},
                {"type": "Company", "name": "GreenTech Manufacturing"},
            ],
            "relationships": [{
                "type": "PARTNERED_WITH",
                "from_type": "Company", "from_name": "Apex Analytics",
                "to_type": "Company", "to_name": "GreenTech Manufacturing",
            }],
        })
        assert len(rels) == 1
        assert rels[0]["rel_type"] == "PARTNERED_WITH"

    def test_an_edge_to_an_entity_that_was_not_extracted_is_dropped(self) -> None:
        """A dangling endpoint would be an arrow into a node that does not
        exist — unwalkable, and a lie about what the text said."""
        _, rels = _run({
            "entities": [{"type": "Company", "name": "Apex Analytics"}],
            "relationships": [{
                "type": "PARTNERED_WITH",
                "from_type": "Company", "from_name": "Apex Analytics",
                "to_type": "Company", "to_name": "Never Mentioned Ltd",
            }],
        })
        assert rels == []


class TestRecordsAreValues:
    def test_a_nested_property_is_dropped_not_carried(self) -> None:
        """Neo4j cannot store an object as a property.

        Carried through, it fails at WRITE time — after every model call in the
        batch has already been paid for, and with an error that names Cypher
        rather than the model that produced it.
        """
        found, _ = _run({"entities": [{
            "type": "Company", "name": "Apex Analytics",
            "properties": {"hq": "Bengaluru", "board": {"chair": "someone"}},
        }]})
        props = next(iter(found.values()))["properties"]
        assert props == {"hq": "Bengaluru"}

    def test_scalars_of_every_kind_survive(self) -> None:
        found, _ = _run({"entities": [{
            "type": "Company", "name": "Apex Analytics",
            "properties": {"staff": 240, "public": True, "score": 4.5, "hq": "Pune"},
        }]})
        assert next(iter(found.values()))["properties"] == {
            "staff": 240, "public": True, "score": 4.5, "hq": "Pune",
        }

    def test_two_mentions_of_one_entity_become_one_node(self) -> None:
        """The point of `name_key`, at the level that actually uses it."""
        found, _ = _run({"entities": [
            {"type": "Company", "name": "Apex Analytics"},
            {"type": "Company", "name": "APEX Analytics."},
        ]})
        assert len(found) == 1
        assert next(iter(found.values()))["mentions"] == 2

    def test_the_same_name_under_two_types_stays_two_nodes(self) -> None:
        """Identity is type + key. A person and a company that share a name are
        not the same thing, and merging them would be unrecoverable."""
        found, _ = _run({"entities": [
            {"type": "Company", "name": "Morgan"},
            {"type": "Person", "name": "Morgan"},
        ]})
        assert len(found) == 2


class TestMalformedOutput:
    def test_a_nameless_entity_is_skipped(self) -> None:
        found, _ = _run({"entities": [
            {"type": "Company", "name": "   "},
            {"type": "Company", "name": "Apex Analytics"},
        ]})
        assert len(found) == 1

    def test_junk_in_the_lists_does_not_abort_the_batch(self) -> None:
        """One malformed item must not discard the passages that parsed."""
        found, rels = _run({
            "entities": ["not a dict", {"type": "Company", "name": "Apex Analytics"}],
            "relationships": ["also not a dict"],
        })
        assert len(found) == 1 and rels == []

    def test_missing_keys_are_an_empty_result_not_a_crash(self) -> None:
        found, rels = _run({})
        assert found == {} and rels == []
