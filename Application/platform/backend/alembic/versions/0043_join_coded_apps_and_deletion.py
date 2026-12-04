"""Join the two chains that forked at 0037_developer_everywhere.

    0037_developer_everywhere ─┬─ 0038_coded_apps                         (dev_helix_agentcore)
                               │
                               └─ 0038_delete_agent ── 0039_delete_product ── 0040_delete_project
                                  ── 0041_delete_lake ── 0042_platform_packages   (dev_helix_agentcore_backup)

The control plane runs `command.upgrade(cfg, "head")` -- singular -- on boot, so it does not start with two heads.

**This is a join, not a change** (as 0034 was). Re-parenting either side would break every database that already
applied it as a child of 0037. The branches write different rows of the same tables:

    0038_coded_apps   platform_action_catalogue / platform_role_actions for agentcore.*_coded_apps
    0038-0042         the same tables for agentcore.delete_agent / helix.delete_product / ... ; platform_packages
                      (the 'platform' app); platform_principals status on re-add

No row is written by both, so neither ordering changes the result.

Revision ID: 0043_join_coded_deletion
Revises: 0038_coded_apps, 0042_platform_packages
"""
from __future__ import annotations

revision = "0043_join_coded_deletion"
down_revision = ("0038_coded_apps", "0042_platform_packages")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
