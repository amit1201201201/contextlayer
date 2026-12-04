"""A model registration request is the eleventh approval surface.

Gate 5 (HELIX_MAKER_CHECKER.md §6.5): a Creator REQUESTS a model and a
Workspace Admin or Super Admin approves it. The registry row itself lives in
`platform_model_registry` — a shared, non-`helix_` table — so the ten-surface
column heuristic in test_approval_maker_checker never sees it; the routing and
audit live here, in `helix_approval_request`, exactly as the other gates do.

Unlike the first ten, this surface genuinely SPLITS raising from deciding:
the request row is written `pending` and decided later from the My Work tab,
which is the case 0047's `decision` vocabulary reserved `pending` for.

Same shape as 0058: drop and re-add the CHECK rather than edit an applied
migration.
"""
from __future__ import annotations

from alembic import op

revision = "0059_model_registration_surface"
down_revision = "0058_pulse_run_surface"
branch_labels = None
depends_on = None

TABLE = "helix_approval_request"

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
    "model_registration",
)


def upgrade() -> None:
    subjects = ", ".join(f"'{s}'" for s in SUBJECT_TYPES)
    op.execute(f"ALTER TABLE {TABLE} DROP CONSTRAINT ck_{TABLE}_subject_type")
    op.execute(
        f"ALTER TABLE {TABLE} ADD CONSTRAINT ck_{TABLE}_subject_type "
        f"CHECK (subject_type IN ({subjects}))"
    )


def downgrade() -> None:
    count = op.get_bind().execute(
        __import__("sqlalchemy").text(
            f"SELECT count(*) FROM {TABLE} WHERE subject_type = 'model_registration'"
        )
    ).scalar()
    if count:
        raise RuntimeError(
            f"{count} approval record(s) carry subject_type='model_registration'; "
            "an audit row is not deletable to make a rollback convenient."
        )
    subjects = ", ".join(f"'{s}'" for s in SUBJECT_TYPES if s != "model_registration")
    op.execute(f"ALTER TABLE {TABLE} DROP CONSTRAINT ck_{TABLE}_subject_type")
    op.execute(
        f"ALTER TABLE {TABLE} ADD CONSTRAINT ck_{TABLE}_subject_type "
        f"CHECK (subject_type IN ({subjects}))"
    )
