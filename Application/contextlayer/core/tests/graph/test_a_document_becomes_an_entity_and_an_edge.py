"""A document-derived entity and a document-stated relationship reach the graph.

This is the test that should have existed before the feature was called done.
The pieces were each unit-tested — the document contract accepts a relationship
kind, `verify` passes a passage-evidenced triple, the relationship pass runs
after the document pass — and none of that proves the thing anybody cares
about: that a fact stated only in a policy ends up as a concept and an edge you
can query.

It did not. On the reference product, after all those parts were in place, the
graph held ZERO entity-to-entity edges and ZERO entities without a column
binding, because the only build that had ever run used the previous code. Green
unit tests over a path that has never executed is exactly the shape of "done"
that is not done.

So this runs the real `accept` against a real database and asserts the two rows
that matter:

  · an entity the SCHEMA cannot evidence — `Salary Band` is in no table —
    is written as a concept;
  · `Pay Grade determines Salary Band`, evidenced by a passage rather than a
    column, is written as an edge between them.
"""
from __future__ import annotations

import importlib
import uuid

import pytest
from sqlalchemy import text as T

pytestmark = pytest.mark.graph

engine = importlib.import_module("app.graph.ontology_engine.engine")
registry_seed = importlib.import_module("app.graph.registry_seed")
ledger = importlib.import_module("app.ledger")


@pytest.fixture()
def product(scoped_session):
    """A product with a lake, and the registry seeded so `determines` can exist."""
    registry_seed.ensure_registry(scoped_session)
    lake = scoped_session.session.execute(
        T("SELECT id FROM helix_lakes WHERE org_id = :o LIMIT 1"),
        {"o": scoped_session.org_id},
    ).scalar()
    workspace = scoped_session.session.execute(
        T("SELECT workspace_id FROM helix_context_products WHERE org_id = :o LIMIT 1"),
        {"o": scoped_session.org_id},
    ).scalar()
    if not (lake and workspace):
        pytest.skip("this database has no lake or workspace")

    pid = uuid.uuid4()
    scoped_session.session.execute(
        T("INSERT INTO helix_context_products "
          "  (id, org_id, lake_id, workspace_id, key, name, owns_meaning_layer, created_at) "
          "VALUES (:id, :o, :l, :w, :k, :n, true, now())"),
        {"id": pid, "o": scoped_session.org_id, "l": lake, "w": workspace,
         "k": f"docedge_{pid.hex[:8]}", "n": f"docedge-{pid.hex[:8]}"},
    )
    return lake, pid


def _accept(scoped, lake, pid):
    """The real accept path, with a pack shaped like one the engine produces.

    `Pay Grade` binds a column; `Salary Band` binds NOTHING, which is what makes
    it document-derived — the schema has no table for it and never will. The
    relationship between them cites a passage rather than a column.
    """
    return engine.accept(
        scoped,
        lake_id=lake,
        product_id=pid,
        entities=[
            {"name": "Pay Grade", "definition": "a band of seniority",
             "grounded_in": ["db.pay_grades.grade_code"], "attributes": []},
            # NO `grounded_in`. This is the half a schema cannot give you.
            {"name": "Salary Band", "definition": "the pay range a grade carries",
             "grounded_in": [], "attributes": []},
        ],
        relationships=[
            {"from": "Pay Grade", "verb": "determines", "to": "Salary Band",
             "evidence": "passage", "via": ["p1"],
             "quote": "Each grade carries a salary band, reviewed annually.",
             "why": "the compensation policy states it"},
        ],
        metrics=[],
        glossary=[],
        rules=[],
        predicates=[
            {"verb": "determines", "label": "determines", "inverse_label": "determined by",
             "cardinality": "one_to_many", "from_type": "Entity", "to_type": "Entity",
             "why": "a grade fixes the band", "family": "domain"},
        ],
        principal_user_id=scoped.principal.user_id,
    )


