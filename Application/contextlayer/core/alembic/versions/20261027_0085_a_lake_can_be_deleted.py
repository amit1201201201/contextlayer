"""A lake can be deleted, with every product in it (docs/agent-product-deletion-plan.md, phase D4).

As with products (0084), nothing a lake produced is erased -- concepts, edges, revisions and the ledger are kept. A
deleted lake is TOMBSTONED: `deleted_at` / `deleted_by` set, its products tombstoned the 0084 way, its unfinished jobs
failed, its key rewritten so the name can be used again.

THE ROW-LEVEL POLICY IS WHAT MAKES IT GONE. `tenant_isolation` on `helix_lakes` gains `AND deleted_at IS NULL` in
USING, so every one of the application's reads -- lists, counts, joins, by-id loads -- stops seeing a deleted lake
without each of them having to remember a filter. WITH CHECK stays the org test alone, so the UPDATE that sets
`deleted_at` is itself allowed. Routes that name a lake but read other tables are refused in `deps.get_scoped`,
which asks this same question once.

An owner's request to delete a lake with products in Prod waits on the approval spine:
`subject_type = 'lake_deletion'`.

Revision ID: 0085_a_lake_can_be_deleted
Revises: 0084_a_product_can_be_deleted
"""
from __future__ import annotations

from alembic import op

revision = "0085_a_lake_can_be_deleted"
down_revision = "0084_a_product_can_be_deleted"
branch_labels = None
depends_on = None

SUBJECTS = ("'term', 'decision_rule', 'ontology_profile', 'composition_plan', 'synthesis_pack', "
            "'consumption_grant', 'service_account', 'pack_import', 'product_version', 'pulse_run', "
            "'model_registration', 'edge_type', 'product_deletion'")


def upgrade() -> None:
    op.execute("ALTER TABLE helix_lakes ADD COLUMN IF NOT EXISTS deleted_at timestamptz")
    op.execute("ALTER TABLE helix_lakes ADD COLUMN IF NOT EXISTS deleted_by uuid")
    op.execute("""
        ALTER POLICY tenant_isolation ON helix_lakes
          USING      (org_id = helix_current_org() AND deleted_at IS NULL)
          WITH CHECK (org_id = helix_current_org())
    """)
    op.execute("ALTER TABLE helix_approval_request DROP CONSTRAINT IF EXISTS ck_helix_approval_request_subject_type")
    op.execute("ALTER TABLE helix_approval_request ADD CONSTRAINT ck_helix_approval_request_subject_type "
               f"CHECK (subject_type IN ({SUBJECTS}, 'lake_deletion'))")


def downgrade() -> None:
    # Refuse rather than resurrect: dropping `deleted_at` would bring every deleted lake back into every list.
    op.execute("""
        DO $$ BEGIN
          IF EXISTS (SELECT 1 FROM helix_lakes WHERE deleted_at IS NOT NULL) THEN
            RAISE EXCEPTION 'deleted lakes exist; downgrading 0085 would bring them back';
          END IF;
        END $$
    """)
    op.execute("ALTER TABLE helix_approval_request DROP CONSTRAINT IF EXISTS ck_helix_approval_request_subject_type")
    op.execute("ALTER TABLE helix_approval_request ADD CONSTRAINT ck_helix_approval_request_subject_type "
               f"CHECK (subject_type IN ({SUBJECTS}))")
    op.execute("""
        ALTER POLICY tenant_isolation ON helix_lakes
          USING      (org_id = helix_current_org())
          WITH CHECK (org_id = helix_current_org())
    """)
    op.execute("ALTER TABLE helix_lakes DROP COLUMN IF EXISTS deleted_by")
    op.execute("ALTER TABLE helix_lakes DROP COLUMN IF EXISTS deleted_at")
