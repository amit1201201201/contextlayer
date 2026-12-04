"""Join the two chains that forked again, this time at 0080/0071.

`0081_a_test_knows_who_ran_it` (the connection-tests `trigger` column) and
`0081_join_environments` (the three-environments model, itself already a
join of a fork at `0071_a_person_is_told`) were authored independently and
both landed on this branch as separate heads off the same ancestor. `app/
main.py::_upgrade_schema` always asks for `"head"` (singular), so a real
`MultipleHeads` error blocked every boot until the two were joined -- same
shape as `0080_join_notify_and_registry`, and the same fix: a pure merge
revision, no DDL of its own.

Revision ID: 0082_join_the_two_0081_forks
Revises: 0081_a_test_knows_who_ran_it, 0081_join_environments
"""

from __future__ import annotations

revision = "0082_join_the_two_0081_forks"
down_revision = ("0081_a_test_knows_who_ran_it", "0081_join_environments")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
