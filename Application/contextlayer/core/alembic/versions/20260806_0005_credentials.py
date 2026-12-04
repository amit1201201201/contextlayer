"""Credential envelopes — the one table holding wrapped secret material.

Separated from ``helix_connections`` deliberately: a connection row is read by
almost every Catalogue and Operations screen, while an envelope is read by
exactly one caller at the moment a connector connects. Co-locating them would
drag ciphertext into every ``SELECT`` that only wanted a source's name.

``DELETE`` is revoked through the retention registry rather than left to
discipline. A credential is rotated by superseding it, so the record of which
envelope was live when an ingest ran survives the rotation — which is the
question an incident actually asks.

Revision ID: 0005_credentials
Revises: 0004_dev_flow
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0005_credentials"
down_revision = "0004_dev_flow"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "helix_connection_credentials",
        sa.Column("org_id", sa.dialects.postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "id",
            sa.dialects.postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("credential_ref", sa.String(255), nullable=False),
        sa.Column("envelope", sa.LargeBinary, nullable=False),
        sa.Column("provider", sa.String(40), nullable=False, server_default="dev_local"),
        sa.Column("superseded_at", sa.DateTime(timezone=True)),
        sa.Column("superseded_by", sa.String(255)),
        sa.Column("rotation_reason", sa.Text),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")
        ),
        sa.Column("data_class", sa.String(32), nullable=False, server_default="secret"),
        # Tenant-unique, so every FK into this table can be composite. A
        # single-column FK would execute its existence check in a context that
        # BYPASSES RLS, leaking existence across tenants through a referential
        # error message.
        sa.UniqueConstraint("org_id", "id", name="uq_helix_connection_credentials_tenant"),
    )
    op.create_index(
        "uq_helix_connection_credentials_ref",
        "helix_connection_credentials",
        ["org_id", "credential_ref"],
        unique=True,
    )

    # The wrapping must never be mistaken for encryption when no KEK is set.
    op.create_check_constraint(
        "ck_helix_connection_credentials_provider_known",
        "helix_connection_credentials",
        "provider IN ('dev_local', 'fernet', 'azure_key_vault', 'aws_kms', 'gcp_kms')",
    )
    # Supersession is a write plus a pointer; a row claiming to be superseded
    # must say what replaced it, or the rotation trail dead-ends.
    op.create_check_constraint(
        "ck_helix_connection_credentials_supersession_is_complete",
        "helix_connection_credentials",
        "(superseded_at IS NULL) = (superseded_by IS NULL)",
    )

    # FORCE RLS plus the tenant policy. Without this the table does not have
    # weaker tenancy — it has none, silently, while every other control still
    # reports correct.
    op.execute("SELECT helix_apply_tenancy('helix_connection_credentials')")

    # Retention: an envelope is never deleted, so the question "which
    # credential was live when this ran?" stays answerable after a rotation.
    op.execute(
        "SELECT helix_forbid_delete('helix_connection_credentials'::regclass, "
        "'Credential envelopes are superseded, never deleted, so a rotation "
        "does not erase which envelope authorised a historical ingest.')"
    )
    op.execute("SELECT helix_reconcile_grants()")


def downgrade() -> None:
    op.execute(
        "DELETE FROM helix_retained_relations "
        "WHERE relation = 'helix_connection_credentials'::regclass"
    )
    op.drop_index("uq_helix_connection_credentials_ref", table_name="helix_connection_credentials")
    op.drop_table("helix_connection_credentials")
    op.execute("SELECT helix_reconcile_grants()")
