"""move the task-slot vocabulary to the helix_ namespace

MOVED, NOT DELETED, and the distinction matters more here than in 0015-0019
because this table is not empty and not unused -- it is in the wrong lineage.

`platform_task_slot_definitions` holds nine rows and every one of them is a
Context Helix concept:

    ontology.authoring   doc.extraction      answer.synthesis
    eval.judge           embedding           voice.interpretation
    autopilot.plan       autopilot.chat      autopilot.author

Not one is an AgentCore concept. It is the list of JOBS a model can be
assigned to, and its only consumer is Helix:

  * 06_consumption_hub_marketplace_autopilot.sql:381 --
    `slot_key text NOT NULL REFERENCES task_slot_definitions(key)` on
    `task_slot_mappings`, which is where Helix records "in this workspace, at
    this stage, answer.synthesis is served by THIS model".

  * 06:398-425 -- `trg_judge_independence()` names `eval.judge` and
    `answer.synthesis` as string literals and REFUSES to let them map to the
    same model family. The model grading an answer must not be the model that
    wrote it. That rule needs this vocabulary to have a subject.

So it takes the path of `connections` (0016), `marketplace_listings` (0018)
and `secrets` (0019): the platform copy is dropped here, and
scripts/prefix_transform.py sends `task_slot_definitions` to the helix_
namespace so file 06's foreign key resolves to `helix_task_slot_definitions`.
Helix's own 02c_seed.sql:314 already seeds the same nine rows, so nothing is
lost when Helix builds -- and the platform baseline stops seeding a copy that
would then be a second source of truth for the same nine keys.

THE ARGUMENT AGAINST, recorded because it is not silly: `platform_model_registry`
became shared by both products in 0013/0014, and "which model does which job"
is a question AgentCore could ask too. If AgentCore ever routes by task slot,
this comes back to the platform lineage. It never has.

Revision ID: 0020_task_slots_to_helix
Revises: 0019_drop_secrets_flags_fleet
"""

from __future__ import annotations

from alembic import op

revision = "0020_task_slots_to_helix"
down_revision = "0019_drop_secrets_flags_fleet"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Nothing in the control plane reads this table -- no app/ module names it,
    # and it has no dependants in the platform lineage, because its only
    # dependant lives in Helix DDL that has never built on this host.
    op.execute("DROP TABLE IF EXISTS platform_task_slot_definitions CASCADE")

    op.execute("""
        DELETE FROM platform_global_control_plane_allowlist
         WHERE to_regclass('public.' || relname) IS NULL
    """)


def downgrade() -> None:
    msg = ("0020 moves the task-slot vocabulary to the helix_ namespace. "
           "Recreating the platform copy would restore a second source of "
           "truth for the same nine keys; revert the commit instead.")
    raise NotImplementedError(msg)
