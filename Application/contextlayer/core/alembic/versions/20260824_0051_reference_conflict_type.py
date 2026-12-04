"""A cross-source foreign key is not an identity claim.

**The defect.** `runner.py` filed EVERY value-overlap hit as `conflict_type =
'identity'`, discarding the direction the measurement had just computed. So this
evidence —

    employees.employee_no  <->  payslips.staff_ref
      left_in_right  0.8889      (89% of employees appear in payslips)
      right_in_left  1.0000      (EVERY payslip staff_ref is an employee)
      direction      right_points_at_left

— which is the textbook signature of a foreign key, was proposed to the reviewer
as "these are the same real-world thing", recommended `map`, and on approval
wrote a canonical entity plus `same_as` bridges.

The bundle then said, in the reader's words, that *"payslip is same as
departments, employees, job assignments"*. It is not. `payslips` REFERENCES
`employees`; one column in it points at one column in the other.

Two visible consequences, both reported:

  * `same as` sections asserting equivalence between a fact table and four
    dimensions.
  * Canonical entities minted during Generate — four of them — for merges that
    were never merges, in a stage that is not supposed to model the business at
    all.

**Why a new type rather than reusing `overlap`.** `overlap` already means
something specific and different: *"these two may hold the same fact from two
systems"* — a duplication question whose answer is which source wins. A foreign
key is not a duplication; it is a JOIN, and its answer is an edge. Folding it
into `overlap` would give one type two incompatible meanings and one default
action that is wrong for half of them.

`reference` therefore joins the vocabulary. `identity` keeps its meaning and
narrows to the case that actually deserves it — `same_population`, where each
side contains the other, which is genuinely two representations of one list.
"""
from alembic import op

revision = "0051_reference_conflict_type"
down_revision = "0050_repoint_orphaned_edges"
branch_labels = None
depends_on = None

TABLE = "helix_graph_proposals"
#: The bare name. The metadata naming convention prefixes it with
#: `ck_<table>_`, so passing the full name here produces
#: `ck_helix_graph_proposals_ck_helix_graph_proposals_conflict_type`.
NAME = "conflict_type"

OLD = ("conflict_type IN ('overlap','identity','semantic_collision','synonymy',"
       "'format_conflict')")
NEW = ("conflict_type IN ('overlap','identity','reference','semantic_collision',"
       "'synonymy','format_conflict')")


def upgrade() -> None:
    op.drop_constraint(NAME, TABLE, type_="check")
    op.create_check_constraint(NAME, TABLE, NEW)


def downgrade() -> None:
    # Anything already filed as `reference` has to become something the old
    # constraint accepts, or the constraint cannot be re-created. `overlap` is
    # the nearest surviving type — it at least keeps the pair on the queue
    # rather than dropping the finding.
    op.execute(
        f"UPDATE {TABLE} SET conflict_type = 'overlap' "
        f" WHERE conflict_type = 'reference'"
    )
    op.drop_constraint(NAME, TABLE, type_="check")
    op.create_check_constraint(NAME, TABLE, OLD)
