"""A join between two tables is identified by its COLUMNS, not by the pair.

`0072_one_fact_one_edge` closed a real hole -- `effective_from` was NULL on
every row, so the natural-key index could never fire and 3,334 duplicate edges
accumulated. It closed it too far.

`performance_reviews` reaches `employees` twice, once on `employee_no` and once
on `reviewer_employee_no`. Those are two different relationships that happen to
share both endpoints and a verb, and `0072` collapsed them into one: the key it
enforced could not tell them apart, so the second was refused as a duplicate of
the first. `test_two_different_keys_between_the_same_pair_both_survive` says so
in as many words, and went red.

What distinguishes them is already on the row -- `properties.from_column` and
`properties.to_column`, written by the structural pass for every declared
foreign key. Folding those into the key keeps both joins and still collapses the
accumulation, because a semantic edge carries neither and every copy of it
therefore reduces to the same empty discriminator.

Domain-neutral: it speaks about foreign keys and edge rows, and nothing about
what any table holds. A finance estate with two dates on one ledger line gets
the same two relationships for the same reason.

Revision ID: 0073_a_join_is_its_columns

KEPT UNDER 32 CHARACTERS -- `alembic_version_helix.version_num` is varchar(32).
Revises: 0072_one_fact_one_edge
"""

from __future__ import annotations

from alembic import op

revision = "0073_a_join_is_its_columns"
down_revision = "0072_one_fact_one_edge"
branch_labels = None
depends_on = None

TABLE = "helix_edges"
INDEX = "uq_helix_edges_natural"

#: The natural key. Every nullable member is folded to a sentinel, because two
#: NULLs are not equal for uniqueness and a key that contains one is only a rule
#: for the rows that happen to fill it -- which is how 0072 came to be needed.
#:
#: `from_column` / `to_column` are the JOIN'S IDENTITY. They are absent on a
#: semantic edge, where they fold to '' and take no part in the comparison.
#: `via`, `why` and `evidence` are deliberately NOT here: they are what the
#: build knew when it drew the edge, not which edge it is, and including them
#: would make every re-run's slightly different wording a new relationship.
KEY = (
    "org_id, lake_id, COALESCE(product_id, '00000000-0000-0000-0000-000000000000'::uuid), "
    "from_concept_id, to_concept_id, edge_type_id, "
    "COALESCE(effective_from, DATE '-infinity'), "
    "COALESCE(properties->>'from_column', ''), "
    "COALESCE(properties->>'to_column', '')"
)


def upgrade() -> None:
    op.execute(f"DROP INDEX IF EXISTS {INDEX}")
    op.execute(f"CREATE UNIQUE INDEX {INDEX} ON {TABLE} ({KEY})")
    op.execute("SELECT helix_reconcile_grants()")


def downgrade() -> None:
    op.execute(f"DROP INDEX IF EXISTS {INDEX}")
    op.execute(
        f"CREATE UNIQUE INDEX {INDEX} ON {TABLE} "
        "(org_id, lake_id, COALESCE(product_id, "
        "'00000000-0000-0000-0000-000000000000'::uuid), from_concept_id, "
        "to_concept_id, edge_type_id, COALESCE(effective_from, DATE '-infinity'))"
    )
    op.execute("SELECT helix_reconcile_grants()")
