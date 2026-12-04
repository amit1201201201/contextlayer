"""platform_help_questions — the console's Help & Support FAQ, for both products

MOVED FROM AGENTCORE in shape, not in data: `agentcore_help_support_question`
holds 0 rows, so there is nothing to carry.

WHY `app` IS THREE-VALUED. Most of what an operator needs to know is true of
the platform regardless of product -- how to add a user, what a scope path is.
Some is not: package reporting differs between AgentCore and Helix. So an entry
is tagged 'platform' (shown on both) or named for one product, and the page
filters on it. Two separate tables, one per product, would duplicate every
platform-wide answer and let the copies drift.

Revision ID: 0009_platform_help
Revises: 0008_org_products
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0009_platform_help"
down_revision = "0008_org_products"
branch_labels = None
depends_on = None

SEED = [
    ("platform", "Who can sign in to this console?",
     "The platform operator: the address in PLATFORM_ROOT_EMAIL, or anyone "
     "whose AgentCore account has role 'root'. Both are accepted so a brand "
     "new deployment has an operator before AgentCore has seen anyone, and so "
     "an operator promoted through AgentCore keeps working."),
    ("platform", "How do I add a user when no organisation exists yet?",
     "Use New User on the User Management page and type the organisation name "
     "in the form. If no organisation matches, it is created with the user. "
     "You do not have to create the organisation first."),
    ("platform", "Why is the Role column empty for most people?",
     "Authentication moved to the control plane; authorisation did not. Role, "
     "department, created-by and expiry still live in AgentCore and are matched "
     "on email address, so a person who has signed up here but has never been "
     "given a product account has those columns blank."),
    ("platform", "I changed a timeout. Why is my session still the old length?",
     "Timeouts are read by the token issuer when a token is MINTED, so a change "
     "applies to the next sign-in or refresh, never to a session already open."),
    ("agentcore", "Where did AgentCore's Release Management page go?",
     "Here. Releases moved into the platform lineage so one page serves both "
     "products, and AgentCore's own page and tables were removed once this "
     "one replaced them."),
    ("helix", "Why does Helix show no packages?",
     "A service appears once it has reported at boot. Helix services that have "
     "never started do not appear at all -- an empty list means nothing has "
     "reported, not that nothing is installed."),
]


def upgrade() -> None:
    op.create_table(
        "platform_help_questions",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"),
                  nullable=False),
        sa.Column("app", sa.TEXT(), server_default=sa.text("'platform'::text"),
                  nullable=False),
        sa.Column("question", sa.TEXT(), nullable=False),
        sa.Column("answer", sa.TEXT(), nullable=False),
        sa.Column("sort_order", sa.INTEGER(), server_default=sa.text("0"),
                  nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.Column("updated_by", sa.UUID(), nullable=True),
        sa.Column("created_at", postgresql.TIMESTAMP(timezone=True),
                  server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", postgresql.TIMESTAMP(timezone=True),
                  server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="platform_help_questions_pkey"),
        sa.CheckConstraint("app IN ('platform','agentcore','helix')",
                           name="ck_platform_help_questions_app"),
        sa.CheckConstraint("length(btrim(question)) > 0 "
                           "AND length(btrim(answer)) > 0",
                           name="ck_platform_help_questions_not_blank"),
        comment=("Help & Support entries for the operator console. `app` is "
                 "'platform' when the answer is true of both products."),
    )
    op.create_index("ix_platform_help_questions_app", "platform_help_questions",
                    ["app", "sort_order"])

    op.execute("ALTER TABLE platform_help_questions ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE platform_help_questions FORCE ROW LEVEL SECURITY")
    op.execute("""
        CREATE POLICY platform_help_questions_rw ON platform_help_questions
          FOR ALL TO platform_app_rw, platform_app_secrets
          USING (true) WITH CHECK (true)
    """)
    op.execute("""
        CREATE POLICY platform_help_questions_ro ON platform_help_questions
          FOR SELECT TO platform_app_ro USING (true)
    """)
    op.execute('GRANT SELECT, INSERT, UPDATE, DELETE ON platform_help_questions'
               ' TO "platform_app_rw", "platform_app_secrets"')
    op.execute('GRANT SELECT ON platform_help_questions TO "platform_app_ro"')

    # Seeded, because a Help page that opens empty answers nothing and reads as
    # broken. Every entry below is a question this build has actually raised.
    for order, (app, question, answer) in enumerate(SEED):
        op.execute(sa.text("""
            INSERT INTO platform_help_questions (app, question, answer, sort_order)
            VALUES (:app, :q, :a, :n)
        """).bindparams(app=app, q=question, a=answer, n=order))


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS platform_help_questions_ro "
               "ON platform_help_questions")
    op.execute("DROP POLICY IF EXISTS platform_help_questions_rw "
               "ON platform_help_questions")
    op.drop_index("ix_platform_help_questions_app",
                  table_name="platform_help_questions")
    op.drop_table("platform_help_questions")
