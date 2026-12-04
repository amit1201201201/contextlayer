"""A policy waiver is a decision nobody signed.

`ck_helix_pulse_runs_decided` demanded that any MANUAL run reaching `complete`
or `rejected` name its decider. That was true when every manual refresh stopped
at a human gate. It stopped being true when `require_approval` began defaulting
to false: the waived path calls `apply_run(actor=None)` deliberately -- a null
`decided_by` is how the ledger tells "a policy waived this" apart from
"somebody approved it" -- and the final `_set_state(..., 'complete')` then
violated the check.

The damage was not a failed run. `apply_run` raises on its LAST statement, so
the whole transaction rolled back: the resync, the recompile and the version
advance were all undone, the run never left `applying`, its `pulse_refresh` job
stayed `queued`, and the worker leased it again and re-ran the entire pipeline.
Observed on `new HR product` -- run ba6ccdde detected one new document and
executed capture, rebuild, synthesis and resync twice, landing nothing.

`rejected` keeps the guard, and keeps it for every trigger, because there is no
automatic rejection anywhere: `reject_run` is reachable only from the route,
which always passes `principal.user_id`. A rejection with no rejecter is still
a contradiction and still refused.

`complete` drops it. A completion may legitimately have no signatory, and
`decision_note` carries the reason ("approval waived by policy"). The property
the constraint was protecting -- that no one can be shown an approval nobody
made -- is unharmed: `decided_by` is null precisely when nobody decided.
"""
from alembic import op

revision = "0083_a_waiver_is_not_a_signature"
down_revision = "0082_join_the_two_0081_forks"
branch_labels = None
depends_on = None

_OLD = ("state NOT IN ('complete', 'rejected') OR decided_by IS NOT NULL "
        "OR trigger <> 'manual'")
_NEW = "state <> 'rejected' OR decided_by IS NOT NULL"


# RAW SQL FOR THE DROPS, deliberately. This tree sets a naming convention, so
# `op.drop_constraint` re-applies the `ck_%(table_name)s_` prefix to a name that
# already carries it and asks the database for
# `ck_helix_pulse_runs_ck_helix_pulse_runs_ck_helix_pulse__397a`, which has
# never existed. `create_check_constraint` is left alone: the same convention
# is what produced the doubled name in the first place, so passing the short
# name back through it reproduces the original exactly.
_NAME = "ck_helix_pulse_runs_ck_helix_pulse_runs_decided"


def upgrade() -> None:
    op.execute(f"ALTER TABLE helix_pulse_runs DROP CONSTRAINT {_NAME}")
    op.create_check_constraint("ck_helix_pulse_runs_decided",
                               "helix_pulse_runs", _NEW)


def downgrade() -> None:
    # Rows this migration made legal exist by now -- manual runs completed
    # under a waiver, with no decider. Re-adding the old check over them would
    # fail, so they are moved to the state they would have reached had the
    # constraint never been widened: `failed`, saying why. That is a lossy
    # rollback and it is the honest one; inventing a `decided_by` to satisfy
    # the check would forge an approval.
    op.execute(
        "UPDATE helix_pulse_runs "
        "   SET state = 'failed', "
        "       error = 'Completed under a waived approval; the decider "
        "constraint was restored by a downgrade.' "
        " WHERE state = 'complete' AND decided_by IS NULL AND trigger = 'manual'"
    )
    op.execute(f"ALTER TABLE helix_pulse_runs DROP CONSTRAINT {_NAME}")
    op.create_check_constraint("ck_helix_pulse_runs_decided",
                               "helix_pulse_runs", _OLD)
