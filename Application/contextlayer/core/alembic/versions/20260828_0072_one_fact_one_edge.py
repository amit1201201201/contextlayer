"""The natural-key index on `helix_edges` has never once fired.

`uq_helix_edges_natural` covers
`(org_id, lake_id, product_id, from_concept_id, to_concept_id, edge_type_id,
effective_from)` and `write_edge` inserts with `ON CONFLICT DO NOTHING`, so on
paper one fact can only be stated once.

**`effective_from` is NULL on all 10,215 rows.** In PostgreSQL two NULLs are not
equal for uniqueness, so no two rows have ever collided in this index and the
`ON CONFLICT` clause has never had a conflict to swallow. `product_id` is
nullable too and NULL on 16 rows, so the same hole exists a second time.

What that produced on the reference organisation: **3,334 duplicate edges out of
10,215 — a third of the graph.** Not stale versions; live, current rows, each a
verbatim copy. Every re-run of a build added another copy of every edge it drew,
so the Semantic Model showed `Payslip Line part_of Payslip` six times, and any
consumer counting relationships counted a number that grew with how often
somebody had pressed build.

This is the same failure family as a CHECK constraint that a NULL satisfies: the
constraint is present, correct-looking, and inert. A uniqueness rule whose key
contains a nullable column is only a rule for the rows that happen to fill it.

Domain-neutral by construction -- it constrains the shape of the edge table, and
knows nothing about what any edge means.

Revision ID: 0072_one_fact_one_edge

KEPT UNDER 32 CHARACTERS -- `alembic_version_helix.version_num` is varchar(32).
Revises: 0071_a_minted_verb_is_live
"""

from __future__ import annotations

from alembic import op

revision = "0072_one_fact_one_edge"
down_revision = "0071_a_minted_verb_is_live"
branch_labels = None
depends_on = None

TABLE = "helix_edges"
INDEX = "uq_helix_edges_natural"

#: The natural key, with every nullable member folded to a sentinel. Written
#: once and reused for the de-duplication and the index so the two cannot drift
#: -- a cleanup that groups by one key and an index that enforces another leaves
#: rows the index will reject the moment anything touches them.
KEY = (
    "org_id, lake_id, COALESCE(product_id, '00000000-0000-0000-0000-000000000000'::uuid), "
    "from_concept_id, to_concept_id, edge_type_id, "
    "COALESCE(effective_from, DATE '-infinity')"
)


def upgrade() -> None:
    # ---- 1 · CHOOSE ONE SURVIVOR PER FACT --------------------------------- #
    #
    # A version pin wins. `helix_product_version_edges` names edge ids, and a
    # frozen version is a record of what was served -- deleting an edge it
    # points at would rewrite history to tidy the present. Among unpinned
    # copies the earliest wins, so the surviving row keeps the original
    # `recorded_from` and the audit trail still says when the fact was first
    # asserted rather than when the duplicate was made.
    op.execute(
        f"""
        CREATE TEMP TABLE _edge_survivor ON COMMIT DROP AS
        SELECT id,
               first_value(id) OVER w AS keep_id,
               row_number()    OVER w AS rn
          FROM {TABLE}
        WINDOW w AS (
            PARTITION BY {KEY}
            ORDER BY (EXISTS (SELECT 1 FROM helix_product_version_edges v
                               WHERE v.edge_id = {TABLE}.id)) DESC,
                     recorded_from ASC,
                     id ASC
        )
        """
    )

    # ---- 2 · MOVE THE PINS ONTO THE SURVIVOR ------------------------------ #
    #
    # In this order: drop the pins that would collide first, then re-point the
    # rest. `(version_id, edge_id)` is the primary key of that table, so a
    # version pinning two copies of one fact cannot be re-pointed twice -- and
    # the second update would abort the migration rather than skip a row.
    op.execute(
        f"""
        DELETE FROM helix_product_version_edges v
         USING _edge_survivor s
         WHERE v.edge_id = s.id
           AND s.rn > 1
           AND EXISTS (SELECT 1 FROM helix_product_version_edges w
                        WHERE w.version_id = v.version_id
                          AND w.edge_id = s.keep_id)
        """
    )
    op.execute(
        f"""
        UPDATE helix_product_version_edges v
           SET edge_id = s.keep_id
          FROM _edge_survivor s
         WHERE v.edge_id = s.id AND s.rn > 1
        """
    )

    # ---- 3 · COLLAPSE ----------------------------------------------------- #
    op.execute(
        f"DELETE FROM {TABLE} WHERE id IN (SELECT id FROM _edge_survivor WHERE rn > 1)"
    )

    # ---- 4 · A KEY THAT CANNOT BE DEFEATED BY A NULL ---------------------- #
    #
    # DROP CONSTRAINT, not DROP INDEX. The old key is a UNIQUE *constraint*, and
    # its index belongs to it -- `DROP INDEX` on it fails with
    # "cannot drop index ... because constraint ... requires it".
    #
    # What replaces it is a plain unique INDEX, and it has to be: a constraint
    # cannot hold an expression, and folding the nullable members is the whole
    # point. `ON CONFLICT DO NOTHING` conflicts on a unique index exactly as it
    # does on a constraint, so `write_edge` is unchanged.
    op.execute(f"ALTER TABLE {TABLE} DROP CONSTRAINT IF EXISTS {INDEX}")
    op.execute(f"DROP INDEX IF EXISTS {INDEX}")
    op.execute(f"CREATE UNIQUE INDEX {INDEX} ON {TABLE} ({KEY})")

    op.execute("SELECT helix_reconcile_grants()")


def downgrade() -> None:
    # The deleted duplicates are NOT restored. They carried no information the
    # survivor does not carry, and inventing rows to satisfy a downgrade would
    # put facts back that were never separately true.
    op.execute(f"DROP INDEX IF EXISTS {INDEX}")
    op.execute(
        f"ALTER TABLE {TABLE} ADD CONSTRAINT {INDEX} UNIQUE "
        "(org_id, lake_id, product_id, from_concept_id, to_concept_id, "
        " edge_type_id, effective_from)"
    )
    op.execute("SELECT helix_reconcile_grants()")
