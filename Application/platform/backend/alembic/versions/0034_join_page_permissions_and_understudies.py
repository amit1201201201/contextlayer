"""Join the two chains that forked at 0031_admin_promotes_own.

Two lines of work branched off the same revision and neither knew about the
other:

    0031_admin_promotes_own ─┬─ 0032_helix_page_permission          (this branch)
                             │
                             └─ 0032_openrouter_provider
                                ── 0033_understudies               (main-platform)

That is two heads, and the control plane runs `command.upgrade(cfg, "head")` --
singular -- on boot, so it does not start at all until this exists.

It is also why Helix could not migrate: `0079_who_answered` republishes the
`helix_models` view over `platform_model_registry.fallback_models`, a column
`0033_understudies` adds. With the platform lineage stuck behind its own fork,
that column never appeared and the Helix upgrade failed on a missing column
several migrations after the one that would have created it.

**This is a join, not a change.** Two `down_revision` entries and an empty body.
Re-parenting either 0032 onto the other would give a tidier line and would break
every database that has already applied it as a child of 0031.

The branches touch disjoint schema:

    this branch     platform_helix_page_permissions (Helix console pages)
    main-platform   platform_model_registry.fallback_models, the openrouter
                    provider row

No table or column is named by both, so neither ordering changes the result.

Revision ID: 0034_join_pages_understudies
Revises: 0032_helix_page_permission, 0033_understudies
"""

from __future__ import annotations

revision = "0034_join_pages_understudies"
down_revision = ("0032_helix_page_permission", "0033_understudies")
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Nothing to do. The join IS the migration."""


def downgrade() -> None:
    """Splitting the branches again is not an operation anything needs."""
