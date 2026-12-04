"""Registered model endpoints.

Separate from `helix_task_slot_mappings` on purpose: a registration is a
*vendor decision* ("our context may go to this provider under this key"), while
a slot binding is an *operational* one ("this job uses that model today").
Conflating them would mean unbinding a slot deregistered a vendor.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Index, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from ..db.base import HelixBase
from ..db.types import JSONBType, UUIDType
from ._mixins import DataClassMixin, TenantMixin, TimestampMixin


class ModelRegistration(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    __tablename__ = "helix_model_registrations"

    key: Mapped[str] = mapped_column(String(80), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    provider: Mapped[str] = mapped_column(String(40), nullable=False)
    #: The provider's own identifier, e.g. `gpt-4o`.
    model_name: Mapped[str] = mapped_column(String(160), nullable=False)
    base_url: Mapped[str] = mapped_column(Text, nullable=False)
    wire: Mapped[str] = mapped_column(String(40), nullable=False, default="openai")

    #: A vault reference. The key itself is never on this row.
    credential_ref: Mapped[str | None] = mapped_column(String(255))
    credential_rotated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    capabilities: Mapped[dict] = mapped_column(JSONBType, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="registered")

    last_tested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_test_ok: Mapped[bool | None] = mapped_column(Boolean)
    last_test_detail: Mapped[str | None] = mapped_column(Text)

    registered_by: Mapped[str | None] = mapped_column(UUIDType)

    __table_args__ = (
        UniqueConstraint("org_id", "key", name="uq_helix_model_registrations_key"),
        Index("ix_helix_model_registrations_status", "org_id", "status"),
    )
