"""A person deleted and added back is one member, not two.

Deleting a user keeps their row as a tombstone (history points at it) and adding the same person again creates a new
row -- both linked to the same platform person. The membership views joined `agentcore_user` on that person, so every
role binding appeared once per row: re-adding a deleted department admin failed with "UPDATE ... on table
'agentcore_user_organization_membership' expected to update 1 row(s); 2 were matched".

Each binding now maps to ONE user row: the live one, else the most recent tombstone (so a deleted person's history
still resolves, as before). The same for who granted it. Columns and the INSTEAD OF triggers are unchanged.

Revision ID: usr0003
Revises: orgsusp01
"""
from __future__ import annotations

from alembic import op

revision = "usr0003"
down_revision = "orgsusp01"
branch_labels = None
depends_on = None

_STATUS = """CASE WHEN b.revoked_at IS NULL AND (b.valid_to IS NULL OR b.valid_to > now()) THEN 'active'::text
                ELSE 'inactive'::text END AS status"""


def _one_user(person: str) -> str:
    return (f"(SELECT x.id FROM agentcore_user x WHERE x.platform_person_id = {person}"
            " ORDER BY x.deleted_at IS NOT NULL, x.create_at DESC NULLS LAST, x.id LIMIT 1)")


def _views(user_join: str, granter_join: str) -> list[str]:
    tail = f"""
           FROM platform_role_bindings b
           JOIN platform_roles r ON r.id = b.role_id AND r.app = 'agentcore'::text
           JOIN platform_principals p ON p.id = b.subject_id
           {user_join}
           LEFT JOIN platform_principals gp ON gp.id = b.granted_by
           {granter_join}"""
    return [
        f"""CREATE OR REPLACE VIEW agentcore_user_organization_membership AS
         SELECT b.id, u.id AS user_id, b.org_id, {_STATUS}, b.role_id, gu.id AS invited_by,
                b.valid_from AS accepted_at, b.created_at, COALESCE(b.updated_at, b.created_at) AS updated_at
         {tail}
          WHERE b.kind = 'binding'::text AND b.scope_type::text = 'org'::text""",
        f"""CREATE OR REPLACE VIEW agentcore_user_department_membership AS
         SELECT b.id, u.id AS user_id, b.org_id, b.scope_id AS department_id, {_STATUS}, b.role_id,
                gu.id AS assigned_by, b.valid_from AS assigned_at, b.created_at,
                COALESCE(b.updated_at, b.created_at) AS updated_at
         {tail}
          WHERE b.kind = 'binding'::text AND b.scope_type::text = 'workspace'::text AND b.scope_id IS NOT NULL""",
    ]


def upgrade() -> None:
    for sql in _views(f"CROSS JOIN LATERAL {_one_user('p.person_id')} u",
                      f"LEFT JOIN LATERAL {_one_user('gp.person_id')} gu ON true"):
        op.execute(sql)


def downgrade() -> None:
    for sql in _views("JOIN agentcore_user u ON u.platform_person_id = p.person_id",
                      "LEFT JOIN agentcore_user gu ON gu.platform_person_id = gp.person_id"):
        op.execute(sql)
