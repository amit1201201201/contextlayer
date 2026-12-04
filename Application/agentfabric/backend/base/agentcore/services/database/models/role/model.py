"""A role, which lives in the control plane's role table.

`__tablename__` is `platform_roles`. AgentCore no longer keeps its own role
table: `agentcore_role` was dropped, exactly as `agentcore_organization` and
`agentcore_department` were dropped when their models were repointed. Same
reasoning, same shape.

WHY THE TABLE WENT. `platform_roles` already held every AgentCore role -- all
seven, each with a SUPERSET of the grants `agentcore_role_permission` carried
(root 73 actions against 48, super_admin 67 against 48). Two tables answering
"what may this role do", one of them authoritative and one of them a weaker
copy, is the same split truth that made a department's admin invisible to the
console. The control plane is the authority, so the copy goes.

`app` IS WHY THIS IS NOT JUST A RENAME, and it is the dangerous part. The table
holds Helix's roles too, and TWO KEYS EXIST UNDER BOTH PRODUCTS:

    agentcore: business_user consumer department_admin developer
               leader_executive root super_admin
    helix:     consumer creator reviewer super_admin workspace_admin

`super_admin` and `consumer` are therefore AMBIGUOUS on key alone. Every query
that selects a role by name must also say `Role.app == "agentcore"`. Without
it, `func.lower(Role.name) == "super_admin"` matches two rows -- and the seven
`_resolve_super_admin_user_id` helpers end `rows[0].id if rows else None`, so an
approval would route to whichever sorted first. `platform_identity` is worse
still: it WRITES the resolved id into a membership row. See
`tests/test_role_app_scope.py`, which fails if any call site drops the filter.

ATTRIBUTE `name`, COLUMN `key`. The control plane calls the machine name `key`
and reserves `name` for nothing; AgentCore has said `Role.name` in about fifteen
places since the beginning. Mapping the attribute onto the differently-named
column keeps both vocabularies honest and leaves those call sites untouched --
SQLAlchemy has always allowed the two to differ.

WHAT IS NO LONGER HERE, and none of it is an oversight:

* `is_active` -- every role in the estate was active, and the control plane has
  no such column. `_assignable_roles_for_creator` filtered on it and the filter
  was a no-op; it is now the `app` filter, which is not.
* `parent_role_id` -- NULL on every row, read only by the deleted CRUD.
  `is_bundle`/`splits_into` are the control plane's version of the idea.
* `description`, `is_system`, `created_by`, `updated_by`, timestamps -- read
  only by `api/roles.py`, which is gone: `platform/backend/app/api/rbac.py`
  already serves the same CRUD, and the console already calls it.

THE SHAPE IS THE PLATFORM LINEAGE'S TO DECIDE. `platform_roles` is registered
in `alembic/env.py:FOREIGN_OWNED_TABLES`, so AgentCore's autogenerate never
proposes a change to it. Only the columns read here are declared; the four this
model ignores are not missing, they are not ours.
"""

from uuid import UUID, uuid4

from sqlalchemy import Boolean, Column, Text
from sqlmodel import Field, SQLModel


class Role(SQLModel, table=True):  # type: ignore[call-arg]
    __tablename__ = "platform_roles"

    id: UUID = Field(default_factory=uuid4, primary_key=True)

    #: The machine name. THE COLUMN IS `key`; see the module docstring.
    name: str = Field(sa_column=Column("key", Text, nullable=False))

    #: `agentcore` or `helix`. NULLABLE in the control plane's schema, so it is
    #: nullable here -- but a query that omits it from its WHERE clause is a
    #: defect, not a convenience.
    app: str | None = Field(default="agentcore",
                            sa_column=Column(Text, nullable=True))

    display_name: str = Field(sa_column=Column(Text, nullable=False))

    #: Whether the role may approve. AgentCore does not write these two; they
    #: are declared because they are read when presenting a role.
    can_approve: bool = Field(default=False,
                              sa_column=Column(Boolean, nullable=False))
    is_read_only: bool = Field(default=False,
                               sa_column=Column(Boolean, nullable=False))
