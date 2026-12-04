"""align the control-plane Helix action matrix with Helix route guards

Revision ID: 0023_helix_actions
Revises: 0022_seed_agentcore_actions
Create Date: 2026-08-17

The platform catalogue uses product-qualified keys, while Helix's internal
management guards use local keys.  The client strips the ``helix.`` prefix at
the boundary; this migration supplies the qualified actions and grants them to
the five Helix roles.  Existing high-level actions remain untouched.

Every insert is idempotent.  The assertion at the end prevents a renamed or
missing role from turning the migration into a successful no-op.
"""
from __future__ import annotations

from alembic import op

revision = "0023_helix_actions"
down_revision = "0022_seed_agentcore_actions"
branch_labels = None
depends_on = None


LOCAL_ACTIONS: dict[str, tuple[str, str]] = {
    "lake.read": ("low", "Read lakes and their governed metadata"),
    "lake.compile": ("high", "Compile a context product"),
    "concept.write": ("medium", "Author concepts and semantic meaning"),
    "proposal.open": ("medium", "Open a governed change proposal"),
    "proposal.approve": ("high", "Approve a governed change proposal"),
    "queue.work": ("medium", "Claim and resolve assigned review work"),
    "promotion.request": ("high", "Request promotion of a context product"),
    "promotion.approve": ("dual_control", "Approve promotion of a context product"),
    "source.manage": ("high", "Register and manage source connections"),
    "grant.manage": ("high", "Create and manage product access grants"),
    "model.manage": ("high", "Register and manage models"),
    "rule.manage": ("medium", "Author and manage semantic rules"),
    "pulse.operate": ("high", "Operate incremental Pulse processing"),
    "profile.manage": ("medium", "Create and manage semantic profiles"),
    "product.consume": ("low", "Consume a published context product"),
}


ROLE_ACTIONS: dict[str, tuple[str, ...]] = {
    "super_admin": tuple(LOCAL_ACTIONS),
    "workspace_admin": (
        "lake.read", "lake.compile", "concept.write", "proposal.approve",
        "queue.work", "promotion.request", "promotion.approve",
        "source.manage", "grant.manage", "model.manage", "rule.manage",
        "pulse.operate", "profile.manage", "product.consume",
    ),
    "creator": (
        "lake.read", "lake.compile", "concept.write", "proposal.open",
        "queue.work", "promotion.request", "source.manage", "model.manage",
        "rule.manage", "pulse.operate", "profile.manage", "product.consume",
    ),
    "reviewer": (
        "lake.read", "proposal.approve", "queue.work", "promotion.approve",
        "grant.manage", "product.consume",
    ),
    "consumer": ("product.consume",),
}


def _platform_key(local: str) -> str:
    return f"helix.{local}"


def upgrade() -> None:
    from sqlalchemy import text

    conn = op.get_bind()
    for local, (risk, description) in LOCAL_ACTIONS.items():
        conn.execute(text("""
            INSERT INTO platform_action_catalogue
                   (key, plane, description, risk_class, requires_mfa_freshness)
            VALUES (:key, 'helix', :description, :risk, false)
            ON CONFLICT (key) DO NOTHING
        """), {
            "key": _platform_key(local),
            "description": description,
            "risk": risk,
        })

    for role, actions in ROLE_ACTIONS.items():
        for local in actions:
            conn.execute(text("""
                INSERT INTO platform_role_actions (role_id, action_key, conditions)
                SELECT r.id, :action, '{}'::jsonb
                  FROM platform_roles r
                 WHERE r.app = 'helix' AND r.key = :role
                ON CONFLICT DO NOTHING
            """), {"role": role, "action": _platform_key(local)})

    _assert_complete(conn)

    # A role's effective action set changed.  Bump every affected principal so
    # product-side capability caches move to a new key immediately.
    conn.execute(text("""
        UPDATE platform_principals p
           SET capabilities_epoch = COALESCE(capabilities_epoch, 0) + 1,
               updated_at = now()
         WHERE EXISTS (
             SELECT 1
               FROM platform_role_bindings b
               JOIN platform_roles r ON r.id = b.role_id
              WHERE b.subject_id = p.id
                AND r.app = 'helix'
                AND b.revoked_at IS NULL
                AND (b.valid_to IS NULL OR b.valid_to > now())
         )
    """))


def _assert_complete(conn) -> None:
    from sqlalchemy import text

    missing: list[str] = []
    for role, actions in ROLE_ACTIONS.items():
        have = set(conn.execute(text("""
            SELECT a.action_key
              FROM platform_roles r
              JOIN platform_role_actions a ON a.role_id = r.id
             WHERE r.app = 'helix' AND r.key = :role
        """), {"role": role}).scalars().all())
        missing.extend(
            f"{role}:{_platform_key(local)}"
            for local in actions if _platform_key(local) not in have
        )
    if missing:
        raise RuntimeError(
            f"{len(missing)} Helix capability grant(s) did not land: "
            f"{missing[:8]}"
        )


def downgrade() -> None:
    from sqlalchemy import text

    conn = op.get_bind()
    for role, actions in ROLE_ACTIONS.items():
        conn.execute(text("""
            DELETE FROM platform_role_actions a
             USING platform_roles r
             WHERE a.role_id = r.id
               AND r.app = 'helix'
               AND r.key = :role
               AND a.action_key = ANY(:actions)
        """), {
            "role": role,
            "actions": [_platform_key(local) for local in actions],
        })
    conn.execute(text("""
        DELETE FROM platform_action_catalogue
         WHERE key = ANY(:actions)
    """), {"actions": [_platform_key(local) for local in LOCAL_ACTIONS]})
