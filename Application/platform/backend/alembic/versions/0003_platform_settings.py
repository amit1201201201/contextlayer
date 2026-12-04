"""platform_timeout_settings — what the Platform Configurations page edits

AgentCore has `agentcore_timeout_settings` (4 rows) driving session timeout,
cookie lifetime, persistent cookie and a Redis TTL. Those are AgentCore's. The
control plane now issues every token for both products, so the session and
cookie lifetimes are genuinely platform-wide and belong here.

NOT NAMED `platform_settings`. That name is already taken by a FEATURE FLAG
table in the baseline -- key, kind, default_on, rollout_pct, jsonb value --
which is a different concept that happens to share an English word. Putting
session timeouts in it would leave one table answering both "is this feature on
for 10% of users" and "how long is a token valid", and neither question would
be findable. This name mirrors `agentcore_timeout_settings`, which is what it
replaces.

THE POINT OF THIS TABLE IS THAT SOMETHING READS IT.

A settings page whose values nothing consults is the most convincing kind of
broken: it saves, it reloads, it shows the new number, and the behaviour never
changes. `app/api/auth.py` reads these on every mint instead of its module
constants, which is the half of this change that actually matters -- the table
on its own is decoration.

Global, no org_id: a token lifetime is a property of the deployment, not of a
tenant. If per-org policy is ever needed, `platform_org_session_policy` already
exists for it and is a different question.

Revision ID: 0003_platform_settings
Revises: 0002_platform_credentials
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0003_platform_settings"
down_revision = "0002_platform_credentials"
branch_labels = None
depends_on = None

TABLE = "platform_timeout_settings"

# Seeded to the values the code uses TODAY, so applying this changes no
# behaviour. A migration that silently retimes every session is not a schema
# change, it is an outage with a version number.
SEED = [
    ("session_timeout", "600", "sec",
     "How long an access token is valid. Read by /auth on every mint."),
    ("refresh_timeout", "604800", "sec",
     "How long a refresh token is valid, and the refresh cookie's lifetime."),
    ("persistent_cookie", "true", "bool",
     "Keep the user signed in across browser restarts."),
    ("redis_ttl", "3600", "sec",
     "Default expiry for cached objects. Advisory until a cache reads it."),
]


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("key", sa.TEXT(), nullable=False),
        # TEXT plus a unit, not a typed column per setting. The page edits a
        # value and a unit; the reader casts. A column per type would mean a
        # migration every time a setting is added.
        sa.Column("value", sa.TEXT(), nullable=False),
        sa.Column("unit", sa.TEXT(), nullable=True),
        sa.Column("description", sa.TEXT(), nullable=True),
        sa.Column("updated_by", sa.UUID(), nullable=True),
        sa.Column("updated_at", postgresql.TIMESTAMP(timezone=True),
                  server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("key", name=f"{TABLE}_pkey"),
        sa.CheckConstraint("unit IN ('sec','min','hours','days','bool','count')",
                           name=f"ck_{TABLE}_unit"),
        comment=(
            "Platform-wide timeouts the operator console edits. Global by "
            "design: a token lifetime is a property of the deployment, not of "
            "a tenant. Read by app/api/auth.py on every mint -- a value "
            "nothing reads is a setting that silently does nothing."),
    )

    op.execute(f"ALTER TABLE {TABLE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {TABLE} FORCE ROW LEVEL SECURITY")
    op.execute(f"""
        CREATE POLICY {TABLE}_rw ON {TABLE}
          FOR ALL TO platform_app_rw, platform_app_secrets
          USING (true) WITH CHECK (true)
    """)
    # Readable by the reporting role: these are timeouts, not secrets, and a
    # dashboard that cannot see them cannot explain a session expiring.
    op.execute(f"""
        CREATE POLICY {TABLE}_ro ON {TABLE}
          FOR SELECT TO platform_app_ro USING (true)
    """)
    op.execute(f'GRANT SELECT, INSERT, UPDATE ON {TABLE}'
               ' TO "platform_app_rw", "platform_app_secrets"')
    op.execute(f'GRANT SELECT ON {TABLE} TO "platform_app_ro"')

    for key, value, unit, description in SEED:
        op.execute(
            sa.text(f"INSERT INTO {TABLE} (key, value, unit, description)"
                    " VALUES (:k, :v, :u, :d) ON CONFLICT (key) DO NOTHING")
            .bindparams(k=key, v=value, u=unit, d=description))


def downgrade() -> None:
    op.execute(f"DROP POLICY IF EXISTS {TABLE}_ro ON {TABLE}")
    op.execute(f"DROP POLICY IF EXISTS {TABLE}_rw ON {TABLE}")
    op.drop_table(TABLE)
