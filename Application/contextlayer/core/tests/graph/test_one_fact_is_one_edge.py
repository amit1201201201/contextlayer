"""A NULL in a unique key makes the key inert.

`uq_helix_edges_natural` covers the edge's natural key and `write_edge` inserts
with `ON CONFLICT DO NOTHING`, so on paper one fact can only be stated once.
`effective_from` was NULL on ALL 10,215 rows, and in PostgreSQL two NULLs are
not equal for uniqueness -- so no two rows ever collided and the `ON CONFLICT`
had nothing to swallow. 3,334 of those rows were duplicates: a third of the
graph, all of it live, none of it stale versions.

The visible symptom was the Semantic Model listing `Payslip Line part_of
Payslip` six times, and a relationship count that grew with how often somebody
had pressed build.

Nothing here mentions a domain. The invariant is about the shape of an edge.
"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text as T

pytestmark = pytest.mark.graph


def test_the_natural_key_index_folds_every_nullable_member(scoped_session):
    """Every nullable column in the key must be COALESCEd in the index.

    Reading the index definition rather than the migration, because what
    protects the table is the index that is actually on it.
    """
    ddl = scoped_session.session.execute(
        T("SELECT indexdef FROM pg_indexes WHERE indexname = 'uq_helix_edges_natural'")
    ).scalar()
    if ddl is None:
        pytest.skip("index absent; migration 0072 has not run on this database")

    nullable = {
        str(c) for (c,) in scoped_session.session.execute(
            T(
                """
                SELECT column_name FROM information_schema.columns
                 WHERE table_name = 'helix_edges' AND is_nullable = 'YES'
                   AND column_name IN ('product_id', 'effective_from')
                """
            )
        ).all()
    }
    for col in nullable:
        assert f"COALESCE({col}" in ddl.replace("coalesce(", "COALESCE("), (
            f"`{col}` is nullable and appears raw in the unique key. Two NULLs "
            f"are not equal, so the index cannot fire on any row where it is "
            f"unset -- which is how 3,334 duplicate edges were written."
        )


def test_no_duplicate_facts_remain(scoped_session):
    """The property, over whatever this database holds."""
    dupes = scoped_session.session.execute(
        T(
            """
            SELECT count(*) FROM (
              SELECT 1 FROM helix_edges
               GROUP BY org_id, lake_id,
                        COALESCE(product_id, '00000000-0000-0000-0000-000000000000'::uuid),
                        from_concept_id, to_concept_id, edge_type_id,
                        COALESCE(effective_from, DATE '-infinity')
              HAVING count(*) > 1
            ) x
            """
        )
    ).scalar()
    assert dupes == 0, f"{dupes} facts are stated by more than one edge row"


def test_writing_the_same_edge_twice_yields_one_row(scoped_session):
    """The end-to-end guarantee, exercised through the real write path.

    `ON CONFLICT DO NOTHING` was already in `write_edge`; what was missing was a
    conflict for it to catch. This asserts the second write is absorbed rather
    than that the code contains a clause.
    """
    from app import ledger
    from app.graph import repository

    row = scoped_session.session.execute(
        T(
            """
            -- SAME PRODUCT, both ends. `write_edge` refuses an edge that
            -- crosses a product boundary, and picking "any other concept in
            -- the lake" hit that refusal rather than the behaviour under test.
            SELECT c.lake_id, c.id AS a,
                   (SELECT id FROM helix_concepts o
                     WHERE o.org_id = c.org_id AND o.lake_id = c.lake_id
                       AND o.product_id IS NOT DISTINCT FROM c.product_id
                       AND o.id <> c.id AND o.recorded_to IS NULL LIMIT 1) AS b
              FROM helix_concepts c
             WHERE c.org_id = helix_current_org() AND c.recorded_to IS NULL
               AND c.product_id IS NOT NULL
             LIMIT 1
            """
        )
    ).mappings().first()
    if row is None or row["b"] is None:
        pytest.skip("need two concepts in one lake to draw an edge between")

    actor = ledger.Actor.user(uuid.uuid4())
    sp = scoped_session.session.begin_nested()
    try:
        for _ in range(2):
            repository.write_edge(
                scoped_session, lake_id=row["lake_id"], from_id=row["a"],
                to_id=row["b"], edge_type="relates_to", actor=actor,
                provenance="inferred", inferred_by_rule="test:idempotency",
                record_ledger=False,
            )
        n = scoped_session.session.execute(
            T(
                """
                SELECT count(*) FROM helix_edges
                 WHERE org_id = helix_current_org() AND from_concept_id = :a
                   AND to_concept_id = :b
                """
            ),
            {"a": row["a"], "b": row["b"]},
        ).scalar()
        assert n == 1, f"writing one fact twice produced {n} rows"
    finally:
        sp.rollback()
