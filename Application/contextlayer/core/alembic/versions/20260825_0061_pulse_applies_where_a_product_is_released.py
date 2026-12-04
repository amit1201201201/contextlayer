"""Where Pulse applies is the release console's answer, not a second one.

`helix_pulse_policies.min_stage` was a per-product control on the Pulse tab —
"only refresh from", four buttons — asking an operator to restate something the
release console already knows. A product is in UAT or it is in Prod, and a
refresh belongs to whichever of those it is released in.

Two answers to one question is one answer too many: a policy left at `dev` while
the product sat in UAT ran refreshes against a stage nobody was releasing from,
and the operator could not tell from the Operations page that it would.

**The rule is now `uat` — released.** Below that a "refresh" is not a refresh:
there is no served bundle to replace on a draft, so the same work is a build,
and Compose is where its cost is visible before it is spent.

Existing rows are normalised rather than left to drift. `min_stage` stays a
column and `save_policy` still honours an explicit value, because the
enforcement tests construct a policy at each stage to prove the gate refuses
correctly — but nothing reachable from a client can set it any more, so a row
that disagrees with this rule can no longer be created.

REPARENTED ONTO THE MERGE, NOT ONTO 0060.

This was written against `0060_a_baseline_is_a_fact` while the row-delta branch
was the only lineage in sight. `0061_merge_deltas_and_model_gate` has since
joined that branch to the model-registration one, so descending from 0060
directly would leave TWO heads again — the merge on one side, this and
`0062_what_a_model_costs` on the other. Helix runs `alembic upgrade head`
(singular) on boot, so a second head is a startup failure before anything
serves, exactly as 0061_merge records for the fork it healed.

Nothing about the statement below changes: `min_stage` lives on
`helix_pulse_policies`, which the other branch does not touch.

Revision ID: 0061_pulse_where_released
Revises: 0061_merge_deltas_and_model_gate
"""
from alembic import op

revision = "0061_pulse_where_released"
down_revision = "0061_merge_deltas_and_model_gate"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Only the rows BELOW the floor move. A policy already at `prod` was a
    # deliberate narrowing by whoever set it, and widening it here would start
    # refreshing a product somebody had held back — the opposite of the problem
    # this migration exists to fix.
    op.execute(
        "UPDATE helix_pulse_policies"
        "   SET min_stage = 'uat', updated_at = now()"
        " WHERE min_stage IN ('draft', 'dev')"
    )
    op.execute("SELECT helix_reconcile_grants()")


def downgrade() -> None:
    # Irreversible by nature: the values these rows held before are not
    # recoverable, and inventing `dev` for all of them would assert something
    # untrue about products that never had it.
    pass
