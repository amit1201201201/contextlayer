"""Re-point edges that were orphaned by supersede-and-insert.

`write_concept` supersedes a concept and inserts a replacement with a NEW ID at
the same path. Until the fix that accompanies this migration, nothing moved the
edges: every relationship written against the old row was left pointing at a
retired revision, and every reader — the exporter, the OKF projection, the graph
route — joins `recorded_to IS NULL` on both endpoints.

So those edges did not come back broken. They came back ABSENT.

Measured on the reference deployment before this ran:

    a freshly generated product     0 of   8 edges reachable
    a product built over weeks    108 of 140 reachable

The first reported "17 concepts and **0 relationships**" while eight accepted
`joins_via` rows — every join the extractor had found from real declared foreign
keys — sat in the table pointing at revisions retired 2.5 minutes later in the
same run.

WHAT THIS DOES
--------------
Walks `superseded_by_id` to the LIVE revision at each path and moves live edges
onto it. Only live edges: a retired edge is history, true of the revision it
names, and rewriting it would falsify what the ledger says was asserted.

The chain is followed transitively — a concept rewritten four times leaves three
retired rows, and an edge on the first must reach the fourth, not the second.

COLLISIONS
----------
`uq_helix_edges_natural` covers (org, lake, product, from, to, type,
effective_from). Where two edges would land on the same tuple the older is
retired instead, because they assert the same thing about the same pair. In
practice extracted joins carry `effective_from IS NULL`, which Postgres treats
as distinct, so two different foreign keys between the same tables both survive
— which is correct.

Not reversible in a meaningful sense: the down path is a no-op, because the
"before" state is edges pointing at retired rows, and deliberately restoring
that would re-break every bundle.
"""
from alembic import op

revision = "0050_repoint_orphaned_edges"
down_revision = "0049_authoring_narration"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # The live revision for every retired concept, followed transitively through
    # `superseded_by_id`. `UNION` (not UNION ALL) terminates the walk if data
    # ever contains a cycle — one would otherwise spin here forever during a
    # deploy, which is the worst place to discover it.
    op.execute(
        """
        WITH RECURSIVE chain AS (
            SELECT c.org_id, c.id AS old_id, c.superseded_by_id AS next_id
              FROM helix_concepts c
             WHERE c.recorded_to IS NOT NULL
               AND c.superseded_by_id IS NOT NULL
            UNION
            SELECT ch.org_id, ch.old_id, n.superseded_by_id
              FROM chain ch
              JOIN helix_concepts n
                ON n.id = ch.next_id AND n.org_id = ch.org_id
             WHERE n.recorded_to IS NOT NULL
               AND n.superseded_by_id IS NOT NULL
        ),
        live AS (
            SELECT ch.org_id, ch.old_id, ch.next_id AS live_id
              FROM chain ch
              JOIN helix_concepts c
                ON c.id = ch.next_id AND c.org_id = ch.org_id
             WHERE c.recorded_to IS NULL
        )
        UPDATE helix_edges e
           SET recorded_to = now()
          FROM live l
         WHERE e.org_id = l.org_id
           AND e.from_concept_id = l.old_id
           AND e.recorded_to IS NULL
           AND EXISTS (
                 SELECT 1 FROM helix_edges d
                  WHERE d.org_id = e.org_id
                    AND d.lake_id = e.lake_id
                    AND d.product_id IS NOT DISTINCT FROM e.product_id
                    AND d.edge_type_id = e.edge_type_id
                    AND d.effective_from IS NOT DISTINCT FROM e.effective_from
                    AND d.recorded_to IS NULL
                    AND d.id <> e.id
                    AND d.from_concept_id = l.live_id
                    AND d.to_concept_id = e.to_concept_id
           )
        """
    )
    _move("from_concept_id")
    _move("to_concept_id")


def _move(column: str) -> None:
    op.execute(
        f"""
        WITH RECURSIVE chain AS (
            SELECT c.org_id, c.id AS old_id, c.superseded_by_id AS next_id
              FROM helix_concepts c
             WHERE c.recorded_to IS NOT NULL
               AND c.superseded_by_id IS NOT NULL
            UNION
            SELECT ch.org_id, ch.old_id, n.superseded_by_id
              FROM chain ch
              JOIN helix_concepts n
                ON n.id = ch.next_id AND n.org_id = ch.org_id
             WHERE n.recorded_to IS NOT NULL
               AND n.superseded_by_id IS NOT NULL
        ),
        live AS (
            SELECT ch.org_id, ch.old_id, ch.next_id AS live_id
              FROM chain ch
              JOIN helix_concepts c
                ON c.id = ch.next_id AND c.org_id = ch.org_id
             WHERE c.recorded_to IS NULL
        )
        UPDATE helix_edges e
           SET {column} = l.live_id, updated_at = now()
          FROM live l
         WHERE e.org_id = l.org_id
           AND e.{column} = l.old_id
           AND e.recorded_to IS NULL
        """
    )


def downgrade() -> None:
    """Deliberately a no-op.

    The state before this migration is edges pointing at retired revisions,
    which is the defect. Restoring it would re-break every bundle and every
    graph, so there is nothing here worth being able to undo.
    """
