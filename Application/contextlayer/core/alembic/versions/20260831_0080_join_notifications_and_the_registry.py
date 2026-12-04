"""Join the two chains that forked at 0070.

Two lines of work branched off `0070_verbs_await_approval` at the same time and
neither knew about the other:

    0070 ─┬─ 0071_a_person_is_told                         (aditya-platform)
          │
          └─ 0071_a_minted_verb_is_live ── 0072 ── 0073 ── 0074 ── 0075
             ── 0076 ── 0077 ── 0078 ── 0079_who_answered  (improve-fixes)

That is two heads. Helix migrates itself on boot with `alembic upgrade head`
(`app/main.py`), singular, so the service does not start at all until this
exists — the failure is `MultipleHeads`, at startup, before anything serves.

**This is a join, not a change.** Two `down_revision` entries and an empty body;
merging the branches is the entire act. Nothing is renumbered and no revision id
moves, for the reason 0057 and 0061 already give: renumbering rewrites
identifiers that are already applied in developer databases, and each of those
would then point at a revision that no longer exists. So there are two `0071`s
on disk with different ids, which is what a healed fork looks like.

RE-PARENTING WAS THE OTHER OPTION AND IS THE WRONG ONE HERE. Pointing
`0071_a_person_is_told` at `0079_who_answered` would give a tidy line, and would
break every database that has already run it as a child of 0070 — which is
every machine that has pulled `main-platform` since the notification work
merged.

The two branches touch disjoint schema, which is why this is a merge and not a
rebase:

    aditya-platform    helix_notifications                     (new table)
    improve-fixes      helix_edge_types.approved_at/by (dropped),
                       helix_edges (natural key), helix_concepts (paths merged),
                       helix_passages / helix_concept_embeddings
                       (embedding_2048), helix_models (view republished),
                       helix_model_calls.served_by_model

No table, column, constraint or index is named by both sides, so neither
ordering of the branches changes the result.

Revision ID: 0080_join_notify_and_registry

KEPT UNDER 32 CHARACTERS — `alembic_version_helix.version_num` is varchar(32).
Revises: 0079_who_answered, 0071_a_person_is_told
"""

from __future__ import annotations

revision = "0080_join_notify_and_registry"
down_revision = ("0079_who_answered", "0071_a_person_is_told")
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Nothing to do. The join IS the migration."""


def downgrade() -> None:
    """Splitting the branches again is not an operation anything needs, and a
    body here could only guess which side to unwind first."""
