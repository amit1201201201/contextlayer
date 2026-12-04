"""platform_packages — the dependency inventory, for both products

MOVED FROM AGENTCORE, and the mechanism moves with the table.

Today `sync_packages_to_db()` runs inside AgentCore's boot, parses its own
pyproject.toml and uv.lock, and INSERTS STRAIGHT INTO a shared table with
`service_name='backend'`. There is no endpoint that accepts a manifest -- I
checked every route in `agentcore/api/packages.py`, and all ten are about
package REQUESTS, not about reporting what is installed.

That means every service writes into one table it does not own. It is exactly
the coupling this programme removes, and Helix's services would have made it
worse: five more writers, same table, no contract.

So this migration carries an `app` column beside the existing `service_name`,
and `POST /platform/v1/packages/report` becomes the only way in. A service
declares what it has; the control plane owns the record.

THE 393 EXISTING ROWS are migrated with app='agentcore'. They are real -- the
inventory AgentCore synced at its last boot -- and throwing them away would
empty the page this work exists to build.

Revision ID: 0004_platform_packages
Revises: 0003_platform_settings
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0004_platform_packages"
down_revision = "0003_platform_settings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "platform_packages",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"),
                  nullable=False),
        # The product. `service_name` alone cannot answer "show me Helix's
        # packages" -- two products can both have a service called `backend`,
        # and one of them eventually will.
        sa.Column("app", sa.TEXT(), nullable=False),
        sa.Column("service_name", sa.TEXT(), nullable=False),
        sa.Column("name", sa.TEXT(), nullable=False),
        sa.Column("version", sa.TEXT(), nullable=False),
        # What the manifest ASKED for (">=9.4.0,<10.0.0"), against what the
        # lock RESOLVED (9.6.1). The page shows both columns because the gap
        # between them is the interesting part.
        sa.Column("version_spec", sa.TEXT(), nullable=True),
        sa.Column("package_type", sa.TEXT(), nullable=False),
        # JSONB, matching what AgentCore already stores: `required_by` is a
        # list of requester names and `source` is an object describing where
        # the wheel came from. Casting either to text on the way across would
        # turn structured data into a string nobody can query.
        sa.Column("source", postgresql.JSONB(), nullable=True),
        sa.Column("required_by", postgresql.JSONB(), nullable=True),
        sa.Column("required_by_details", postgresql.JSONB(), nullable=True),
        # Which build this inventory came from. A release captures a snapshot,
        # which is what ties this table to 0005.
        sa.Column("snapshot_id", sa.TEXT(), nullable=True),
        sa.Column("build_id", sa.TEXT(), nullable=True),
        sa.Column("commit_sha", sa.TEXT(), nullable=True),
        sa.Column("release_id", sa.UUID(), nullable=True),
        sa.Column("reported_at", postgresql.TIMESTAMP(timezone=True),
                  server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="platform_packages_pkey"),
        sa.CheckConstraint("app IN ('agentcore','helix')",
                           name="ck_platform_packages_app"),
        sa.CheckConstraint("package_type IN ('managed','transitive')",
                           name="ck_platform_packages_type"),
        # One row per package per service per snapshot. Without this a service
        # that reports twice doubles the page's counts, and "222 managed"
        # becomes 444 with no error anywhere.
        sa.UniqueConstraint("app", "service_name", "name", "snapshot_id",
                            name="uq_platform_packages_identity"),
        comment=(
            "What each service actually has installed, reported by the service "
            "itself through POST /platform/v1/packages/report. Carries `app` so "
            "one table serves both products."),
    )
    op.create_index("ix_platform_packages_app_service", "platform_packages",
                    ["app", "service_name"])
    op.create_index("ix_platform_packages_name", "platform_packages", ["name"])

    op.execute("ALTER TABLE platform_packages ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE platform_packages FORCE ROW LEVEL SECURITY")
    op.execute("""
        CREATE POLICY platform_packages_rw ON platform_packages
          FOR ALL TO platform_app_rw, platform_app_secrets
          USING (true) WITH CHECK (true)
    """)
    op.execute("""
        CREATE POLICY platform_packages_ro ON platform_packages
          FOR SELECT TO platform_app_ro USING (true)
    """)
    op.execute('GRANT SELECT, INSERT, UPDATE, DELETE ON platform_packages'
               ' TO "platform_app_rw", "platform_app_secrets"')
    op.execute('GRANT SELECT ON platform_packages TO "platform_app_ro"')

    # Carry the existing inventory across. Guarded on the source table
    # existing: the platform lineage must build on a database that has no
    # AgentCore in it at all.
    op.execute("""
        DO $$
        DECLARE moved integer;
        BEGIN
          IF to_regclass('public.agentcore_package') IS NULL THEN
            RAISE NOTICE 'no agentcore_package table; nothing to carry over';
            RETURN;
          END IF;
          INSERT INTO platform_packages
            (app, service_name, name, version, version_spec, package_type,
             source, required_by, required_by_details, snapshot_id, build_id,
             commit_sha, release_id)
          SELECT 'agentcore', COALESCE(service_name, 'backend'), name,
                 COALESCE(version, 'unknown'), version_spec,
                 CASE WHEN package_type IN ('managed','transitive')
                      THEN package_type ELSE 'transitive' END,
                 source::jsonb, required_by::jsonb, required_by_details::jsonb,
                 snapshot_id, build_id, commit_sha, release_id
            FROM agentcore_package
          ON CONFLICT ON CONSTRAINT uq_platform_packages_identity DO NOTHING;
          GET DIAGNOSTICS moved = ROW_COUNT;
          RAISE NOTICE 'packages carried over from AgentCore: %', moved;
        END $$;
    """)


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS platform_packages_ro ON platform_packages")
    op.execute("DROP POLICY IF EXISTS platform_packages_rw ON platform_packages")
    op.drop_index("ix_platform_packages_name", table_name="platform_packages")
    op.drop_index("ix_platform_packages_app_service", table_name="platform_packages")
    op.drop_table("platform_packages")
