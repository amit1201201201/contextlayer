"""platform_releases — release management, for both products

MOVED FROM AGENTCORE, and all three source tables are EMPTY:

    agentcore_product_release            0 rows
    agentcore_release_detail             0 rows
    agentcore_release_package_snapshot   0 rows

so this moves with no data migration, which is why it is the safer of the two
table families the console takes over.

ONLY TWO TABLES ARRIVE, not three. `agentcore_release_detail` has no writer
anywhere in the repo -- its insert path died with the `bump-with-details`
endpoint, which is now a stub that raises 400 unconditionally, and the
frontend never calls the one route that reads it. Porting it would create an
empty table serving an endpoint nobody calls.

THE DOCUMENT LIVES IN THE DATABASE. AgentCore writes it to
`{config_dir}/release_documents/...` or to an Azure container, and stores only
the path. Both halves of that cost something here: the local path does not
survive a container restart unless config_dir is a mounted volume, and the
Azure half pulls azure-identity, azure-storage-blob, aiofile and anyio in for
a file that gets written a few times a year. A release document is a .docx of
a few hundred kilobytes and Postgres stores it in TOAST without complaint, so
`document_bytes BYTEA` replaces five dependencies, a storage-type branch and
a class of "the file is gone" incidents. The size ceiling is enforced by the
endpoint, not here.

`end_date = 9999-12-31` MEANS ACTIVE. That is AgentCore's convention and it
comes across unchanged, because the page reads it directly and inventing a
boolean here would mean translating in both directions forever.

Revision ID: 0005_platform_releases
Revises: 0004_platform_packages
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0005_platform_releases"
down_revision = "0004_platform_packages"
branch_labels = None
depends_on = None

RW = ("platform_app_rw", "platform_app_secrets")


def upgrade() -> None:
    op.create_table(
        "platform_releases",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"),
                  nullable=False),
        # The product. AgentCore and Helix version INDEPENDENTLY -- AgentCore
        # can be on 2.4.1 while Helix is on 1.0.0 -- so every uniqueness
        # constraint below is scoped by this column. A single global version
        # would force one product to bump because the other shipped.
        sa.Column("app", sa.TEXT(), nullable=False),
        sa.Column("version", sa.TEXT(), nullable=False),
        sa.Column("major", sa.INTEGER(), nullable=False),
        sa.Column("minor", sa.INTEGER(), nullable=False),
        sa.Column("patch", sa.INTEGER(), nullable=False),
        sa.Column("release_notes", sa.TEXT(), nullable=True),

        # --- the document ------------------------------------------------
        sa.Column("document_file_name", sa.TEXT(), nullable=True),
        sa.Column("document_content_type", sa.TEXT(), nullable=True),
        sa.Column("document_size", sa.BIGINT(), nullable=True),
        # sha256 hex. AgentCore refuses a re-upload of a document it has
        # already seen, which is how "I bumped twice by accident" is caught
        # before it becomes two releases with identical notes.
        sa.Column("document_hash", sa.TEXT(), nullable=True),
        sa.Column("document_bytes", postgresql.BYTEA(), nullable=True),
        # NO FOREIGN KEY, deliberately. The platform operator can authenticate
        # as PLATFORM_ROOT_EMAIL, which has no row in platform_persons at all
        # (see require_operator in app/deps/auth.py) -- an FK here would make
        # the root operator the one identity that cannot cut a release.
        sa.Column("document_uploaded_by", sa.UUID(), nullable=True),
        sa.Column("document_uploaded_at", postgresql.TIMESTAMP(timezone=True),
                  nullable=True),

        # --- validity, slowly-changing-dimension style ---------------------
        sa.Column("start_date", sa.DATE(), nullable=False),
        sa.Column("end_date", sa.DATE(), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.Column("created_at", postgresql.TIMESTAMP(timezone=True),
                  server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", postgresql.TIMESTAMP(timezone=True),
                  server_default=sa.text("now()"), nullable=False),

        sa.PrimaryKeyConstraint("id", name="platform_releases_pkey"),
        sa.CheckConstraint("app IN ('agentcore','helix')",
                           name="ck_platform_releases_app"),
        sa.CheckConstraint("major >= 0 AND minor >= 0 AND patch >= 0",
                           name="ck_platform_releases_semver_nonneg"),
        sa.UniqueConstraint("app", "version",
                            name="uq_platform_releases_app_version"),
        # Belt and braces with the one above: `version` is a formatted string
        # and the three integers are what the bump arithmetic actually reads.
        # Without this, a hand-written row of ('2.0.0', 1, 9, 9) would make the
        # next bump collide with a version that already exists.
        sa.UniqueConstraint("app", "major", "minor", "patch",
                            name="uq_platform_releases_app_semver"),
        comment=(
            "Product releases for both AgentCore and Helix. end_date "
            "9999-12-31 marks the active release for an app."),
    )
    op.create_index("ix_platform_releases_app_end_date", "platform_releases",
                    ["app", "end_date"])
    op.create_index("ix_platform_releases_document_hash", "platform_releases",
                    ["document_hash"])

    op.create_table(
        "platform_release_packages",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"),
                  nullable=False),
        sa.Column("release_id", sa.UUID(), nullable=False),
        sa.Column("service_name", sa.TEXT(), nullable=False),
        sa.Column("name", sa.TEXT(), nullable=False),
        sa.Column("version", sa.TEXT(), nullable=False),
        sa.Column("version_spec", sa.TEXT(), nullable=True),
        sa.Column("package_type", sa.TEXT(), nullable=False),
        sa.Column("required_by", postgresql.JSONB(), nullable=True),
        sa.Column("source", postgresql.JSONB(), nullable=True),
        sa.Column("captured_at", postgresql.TIMESTAMP(timezone=True),
                  server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="platform_release_packages_pkey"),
        sa.ForeignKeyConstraint(["release_id"], ["platform_releases.id"],
                                name="fk_platform_release_packages_release",
                                ondelete="CASCADE"),
        sa.CheckConstraint("package_type IN ('managed','transitive')",
                           name="ck_platform_release_packages_type"),
        sa.UniqueConstraint("release_id", "service_name", "name",
                            "package_type",
                            name="uq_platform_release_packages_identity"),
        comment=(
            "An immutable COPY of platform_packages taken when a release is "
            "cut. It is a copy rather than a release_id stamp because "
            "POST /packages/report deletes and reinserts a service's rows on "
            "every boot -- a stamped row would be deleted by the next boot "
            "and the release's history would silently empty."),
    )
    op.create_index("ix_platform_release_packages_release",
                    "platform_release_packages", ["release_id"])

    for table in ("platform_releases", "platform_release_packages"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"""
            CREATE POLICY {table}_rw ON {table}
              FOR ALL TO platform_app_rw, platform_app_secrets
              USING (true) WITH CHECK (true)
        """)
        op.execute(f"""
            CREATE POLICY {table}_ro ON {table}
              FOR SELECT TO platform_app_ro USING (true)
        """)
        op.execute(f'GRANT SELECT, INSERT, UPDATE, DELETE ON {table}'
                   f' TO "{RW[0]}", "{RW[1]}"')
        op.execute(f'GRANT SELECT ON {table} TO "platform_app_ro"')


def downgrade() -> None:
    for table in ("platform_release_packages", "platform_releases"):
        op.execute(f"DROP POLICY IF EXISTS {table}_ro ON {table}")
        op.execute(f"DROP POLICY IF EXISTS {table}_rw ON {table}")
    op.drop_index("ix_platform_release_packages_release",
                  table_name="platform_release_packages")
    op.drop_table("platform_release_packages")
    op.drop_index("ix_platform_releases_document_hash",
                  table_name="platform_releases")
    op.drop_index("ix_platform_releases_app_end_date",
                  table_name="platform_releases")
    op.drop_table("platform_releases")
