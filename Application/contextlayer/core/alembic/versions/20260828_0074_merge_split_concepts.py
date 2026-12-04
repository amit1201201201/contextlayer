"""Merge concepts that two writers split across two spellings of one slug.

`ontology_engine/engine` and `graph/document_authoring` slugged a title with a
HYPHEN; `build/accept` and `graph/compile_stages` with an UNDERSCORE. A path is
a concept's identity -- `write_concept` finds the existing row by path -- so the
same subject was written twice, once per spelling, with its edges divided
between the copies::

    entities/payslip-line   part_of   entities/payslip
    entities/payslip_line   part_of   entities/payslip

That is what listed one relationship twice on screen. Not a rendering fault: the
read layer de-duplicates by concept id, and there were genuinely two.

The writers now share `graph/naming.concept_slug`, so no new split can open.
This migration closes the ones already open.

WHICH COPY SURVIVES
-------------------
The underscore spelling, because that is what `concept_slug` now emits and the
alternative is renaming every future write to match history. Between two
candidates a version-pinned concept wins: `helix_product_version_concepts` is
ON DELETE RESTRICT, and a frozen version records what was served.

WHY EVERY REFERENCE IS RE-POINTED BEFORE ANYTHING IS DELETED
------------------------------------------------------------
Six of the eight foreign keys into `helix_concepts` are ON DELETE CASCADE,
including both ends of `helix_edges`. Deleting the loser first would silently
take its edges with it -- which is the opposite of a merge, and it would look
like it worked.

Domain-neutral: it reconciles rows by string identity and knows nothing about
what any concept means.

Revision ID: 0074_merge_split_concepts

KEPT UNDER 32 CHARACTERS -- `alembic_version_helix.version_num` is varchar(32).
Revises: 0073_a_join_is_its_columns
"""

from __future__ import annotations

from alembic import op

