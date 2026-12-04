"""record who last changed a scope

Revision ID: 0027_org_unit_updated_by
Revises: 0026_dept_org_units
Create Date: 2026-08-20

ORG-UNITS PLAN, OPEN DECISION 6, resolved to "add it".

`agentcore_department` carries `created_by`, `created_at`, `updated_by` and
`updated_at`. `platform_org_units` carried every one of those except
`updated_by`, so projecting a department onto the tree lost the answer to "who
last changed this scope" -- and a scope is the thing role bindings resolve
against, which makes that a governance question rather than a tidiness one.

NULLABLE, because the rows that already exist have no answer. Two org units
were created by migration 0025/0026 and two by a test; inventing an actor for
any of them would be worse than leaving it blank. It fills in from the next
change onward.

NO FOREIGN KEY, deliberately. `agentcore_department.updated_by` points at
`agentcore_user.id`, and `platform_org_units` must not gain a reference to a
product's table -- that is the ownership rule the whole three-prefix design
rests on, and the control plane has to remain deployable on a database with no
`agentcore_` tables at all. The value is a platform person id where one is
known and an actor id otherwise; `created_by` on this table is already the same
shape.
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0027_org_unit_updated_by"
down_revision: Union[str, None] = "0026_dept_org_units"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, None] = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE platform_org_units ADD COLUMN IF NOT EXISTS updated_by uuid"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE platform_org_units DROP COLUMN IF EXISTS updated_by")
