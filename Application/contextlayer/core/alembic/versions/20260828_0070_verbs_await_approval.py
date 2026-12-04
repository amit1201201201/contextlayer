"""A verb the engine minted is not sanctioned until somebody says so.

`helix_edge_type_registry` had no approval state, and every write path treated
an inserted row as immediately live. The consequences compounded in one
direction only, because nothing in this application can retire, merge or rename
an edge type — there is no DELETE or UPDATE on this table anywhere in `app/`.

What that produced on the reference organisation: 41 `domain` verbs accumulated
across builds, including `located_in`, `located_at` AND `is_located_in` for one
relationship. Each was minted by a build, became "sanctioned" the instant it was
inserted, was printed into the NEXT build's prompt as legal vocabulary, and was
then reused for ever without passing a gate again. The studio auto-accepts a
pack the moment it settles, so no human ever saw any of them.

**Concepts do not need this and verbs do.** A concept lands as `draft`, is
visible in the Atlas, and can be edited or retired — accepting a pack of drafts
is a reversible act, which is why the studio is right to do it in one click. An
edge type changes the TYPE SYSTEM: it is org-scoped, it constrains what every
future build may assert, and it cannot be taken back. Those are different
decisions and only one of them is safe to make on somebody's behalf.

So the row is still written — a relationship needing the verb still lands, and
nothing is lost — but until it is approved it is excluded from the vocabulary
offered to the next build. Pending is the DEFAULT for a minted verb and NOT for
a builtin: the platform's own 26 are sanctioned by shipping.

Revision ID: 0064_verbs_await_approval

KEPT UNDER 32 CHARACTERS. `alembic_version_helix.version_num` is
`varchar(32)`, so a longer id applies every DDL statement and then fails on the
bookkeeping UPDATE — the whole migration rolls back and the error names the
version table rather than the length.
Revises: 0063_graph_chat
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0070_verbs_await_approval"
# RE-PARENTED onto the trunk tip. This was authored as `0064` off
# `0063_graph_chat` at the same time as `0064_a_version_records_what_it_
# contains`, so merging main-platform produced two heads and two
# revisions both calling themselves 0064. Sequencing it after their
# chain keeps the history linear and leaves no permanent merge node.
down_revision = "0069_a_version_is_stopped"
branch_labels = None
depends_on = None

TABLE = "helix_edge_type_registry"


def upgrade() -> None:
    # NOT NULL WITH A SERVER DEFAULT, and the order matters. A nullable column
    # here would make `approval_state IS NULL` a third state that every reader
    # has to remember to handle, and a CHECK over a NULL passes — so a row that
    # skipped the constraint would look compliant. Neither is worth the column
    # being briefly convenient.
    op.add_column(
        TABLE,
        sa.Column(
            "approval_state",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'approved'"),
        ),
    )
    op.add_column(TABLE, sa.Column("approved_by", sa.dialects.postgresql.UUID(as_uuid=True)))
    op.add_column(TABLE, sa.Column("approved_at", sa.DateTime(timezone=True)))
    op.add_column(TABLE, sa.Column("proposed_reason", sa.Text()))

    # EXISTING ROWS ARE APPROVED, deliberately. They are already in use — 41 of
    # them carry live edges — and retroactively marking them pending would strip
    # verbs out of prompts for products that have been modelling with them for
    # weeks. The new rule governs what is minted from here; the accumulated
    # duplicates are a cleanup, not a migration.
    #
    # The default then flips to `proposed` for new inserts, below.
    op.execute(f"UPDATE {TABLE} SET approval_state = 'approved' WHERE builtin")

    # THE FULL NAME, as every other migration in this lineage passes it. There
    # is no `naming_convention` configured on the metadata here, so alembic uses
    # the string verbatim — a bare "approval_state" would create a constraint
    # actually called `approval_state`, which no `drop_constraint` in the
    # downgrade would find.
    op.create_check_constraint(
        f"ck_{TABLE}_approval_state",
        TABLE,
        "approval_state IN ('proposed', 'approved', 'rejected')",
    )

    # A BUILTIN CANNOT BE PENDING. The platform's own vocabulary is sanctioned
    # by shipping; a builtin awaiting approval would be a verb the engine is
    # told to use and then refused for using.
    op.create_check_constraint(
        f"ck_{TABLE}_builtin_is_approved",
        TABLE,
        "NOT builtin OR approval_state = 'approved'",
    )

    op.create_index(
        f"ix_{TABLE}_pending",
        TABLE,
        ["org_id", "approval_state"],
        postgresql_where=sa.text("approval_state = 'proposed'"),
    )

    # New rows default to pending. Set AFTER the backfill so the rows that were
    # already there keep the state the UPDATE above gave them.
    op.execute(f"ALTER TABLE {TABLE} ALTER COLUMN approval_state SET DEFAULT 'proposed'")

    # THE APPROVAL SPINE, not a private mechanism. Every other approvable thing
    # in this product routes its decision through `helix_approval_request`, and
    # a twelfth surface that kept its own would be a second maker-checker for
    # somebody to forget to audit. `tests/test_approval_maker_checker.py` exists
    # to catch exactly that drift and did — it counts the tables carrying
    # approval columns and refuses to let the number move without this list.
    op.execute("ALTER TABLE helix_approval_request DROP CONSTRAINT ck_helix_approval_request_subject_type")
    op.execute(
        "ALTER TABLE helix_approval_request ADD CONSTRAINT ck_helix_approval_request_subject_type "
        "CHECK (subject_type IN ('term', 'decision_rule', 'ontology_profile', "
        "'composition_plan', 'synthesis_pack', 'consumption_grant', "
        "'service_account', 'pack_import', 'product_version', 'pulse_run', "
        "'model_registration', 'edge_type'))"
    )

    # The application role cannot read a column it was never granted.
    op.execute("SELECT helix_reconcile_grants();")


def downgrade() -> None:
    # The CHECK goes back first: an `edge_type` approval row would refuse the
    # narrower constraint, so this fails loudly if one exists rather than
    # deleting the record it was written to keep.
    op.execute("ALTER TABLE helix_approval_request DROP CONSTRAINT ck_helix_approval_request_subject_type")
    op.execute(
        "ALTER TABLE helix_approval_request ADD CONSTRAINT ck_helix_approval_request_subject_type "
        "CHECK (subject_type IN ('term', 'decision_rule', 'ontology_profile', "
        "'composition_plan', 'synthesis_pack', 'consumption_grant', "
        "'service_account', 'pack_import', 'product_version', 'pulse_run', "
        "'model_registration'))"
    )
    op.drop_index(f"ix_{TABLE}_pending", table_name=TABLE)
    op.drop_constraint(f"ck_{TABLE}_builtin_is_approved", TABLE, type_="check")
    op.drop_constraint(f"ck_{TABLE}_approval_state", TABLE, type_="check")
    for col in ("proposed_reason", "approved_at", "approved_by", "approval_state"):
        op.drop_column(TABLE, col)
