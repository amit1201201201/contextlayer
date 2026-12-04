"""An eleventh queue producer: ontology pack imports.

The review queue is deliberately one inbox with a closed set of producers — the
CHECK is what stops a second inbox being invented by accident, and it has earned
that. Adding to it should therefore be a deliberate act with a reason, which is
what this migration is.

**Why a pack import is genuinely a new kind rather than an existing one.** The
nearest candidate was `improvement_proposal`, and it misdescribes this in the
way that matters: an improvement proposal originates from a *signal* — a
down-vote, a dead-weight concept, a drift — and asks whether a change is
warranted. A pack import originates from a person choosing a starting ontology,
and asks whether a specific, fully-formed set of concepts and relationships
should land. The evidence differs, the action differs, and the queue's routing
and SLA rules read `kind`.

Filing it as `improvement_proposal` would also make the improvement metrics
wrong: "% of shipped improvements that moved their target metric" is the Learn
console's headline number, and a pack import has no target metric to move.

Revision ID: 0011_queue_pack_kind
Revises: 0010_ontology_packs
"""
from __future__ import annotations

from alembic import op

revision = "0011_queue_pack_kind"
down_revision = "0010_ontology_packs"
branch_labels = None
depends_on = None

_KINDS = (
    "pulse_merge", "reconciliation", "inference", "ai_authored_verify",
    "schema_drift", "certification_expiry", "orphan", "retrieval_dead_weight",
    "flag_threshold", "improvement_proposal",
    # New.
    "ontology_pack",
)


def upgrade() -> None:
    op.execute("ALTER TABLE helix_review_queue_items DROP CONSTRAINT ck_helix_review_queue_items_kind")
    values = ", ".join(f"'{k}'" for k in _KINDS)
    op.execute(
        f"ALTER TABLE helix_review_queue_items "
        f"ADD CONSTRAINT ck_helix_review_queue_items_kind CHECK (kind IN ({values}))"
    )


def downgrade() -> None:
    # Rows of the new kind must go before the constraint narrows, or the
    # downgrade fails against exactly the data it was meant to remove.
    op.execute("DELETE FROM helix_review_queue_items WHERE kind = 'ontology_pack'")
    op.execute("ALTER TABLE helix_review_queue_items DROP CONSTRAINT ck_helix_review_queue_items_kind")
    values = ", ".join(f"'{k}'" for k in _KINDS if k != "ontology_pack")
    op.execute(
        f"ALTER TABLE helix_review_queue_items "
        f"ADD CONSTRAINT ck_helix_review_queue_items_kind CHECK (kind IN ({values}))"
    )
