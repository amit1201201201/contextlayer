"""A product has three environments: Dev, UAT and Prod.

`stage` was carrying two facts at once. `test` and `uat` were never two
environments — they were one environment and two states of it: a frozen
candidate nobody had decided on, and a candidate that had cleared the release
gate. The word `test` on a screen read as a fourth environment that does not
exist, and `stageLabel` in the frontend had already been made to map it away.

Merging the two values without replacing what they encoded would have deleted
the UAT gate: `promoted_at` cannot stand in, because it is set only on
promotion to Prod — both approved UAT rows in this database carry NULL. With
one value for both states, an unreviewed candidate becomes indistinguishable
from an approved one, and `freeze_candidate`'s in-flight check starts matching
versions that have already shipped to UAT.

So the fact is moved rather than dropped. After this migration:

    stage      the ENVIRONMENT. 'uat' or 'prod', nothing else.
    approved_at  NULL  -> a frozen candidate, awaiting the UAT gate
                 set   -> it cleared the gate, and who decided it is beside it

Every `stage = 'test'` in the code becomes `stage = 'uat' AND approved_at IS
NULL`, and every `stage = 'uat'` becomes `... AND approved_at IS NOT NULL`.

A version is still never `dev`. Dev is the Lake curated in place, and it lives
as columns on `helix_context_products` — there is no frozen artefact there to
carry a row here. Three environments; two of them have versions.

`ck_helix_product_versions_prod_was_approved` is new and could not be expressed
before: a version in Prod must have cleared UAT. Under the old vocabulary that
was an invariant nothing enforced, because 'prod' said nothing about the gate.
"""
from __future__ import annotations

from alembic import op

revision = "0072_three_environments"
down_revision = "0071_a_person_is_told"
branch_labels = None
depends_on = None

TABLE = "helix_product_versions"


