"""The model catalogue — registered endpoints, and a unique slot binding.

A registration is a **vendor and data-exposure decision**: our context may be
sent to this provider, under this credential. It is kept separate from the task
slot that uses it, so unbinding a job never quietly deregisters a vendor.

Also adds the unique constraint `helix_task_slot_mappings` was missing. Without
it, binding a slot twice created two rows and the resolver picked whichever the
planner returned first — a model swap that appeared to work and did nothing.

Revision ID: 0006_model_catalogue
Revises: 0005_credentials
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0006_model_catalogue"
down_revision = "0005_credentials"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "helix_model_registrations",
        sa.Column("org_id", sa.dialects.postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "id",
            sa.dialects.postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("key", sa.String(80), nullable=False),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("provider", sa.String(40), nullable=False),
        sa.Column("model_name", sa.String(160), nullable=False),
        sa.Column("base_url", sa.Text, nullable=False),
        sa.Column("wire", sa.String(40), nullable=False, server_default="openai"),
        sa.Column("credential_ref", sa.String(255)),
        sa.Column("credential_rotated_at", sa.DateTime(timezone=True)),
        sa.Column(
            "capabilities",
            sa.dialects.postgresql.JSONB,
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("status", sa.String(32), nullable=False, server_default="registered"),
        sa.Column("last_tested_at", sa.DateTime(timezone=True)),
        sa.Column("last_test_ok", sa.Boolean),
        sa.Column("last_test_detail", sa.Text),
        sa.Column("registered_by", sa.dialects.postgresql.UUID(as_uuid=True)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")
        ),
        sa.Column("updated_at", sa.DateTime(timezone=True)),
        sa.Column("data_class", sa.String(32), nullable=False, server_default="control"),
        sa.UniqueConstraint("org_id", "id", name="uq_helix_model_registrations_org_id"),
        sa.UniqueConstraint("org_id", "key", name="uq_helix_model_registrations_key"),
    )
    op.create_index(
        "ix_helix_model_registrations_status",
        "helix_model_registrations",
        ["org_id", "status"],
    )

    op.create_check_constraint(
        "ck_helix_model_registrations_provider",
        "helix_model_registrations",
        "provider IN ('openai', 'azure_openai', 'anthropic', 'openai_compatible')",
    )
    op.create_check_constraint(
        "ck_helix_model_registrations_status",
        "helix_model_registrations",
        "status IN ('registered', 'active', 'unreachable', 'suspended', 'retired')",
    )
    # A rotation timestamp with no credential is a claim about material that is
    # not there — usually the sign that a key was cleared and the audit trail
    # was not.
    op.create_check_constraint(
        "ck_helix_model_registrations_rotation_implies_credential",
        "helix_model_registrations",
        "credential_rotated_at IS NULL OR credential_ref IS NOT NULL",
    )

    op.execute("SELECT helix_apply_tenancy('helix_model_registrations')")

    # THE MISSING CONSTRAINT. Slot bindings were unconstrained, so binding a
    # slot twice produced two rows and the resolver took whichever came back
    # first — a model swap that reported success and changed nothing.
    op.execute(
        """
        DELETE FROM helix_task_slot_mappings a
        USING helix_task_slot_mappings b
        WHERE a.ctid < b.ctid
          AND a.org_id = b.org_id
          AND a.slot_key = b.slot_key
          AND a.fallback_order = b.fallback_order
        """
    )
    op.create_unique_constraint(
        "uq_helix_task_slot_mappings_slot",
        "helix_task_slot_mappings",
        ["org_id", "slot_key", "fallback_order"],
    )

    op.execute("SELECT helix_reconcile_grants()")


def downgrade() -> None:
    op.drop_constraint(
        "uq_helix_task_slot_mappings_slot", "helix_task_slot_mappings", type_="unique"
    )
    op.drop_index("ix_helix_model_registrations_status", table_name="helix_model_registrations")
    op.drop_table("helix_model_registrations")
    op.execute("SELECT helix_reconcile_grants()")
