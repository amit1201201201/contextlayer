"""platform_organizations — AgentCore's column names, and only the columns used

WHY. The two products described an organisation in two different vocabularies:
`legal_name` here against `name` there, `commercial_tier` against `tier`. One
platform table serving both products should not force a translation at every
call site, and six of the columns recorded properties nothing reads.

RENAMED
    legal_name       -> name
    commercial_tier  -> tier

ADDED, to match agentcore_organization
    description, owner_user_id, created_by, updated_by

DROPPED
    slug, home_region, residency_family, isolation_mode,
    regulated_mode, super_admin_standing_read

WHAT WAS CHECKED BEFORE DROPPING THEM. No row-level security policy reads any
of the six -- verified against pg_policies -- so tenant isolation does not
depend on them; RLS keys on `org_id`, not on `isolation_mode`. They were
stored attributes set at creation and read back, nothing more.

`soft_delete_at` and `erase_at` are KEPT, deliberately and against the
otherwise-clean sweep. They are the erasure trail that
`platform_deletion_certificates` is built to outlive -- "proof of erasure must
survive what it erased" -- and a deletion record with no record of when
deletion was due is not a trail.

WHAT IS LOST, said plainly: `home_region` and `residency_family` recorded where
an organisation's data legally lives. Nothing enforces them today, which is why
this is safe now, but a residency rule that has to be reconstructed later has
no column to be reconstructed into.

EVERY STEP IS GUARDED, and that is not defensive habit. The 0001 baseline is
edited in the same change so a NEW database creates the final shape directly.
On such a database this migration still runs -- and would fail trying to rename
a `legal_name` that was never created. `IF EXISTS` on every operation makes it a
no-op there and a real migration on a database that already has the old shape.

Revision ID: 0007_org_columns
Revises: 0006_agentcore_actions
"""

from __future__ import annotations

from alembic import op

revision = "0007_org_columns"
down_revision = "0006_agentcore_actions"
branch_labels = None
depends_on = None

RENAMES = [("legal_name", "name"), ("commercial_tier", "tier")]

ADDITIONS = [
    ("description", "text"),
    ("owner_user_id", "uuid"),
    ("created_by", "uuid"),
    ("updated_by", "uuid"),
]

DROPS = ["slug", "home_region", "residency_family", "isolation_mode",
         "regulated_mode", "super_admin_standing_read"]

# Constraints naming the dropped columns. Postgres drops a CHECK automatically
# with its column, but the two-column check and the slug UNIQUE are named and
# are removed explicitly so the intent is visible rather than incidental.
CONSTRAINTS = [
    "platform_organizations_isolation_mode_check",
    "platform_organizations_check",              # NOT regulated OR NOT standing_read
    "platform_organizations_slug_key",
]


def _has_column(name: str) -> bool:
    return bool(op.get_bind().exec_driver_sql(
        "SELECT 1 FROM information_schema.columns "
        "WHERE table_name = 'platform_organizations' AND column_name = %s",
        (name,)).first())


def upgrade() -> None:
    for constraint in CONSTRAINTS:
        op.execute("ALTER TABLE platform_organizations "
                   f"DROP CONSTRAINT IF EXISTS {constraint}")

    for old, new in RENAMES:
        if _has_column(old) and not _has_column(new):
            op.execute(f"ALTER TABLE platform_organizations "
                       f"RENAME COLUMN {old} TO {new}")

    for column, type_ in ADDITIONS:
        op.execute(f"ALTER TABLE platform_organizations "
                   f"ADD COLUMN IF NOT EXISTS {column} {type_}")

    for column in DROPS:
        op.execute(f"ALTER TABLE platform_organizations "
                   f"DROP COLUMN IF EXISTS {column}")


def downgrade() -> None:
    # Reversible in shape, not in content: the six dropped columns come back
    # empty, and three of them were NOT NULL. They are recreated nullable
    # rather than with invented defaults -- a fabricated `home_region` is worse
    # than an absent one, because it reads as a fact.
    for column in DROPS:
        type_ = ("boolean" if column in ("regulated_mode",
                                         "super_admin_standing_read")
                 else "text")
        op.execute(f"ALTER TABLE platform_organizations "
                   f"ADD COLUMN IF NOT EXISTS {column} {type_}")
    for old, new in RENAMES:
        if _has_column(new) and not _has_column(old):
            op.execute(f"ALTER TABLE platform_organizations "
                       f"RENAME COLUMN {new} TO {old}")
    for column, _type in ADDITIONS:
        op.execute(f"ALTER TABLE platform_organizations "
                   f"DROP COLUMN IF EXISTS {column}")
