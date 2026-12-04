"""An admin may promote their own product. `helix.promotion.approve` is not dual_control.

**The owner's decision, and the comparison it was made against.** AgentCore —
the other product on this database — lets any admin, `department_admin`
included, publish an agent straight to Prod: no request, no reviewer, no wait.
Only a developer's publish becomes an approval request. Helix required a second
person for everyone, so a Workspace Admin who built a product in their own
workspace could not ship it, while the agent beside it shipped alone. That
difference had no explanation, and the platform now answers the same way twice.

WHAT THIS COLUMN DOES AND DOES NOT DO. `risk_class = 'dual_control'` is read in
exactly one place: `governance.refuse_self_approval`, which treats it as "tier
is not enough, a dual_control action needs a second person or recorded
break-glass". Dropping to `high` hands the question back to the tier —
`platform_roles.can_approve`, which is TRUE for `super_admin`,
`workspace_admin` and `reviewer`, and FALSE for `creator`. A Creator still
cannot bless their own release.

`helix.product.promote.prod` STAYS `dual_control` and is deliberately left
alone. It is the raw promote capability rather than the approval one, no call
site passes it to `refuse_self_approval` today, and leaving it marked keeps the
stronger statement available for whatever asks the question next.

WHY A MIGRATION RATHER THAN AN EDIT TO 0023. That migration is history and has
already run everywhere. Re-running installs would still seed `dual_control`
from its own table, and this then corrects it — which is the intended order:
each migration says what changed and when, and 0023's row remains the true
record of what the rule was before today.

**Nothing is recorded less.** The promotion still writes `self_approved = true`
on `helix_product_versions`; the CHECK added in `0045_release_self_approval`
admits the row only BECAUSE that flag is set, and `WHERE self_approved` still
answers "which releases skipped review" in one query. That is the part
AgentCore genuinely lacks: four of its five Prod deployments carry no approval
row at all, so the same question has no answer there.

Revision ID: 0031_admin_promotes_own
Revises: 0030_upsert_person_email_link
"""
from alembic import op

revision = "0031_admin_promotes_own"
down_revision = "0030_upsert_person_email_link"
branch_labels = None
depends_on = None

ACTION = "helix.promotion.approve"


def upgrade() -> None:
    # `high` and not `medium`: approving a promotion is still one of the most
    # consequential things anybody does here — it is the act that puts
    # something in front of customers. What changed is who may be the second
    # pair of eyes, not how much the action matters.
    op.execute(
        "UPDATE platform_action_catalogue "
        "   SET risk_class = 'high' "
        f" WHERE key = '{ACTION}' AND risk_class = 'dual_control'"
    )


def downgrade() -> None:
    # Putting the label back WITHOUT the code that reads it would restore the
    # exact defect the dual_control work existed to close: a catalogue
    # advertising two-person control that nothing enforces. So this is only
    # correct alongside reverting `governance.DUAL_CONTROL_ACTIONS`, and the
    # conformance test `test_dual_control.py` is what catches the half-revert —
    # it compares the live catalogue against the code's set and fails on drift
    # in either direction.
    op.execute(
        "UPDATE platform_action_catalogue "
        "   SET risk_class = 'dual_control' "
        f" WHERE key = '{ACTION}' AND risk_class = 'high'"
    )
