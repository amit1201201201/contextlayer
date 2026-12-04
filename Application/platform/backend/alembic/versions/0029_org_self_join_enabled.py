"""an organisation can accept self-signups without naming email domains

Revision ID: 0029_self_join_enabled
Revises: 0028_self_join_domains
Create Date: 2026-08-24

WHY 0028 WAS NOT ENOUGH. It keyed self-signup on the email domain, which is a
poor discriminator and a worse policy: it ties membership to whatever address
somebody happens to use, breaks for contractors and personal addresses, and
makes the rule invisible to anyone reading the organisation. Asked for a
generic mechanism instead.

`self_join_enabled` is that mechanism: a switch on the organisation, meaning
"people who sign up may join this organisation as a consumer". No addresses, no
pattern matching, nothing to keep in step with an identity provider.

WHY A SWITCH AND NOT "THE ONLY ORGANISATION". Deriving it -- "if the deployment
has exactly one organisation, join it" -- needs no configuration at all, and
that is exactly what makes it wrong: it would silently start admitting
self-signups on every existing single-tenant deployment the moment this shipped,
without anybody choosing it, and would silently STOP the day a second
organisation was created. A rule that turns itself on and off as a side effect
of unrelated work is not a policy anybody can rely on.

DEFAULT FALSE, so every existing organisation opts out and every deployment
behaves exactly as it does today until somebody turns it on deliberately.

`self_join_domains` (0028) SURVIVES as an optional NARROWING, not a
prerequisite. Enabled with no domains means anyone who signs up may join;
enabled with domains means only those addresses may. It can restrict, never
grant -- which is the safe direction for a column to have.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0029_self_join_enabled"
down_revision = "0028_self_join_domains"
branch_labels = None
depends_on = None

TABLE = "platform_organizations"
COLUMN = "self_join_enabled"


def upgrade() -> None:
    op.add_column(
        TABLE,
        sa.Column(
            COLUMN,
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
            comment=(
                "When true, a person who signs up joins this organisation as "
                "consumer. self_join_domains, if set, narrows that to those "
                "addresses. False for every existing organisation, so nothing "
                "changes until an operator turns it on."
            ),
        ),
    )


def downgrade() -> None:
    op.drop_column(TABLE, COLUMN)
