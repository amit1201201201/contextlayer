"""One `min_stage` CHECK, found by what it constrains rather than by its name.

0054 tried to widen the check and instead added a second one beside it. This
schema's metadata carries a naming convention that DOUBLES the prefix — the
constraint 0053 created is really

    ck_helix_pulse_policies_ck_helix_pulse_policies_min_stage

so `DROP CONSTRAINT IF EXISTS ck_helix_pulse_policies_min_stage` matched nothing
and dropped nothing. `IF EXISTS` then turned that failure into silence, and the
`ADD` created a second constraint under the plain name. Both applied, so the
column accepted only their INTERSECTION — `draft | dev | prod` — and `uat`, the
whole point of 0054, was the one value refused.

That is worse than either constraint alone, and nothing failed while it was
happening: the migration reported success and the next `uat` write reported a
CHECK violation naming a constraint that looked correct.

So this one does not guess a name. It drops every check on the table whose
DEFINITION mentions `min_stage`, whatever they are called, and adds exactly one
back. Written that way deliberately — a migration that repairs a naming mistake
must not depend on the naming.

Revision ID: 0055_one_min_stage_check
Revises: 0054_pulse_min_stage_says_uat
"""
from alembic import op

revision = "0055_one_min_stage_check"
down_revision = "0054_pulse_min_stage_says_uat"
branch_labels = None
depends_on = None

_DROP_BY_DEFINITION = """
DO $$
DECLARE con record;
BEGIN
    FOR con IN
        SELECT conname
          FROM pg_constraint
         WHERE conrelid = 'helix_pulse_policies'::regclass
           AND contype = 'c'
           AND pg_get_constraintdef(oid) LIKE '%min_stage%'
    LOOP
        EXECUTE format(
            'ALTER TABLE helix_pulse_policies DROP CONSTRAINT %I', con.conname
        );
    END LOOP;
END $$;
"""


def upgrade() -> None:
    op.execute(_DROP_BY_DEFINITION)
    # Migrated, not dropped: a policy that said `test` meant UAT and still does.
    op.execute(
        "UPDATE helix_pulse_policies SET min_stage = 'uat' WHERE min_stage = 'test'"
    )
    op.execute(
        """
        ALTER TABLE helix_pulse_policies
          ADD CONSTRAINT ck_helix_pulse_policies_min_stage
          CHECK (min_stage IN ('draft', 'dev', 'uat', 'prod'))
        """
    )


def downgrade() -> None:
    op.execute(_DROP_BY_DEFINITION)
    op.execute(
        "UPDATE helix_pulse_policies SET min_stage = 'test' WHERE min_stage = 'uat'"
    )
    op.execute(
        """
        ALTER TABLE helix_pulse_policies
          ADD CONSTRAINT ck_helix_pulse_policies_min_stage
          CHECK (min_stage IN ('draft', 'dev', 'test', 'prod'))
        """
    )