def test_a_document_only_entity_is_written(scoped_session, product):
    """`Salary Band` is in no table. If a concept can only exist when a column
    evidences it, every fact a policy states alone is unreachable."""
    lake, pid = product
    _accept(scoped_session, lake, pid)

    titles = {
        r.title
        for r in scoped_session.session.execute(
            T("SELECT c.title FROM helix_concepts c "
              "  JOIN helix_node_type_registry nt ON nt.id = c.node_type_id "
              " WHERE c.product_id = :p AND c.recorded_to IS NULL AND nt.key = 'Entity'"),
            {"p": pid},
        ).all()
    }
    assert "Salary Band" in titles, f"the document-derived entity was dropped: {titles}"
    assert "Pay Grade" in titles


def test_the_passage_evidenced_relationship_becomes_an_edge(scoped_session, product):
    """The whole point. An edge between two entities, justified by a sentence."""
    lake, pid = product
    _accept(scoped_session, lake, pid)

    rows = scoped_session.session.execute(
        T("SELECT et.key AS verb, cf.title AS frm, ct.title AS too, "
          "       e.properties->>'evidence' AS evidence, e.properties->>'quote' AS quote "
          "  FROM helix_edges e "
          "  JOIN helix_edge_type_registry et ON et.id = e.edge_type_id "
          "  JOIN helix_concepts cf ON cf.id = e.from_concept_id "
          "  JOIN helix_concepts ct ON ct.id = e.to_concept_id "
          " WHERE e.product_id = :p AND e.recorded_to IS NULL AND et.key = 'determines'"),
        {"p": pid},
    ).all()

    assert rows, "no `determines` edge was written at all"
    r = rows[0]
    assert (r.frm, r.too) == ("Pay Grade", "Salary Band")
    assert r.evidence == "passage", (
        "the edge lost the fact that a document, not a column, justified it"
    )
    assert r.quote and "salary band" in r.quote.lower(), (
        "the sentence that justifies the edge was not carried onto it"
    )


def test_the_verb_is_registered_and_is_live(scoped_session, product):
    """`determines` is not a platform verb. Minting it is how the vocabulary
    grows, and it lands LIVE.

    This test asserted the opposite until 0071. `0070_verbs_await_approval`
    withheld a minted verb until somebody approved it, which was a defensible
    call about a type system that cannot be retired -- but it shipped with no
    route, no screen and no way through: every row already marked `approved`
    carried `approved_by IS NULL`, grandfathered by that migration rather than
    decided by a person.

    So the gate only ever trapped. Twelve well-formed verbs -- `determines` and
    `works_under` and `reports_through` among them -- sat in `proposed` forever,
    absent from the next build's vocabulary, and that build expressed everything
    it could not name with the one thing always available: a builtin. Measured
    on HR Transform, ten relationships survived synthesis spelled `part_of`,
    every one. A graph that says only `part_of` has lost the distinctions the
    gate existed to protect.

    Duplicate control did not go with the gate. `verb_stem()` folds orthographic
    variants in both `shape()` and `register()`, automatically, every time --
    which is what stops `located_in` / `located_at` / `is_located_in` without
    asking anybody to notice.
    """
    lake, pid = product
    _accept(scoped_session, lake, pid)

    row = scoped_session.session.execute(
        T("SELECT builtin, approval_state FROM helix_edge_type_registry "
          " WHERE org_id = :o AND key = 'determines'"),
        {"o": scoped_session.org_id},
    ).first()
    assert row is not None, "the verb the relationship needed was never registered"
    assert row.approval_state == "approved", (
        "a minted verb landed withheld; it would be invisible to the next build "
        "and that build would fall back on a builtin"
    )


def test_a_minted_verb_is_offered_to_the_next_build(scoped_session, product):
    """The consequence that actually matters, asserted end to end.

    Registration state is bookkeeping; being OFFERED is the behaviour. Pinning
    only the column would pass again the moment somebody re-filtered
    `_allowed_verbs`, which is precisely where the old gate did its damage.
    """
    from app.graph.ontology_engine.engine import _allowed_verbs

    lake, pid = product
    _accept(scoped_session, lake, pid)

    offered, _ = _allowed_verbs(scoped_session, lake_id=lake)
    keys = {s.split(" — ")[0].strip() for s in offered}
    assert "determines" in keys, (
        "a verb this lake minted and used is not in the vocabulary offered to "
        f"the next build; offered: {sorted(keys)}"
    )
