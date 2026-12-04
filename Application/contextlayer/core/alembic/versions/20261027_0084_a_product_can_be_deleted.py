"""A product, or some of its versions, can be deleted (docs/agent-product-deletion-plan.md, phase D2).

Nothing a product produced is erased: concepts, edges, revisions and the ledger are kept by design. What "delete"
means here is that it stops existing for everybody:

* A VERSION is RETIRED -- `retired_at` / `retired_by` / `retired_reason`. It stops serving (the suspension flags
  `pep.authorise` already honours), grants and shares pinned to it are revoked, and its stage falls back to the
  previous version released there, or to none. Unlike a stop, a retirement cannot be undone: start, the release
  gates and rollback refuse a retired version.
* A PRODUCT is TOMBSTONED -- `deleted_at` / `deleted_by`. Every version is retired, every grant and share revoked,
  and the product disappears from every listing and by-id read; its key is rewritten so the name can be used again.
* An owner's request to delete what is in Prod waits on the approval spine like every other decision here:
  `subject_type = 'product_deletion'`, with the versions it names in the new `payload` column.

Columns only, no models (as 0069 did for the suspension): 0001 builds from today's models, so nothing here may
assume the columns are absent -- hence IF NOT EXISTS throughout.

Revision ID: 0084_a_product_can_be_deleted
Revises: 0083_a_waiver_is_not_a_signature
"""
from __future__ import annotations

from alembic import op

revision = "0084_a_product_can_be_deleted"
down_revision = "0083_a_waiver_is_not_a_signature"
branch_labels = None
depends_on = None

SUBJECTS = ("'term', 'decision_rule', 'ontology_profile', 'composition_plan', 'synthesis_pack', "
            "'consumption_grant', 'service_account', 'pack_import', 'product_version', 'pulse_run', "
            "'model_registration', 'edge_type'")


def upgrade() -> None:
    op.execute("ALTER TABLE helix_product_versions ADD COLUMN IF NOT EXISTS retired_at timestamptz")
    op.execute("ALTER TABLE helix_product_versions ADD COLUMN IF NOT EXISTS retired_by uuid")
    op.execute("ALTER TABLE helix_product_versions ADD COLUMN IF NOT EXISTS retired_reason text")
    op.execute("ALTER TABLE helix_context_products ADD COLUMN IF NOT EXISTS deleted_at timestamptz")
    op.execute("ALTER TABLE helix_context_products ADD COLUMN IF NOT EXISTS deleted_by uuid")
    op.execute("ALTER TABLE helix_approval_request ADD COLUMN IF NOT EXISTS payload jsonb")

    # The approval spine gains one surface; `approval_record.SUBJECT_TYPES` and
    # tests/test_approval_maker_checker.py move with it.
    op.execute("ALTER TABLE helix_approval_request DROP CONSTRAINT IF EXISTS ck_helix_approval_request_subject_type")
    op.execute("ALTER TABLE helix_approval_request ADD CONSTRAINT ck_helix_approval_request_subject_type "
               f"CHECK (subject_type IN ({SUBJECTS}, 'product_deletion'))")

    op.execute("SELECT helix_reconcile_grants();")


def downgrade() -> None:
    # The narrower CHECK goes back first, and fails loudly if a deletion request exists rather than deleting the
    # record it was written to keep (the same choice 0070 made).
    op.execute("ALTER TABLE helix_approval_request DROP CONSTRAINT IF EXISTS ck_helix_approval_request_subject_type")
    op.execute("ALTER TABLE helix_approval_request ADD CONSTRAINT ck_helix_approval_request_subject_type "
               f"CHECK (subject_type IN ({SUBJECTS}))")
    op.execute("ALTER TABLE helix_approval_request DROP COLUMN IF EXISTS payload")
    op.execute("ALTER TABLE helix_context_products DROP COLUMN IF EXISTS deleted_by")
    op.execute("ALTER TABLE helix_context_products DROP COLUMN IF EXISTS deleted_at")
    op.execute("ALTER TABLE helix_product_versions DROP COLUMN IF EXISTS retired_reason")
    op.execute("ALTER TABLE helix_product_versions DROP COLUMN IF EXISTS retired_by")
    op.execute("ALTER TABLE helix_product_versions DROP COLUMN IF EXISTS retired_at")
    op.execute("SELECT helix_reconcile_grants();")
