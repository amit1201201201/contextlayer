"""Credential envelopes — the one table that holds wrapped secret material.

Separated from `helix_connections` on purpose. A connection row is read by
almost every screen in Catalogue and Operations; a credential envelope is read
by exactly one caller, `app.connect.vault.get`, at the moment a connector is
about to connect. Keeping them in one table would mean every `SELECT *` over
connections carried ciphertext into memory it had no use for.

`DELETE` is revoked on this table by the retention registry rather than left to
discipline: a credential is rotated by superseding it, so the trail of which
envelope was live when an ingest ran survives the rotation.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, Index, LargeBinary, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from ..db.base import HelixBase
from ._mixins import DataClassMixin, TenantMixin


class ConnectionCredential(TenantMixin, DataClassMixin, HelixBase):
    __tablename__ = "helix_connection_credentials"

    #: The opaque handle stored on the connection row. Format
    #: `vault://<scope>/<uuid>` — the scope segment makes an orphaned envelope
    #: traceable to what it belonged to after the connection itself is gone.
    credential_ref: Mapped[str] = mapped_column(String(255), nullable=False)

    #: Wrapped material. Never plaintext, never returned by an API layer.
    envelope: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)

    #: Which wrapping produced this envelope, so a deployment that changes its
    #: key-encryption key can tell what it can still unwrap.
    provider: Mapped[str] = mapped_column(String(40), nullable=False, default="dev_local")

    #: Set when a newer envelope supersedes this one. Rotation is a write plus
    #: a pointer, never an UPDATE in place.
    superseded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    superseded_by: Mapped[str | None] = mapped_column(String(255))

    rotation_reason: Mapped[str | None] = mapped_column(Text)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        Index(
            "uq_helix_connection_credentials_ref",
            "org_id",
            "credential_ref",
            unique=True,
        ),
    )