def upgrade() -> None:
    # ADD COLUMN **IF NOT EXISTS**, and the reason is `0001_graph_foundation`.
    #
    # That migration does not create its eleven tenant tables from frozen DDL:
    # it imports `app.db.base.helix_metadata` and builds them from the models
    # as they are declared TODAY. So on a database that already existed when
    # this migration was written, `0001` created `helix_product_versions`
    # without these two columns and the plain `add_column` below worked. On a
    # FRESH database -- a new environment, a dropped-and-recreated local, CI --
    # `0001` now creates the table with `approved_at`/`approved_by` already on
    # it, because the model carries them, and the unconditional ADD COLUMN
    # failed with DuplicateColumn. The whole chain then rolled back and Helix
    # came up with no schema at all, which is how this was found.
    #
    # `IF NOT EXISTS` is the same treatment `0013_consumption` already applies
    # for the same reason. It is idempotent on both paths: the column is added
    # where `0001` did not supply it, and skipped where it did. The backfills
    # below are unchanged and correct either way -- on a fresh database they
    # simply match no rows.
    op.execute(f"ALTER TABLE {TABLE} ADD COLUMN IF NOT EXISTS approved_at timestamptz")
    op.execute(f"ALTER TABLE {TABLE} ADD COLUMN IF NOT EXISTS approved_by uuid")

    # THE DECISION ITSELF IS THE BEST SOURCE. `helix_approval_request` holds
    # who reviewed each version and when; reading it back is the only backfill
    # that recovers a real approver rather than inventing one.
    op.execute(
        f"""
        UPDATE {TABLE} v
           SET approved_at = r.reviewed_at,
               approved_by = r.reviewed_by
          FROM helix_approval_request r
         WHERE r.subject_type = 'product_version'
           AND r.subject_id = v.id
           AND r.decision = 'approved'
           AND r.reviewed_at IS NOT NULL
           AND v.stage IN ('uat', 'prod')
        """
    )

    # THE FALLBACK, and it deliberately leaves `approved_by` NULL. A version
    # that reached UAT or Prod before the approval spine recorded decisions
    # did clear a gate -- the stage is the evidence -- but nothing here knows
    # who decided it. Writing a plausible name would be worse than an honest
    # blank: `approved_by` is read by the four-eyes checks, and a guess there
    # is a fabricated audit trail.
    op.execute(
        f"""
        UPDATE {TABLE}
           SET approved_at = COALESCE(promoted_at, updated_at, frozen_at, created_at)
         WHERE stage IN ('uat', 'prod')
           AND approved_at IS NULL
        """
    )

    # THE RENAME, and it must run AFTER both backfills. A `test` row turned
    # into `uat` first would be swept up by the fallback above and marked
    # approved -- the exact control this migration exists to preserve, deleted
    # by its own ordering.
    op.execute(f"UPDATE {TABLE} SET stage = 'uat' WHERE stage = 'test'")

    # DROP IF EXISTS, THEN ADD -- for the same `0001_graph_foundation` reason
    # given above the ADD COLUMNs. Postgres has no `ADD CONSTRAINT IF NOT
    # EXISTS`, so drop-then-add is the idempotent form, and it is the one
    # `0013_consumption` already uses in this lineage. On a database that
    # predates this migration the DROP clears the old constraint and the ADD
    # installs the new one; on a fresh database, where `0001` already built
    # both from the model, the DROP clears what it made and the ADD puts back
    # an identical definition. Neither path can raise DuplicateObject, and
    # neither can raise UndefinedObject on a constraint that was never there.
    op.execute(f"ALTER TABLE {TABLE} DROP CONSTRAINT IF EXISTS ck_{TABLE}_stage")
    op.execute(
        f"ALTER TABLE {TABLE} ADD CONSTRAINT ck_{TABLE}_stage "
        f"CHECK (stage IN ('uat', 'prod'))"
    )
    op.execute(f"ALTER TABLE {TABLE} DROP CONSTRAINT IF EXISTS ck_{TABLE}_prod_was_approved")
    op.execute(
        f"ALTER TABLE {TABLE} ADD CONSTRAINT ck_{TABLE}_prod_was_approved "
        f"CHECK (stage <> 'prod' OR approved_at IS NOT NULL)"
    )

    # The grants table speaks the same vocabulary and has no CHECK at all,
    # which is how three `dev` grants got in past an API that forbids them.
    # Those are left exactly as found -- they are a pre-existing defect to be
    # reported, not silently rewritten under cover of a rename.
    op.execute("UPDATE helix_consumption_grants SET stage = 'uat' WHERE stage = 'test'")

    # THE DOMAIN IS WHERE `test` ACTUALLY LIVED. Six columns across Helix and
    # the platform are typed `helix_stage_t`, and while it admits `test` the
    # word is still a legal value everywhere -- any future writer can put it
    # back, and the per-table CHECK above only guards one of the six. Narrowing
    # the domain is what makes three environments true of the database rather
    # than of one table.
    #
    # `dev` STAYS. A product version is never dev, but a grant may be, and
    # three such rows exist; the domain is shared, so it has to admit the union
    # of what its columns legitimately hold.
    op.execute("ALTER DOMAIN helix_stage_t DROP CONSTRAINT helix_stage_t_check")
    op.execute("ALTER DOMAIN helix_stage_t ADD CONSTRAINT helix_stage_t_check "
               "CHECK (VALUE IN ('dev', 'uat', 'prod'))")


def downgrade() -> None:
    # THE DOMAIN WIDENS FIRST. Every statement below writes `test` back, and
    # each one would be refused while the narrowed constraint still stands.
    op.execute("ALTER DOMAIN helix_stage_t DROP CONSTRAINT helix_stage_t_check")
    op.execute("ALTER DOMAIN helix_stage_t ADD CONSTRAINT helix_stage_t_check "
               "CHECK (VALUE IN ('dev', 'test', 'uat', 'prod'))")
    op.execute(f"ALTER TABLE {TABLE} DROP CONSTRAINT ck_{TABLE}_prod_was_approved")
    op.execute(f"ALTER TABLE {TABLE} DROP CONSTRAINT ck_{TABLE}_stage")

    # BACK TO TWO STATES IN ONE COLUMN, and this is the only order that
    # survives: unapproved UAT rows become `test` again while `approved_at` is
    # still there to identify them. Dropping the column first would lose the
    # distinction, and every candidate would come back looking approved.
    op.execute(f"UPDATE {TABLE} SET stage = 'test' WHERE stage = 'uat' AND approved_at IS NULL")

    op.execute(
        f"ALTER TABLE {TABLE} ADD CONSTRAINT ck_{TABLE}_stage "
        f"CHECK (stage IN ('test', 'uat', 'prod'))"
    )
    op.execute("UPDATE helix_consumption_grants SET stage = 'test' WHERE stage = 'uat'")

    op.drop_column(TABLE, "approved_by")
    op.drop_column(TABLE, "approved_at")
