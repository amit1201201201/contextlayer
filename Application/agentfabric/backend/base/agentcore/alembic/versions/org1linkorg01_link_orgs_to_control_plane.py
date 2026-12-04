"""Make the org link real: backfill platform_org_id and enforce it.

WHAT WAS WRONG. `agentcore_organization.platform_org_id` is the column that
says which control-plane organisation a local row projects. It was NULL on
every row, so the two tables agreed only because somebody happened to seed
AgentCore's row with the platform's UUID. The designed link was empty and the
coincidence was doing the work.

That matters because two functions project an organisation into AgentCore and
they used OPPOSITE strategies:

    users.py:_mirror_org_for_agentcore    reuses the platform UUID, link NULL
    platform_identity.py:mirror_platform_org   invented an id, link set

Whichever ran first decided the shape. The companion change to
`mirror_platform_org` makes both reuse the control plane's id; this migration
repairs the rows written before that and stops the column drifting again.

WHY THE BACKFILL IS `id`, NOT A LOOKUP. Every row written by the console path
already carries the platform's UUID as its own primary key -- that is exactly
what that function does. So `platform_org_id = id` is not a guess: it restates
the fact the row was created with. Rows written by the OTHER path already have
the column set and are left alone.

Rows that match neither -- an organisation created inside AgentCore before the
control plane existed -- are deliberately NOT touched. There is nothing here
that can tell which control-plane org they belong to, and inventing a link
would be worse than leaving it null for an administrator to resolve.

Revision ID: org1linkorg01
Revises: ck1renameck01
Create Date: 2026-08-17
"""
from __future__ import annotations

from alembic import op

revision = "org1linkorg01"
down_revision = "ck1renameck01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 1. Restate the link the console path already implied.
    #
    # Guarded on the row not already being claimed, so a row the sign-in path
    # linked correctly is never overwritten, and re-running is a no-op.
    op.execute(
        """
        UPDATE agentcore_organization
           SET platform_org_id = id
         WHERE platform_org_id IS NULL
           AND EXISTS (SELECT 1 FROM platform_organizations p WHERE p.id = agentcore_organization.id)
        """
    )

    # 2. One local row per control-plane organisation, enforced.
    #
    # WITHOUT THIS the repair is a one-off tidy-up that the next divergence
    # undoes. With it, a second projection of the same organisation cannot be
    # written at all -- which is the actual failure this pair of changes
    # exists to prevent, and the one a rename used to cause silently.
    #
    # Partial, because NULL is still legitimate: an organisation created inside
    # AgentCore and not yet matched to a control-plane row has no link to give,
    # and several such rows must not collide with each other.
    op.execute(
        """
        DO $$
        BEGIN
          IF NOT EXISTS (
                SELECT 1 FROM pg_indexes
                 WHERE tablename = 'agentcore_organization'
                   AND indexname = 'uq_agentcore_organization_platform_org_id')
          THEN
            CREATE UNIQUE INDEX uq_agentcore_organization_platform_org_id
                ON agentcore_organization (platform_org_id)
             WHERE platform_org_id IS NOT NULL;
          END IF;
        END $$;
        """
    )


def downgrade() -> None:
    # The index goes; the backfilled values stay.
    #
    # Dropping them would mean re-introducing the ambiguity this fixed, and the
    # values are not lossy -- they restate each row's own id. A downgrade that
    # made the schema worse than it found it is not a rollback.
    op.execute(
        "DROP INDEX IF EXISTS uq_agentcore_organization_platform_org_id"
    )
