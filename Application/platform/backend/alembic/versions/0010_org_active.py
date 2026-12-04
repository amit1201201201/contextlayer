"""organisations are active when created, not stuck in 'provisioning'

EVERY ORGANISATION IN THE DATABASE READ 'provisioning' -- all 119 of them --
because `platform_organizations.status` defaults to that and nothing ever moved
it on. The baseline's comment explains the intent: "Creation is a workflow
(Doc 02 3.8), never a row insert", so `provisioning` was meant to be the state
an org sat in while that workflow ran.

There is no such workflow. `POST /orgs` inserts the row and the org is usable
immediately -- bindings can be granted against it, identities added to it,
packages reported for it. A status column that says otherwise for every row
does not describe a state, it describes an abandoned intention, and an operator
reading the console cannot tell a healthy org from a stalled one because they
all look the same.

So creation now writes 'active', and the rows already stranded are moved with
it. `suspended`, `soft_deleted` and `erased` remain meaningful and are
untouched -- only the value nothing could ever leave is corrected.

If a provisioning workflow does arrive, it re-introduces the state at the
point it starts owning it, with a transition out.

Revision ID: 0010_org_active
Revises: 0009_platform_help
"""

from __future__ import annotations

from alembic import op

revision = "0010_org_active"
down_revision = "0009_platform_help"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE platform_organizations "
               "ALTER COLUMN status SET DEFAULT 'active'")
    # Only the stranded ones. An org somebody deliberately suspended or
    # soft-deleted must not be quietly reactivated by a schema change.
    op.execute("UPDATE platform_organizations SET status = 'active' "
               " WHERE status = 'provisioning'")


def downgrade() -> None:
    op.execute("ALTER TABLE platform_organizations "
               "ALTER COLUMN status SET DEFAULT 'provisioning'")
    # The rows are NOT moved back. Which of them were 'provisioning' before
    # this ran is not recorded anywhere, and guessing would mark live
    # organisations as half-built.
