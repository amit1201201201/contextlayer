"""A Developer is a Developer everywhere, and so is a Department Admin.

Two of Helix's four labels never had a reason to differ from Agent Fabric's
except that nobody had gone back to fix them. `workspace_admin` and
`department_admin` are the same job — runs one org unit — under two names;
`creator` and `developer` are the same job — connects sources, builds,
requests promotion — under two names. The confusion this produced was
concrete, not theoretical: an Agent Fabric admin ticks "also create in
Context Helix" for a Developer, and the person shows up over there as a
"Creator" — same person, same access tier, a different word, with nothing
in the UI explaining why.

WHAT THIS DOES NOT DO. It does not touch `key`, `app`, or a single row in
`platform_role_actions` — every permission stays exactly what it was.
`platform_roles` already stores `display_name` per `(app, key)` row for
exactly this reason (decision 010): the label is free to move without the
grant moving with it. This migration moves two labels.

WHAT STAYS DIFFERENT, ON PURPOSE. Agent Fabric's own screens are untouched
— decision 010's continuity ruling for its live customer still holds, and
this migration writes no `agentcore` row. `reviewer` and `business_user`
keep their own names too: `reviewer` approves and `business_user` cannot,
so lending them the same word would assert an equivalence the permission
tables don't back up. Only the two pairs that already mean the same thing
now say so.

Revision ID: 0037_developer_everywhere
Revises: 0036_creator_sees_spend
"""
from alembic import op
from sqlalchemy import text

revision = "0037_developer_everywhere"
down_revision = "0036_creator_sees_spend"
branch_labels = None
depends_on = None


#: (app, key) -> (new label, old label). Helix only; Agent Fabric is frozen
#: by decision 010 and is not part of this change.
RELABEL: dict[tuple[str, str], tuple[str, str]] = {
    ("helix", "workspace_admin"): ("Department Admin", "Workspace Admin"),
    ("helix", "creator"): ("Developer", "Creator"),
}


def upgrade() -> None:
    conn = op.get_bind()

    for (app, key), (new_label, _old_label) in RELABEL.items():
        conn.execute(text("""
            UPDATE platform_roles
               SET display_name = :new_label
             WHERE app = :app AND key = :key
        """), {"new_label": new_label, "app": app, "key": key})

    # A relabel that lands on nothing is the failure mode worth catching:
    # `key` renamed or the row missing, and the UPDATE quietly touches zero
    # rows while the migration reports success.
    for (app, key), (new_label, _old_label) in RELABEL.items():
        current = conn.execute(text("""
            SELECT display_name FROM platform_roles WHERE app = :app AND key = :key
        """), {"app": app, "key": key}).scalar()
        if current != new_label:
            raise RuntimeError(
                f"{app}.{key} holds display_name={current!r} after the "
                f"UPDATE meant to set {new_label!r} — the role is missing "
                f"or was renamed, and the relabel landed nowhere")


def downgrade() -> None:
    conn = op.get_bind()

    for (app, key), (_new_label, old_label) in RELABEL.items():
        conn.execute(text("""
            UPDATE platform_roles
               SET display_name = :old_label
             WHERE app = :app AND key = :key
        """), {"old_label": old_label, "app": app, "key": key})
