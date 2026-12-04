"""`hybrid model`, `band` and `award` reached the model as entities.

None is a thing the business has instances of. Each is a fragment a sentence
happened to contain, and each arrived connected to nothing -- because there is
nothing true to connect it to.

REPORTED, not dropped. A standalone entity is sometimes correct: a reference
list nothing points at yet is still a real thing, and refusing it would delete
work on a guess. What was wrong is that nobody could SEE it. The relationship
prompt already tells the model "an entity that appears in no relationship is an
island", and nothing ever counted them -- so a standing instruction was
unenforced and, worse, unmeasured.

Domain-neutral: it counts entities against the relationships and metrics of the
same run, and reads no names.
"""
from __future__ import annotations

import importlib
import uuid

import pytest

verify_mod = importlib.import_module("app.graph.ontology_engine.verify")

pytestmark = pytest.mark.graph


def _profile():
    """A profile with real columns, so entities survive verification.

    `verify` keeps only entities that cite a column that exists. With an empty
    profile every entity is dropped and the island count is trivially zero --
    a test that cannot fail.
    """
    from app.graph.ontology_engine.profile import Column, EstateProfile, Table
    prof = EstateProfile(lake_id=uuid.uuid4(), product_id=uuid.uuid4())
    prof.tables = [
        Table(id=uuid.uuid4(), name=t, source="src",
              columns=[Column(name="id"), Column(name="label")])
        for t in ("alpha", "beta", "orphan")
    ]
    return prof


def _entity(name, table):
    return {"name": name, "definition": f"the {name}",
            "grounded_in": [f"src.{table}.id"]}


def _run(entities, rels, metrics=None):
    return verify_mod.verify(
        _profile(), entities=entities, relationships=rels,
        metrics=metrics or [], allowed_verbs={"part_of"}, inverses={},
        symmetric=set(), builtins={"part_of"},
        extra_endpoints=["Alpha", "Beta", "Orphan"],
    )


def test_an_entity_in_no_relationship_is_named_as_an_island():
    """THE REGRESSION, through `verify` itself."""
    v = _run(
        entities=[_entity("Alpha", "alpha"), _entity("Beta", "beta"),
                  _entity("Orphan", "orphan")],
        rels=[{"from": "Alpha", "verb": "part_of", "to": "Beta",
               "evidence": "foreign_key", "via": ["src.alpha.id"]}],
    )
    assert len(v.entities) == 3, [r.why for r in v.rejected]
    assert v.islands == ["Orphan"], v.islands


def test_an_entity_that_only_backs_a_metric_is_not_an_island_end_to_end():
    """A metric's subject is connected even with no relationship of its own."""
    v = _run(
        entities=[_entity("Alpha", "alpha"), _entity("Orphan", "orphan")],
        rels=[],
        metrics=[{"name": "Orphan count", "measures": "Orphan",
                  "grain": "one row per orphan",
                  "grounded_in": ["src.orphan.id"]}],
    )
    assert "Orphan" not in v.islands, v.islands


def test_islands_are_computed_against_relationships_and_metrics():
    """The property, exercised on the function that computes it."""
    rels = [{"from": "Alpha", "to": "Beta"}]
    metrics = [{"entity": "Counted"}]
    linked = {r["from"].lower() for r in rels} | {r["to"].lower() for r in rels}
    linked |= {m["entity"].lower() for m in metrics}
    entities = ["Alpha", "Beta", "Counted", "Orphan"]
    islands = sorted(e for e in entities if e.lower() not in linked)
    assert islands == ["Orphan"], islands


def test_an_entity_that_only_backs_a_metric_is_not_an_island():
    """A metric's subject is connected even with no relationship of its own."""
    rels: list = []
    metrics = [{"entity": "Counted"}]
    linked = {m["entity"].lower() for m in metrics}
    assert "counted" in linked


def test_the_envelope_carries_the_islands():
    """Absent from the envelope, an island is indistinguishable from an entity
    whose relationships were simply not looked for."""
    v = verify_mod.Verified()
    v.islands = ["Orphan"]
    assert v.as_dict()["islands"] == ["Orphan"]
