"""DECO-04 · projection columns and the backfill watermark. Gate G2 expand.

Revision ID: d1e2c0up1ing
Revises: a9c0re000001
Create Date: 2026-08-05

EXPAND ONLY. Every column added here is NULLABLE and unread; one existing
column is WIDENED from NOT NULL to nullable. Nothing is backfilled, nothing is
dropped, and no behaviour changes until a flag is flipped in a later release.

WHAT AND WHY

  agentcore_organization.platform_org_id   the platform_organizations row that
                        .source           owns this org, and where the row came
                                          from so a backfill knows what it has
                                          already done.

  agentcore_department .platform_scope_id  a department becomes a
                       .scope_type         platform_org_units row; scope_path
                       .scope_path         is the control plane's ltree, as
                                           TEXT -- AgentCore has no ltree
                                           extension and does not need one.
                       .admin_user_id      NOT NULL -> NULLABLE. One NOT NULL
                                           column means exactly one admin
                                           forever: never two, never briefly
                                           none, and when that person is
                                           deleted the cascade takes the whole
                                           department.

  agentcore_user       .org_id             see the hazard note below
                       .platform_person_id the platform_persons row for this
                                           human.

  agentcore_backfill_watermark             what the four Gate G2 backfills
                                           resume from. Standing rule 2: no
                                           migration carries a data backfill,
                                           because a migration can be stamped
                                           applied without running.

THE user.org_id HAZARD, AND WHY THIS IS SAFE NOW

hard_delete's org-scoped delete used to compute its table list AT RUNTIME by
scanning SQLModel.metadata for any table with an org_id column. The instant
this column existed, deleting an organisation would have started issuing

    DELETE FROM agentcore_user WHERE org_id = :org

unconditionally -- bypassing the delete_member_users flag and the skip_user_ids
set, and deleting the acting operator's own row.

DECO-01.4 replaced that scan with a checked-in list from which agentcore_user
is deliberately absent, and test_hard_delete_blast_radius.py asserts it stays
absent. This migration is safe ONLY because that landed first. It is the
hard prerequisite the DECO spec names: "No flag, no exception."

NO FOREIGN KEYS TO PLATFORM TABLES. platform_* lives in a namespace the
agentcore_app role has no privilege on, by design and now by assertion. A
cross-product foreign key would make the two products undeployable apart and
would fail to create at all under the grant boundary.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "d1e2c0up1ing"
down_revision: Union[str, None] = "a9c0re000001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("agentcore_organization",
                  sa.Column("platform_org_id", sa.Uuid(), nullable=True))
    op.add_column("agentcore_organization",
                  sa.Column("source", sa.String(length=32), nullable=True))
    op.create_index(op.f("ix_agentcore_organization_platform_org_id"),
                    "agentcore_organization", ["platform_org_id"], unique=False)

    op.add_column("agentcore_department",
                  sa.Column("platform_scope_id", sa.Uuid(), nullable=True))
    op.add_column("agentcore_department",
                  sa.Column("scope_type", sa.String(length=16), nullable=True))
    op.add_column("agentcore_department",
                  sa.Column("scope_path", sa.String(length=512), nullable=True))
    op.create_index(op.f("ix_agentcore_department_platform_scope_id"),
                    "agentcore_department", ["platform_scope_id"], unique=False)
    op.create_index(op.f("ix_agentcore_department_scope_path"),
                    "agentcore_department", ["scope_path"], unique=False)
    # Widening. Existing rows keep their value; every writer still writes one.
    op.alter_column("agentcore_department", "admin_user_id",
                    existing_type=sa.Uuid(), nullable=True)

    op.add_column("agentcore_user",
                  sa.Column("org_id", sa.Uuid(), nullable=True))
    op.add_column("agentcore_user",
                  sa.Column("platform_person_id", sa.Uuid(), nullable=True))
    op.create_index(op.f("ix_agentcore_user_org_id"),
                    "agentcore_user", ["org_id"], unique=False)
    op.create_index(op.f("ix_agentcore_user_platform_person_id"),
                    "agentcore_user", ["platform_person_id"], unique=False)

    op.create_table(
        "agentcore_backfill_watermark",
        sa.Column("job_name", sa.String(length=128), nullable=False),
        sa.Column("last_id", sa.String(length=64), nullable=True),
        sa.Column("last_run_at", sa.DateTime(), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("rows_done", sa.Integer(), nullable=False,
                  server_default=sa.text("0")),
        sa.Column("completed", sa.Boolean(), nullable=False,
                  server_default=sa.text("false")),
        sa.PrimaryKeyConstraint("job_name"),
    )

    # Standing rule 3: grants are part of the migration, never a runbook step.
    # Decision 008 made the prefix the list, so the function walks
    # `agentcore\_%` rather than a checked-in file -- the new table is covered
    # without anyone remembering to add it. Guarded because the reconcilers
    # live in the platform's packaged conventions and are not present in
    # every environment
    # AgentCore runs in.
    op.execute("""
        DO $$
        BEGIN
          IF EXISTS (SELECT 1 FROM pg_proc WHERE proname = 'agentcore_reconcile_grants') THEN
            PERFORM agentcore_reconcile_grants();
          END IF;
        END $$;
    """)


def downgrade() -> None:
    op.drop_table("agentcore_backfill_watermark")

    op.drop_index(op.f("ix_agentcore_user_platform_person_id"), table_name="agentcore_user")
    op.drop_index(op.f("ix_agentcore_user_org_id"), table_name="agentcore_user")
    op.drop_column("agentcore_user", "platform_person_id")
    op.drop_column("agentcore_user", "org_id")

    # Narrowing back to NOT NULL would fail if any row had been left NULL, so
    # the reverse is only clean while nothing has used the new freedom. That is
    # true for as long as DEPT_ADMIN_FROM_BINDINGS is false, which is its
    # default -- and it is why the flag, not this downgrade, is the rollback.
    op.alter_column("agentcore_department", "admin_user_id",
                    existing_type=sa.Uuid(), nullable=False)
    op.drop_index(op.f("ix_agentcore_department_scope_path"), table_name="agentcore_department")
    op.drop_index(op.f("ix_agentcore_department_platform_scope_id"), table_name="agentcore_department")
    op.drop_column("agentcore_department", "scope_path")
    op.drop_column("agentcore_department", "scope_type")
    op.drop_column("agentcore_department", "platform_scope_id")

    op.drop_index(op.f("ix_agentcore_organization_platform_org_id"), table_name="agentcore_organization")
    op.drop_column("agentcore_organization", "source")
    op.drop_column("agentcore_organization", "platform_org_id")
