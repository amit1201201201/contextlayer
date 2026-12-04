"""Consumers, grants and the answer record.

The seam where a Context Product becomes something an agent can use. Two rules
shape these tables:

**A grant is pinned.** To a product version and a stage, so *"which version
answered this?"* has a stable answer months later. An unpinned grant reads
whatever is current, and then the ledger records an answer nobody can reproduce.

**A grant confers READ authority only.** The column below states it, the
response envelope repeats it, and the ledger records the two events separately:
Helix records *what it said*; an acting system records *what it did*. Joined by
reference, never merged — "we answered a question" and "we moved money" are
different classes of event and collapsing them loses the distinction exactly
when an auditor needs it.
"""
from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import CITEXT
from sqlalchemy.orm import Mapped, mapped_column

from ..db.base import HelixBase
from ..db.types import JSONBType, StageT, UUIDType
from ._mixins import (
    DataClassMixin,
    TenantMixin,
    TimestampMixin,
    tenant_fk,
    tenant_unique,
)


class Consumer(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """A registered consumer — an agent, a copilot, a dashboard, a person."""

    __tablename__ = "helix_consumers"

    workspace_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    key: Mapped[str] = mapped_column(CITEXT, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'agent'"))
    owner_user_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    service_account_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    #: Populated from the Gateway's own call log, so the Consumer Registry can
    #: answer "is anything still using this?" before a product is retired.
    last_call_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    call_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))

    __table_args__ = (
        tenant_unique("helix_consumers"),
        UniqueConstraint("org_id", "workspace_id", "key", name="uq_helix_consumers_key"),
        CheckConstraint(
            "kind IN ('agent','copilot','dashboard','person','coding_agent')", name="kind"
        ),
    )


class ConsumptionGrant(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """What a consumer may read, pinned, masked, revocable."""

    __tablename__ = "helix_consumption_grants"

    consumer_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    product_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    lake_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)

    #: PINNED. A Test grant reads the candidate; a Prod grant reads what serves.
    #: A new Dev->Test freeze SUSPENDS active Test grants, because the candidate
    #: those approvers signed off no longer exists.
    product_version_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    stage: Mapped[str] = mapped_column(StageT(), nullable=False, server_default=text("'prod'"))

    #: A hash, never the token. A leaked database dump must not be a leaked
    #: credential set.
    token_hash: Mapped[str | None] = mapped_column(Text)

    masking_policy: Mapped[dict | None] = mapped_column(JSONBType)
    row_filters: Mapped[dict | None] = mapped_column(JSONBType)
    quota_per_day: Mapped[int | None] = mapped_column(Integer)

    #: Under on-behalf-of, the verified human a service account acts for. This
    #: is what makes a consumer vote attributable in the learning loop.
    on_behalf_of_user_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)

    approved_by: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    approval_request_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Revocation is instant and permanent. A revoked grant 404s rather than
    #: 403s: existence does not leak to an identity that has lost access.
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_reason: Mapped[str | None] = mapped_column(Text)

    #: Stated in the schema, not only in the response. A Helix grant NEVER
    #: implies authority to write, send, trigger or transact.
    confers_action_authority: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )

    __table_args__ = (
        tenant_unique("helix_consumption_grants"),
        tenant_fk(table="helix_consumption_grants", column="consumer_id",
                  parent="helix_consumers", ondelete="CASCADE"),
        tenant_fk(table="helix_consumption_grants", column="lake_id", parent="helix_lakes"),
        # The read/act boundary, enforced rather than documented. Nothing may
        # set this true: a Helix grant is read authority, full stop.
        CheckConstraint("NOT confers_action_authority", name="read_authority_only"),
        Index(
            "ix_helix_grants_live",
            "org_id",
            "consumer_id",
            postgresql_where=text("revoked_at IS NULL"),
        ),
    )
