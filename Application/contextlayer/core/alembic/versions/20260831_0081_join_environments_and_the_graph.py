"""Join the two chains that forked at 0071_a_person_is_told.

0080 healed the fork at 0070 and became the single head. It did not know about a
third branch hanging off the same revision it joined FROM:

    0071_a_person_is_told ─┬─ 0072_three_environments              (this branch)
                           │
                           └─ … ── 0080_join_notify_and_registry   (main-platform)

So the moment the two trees met there were two heads again. Helix migrates
itself on boot with `alembic upgrade head`, singular, so the service does not
start at all until this exists — `MultipleHeads`, at startup, before anything
serves. Git reports none of this: both sides are textually clean and the break
only appears when the files sit in one directory.

**This is a join, not a change.** Two `down_revision` entries and an empty body,
for the reason 0080 gives at length: re-parenting `0072_three_environments` onto
0080 would give a tidier line and would break every database that has already
applied it as a child of `0071_a_person_is_told` — which is every machine that
ran the three-environments change.

The two branches touch disjoint schema, which is why this is a merge and not a
rebase:

    this branch      helix_product_versions (stage, approved_at/by),
                     helix_stage_t (domain narrowed to dev/uat/prod),
                     helix_context_products, helix_consumption_grants,
                     helix_approval_request
    main-platform    helix_concepts, helix_edges, helix_edge_type_registry,
                     helix_passages, helix_concept_embeddings, helix_models,
                     helix_model_calls, helix_pack_items

No table, column, constraint, index or domain is named by both sides, so
neither ordering of the branches changes the result.

Revision ID: 0081_join_environments

KEPT UNDER 32 CHARACTERS — `alembic_version_helix.version_num` is varchar(32).
Revises: 0072_three_environments, 0080_join_notify_and_registry
"""

from __future__ import annotations

revision = "0081_join_environments"
down_revision = ("0072_three_environments", "0080_join_notify_and_registry")
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Nothing to do. The join IS the migration."""


def downgrade() -> None:
    """Splitting the branches again is not an operation anything needs, and a
    downgrade that re-forked the lineage would leave the database in the state
    this migration exists to prevent."""
