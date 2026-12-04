"""Join the two chains that forked at 0057.

Two lines of work branched off `0057_merge_graph_and_pulse` at the same time
and neither knew about the other:

    0057 ─┬─ 0058_row_deltas ── 0059_an_empty_array_is_not_null
          │  ── 0060_a_baseline_is_a_fact                        (main-platform)
          └─ 0058_pulse_run_surface ── 0059_model_registration_surface
                                                                 (aditya-platform)

That is two heads. Helix migrates itself on boot with `alembic upgrade head`
(`app/main.py`), singular, so the service does not start at all until this
exists — the failure is `MultipleHeads`, at startup, before anything serves.

**This is a join, not a change.** Two `down_revision` entries and an empty
body; merging the branches is the entire act. Nothing is renumbered and no
revision id moves, for the reason 0057 already gives: renumbering rewrites
identifiers that are already applied in developer databases, and each of those
would then point at a revision that no longer exists. So there are two `0058`s
and two `0059`s on disk with different ids, which is what a healed fork looks
like.

The two branches touch disjoint schema, which is why this is a merge and not a
rebase:

    main-platform      helix_row_snapshots, helix_row_deltas  (both new),
                       helix_discovered_objects.rows_baselined_at
    aditya-platform    helix_approval_request.subject_type (two more surfaces),
                       helix_pulse_runs, platform_model_registry

No table, column or constraint is named by both sides, so neither ordering of
the branches changes the result.

Revision ID: 0061_merge_deltas_and_model_gate
Revises: 0060_a_baseline_is_a_fact, 0059_model_registration_surface
"""

revision = "0061_merge_deltas_and_model_gate"
down_revision = ("0060_a_baseline_is_a_fact", "0059_model_registration_surface")
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Nothing to do. The merge IS the migration."""


def downgrade() -> None:
    """Splitting back into two heads. Alembic handles the bookkeeping."""
