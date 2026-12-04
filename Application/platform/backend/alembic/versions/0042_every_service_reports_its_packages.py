"""platform_packages: the control plane and the frontend report too

Revision ID: 0042_platform_packages
Revises: 0041_delete_lake
Create Date: 2026-10-28

Package management covered one service: only the Agent Fabric backend reported to `platform_packages`. Every Python
service now reports at start-up (app/package_report.py) and the frontend from its pipeline. Agent Fabric's services go
under `agentcore` and Helix's under `helix`; the control plane and the frontend belong to neither product, so they report
under a third value, `platform`, which the CHECK did not allow. IDEMPOTENT.

0004 named the CHECK `ck_platform_packages_app`, but the naming convention stored it as
`ck_platform_packages_ck_platform_packages_app`; both names are dropped so neither old copy is left refusing `platform`.
"""
from __future__ import annotations

from alembic import op

revision = "0042_platform_packages"
down_revision = "0041_delete_lake"
branch_labels = None
depends_on = None


_OLD = ("ck_platform_packages_app", "ck_platform_packages_ck_platform_packages_app")


def _drop() -> None:
    for name in _OLD:
        op.execute(f"ALTER TABLE platform_packages DROP CONSTRAINT IF EXISTS {name}")


def upgrade() -> None:
    _drop()
    op.execute("ALTER TABLE platform_packages ADD CONSTRAINT ck_platform_packages_app "
               "CHECK (app IN ('agentcore', 'helix', 'platform'))")


def downgrade() -> None:
    op.execute("DELETE FROM platform_packages WHERE app = 'platform'")
    _drop()
    op.execute("ALTER TABLE platform_packages ADD CONSTRAINT ck_platform_packages_ck_platform_packages_app "
               "CHECK (app IN ('agentcore', 'helix'))")
