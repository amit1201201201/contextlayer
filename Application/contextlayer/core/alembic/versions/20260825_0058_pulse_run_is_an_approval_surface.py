"""A Pulse run is the tenth approval surface.

Migration 0053 gave `helix_pulse_runs` a human gate — a refresh whose policy
ticks "ask before the new bundle serves" stops at `awaiting_approval` and a
person approves or rejects it (HELIX_MAKER_CHECKER.md, gate 3). The run row
records the outcome (`requested_by`, `decided_by`, `decided_at`), but the
decision was never routed through `helix_approval_request`, so the one-query
answers that table exists for — the approvals inbox, "which decisions skipped
review" — were silently blind to an entire gate.

This registers `pulse_run` in the `subject_type` CHECK; `apply_run` and
`reject_run` now write the record. A WAIVED approval (policy unattended,
`actor=None`) is deliberately not recorded — it is a policy fact on the run
row, not a decision somebody made.

The CHECK is dropped and re-added rather than edited in 0047: that migration
has already run everywhere that matters, and rewriting an applied revision is
how two databases that claim the same version stop being the same database.
"""
from __future__ import annotations

from alembic import op

revision = "0058_pulse_run_surface"
down_revision = "0057_merge_graph_and_pulse"
branch_labels = None
depends_on = None

TABLE = "helix_approval_request"

#: 0047's nine, plus the Pulse gate. Kept as a literal list, matching 0047's
#: own style, so the constraint's contents are readable in the migration that
#: shipped them.
SUBJECT_TYPES = (
    "term",
    "decision_rule",
    "ontology_profile",
    "composition_plan",
    "synthesis_pack",
    "consumption_grant",
    "service_account",
    "pack_import",
    "product_version",
    "pulse_run",
)


def upgrade() -> None:
    subjects = ", ".join(f"'{s}'" for s in SUBJECT_TYPES)
    op.execute(f"ALTER TABLE {TABLE} DROP CONSTRAINT ck_{TABLE}_subject_type")
    op.execute(
        f"ALTER TABLE {TABLE} ADD CONSTRAINT ck_{TABLE}_subject_type "
        f"CHECK (subject_type IN ({subjects}))"
    )


def downgrade() -> None:
    # Rows written for the tenth surface would refuse the narrower CHECK, and
    # deleting audit rows to satisfy a rollback would be destroying the record
    # the table exists to keep. Refuse instead, naming the obstacle.
    count = op.get_bind().execute(
        __import__("sqlalchemy").text(
            f"SELECT count(*) FROM {TABLE} WHERE subject_type = 'pulse_run'"
        )
    ).scalar()
    if count:
        raise RuntimeError(
            f"{count} approval record(s) carry subject_type='pulse_run'; the "
            "narrower CHECK would refuse them. An audit row is not deletable "
            "to make a rollback convenient."
        )
    subjects = ", ".join(f"'{s}'" for s in SUBJECT_TYPES if s != "pulse_run")
    op.execute(f"ALTER TABLE {TABLE} DROP CONSTRAINT ck_{TABLE}_subject_type")
    op.execute(
        f"ALTER TABLE {TABLE} ADD CONSTRAINT ck_{TABLE}_subject_type "
        f"CHECK (subject_type IN ({subjects}))"
    )
