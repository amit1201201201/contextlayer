"""Join the two chains that forked at 0049.

Two lines of work branched off `0049_authoring_narration` at the same time and
neither knew about the other:

    0049 ─┬─ 0050_graph_ontology ── 0051_graph_enrichment          (main-platform)
          └─ 0050_repoint_orphaned_edges ── 0051_reference_conflict_type
             ── 0052_procedures_may_govern ── 0053_product_pulse
             ── 0054_pulse_min_stage_says_uat ── 0055_one_min_stage_check
             ── 0056_blocked_is_not_failed                          (improve-fixes)

That is two heads, and `alembic upgrade head` refuses to choose between them.

**This is a join, not a change.** It has two `down_revision` entries and an
empty body — merging the branches is the entire act. Nothing is renumbered and
no revision id moves: renumbering would rewrite identifiers that are already
applied in developer databases, and every one of those would then point at a
revision that no longer exists.

So the numbers read out of order from here — there are two `0050`s and two
`0051`s on disk, with different ids. That is what a real fork looks like after
it is healed, and it is preferable to the alternative, which is a chain that
looks tidy and does not match what anybody has actually run.

The two branches touch disjoint schema. `graph_ontology` and `graph_enrichment`
add the Neo4j-backed graph tables; the other line repoints orphaned edges, adds
a conflict type, widens two edge verbs and creates the Pulse policy and run
tables. There is nothing to reconcile between them — which is why this is safe
to merge rather than to rebase.

Revision ID: 0057_merge_graph_and_pulse
Revises: 0051_graph_enrichment, 0056_blocked_is_not_failed
"""

revision = "0057_merge_graph_and_pulse"
down_revision = ("0051_graph_enrichment", "0056_blocked_is_not_failed")
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Nothing to do. The merge IS the migration."""


def downgrade() -> None:
    """Splitting back into two heads. Alembic handles the bookkeeping."""
