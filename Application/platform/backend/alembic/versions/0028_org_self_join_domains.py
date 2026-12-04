"""let an organisation accept self-signups from its own email domains

Revision ID: 0028_self_join_domains
Revises: 0027_org_unit_updated_by
Create Date: 2026-08-24

THE PROBLEM THIS SOLVES. Signup creates a PERSON and nothing else -- no
organisation, no principal, no binding -- and that is deliberate: "putting them
in an org is the operator's act, in the console."

AgentCore tolerates that state because `agentcore_user.org_id` is NULLABLE and
its row grants nothing. Helix cannot: a Helix role IS a `platform_role_bindings`
row, `org_id` is NOT NULL, the RLS policy is `org_id = app_current_org()`, and
`/me/orgs?product=helix` filters on the bindings join. A person with no
organisation therefore has no Helix identity to resolve, and the product refuses
them. Measured alternative: making the org optional would touch 577 uses of
`.org_id` and 200 routes behind `get_scoped`, which is not a change anybody
should make to admit a consumer.

So the person needs an organisation. The only real question is WHO DECIDES, and
this column is the answer: an operator names the email domains their
organisation accepts, once, instead of approving each person. Setting it is
still the operator's act -- it is the same act, moved earlier and made a policy.

WHY NOT REUSE `platform_identity_providers.allowed_email_domains`. That column
already maps domains to an org, and it means something narrower: "which domains
may sign in THROUGH THIS IDENTITY PROVIDER". Borrowing it would make configuring
SSO silently also open password self-signup, which is a different decision that
an operator did not make. Two meanings, one column, is how a control gets
widened by accident.

DEFAULT NULL, AND THAT IS THE SAFETY PROPERTY. Every existing organisation gets
NULL, no organisation accepts a self-signup, and every signup behaves exactly as
it does today. The feature is inert until somebody deliberately turns it on for
one organisation.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0028_self_join_domains"
down_revision = "0027_org_unit_updated_by"
branch_labels = None
depends_on = None

TABLE = "platform_organizations"
COLUMN = "self_join_domains"


def upgrade() -> None:
    op.add_column(
        TABLE,
        sa.Column(
            COLUMN,
            sa.ARRAY(sa.Text()),
            nullable=True,
            comment=(
                "Email domains whose self-signups join this organisation as "
                "consumer. NULL or empty means nobody self-joins, which is the "
                "default and the existing behaviour."
            ),
        ),
    )

    # LOWERCASE, ENFORCED. A domain is case-insensitive, and the lookup at
    # signup compares lowercase. Storing 'PwC.com' would create a rule that
    # silently never matches -- an operator would set it, watch it do nothing,
    # and have no way to see why. Refusing the row is the kinder failure.
    #
    # Written without a subquery: `CHECK (col = ARRAY(SELECT lower(d) FROM
    # unnest(col)))` is the obvious form and Postgres refuses it outright --
    # "cannot use subquery in check constraint". Flattening to a string and
    # comparing it lowercased asks the same question with only scalar
    # functions, which a CHECK will accept.
    op.execute(f"""
        ALTER TABLE {TABLE}
          ADD CONSTRAINT ck_{TABLE}_self_join_domains_lowercase
          CHECK ({COLUMN} IS NULL
                 OR array_to_string({COLUMN}, ',')
                    = lower(array_to_string({COLUMN}, ',')))
    """)

    # ONE ORGANISATION PER DOMAIN is NOT enforced here, deliberately.
    #
    # Two organisations claiming 'pwc.com' would make the signup lookup
    # ambiguous, and a unique index across an unnested array is not something
    # Postgres will express -- an expression index cannot span rows produced by
    # unnest.
    #
    # So the guarantee lives where it can actually be made: the signup lookup
    # REFUSES TO GUESS when more than one organisation matches, and falls back
    # to today's behaviour of creating the person only. An ambiguous rule that
    # picks one silently is worse than one that does nothing, because the
    # person lands in a tenant nobody chose for them.


def downgrade() -> None:
    op.execute(f"ALTER TABLE {TABLE} DROP CONSTRAINT IF EXISTS "
               f"ck_{TABLE}_self_join_domains_lowercase")
    op.drop_column(TABLE, COLUMN)
