"""${message}

Revision ID: ${up_revision}
Revises: ${down_revision | comma,n}
Create Date: ${create_date}

PROGRAMME RULE: every migration in every lineage calls its own
platform_reconcile_grants() as its FINAL step. Grants are part of the
migration, never a runbook step.
"""
from alembic import op
import sqlalchemy as sa
${imports if imports else ""}

revision = ${repr(up_revision)}
down_revision = ${repr(down_revision)}
branch_labels = ${repr(branch_labels)}
depends_on = ${repr(depends_on)}


def upgrade() -> None:
    ${upgrades if upgrades else "pass"}
    op.execute("SELECT platform_reconcile_grants();")


def downgrade() -> None:
    ${downgrades if downgrades else "pass"}
