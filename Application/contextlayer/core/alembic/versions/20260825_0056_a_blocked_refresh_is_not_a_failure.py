"""A refresh waiting on an identity decision is `blocked`, not `failed`.

A rebuild that finds new cross-source overlap stops at MEDIATE and asks a human
whether two columns are the same identity — whether `employees.employee_no` and
`payslips.staff_ref` name one person. That is a judgement, it is the whole
reason MEDIATE exists, and a scheduled refresh has nobody standing there to be
asked.

The first real refresh over a real schema change ended `failed — Unresolved
cross-source identity questions`. That was better than pretending it had
succeeded, and still wrong in a way that matters: `failed` reads as a defect,
sends the reader to the logs, and offers nothing to do. The truthful state is
that the run is FINE and is waiting on nine answers.

So `blocked` joins the vocabulary, and it is deliberately NOT terminal:
`watermark_for` counts only `complete` and `no_changes`, so a blocked run does
not advance the watermark and the changes it saw are still pending. The
single-flight index keeps it in flight, so nothing else starts over the top of
it — a second refresh would ask the same nine questions again.

Constraints are dropped BY WHAT THEY CONSTRAIN, not by a guessed name. 0054
guessed one and silently added a second CHECK beside the first; this table's
real name is `ck_helix_pulse_runs_ck_helix_pulse_runs_state`, doubled by the
metadata's naming convention.

Revision ID: 0056_blocked_is_not_failed
Revises: 0055_one_min_stage_check
"""
from alembic import op

revision = "0056_blocked_is_not_failed"
down_revision = "0055_one_min_stage_check"
branch_labels = None
depends_on = None

_DROP_STATE_CHECK = """
DO $$
DECLARE con record;
BEGIN
    FOR con IN
        SELECT conname
          FROM pg_constraint
         WHERE conrelid = 'helix_pulse_runs'::regclass
           AND contype = 'c'
           AND pg_get_constraintdef(oid) LIKE '%detecting%'
    LOOP
        EXECUTE format(
            'ALTER TABLE helix_pulse_runs DROP CONSTRAINT %I', con.conname
        );
    END LOOP;
END $$;
"""


def upgrade() -> None:
    op.execute(_DROP_STATE_CHECK)
    op.execute(
        """
        ALTER TABLE helix_pulse_runs
          ADD CONSTRAINT ck_helix_pulse_runs_state
          CHECK (state IN ('detecting', 'planning', 'no_changes', 'running',
                           'blocked', 'awaiting_approval', 'applying',
                           'complete', 'failed', 'rejected', 'cancelled'))
        """
    )
    # In flight, so nothing laps a run that is waiting on a person.
    op.execute("DROP INDEX IF EXISTS uq_helix_pulse_runs_single_flight")
    op.execute(
        """
        CREATE UNIQUE INDEX uq_helix_pulse_runs_single_flight
            ON helix_pulse_runs (org_id, product_id)
         WHERE state IN ('detecting', 'planning', 'running', 'blocked',
                         'awaiting_approval', 'applying')
        """
    )
    # Where the answers are given, and how many are outstanding. Nullable: only
    # a blocked run has either.
    op.execute(
        "ALTER TABLE helix_pulse_runs "
        "  ADD COLUMN IF NOT EXISTS checkpoint_id uuid, "
        "  ADD COLUMN IF NOT EXISTS blocked_on integer"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE helix_pulse_runs "
        "  DROP COLUMN IF EXISTS checkpoint_id, "
        "  DROP COLUMN IF EXISTS blocked_on"
    )
    op.execute("DROP INDEX IF EXISTS uq_helix_pulse_runs_single_flight")
    op.execute(
        """
        CREATE UNIQUE INDEX uq_helix_pulse_runs_single_flight
            ON helix_pulse_runs (org_id, product_id)
         WHERE state IN ('detecting', 'planning', 'running',
                         'awaiting_approval', 'applying')
        """
    )
    op.execute(_DROP_STATE_CHECK)
    op.execute(
        """
        ALTER TABLE helix_pulse_runs
          ADD CONSTRAINT ck_helix_pulse_runs_state
          CHECK (state IN ('detecting', 'planning', 'no_changes', 'running',
                           'awaiting_approval', 'applying', 'complete',
                           'failed', 'rejected', 'cancelled'))
        """
    )
