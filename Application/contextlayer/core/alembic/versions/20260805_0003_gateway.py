"""Consumers and consumption grants.

Revision ID: 0003_gateway
Revises: 0002_full_lineage
Create Date: 2026-08-05
"""
from __future__ import annotations

import sys
from pathlib import Path

import sqlalchemy as sa
from alembic import op

revision = "0003_gateway"
down_revision = "0002_full_lineage"
branch_labels = None
depends_on = None

CORE_ROOT = Path(__file__).resolve().parents[2]
if str(CORE_ROOT) not in sys.path:
    sys.path.insert(0, str(CORE_ROOT))

TABLES = ("helix_consumers", "helix_consumption_grants")


def upgrade() -> None:
    conn = op.get_bind()

    from app.db.base import helix_metadata
    import app.models  # noqa: F401

    for name in TABLES:
        helix_metadata.tables[name].create(bind=conn, checkfirst=False)
        op.execute(sa.text(f"SELECT helix_apply_tenancy('{name}'::regclass)"))

    # A CI assertion for the read/act boundary. The CHECK on the table refuses
    # the write; this catches a row that arrived before the constraint existed,
    # or through one that was disabled.
    op.execute(
        sa.text(
            """
            CREATE OR REPLACE VIEW helix_ci_grants_conferring_action_authority
            WITH (security_invoker = true) AS
            SELECT id, consumer_id, product_id
            FROM helix_consumption_grants
            WHERE confers_action_authority
            """
        )
    )

    n = conn.execute(sa.text("SELECT helix_reconcile_grants()")).scalar_one()
    if not n:
        raise RuntimeError("helix_reconcile_grants() touched no relations")


def downgrade() -> None:
    op.execute(sa.text("DROP VIEW IF EXISTS helix_ci_grants_conferring_action_authority"))

    from app.db.base import helix_metadata
    import app.models  # noqa: F401

    conn = op.get_bind()
    for name in reversed(TABLES):
        helix_metadata.tables[name].drop(bind=conn, checkfirst=True)
