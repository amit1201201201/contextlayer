"""The Compose surface may record a decision.

``POST /reconciliation/{id}:answer`` — the "answer in your own words" door, the
one that captures *"same person, but payroll is authoritative"* instead of
flattening it onto Accept or Reject — declares ``surface: str = "compose"`` as
its default (``AnswerBody``, ``app/api/reconcile_routes.py``). It passes that
value straight through to ``reconcile.decide``.

``ck_helix_reconciliation_decisions_surface`` permitted only ``'atlas'`` and
``'autopilot'``.

So **every call to that endpoint that did not explicitly override the surface
raised a CheckViolation** — a 500, after the model had already been asked to
interpret the sentence. Verified against the running service: the identical
request succeeds with ``surface='atlas'`` and fails with the default.

The endpoint, its Pydantic default and its docstring all say Compose is a
first-class place to answer an identity question. The database was the only
component that disagreed, and it disagreed silently until the INSERT. Since the
product is moving the merge / keep-distinct / in-my-own-words questions INTO
Compose — where the person still has the generation in their head — the
vocabulary has to admit the surface they will be answering from.

**Widened, not dropped.** ``surface`` still cannot be an arbitrary string: it
names where a human decision was taken, and "somewhere" is not an audit trail.
``NULL`` remains permitted for the rows written before the column existed.

Revision ID: 0044_reconcile_surface_compose
Revises: 0043_grant_self_approval
"""

from __future__ import annotations

from alembic import op

revision = "0044_reconcile_surface_compose"
down_revision = "0043_grant_self_approval"
branch_labels = None
depends_on = None

TABLE = "helix_reconciliation_decisions"
CONSTRAINT = "ck_helix_reconciliation_decisions_surface"

#: Compose joins the vocabulary. Atlas and Autopilot are unchanged.
WIDENED = "surface IS NULL OR surface IN ('atlas','autopilot','compose')"
ORIGINAL = "surface IS NULL OR surface IN ('atlas','autopilot')"


#: Raw DDL, deliberately.
#:
#: `op.drop_constraint(CONSTRAINT, ...)` re-applies the metadata naming
#: convention to a name that is ALREADY in its final form, producing
#: `ck_helix_reconciliation_decisions_ck_helix_reconciliati_4ab9` -- a
#: constraint that does not exist, so the migration dies mid-run having
#: committed nothing and leaving the lineage one revision behind. The
#: convention is right for `sa.CheckConstraint(name="surface")` in the model
#: and wrong for a literal name here, and raw SQL is the way to say exactly
#: which object is meant.


def upgrade() -> None:
    op.execute(f"ALTER TABLE {TABLE} DROP CONSTRAINT {CONSTRAINT}")
    op.execute(f"ALTER TABLE {TABLE} ADD CONSTRAINT {CONSTRAINT} CHECK ({WIDENED})")


def downgrade() -> None:
    # Rows recorded from Compose would violate the original rule. They are real
    # decisions taken by real people, so they are re-surfaced as 'atlas' rather
    # than deleted -- Compose IS an Atlas-layer act, and the ledger entry keeps
    # the precise provenance either way.
    op.execute(
        f"UPDATE {TABLE} SET surface = 'atlas' WHERE surface = 'compose'"  # noqa: S608
    )
    op.execute(f"ALTER TABLE {TABLE} DROP CONSTRAINT {CONSTRAINT}")
    op.execute(f"ALTER TABLE {TABLE} ADD CONSTRAINT {CONSTRAINT} CHECK ({ORIGINAL})")
