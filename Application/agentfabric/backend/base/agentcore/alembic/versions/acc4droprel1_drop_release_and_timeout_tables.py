"""drop the release cluster and timeout settings — the platform owns both now

FOUR TABLES LEAVE AGENTCORE:

    agentcore_product_release            0 rows
    agentcore_release_detail             0 rows   (had no writer at all)
    agentcore_release_package_snapshot   0 rows
    agentcore_timeout_settings           4 rows

The three release tables were empty, so nothing is lost. Their replacement is
`platform_releases` + `platform_release_packages`, which carry an `app` column
and serve both products from the console's Release Management page.

TIMEOUT SETTINGS IS THE ONE WITH DATA, and its four rows are not lost either:
the identical four already exist in `platform_timeout_settings`, which the
control plane reads when it MINTS a token (app/api/auth.py). That is the only
place the value can matter now -- AgentCore stopped issuing tokens when
identity moved, and the chain that read this table
(create_refresh_token -> create_user_tokens -> _resolve_runtime_token_config)
has had no entry point since api/login.py was deleted. It was dead code
reading a live table.

THE FOREIGN KEYS ARE DROPPED BEFORE THE TABLES, and one of them is not
obvious: `agentcore_package.release_id` points at agentcore_product_release,
and agentcore_package SURVIVES this migration. So the constraint is dropped
and the column is kept, nullable. Five sidecar services still write that
column, and every one of them resolves it through
`SELECT to_regclass('public.agentcore_product_release') IS NOT NULL` inside a
try/except -- verified in all five. With the table gone they write NULL and
keep running, which is why this does not have to wait for them to be
converted to the reporting endpoint.

Revision ID: acc4droprel1
Revises: acc3consdash
"""

from __future__ import annotations

from alembic import op

revision = "acc4droprel1"
down_revision = "acc3consdash"
branch_labels = None
depends_on = None

# Dependents first, then the parent. Order matters: product_release cannot be
# dropped while three constraints still reference it.
FK_DROPS = [
    ("agentcore_release_detail", "fk_release_detail_release_id_product_release"),
    ("agentcore_release_package_snapshot",
     "fk_release_package_snapshot_release_id_product_release"),
    ("agentcore_package", "fk_package_release_id_product_release"),
]

TABLES = [
    "agentcore_release_detail",
    "agentcore_release_package_snapshot",
    "agentcore_product_release",
    "agentcore_timeout_settings",
]


def upgrade() -> None:
    # IF EXISTS throughout. This migration has to apply to a database that was
    # built after these tables stopped being created, and to one that still has
    # them -- and a drop that raises on an already-absent table turns a
    # re-run into a failed boot.
    for table, constraint in FK_DROPS:
        op.execute(f"ALTER TABLE IF EXISTS {table} "
                   f"DROP CONSTRAINT IF EXISTS {constraint}")

    for table in TABLES:
        op.execute(f"DROP TABLE IF EXISTS {table} CASCADE")


def downgrade() -> None:
    # Deliberately not implemented, and the reason is that a downgrade would
    # be a lie. It could recreate four empty tables, but it cannot restore the
    # 1,174-line releases router, the two frontend pages, or the four
    # timeout rows -- all of which are removed in the same change and live in
    # git, not here. Recover by reverting the commit.
    msg = ("acc4droprel1 removes features, not just tables. Revert the commit "
           "that contains it; recreating the tables alone would leave AgentCore "
           "with no code to use them.")
    raise NotImplementedError(msg)
