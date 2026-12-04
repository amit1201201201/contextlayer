"""`min_stage` speaks the release console's vocabulary.

The column was created accepting `draft | dev | test | prod`, borrowed from
`helix_product_versions.stage`. That is the storage spelling, and it is not what
anybody says: the release console labels the same state **UAT**, the stage filter
is `Draft / Dev / UAT / Prod`, and a steward asking for "refresh once it is in
UAT" would have had to type `test`.

So the vocabulary here is the one on screen, and `product.stage_of` is the single
place that knows UAT is spelled `test` one table over.

Existing rows are migrated rather than dropped — a policy saying `test` meant UAT
and still does.

Revision ID: 0054_pulse_min_stage_says_uat
Revises: 0053_product_pulse
"""
from alembic import op

revision = "0054_pulse_min_stage_says_uat"
down_revision = "0053_product_pulse"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE helix_pulse_policies "
        "DROP CONSTRAINT IF EXISTS ck_helix_pulse_policies_min_stage"
    )
    op.execute(
        "UPDATE helix_pulse_policies SET min_stage = 'uat' WHERE min_stage = 'test'"
    )
    op.execute(
        """
        ALTER TABLE helix_pulse_policies
          ADD CONSTRAINT ck_helix_pulse_policies_min_stage
          CHECK (min_stage IN ('draft', 'dev', 'uat', 'prod'))
        """
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE helix_pulse_policies "
        "DROP CONSTRAINT IF EXISTS ck_helix_pulse_policies_min_stage"
    )
    op.execute(
        "UPDATE helix_pulse_policies SET min_stage = 'test' WHERE min_stage = 'uat'"
    )
    op.execute(
        """
        ALTER TABLE helix_pulse_policies
          ADD CONSTRAINT ck_helix_pulse_policies_min_stage
          CHECK (min_stage IN ('draft', 'dev', 'test', 'prod'))
        """
    )
