"""Restore six role/permission grants AgentCore's own seed matrix already says it has

Revision ID: rbac1repair01
Revises: org2dropac01
Create Date: 2026-08-18

WHAT THIS IS FOR. An environment switch existed to let authorisation move
from AgentCore's tables to the control plane without a flag day. Deleting that
switch needed the two answers to agree; they differed on six grants, and every
one of the six was the SAME shape -- the control plane had it, AgentCore did
not.

WHICH SIDE WAS RIGHT, AND HOW THAT WAS DECIDED. Not by preference. The product's
own matrix is seeded by
`n2o3p4q5r6s7_seed_default_role_permissions_from_excel_matrix`, and it lists all
six. The control plane's copy matches that matrix exactly. AgentCore's live
`agentcore_role_permission` had drifted away from it:

    role              permission                          matrix  control plane  agentcore
    consumer          add_new_knowledge                    yes        yes          NO
    consumer          view_knowledge_base                  yes        yes          NO
    super_admin       prod_publish_approval_not_required   yes        yes          NO
    department_admin  prod_publish_approval_not_required   yes        yes          NO
    developer         prod_publish_approval_required       yes        yes          NO
    business_user     prod_publish_approval_required       yes        yes          NO

So the cutover to `control_plane` did not over-grant anything. It restored what
the matrix always said, and this migration brings AgentCore's tables back in
line so the two sources agree and the flag can be retired.

THESE KEYS ARE LOAD-BEARING, not decoration. `prod_publish_approval_not_required`
is what `WorkflowPage/index.tsx:195` reads as `canDirectPromoteToProd` -- with
nobody holding it, no role could promote to production without approval. All
four keys already exist in `agentcore_permission`; only the role links were
missing.

DATA, NOT SCHEMA. No table or column changes, so this adds no `alembic check`
difference and cannot stop the service starting -- the trap that governs every
other migration in this lineage.

THE LINK TABLE CARRIES ITS OWN `id` AND TIMESTAMPS, none of which have a
database default, so all three are supplied here. A bare
`INSERT (role_id, permission_id)` fails on the NOT NULL id.

IDEMPOTENT, and it invents nothing: a grant is inserted only where BOTH the role
and the permission already exist and the link does not. A deployment whose
matrix legitimately differs is not overwritten wholesale -- only these six pairs
are touched.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "rbac1repair01"
down_revision: Union[str, None] = "org2dropac01"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, None] = None

GRANTS = [
    ("consumer", "add_new_knowledge"),
    ("consumer", "view_knowledge_base"),
    ("super_admin", "prod_publish_approval_not_required"),
    ("department_admin", "prod_publish_approval_not_required"),
    ("developer", "prod_publish_approval_required"),
    ("business_user", "prod_publish_approval_required"),
]


def upgrade() -> None:
    for role, perm in GRANTS:
        op.execute(f"""
            INSERT INTO agentcore_role_permission
                   (id, role_id, permission_id, created_at, updated_at)
            SELECT gen_random_uuid(), r.id, p.id, now(), now()
              FROM agentcore_role r, agentcore_permission p
             WHERE lower(r.name) = lower('{role}')
               AND p.key = '{perm}'
               AND NOT EXISTS (
                    SELECT 1 FROM agentcore_role_permission rp
                     WHERE rp.role_id = r.id AND rp.permission_id = p.id)
        """)


def downgrade() -> None:
    # Removes only what upgrade() added, by the same pairs.
    for role, perm in GRANTS:
        op.execute(f"""
            DELETE FROM agentcore_role_permission rp
             USING agentcore_role r, agentcore_permission p
             WHERE rp.role_id = r.id AND rp.permission_id = p.id
               AND lower(r.name) = lower('{role}')
               AND p.key = '{perm}'
        """)
