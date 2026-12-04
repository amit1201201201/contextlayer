"""platform_credentials — the control plane becomes the identity provider

Signing in moves out of AgentCore and into this service, so that ONE identity
serves both products instead of each growing its own. The control plane already
had most of what that needs: RS256 signing with a stable RFC 7638 kid, a
published JWKS, `platform_sessions`, token introspection and revocation, and an
OIDC relying party for Entra. The one thing it had no room for was a HUMAN
PASSWORD -- `platform_principals.client_secret_hash` exists, but that is a
service client's secret, not a person's.

WHY IT HANGS OFF platform_persons AND NOT platform_principals.

A principal is a person IN AN ORGANISATION; a person working for two customers
has one person row and two principals. You do not authenticate twice because
you belong to two orgs, so the credential belongs to the human, not to the
membership. platform_persons carries no org_id for exactly this reason, and
this table inherits that.

It also means signup works before anyone has been put in an organisation --
which is the situation every first user is in, and the reason AgentCore's
signup leaves org_id null today.

NO ROLE COLUMN, DELIBERATELY. This table answers "is this who they say they
are". What they may then DO is a role binding at a scope
(platform_role_bindings) for the control plane, and agentcore_user.role for
AgentCore until that migration completes. Putting a role here would create a
third place where authority is decided.

Revision ID: 0002_platform_credentials
Revises: 0001_platform_baseline
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0002_platform_credentials"
down_revision = "0001_platform_baseline"
branch_labels = None
depends_on = None

APP_ROLES = ("platform_app_rw", "platform_app_secrets", "platform_app_ro")


def upgrade() -> None:
    op.create_table(
        "platform_credentials",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"),
                  nullable=False),
        sa.Column("person_id", sa.UUID(), nullable=False),
        # CITEXT, like platform_persons.contact_email. An email address is not
        # case-sensitive, and a lookup that treats Owner@x.com and owner@x.com
        # as two accounts is how one person ends up with two identities and a
        # password that works for only one of them.
        sa.Column("email", postgresql.CITEXT(), nullable=False),
        sa.Column("password_hash", sa.TEXT(), nullable=False),
        sa.Column("is_active", sa.BOOLEAN(), server_default=sa.text("true"),
                  nullable=False),
        sa.Column("last_login_at", postgresql.TIMESTAMP(timezone=True),
                  nullable=True),
        # Recorded, not enforced here. Lockout policy belongs with the login
        # handler, which can see the rate limiter and the session policy; the
        # column exists so that policy has something durable to read.
        sa.Column("failed_attempts", sa.INTEGER(), server_default=sa.text("0"),
                  nullable=False),
        # Password reset moved here with the rest of identity. Two columns
        # rather than a table: a reset token is single-use, short-lived and
        # one-per-account, so it has exactly the lifecycle of a column on the
        # account. Stored as a HASH -- a table of live reset tokens is a table
        # of ready-made account takeovers if it is ever read.
        sa.Column("reset_token_hash", sa.TEXT(), nullable=True),
        sa.Column("reset_token_expires_at", postgresql.TIMESTAMP(timezone=True),
                  nullable=True),
        sa.Column("created_at", postgresql.TIMESTAMP(timezone=True),
                  server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", postgresql.TIMESTAMP(timezone=True),
                  nullable=True),
        sa.PrimaryKeyConstraint("id", name="platform_credentials_pkey"),
        # One credential per human. Two rows for one person is two passwords
        # that both open the same door, and only one of them gets rotated.
        sa.UniqueConstraint("person_id", name="platform_credentials_person_id_key"),
        sa.UniqueConstraint("email", name="platform_credentials_email_key"),
        sa.ForeignKeyConstraint(["person_id"], ["platform_persons.id"],
                                name="platform_credentials_person_id_fkey",
                                ondelete="CASCADE"),
        comment=(
            "Password credentials for humans, keyed to the cross-org person "
            "rather than to a per-org principal: you authenticate once no "
            "matter how many organisations you belong to. No org_id and no "
            "role by design -- this table answers who you are, not what you "
            "may do."),
    )
    op.create_index("ix_platform_credentials_email", "platform_credentials",
                    ["email"], unique=False)

    # RLS, matching platform_persons. The table has no org_id, so there is no
    # org comparison to make: it is readable only by the roles that need it,
    # and platform_app_ro is deliberately NOT among the writers.
    op.execute("ALTER TABLE platform_credentials ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE platform_credentials FORCE ROW LEVEL SECURITY")
    op.execute("""
        CREATE POLICY platform_credentials_rw ON platform_credentials
          FOR ALL TO platform_app_rw, platform_app_secrets
          USING (true) WITH CHECK (true)
    """)

    op.execute('GRANT SELECT, INSERT, UPDATE, DELETE ON platform_credentials'
               ' TO "platform_app_rw", "platform_app_secrets"')
    # A password hash is not something a read-only reporting role needs, and
    # SELECT on this table is SELECT on every hash in the deployment.
    op.execute('REVOKE ALL ON platform_credentials FROM "platform_app_ro"')


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS platform_credentials_rw ON platform_credentials")
    op.drop_index("ix_platform_credentials_email", table_name="platform_credentials")
    op.drop_table("platform_credentials")