revision = "0074_merge_split_concepts"
down_revision = "0073_a_join_is_its_columns"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ---- 1 · PAIR THE SPLITS --------------------------------------------- #
    #
    # Grouped on the folder plus the separator-folded leaf, so only paths that
    # differ *by the separator alone* are paired. Two concepts that genuinely
    # have different names, or that sit in different folders, are left alone --
    # `rules/x` and `entities/x` are not the same concept and never were.
    op.execute(
        """
        CREATE TEMP TABLE _concept_merge ON COMMIT DROP AS
        WITH folded AS (
            SELECT c.id, c.org_id, c.product_id, c.path,
                   regexp_replace(c.path, '/[^/]*$', '')                     AS folder,
                   replace(regexp_replace(c.path, '^.*/', ''), '-', '_')     AS leaf_key,
                   (c.path LIKE '%\\_%')                                     AS is_underscore,
                   EXISTS (SELECT 1 FROM helix_product_version_concepts v
                            WHERE v.concept_id = c.id)                       AS pinned
              FROM helix_concepts c
             WHERE c.recorded_to IS NULL
        ),
        grouped AS (
            SELECT *,
                   first_value(id) OVER (
                       PARTITION BY org_id, product_id, folder, leaf_key
                       ORDER BY is_underscore DESC, pinned DESC, id ASC
                   ) AS keep_id,
                   count(*) OVER (
                       PARTITION BY org_id, product_id, folder, leaf_key
                   ) AS n
              FROM folded
        )
        SELECT id AS drop_id, keep_id, org_id FROM grouped
         WHERE n > 1 AND id <> keep_id
        """
    )

    # ---- 2 · RE-POINT EVERY REFERENCE ------------------------------------ #
    #
    # For each table: delete the rows that would collide with one the survivor
    # already has, then move the rest. The collision test is that table's own
    # unique key -- an UPDATE cannot ON CONFLICT, so the duplicate has to go
    # first or the statement aborts the migration.
    #
    # Each discriminator is a template applied to BOTH sides, so the survivor
    # row and the candidate are compared on exactly the same expression. A
    # scalar subquery cannot return several columns, so this is a join.
    NIL = "'00000000-0000-0000-0000-000000000000'::uuid"
    EDGE_KEY = [
        "{a}.edge_type_id", "{a}.lake_id",
        "COALESCE({a}.product_id, " + NIL + ")",
        "COALESCE({a}.effective_from, DATE '-infinity')",
        "COALESCE({a}.properties->>'from_column', '')",
        "COALESCE({a}.properties->>'to_column', '')",
    ]
    reroutes = [
        ("helix_edges", "from_concept_id", EDGE_KEY + ["{a}.to_concept_id"]),
        ("helix_edges", "to_concept_id", EDGE_KEY + ["{a}.from_concept_id"]),
        ("helix_concept_sources", "concept_id", ["{a}.source_key"]),
        ("helix_terms", "concept_id",
         ["{a}.product_id", "{a}.language", "lower({a}.term)"]),
        ("helix_semantic_mappings", "concept_id", ["{a}.attribute_name"]),
        ("helix_passages", "document_concept_id", ["{a}.ordinal"]),
    ]
    for table, column, key in reroutes:
        same = " AND ".join(
            f"{e.format(a='k')} IS NOT DISTINCT FROM {e.format(a='t')}" for e in key
        )
        if table == "helix_edges":
            # A FROZEN VERSION PINS EDGE IDS, ON DELETE RESTRICT. The doomed
            # copy may be one of them, so the pin moves to the survivor first --
            # deleting the edge under it aborts the migration, and dropping the
            # pin would quietly rewrite what a released version served.
            op.execute(
                f"""
                UPDATE helix_product_version_edges v SET edge_id = k.id
                  FROM _concept_merge m, helix_edges t, helix_edges k
                 WHERE v.edge_id = t.id
                   AND t.{column} = m.drop_id
                   AND k.org_id = t.org_id AND k.{column} = m.keep_id
                   AND {same}
                   AND NOT EXISTS (SELECT 1 FROM helix_product_version_edges w
                                    WHERE w.version_id = v.version_id
                                      AND w.edge_id = k.id)
                """
            )
            # Whatever still points at a doomed copy is a version that already
            # pins the survivor, so the pin is redundant rather than lost.
            op.execute(
                f"""
                DELETE FROM helix_product_version_edges v
                 USING _concept_merge m, helix_edges t, helix_edges k
                 WHERE v.edge_id = t.id
                   AND t.{column} = m.drop_id
                   AND k.org_id = t.org_id AND k.{column} = m.keep_id
                   AND {same}
                """
            )
        op.execute(
            f"""
            DELETE FROM {table} t
             USING _concept_merge m, {table} k
             WHERE t.{column} = m.drop_id
               AND k.org_id = t.org_id
               AND k.{column} = m.keep_id
               AND {same}
            """
        )
        op.execute(
            f"""
            UPDATE {table} t SET {column} = m.keep_id
              FROM _concept_merge m
             WHERE t.{column} = m.drop_id
            """
        )

    # `helix_product_version_concepts` is keyed on (version_id, concept_id) and
    # has no org column, so it is re-pointed on its own terms.
    op.execute(
        """
        DELETE FROM helix_product_version_concepts v
         USING _concept_merge m
         WHERE v.concept_id = m.drop_id
           AND EXISTS (SELECT 1 FROM helix_product_version_concepts w
                        WHERE w.version_id = v.version_id
                          AND w.concept_id = m.keep_id)
        """
    )
    op.execute(
        """
        UPDATE helix_product_version_concepts v SET concept_id = m.keep_id
          FROM _concept_merge m WHERE v.concept_id = m.drop_id
        """
    )
    op.execute(
        """
        UPDATE helix_attested_computations a SET concept_id = m.keep_id
          FROM _concept_merge m WHERE a.concept_id = m.drop_id
        """
    )

    # ---- 3 · A CONCEPT MAY NOT POINT AT ITSELF --------------------------- #
    #
    # Merging two endpoints of one edge collapses it to a self-loop. That is
    # not a relationship, and `write_edge` refuses to draw one -- so it must not
    # survive here either.
    op.execute(
        """
        DELETE FROM helix_product_version_edges v
         USING helix_edges e
         WHERE v.edge_id = e.id AND e.from_concept_id = e.to_concept_id
        """
    )
    op.execute("DELETE FROM helix_edges WHERE from_concept_id = to_concept_id")

    # ---- 4 · DROP THE LOSERS --------------------------------------------- #
    op.execute(
        "DELETE FROM helix_concepts WHERE id IN (SELECT drop_id FROM _concept_merge)"
    )

    op.execute("SELECT helix_reconcile_grants()")


def downgrade() -> None:
    # Not reversible. The losing rows carried no fact the survivor does not now
    # carry, and re-splitting one concept into two would put back an identity
    # error rather than a fact.
    pass
