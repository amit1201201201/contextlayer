"""The control plane's declarative base — and its own MetaData registry.

CONDITION 3.  FND-03.3.  Mirror of helix/core/db/base.py; read that file for
the full rationale, which applies here unchanged.

The short version: `SQLModel.metadata` is a process-global registry, and
AgentCore's boot iterates all of it via `create_all`. A control-plane model
built on SQLModel would be created by an AgentCore boot — outside this
package's Alembic lineage, with no grants, and `alembic_version_platform`
would have no record of it.

`sqlmodel` is FORBIDDEN as a dependency of this package. Absent from
pyproject.toml, not merely unimported. Enforced by
tests/test_db_conditions.py::test_no_sqlmodel_in_helix_or_platform.
"""

from __future__ import annotations

from sqlalchemy import MetaData
from sqlalchemy.orm import DeclarativeBase

# Identical to Helix's on purpose. The two registries must stay separate, but
# there is no reason for the names inside them to differ, and a divergence
# here would show up as noise in every schema diff that spans both.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

platform_metadata = MetaData(naming_convention=NAMING_CONVENTION)


class PlatformBase(DeclarativeBase):
    """Every control-plane ORM model inherits from this. Nothing else."""

    metadata = platform_metadata


__all__ = ["PlatformBase", "platform_metadata", "NAMING_CONVENTION"]
