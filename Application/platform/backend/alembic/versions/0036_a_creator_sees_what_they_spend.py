"""A Creator sees what their own work costs.

FinOps -- Spend and Model rates -- sits under the `observability` area, and the
rail hid it from Creators. Every route behind it was already theirs:
`/finops/summary`, `/finops/prices` and `/finops/consumers` are gated on
`lake.read`, and writing a rate is `model.manage`. A Creator holds both. The
screen worked; nothing offered it.

**This is the "usable but unseen" drift `_AREA_ACTIONS` was written to end**,
and it survived because the two facts live in different places. The area is
declared as `observability -> ("ledger.read",)`, from the days when the ledger
was the only thing on it. FinOps was added to the same area later and brought
its own, much lower, requirement with it. So the gate kept asking for the
ledger's permission to open a page about cost.

**A page grant, not `ledger.read`.** Migration 0032 exists exactly so a screen
can be offered without granting a verb, and this uses it: the Creator gains the
page and no capability at all. `_AREA_ACTIONS["observability"]` gains `lake.read`
alongside it, because the map is ANY-OF and the area genuinely has two screens
on it now -- but that only matters for a role holding NO page grant, since a
page grant always wins over the fallback.

**WHAT THIS DOES NOT DO, stated plainly because the first draft of this note
claimed otherwise.** It does not keep the Creator out of the decision ledger.
`GET /ledger/entries` carries no capability guard -- only `get_scoped`, which is
tenant isolation and not authorisation -- and no client route in the Helix shell
is area-guarded either. Any signed-in identity could already read the ledger by
typing its URL, before this migration and after it. `ledger.read` gates the RAIL
and nothing else. That gap is pre-existing and untouched here; this migration
changes exactly one thing, which is that a Creator is now OFFERED FinOps.

Revision ID: 0036_creator_sees_spend
Revises: 0035_approvals_for_approvers
"""
from alembic import op
from sqlalchemy import text

revision = "0036_creator_sees_spend"
down_revision = "0035_approvals_for_approvers"
branch_labels = None
depends_on = None


#: role -> the actions it gains.
GRANTED: dict[str, tuple[str, ...]] = {
    "creator": ("helix.view_observability_page",),
}


def _bump_epoch(conn) -> None:
    """New capability-cache key for anyone bound through a helix role.

    Without this the change lands in the table and the signed-in Creator keeps
    being served the cached answer, so the rail looks unchanged until the cache
    expires -- and the migration reads as having done nothing.
    """
    conn.execute(text("""
        UPDATE platform_principals p
           SET capabilities_epoch = COALESCE(capabilities_epoch, 0) + 1,
               updated_at = now()
         WHERE EXISTS (
             SELECT 1 FROM platform_role_bindings b
               JOIN platform_roles r ON r.id = b.role_id
              WHERE b.subject_id = p.id AND r.app = 'helix'
                AND b.revoked_at IS NULL
                AND (b.valid_to IS NULL OR b.valid_to > now()))
    """))


def upgrade() -> None:
    conn = op.get_bind()

    # THE CATALOGUE FIRST. `platform_role_actions` has no foreign key to the
    # catalogue, but the seed bundle's own assertion fails the whole load on a
    # role_action naming a key that is not in it. 0032 inserted all nine page
    # keys, so this is belt-and-braces for a database restored from a snapshot
    # taken between the two -- and it is idempotent either way.
    for role, actions in GRANTED.items():
        for action in actions:
            conn.execute(text("""
                INSERT INTO platform_action_catalogue
                       (key, plane, description, risk_class, requires_mfa_freshness)
                VALUES (:key, 'helix', :description, 'low', false)
                ON CONFLICT (key) DO NOTHING
            """), {"key": action, "description": "Open Evidence and the decision ledger"})

            conn.execute(text("""
                INSERT INTO platform_role_actions (role_id, action_key, conditions)
                SELECT r.id, :action, '{}'::jsonb
                  FROM platform_roles r
                 WHERE r.app = 'helix' AND r.key = :role
                ON CONFLICT DO NOTHING
            """), {"role": role, "action": action})

    # A GRANT THAT LANDED ON NOTHING IS THE FAILURE MODE HERE. `WHERE r.key =
    # :role` matches no row if the role was renamed or never seeded, and the
    # INSERT ... SELECT then succeeds having written nothing at all. The
    # migration would report success and the rail would be unchanged.
    for role, actions in GRANTED.items():
        landed = conn.execute(text("""
            SELECT count(*) FROM platform_role_actions a
              JOIN platform_roles r ON r.id = a.role_id
             WHERE r.app = 'helix' AND r.key = :role
               AND a.action_key = ANY(:actions)
        """), {"role": role, "actions": list(actions)}).scalar()
        if landed != len(actions):
            raise RuntimeError(
                f"helix role {role!r} holds {landed} of {len(actions)} intended "
                f"page grants; the role is missing or renamed and the grant "
                f"silently went nowhere")

    _bump_epoch(conn)


def downgrade() -> None:
    conn = op.get_bind()

    for role, actions in GRANTED.items():
        conn.execute(text("""
            DELETE FROM platform_role_actions a
             USING platform_roles r
             WHERE r.id = a.role_id
               AND r.app = 'helix' AND r.key = :role
               AND a.action_key = ANY(:actions)
        """), {"role": role, "actions": list(actions)})

    _bump_epoch(conn)
