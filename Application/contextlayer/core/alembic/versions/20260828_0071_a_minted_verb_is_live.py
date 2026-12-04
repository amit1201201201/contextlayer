"""A verb the engine mints is vocabulary immediately.

`0070_verbs_await_approval` withheld a newly minted verb from the next build
until somebody approved it. The reasoning was sound and the observed problem was
real -- `located_in`, `located_at` AND `is_located_in` for one relationship. But
it shipped a gate with **no way through it**:

  · no API route writes `approval_state` (no `:approve` on the registry),
  · no screen in `frontend/src` reads the column at all,
  · every one of the 54 rows already marked `approved` on the reference org has
    `approved_by IS NULL` and `approved_at IS NULL` -- they were grandfathered by
    0070 itself, not decided by a person.

So the only rows that ever reached `proposed` were the ones minted AFTER 0070,
and nothing could ever move them. Twelve verbs sat there permanently:
`determines`, `works_under`, `reports_through`, `graded_as`, `staff_member_of`,
`has_manager`, `belongs_to_department`, `has_grade`, `has_head`,
`has_parent_department`, `held_by`, `rated_for`.

Those are not junk. They are the specific, well-formed verbs a build minted
after the engine was fixed to stop reaching for `relates_to`. Withheld, they
were absent from the next build's offered vocabulary, so that build could
express nothing precisely and fell back on the one thing always available: a
builtin. Measured on HR Transform immediately before this migration -- ten
relationships survived synthesis and every single one was spelled `part_of`.

That is the same failure 0070 set out to prevent, reached from the other side.
The old failure was one meaning wearing three names. The new one is every
meaning wearing the same name, which is worse: three spellings can be merged
later, and a graph that says only `part_of` has already lost the distinctions.

**The decision this migration records** (Pranjal, 28 Aug 2026): a minted verb is
live on mint. New use cases arrive constantly and each needs vocabulary the
platform's 27 builtins do not have; making a human ratify each one, through a
surface that does not exist, buys nothing and costs the relationship layer.

Duplicate control does NOT go away with the gate -- it moves to where it always
belonged, in code that runs every time. `predicates.shape()` and
`predicates.register()` both fold orthographic variants through `verb_stem()`
and hand back the verb that already exists, so a second spelling of a sanctioned
meaning is answered with the first rather than registered beside it. That check
is automatic and needs nobody's attention, which is the difference between a
canonicalisation and a queue.

The column, its CHECK and `rejected` all STAY. Retiring a verb is the capability
this table actually lacks, and the state machine that work will need is already
here; nothing is gained by tearing it out and adding it back.

Revision ID: 0071_a_minted_verb_is_live

KEPT UNDER 32 CHARACTERS -- `alembic_version_helix.version_num` is
`varchar(32)`, and a longer id applies every statement and then fails on the
bookkeeping UPDATE, naming the version table rather than the length.
Revises: 0070_verbs_await_approval
"""

from __future__ import annotations

from alembic import op

revision = "0071_a_minted_verb_is_live"
down_revision = "0070_verbs_await_approval"
branch_labels = None
depends_on = None

TABLE = "helix_edge_type_registry"


def upgrade() -> None:
    # 1. A NEW ROW IS LIVE. `predicates.register()` also names the state
    #    explicitly, so the two agree and neither depends on the other; a
    #    default is what protects every OTHER insert path into this table.
    op.execute(f"ALTER TABLE {TABLE} ALTER COLUMN approval_state SET DEFAULT 'approved'")

    # 2. RELEASE WHAT IS ALREADY TRAPPED.
    #
    #    Only `proposed` is touched. A `rejected` verb was refused on purpose
    #    and stays refused -- sweeping it up with the rest would turn one
    #    person's decision into a silent reversal, which is the failure mode
    #    this migration is itself trying not to repeat.
    #
    #    `approved_by` stays NULL deliberately. Nobody approved these, and
    #    writing a user id would be inventing an audit record. The migration's
    #    own name is the provenance.
    op.execute(
        f"""
        UPDATE {TABLE}
           SET approval_state = 'approved',
               approved_at    = now()
         WHERE approval_state = 'proposed'
        """
    )

    # 3. EVERY MIGRATION IN THIS LINEAGE ENDS HERE. New grants are reconciled
    #    for the roles that read this table; skipping it leaves the app able to
    #    see a column it cannot select.
    op.execute("SELECT helix_reconcile_grants()")


def downgrade() -> None:
    # The default goes back. Rows are NOT returned to `proposed`: this
    # migration cannot tell which of them 0070 grandfathered from which it
    # released, and guessing would withhold verbs that were live before either
    # migration existed.
    op.execute(f"ALTER TABLE {TABLE} ALTER COLUMN approval_state SET DEFAULT 'proposed'")
    op.execute("SELECT helix_reconcile_grants()")
