"""Connect and Pulse — sources in, changes through.

**Connect.** The addressable market equals the set of sources the platform can
honestly connect. Two rules here are security boundaries rather than
conveniences:

* ``discover()`` returns **structure only** — names, types, relationships. It is
  control plane. ``profile()`` returns row counts, distinct values and samples;
  it is **data plane** and requires the same elevation as reading a concept. A
  discovery call that returns samples leaks business content to admins who are
  explicitly blocked from reading concepts, and *a table named
  ``layoff_candidates_2026`` is a disclosure with zero rows attached.*

* **Capability flags, not promises.** Each connector declares what it truly
  supports, and the UI reflects it honestly. ``deletes_detectable`` is the flag
  teams forget and the one that silently corrupts a lake.

**Pulse.** One normalized envelope, six capture tiers, and one rule that decides
everything downstream: **data flows; meaning waits for a human.**
"""
from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Index,
    Integer,
    Numeric,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import CITEXT
from sqlalchemy.orm import Mapped, mapped_column

from ..db.base import HelixBase
from ..db.types import JSONBType, SensitivityT, UUIDType
from ._mixins import (
    DataClassMixin,
    ProductScopeMixin,
    TenantMixin,
    TimestampMixin,
    tenant_fk,
    tenant_unique,
)

#: A ladder, and every connection sits VISIBLY on the highest rung its source
#: and its owner allow. Freshness honesty is a feature: no fake "live" badges.
CAPTURE_TIERS = {
    "T1": "log-based CDC — near-zero source impact, seconds",
    "T2": "trigger-based — write overhead, needs DDL rights",
    "T3": "webhooks — source pushes, seconds",
    "T4": "incremental polling — high-watermark, minutes to hours",
    "T5": "snapshot diff — works on sources with NO change signal at all",
    "T6": "document events — storage notifications or folder watch",
}


class Connection(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """A configured, tested, read-only source binding."""

    __tablename__ = "helix_connections"

    workspace_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    key: Mapped[str] = mapped_column(CITEXT, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    connector_kind: Mapped[str] = mapped_column(Text, nullable=False)
    connector_version: Mapped[str | None] = mapped_column(Text)

    #: Auth is METHOD-FIRST, not field-first: pick source type, pick auth
    #: method, render THAT method's field set. A flat host/user/password form
    #: does not survive contact with workload identity federation.
    auth_method: Mapped[str | None] = mapped_column(Text)
    #: A reference into the secrets service. Never the material itself.
    credential_ref: Mapped[str | None] = mapped_column(Text)
    #: Which vault backs `credential_ref` — the local dev box or the platform
    #: secrets service. Recorded so an environment cannot silently fall back to
    #: the dev implementation while looking configured.
    credential_provider: Mapped[str | None] = mapped_column(Text)
    credential_rotated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    #: The NON-SECRET half of the connection: host, port, database, object
    #: prefix, include globs, byte caps. Everything the connector needs that is
    #: not credential material, which lives behind `credential_ref` and is
    #: unreadable from any route handler.
    config: Mapped[dict] = mapped_column(
        JSONBType, nullable=False, server_default=text("'{}'::jsonb")
    )

    #: Where this connection may be used: lake ids or ltree scope prefixes. An
    #: EMPTY list means "nowhere yet", not "everywhere" — a connection reachable
    #: from every lake by default is a lateral path between them, and defaulting
    #: to the permissive reading is how that path gets created by accident.
    usage_scopes: Mapped[list] = mapped_column(
        JSONBType, nullable=False, server_default=text("'[]'::jsonb")
    )

    #: What the connector TRULY supports.
    capabilities: Mapped[dict] = mapped_column(
        JSONBType, nullable=False, server_default=text("'{}'::jsonb")
    )
    capture_tier: Mapped[str | None] = mapped_column(Text)

    #: Read-only comes from the GRANT on the technical user, not from an OAuth
    #: scope -- no source in the catalogue enforces read-only through a scope.
    #: The connector's job is to generate and verify that grant, not to assume
    #: the token constrains it.
    permitted_operations: Mapped[list] = mapped_column(
        JSONBType, nullable=False, server_default=text("'[\"select\"]'::jsonb")
    )
    read_only_verified: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )

    status: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'draft'"))
    status_detail: Mapped[str | None] = mapped_column(Text)
    approval_request_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    last_tested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: The newest helix_connection_tests row, so the health board reads one
    #: pointer instead of a per-connection ORDER BY. A soft reference: tests are
    #: prunable and a connection must survive losing its diagnostic history.
    last_test_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    paused_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    paused_reason: Mapped[str | None] = mapped_column(Text)

    #: Warehouse cost controls: profiling a 40TB table is a bill, not a load
    #: problem, and a surprise four-figure spend is a churn event.
    max_bytes_scanned_per_run: Mapped[int | None] = mapped_column(BigInteger)
    dry_run_before_profile: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("true")
    )

    __table_args__ = (
        tenant_unique("helix_connections"),
        UniqueConstraint("org_id", "workspace_id", "key", name="uq_helix_connections_ws_key"),
        CheckConstraint(
            "status IN ('draft','pending_approval','testing','active','paused','error')",
            name="status",
        ),
        CheckConstraint(
            "capture_tier IS NULL OR capture_tier IN ('T1','T2','T3','T4','T5','T6')",
            name="capture_tier",
        ),
    )


class DiscoveredObject(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """Structure only — the control-plane half of the discover/profile split.

    ``data_class`` is ``operational_metadata`` here and ``content`` on the
    profile table, which is what makes the boundary auditable rather than merely
    documented.
    """

    __tablename__ = "helix_discovered_objects"

    connection_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    sync_run_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    object_kind: Mapped[str] = mapped_column(Text, nullable=False)
    schema_name: Mapped[str | None] = mapped_column(Text)
    object_name: Mapped[str] = mapped_column(Text, nullable=False)

    #: Names, types, nullability, declared foreign keys. No values.
    columns: Mapped[dict | None] = mapped_column(JSONBType)
    declared_foreign_keys: Mapped[dict | None] = mapped_column(JSONBType)
    row_count_estimate: Mapped[int | None] = mapped_column(BigInteger)

    #: PII auto-classification at DISCOVER time, by name pattern and type --
    #: surfaced for steward confirmation rather than applied silently. The
    #: suggestion comes from helix_classification_rules, which ships EMPTY: with
    #: no rules configured both of these stay NULL and the evidence says so,
    #: rather than a default domain being invented for the tenant.
    suggested_sensitivity: Mapped[str | None] = mapped_column(SensitivityT())
    suggested_domain: Mapped[str | None] = mapped_column(Text)
    classification_evidence: Mapped[dict | None] = mapped_column(JSONBType)

    #: For document sources: extracted text length, page count and detected
    #: metadata. Counts and structure only -- the extracted TEXT is data plane
    #: and lives behind the same elevation as a profile sample.
    document_profile: Mapped[dict | None] = mapped_column(JSONBType)

    content_hash: Mapped[str | None] = mapped_column(Text)
    first_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    disappeared_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        tenant_unique("helix_discovered_objects"),
        tenant_fk(
            table="helix_discovered_objects",
            column="connection_id",
            parent="helix_connections",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "org_id", "connection_id", "schema_name", "object_name",
            name="uq_helix_discovered_objects",
        ),
        {"comment": "STRUCTURE ONLY. Samples and row counts live in the profile table."},
    )


class ProfileSample(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """The data-plane half. Requires the same elevation as reading a concept."""

    __tablename__ = "helix_profile_samples"

    connection_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    object_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    column_name: Mapped[str | None] = mapped_column(Text)
    row_count: Mapped[int | None] = mapped_column(BigInteger)
    distinct_count: Mapped[int | None] = mapped_column(BigInteger)
    null_fraction: Mapped[float | None] = mapped_column(Numeric)
    #: Bounded and MASKED before anything sees them.
    sample_values: Mapped[dict | None] = mapped_column(JSONBType)
    masked: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    profiled_by: Mapped[uuid.UUID | None] = mapped_column(UUIDType)

    __table_args__ = (
        tenant_unique("helix_profile_samples"),
        tenant_fk(
            table="helix_profile_samples",
            column="object_id",
            parent="helix_discovered_objects",
            ondelete="CASCADE",
        ),
        Index("ix_helix_profile_samples_object", "org_id", "object_id"),
    )


class SchemaDriftEvent(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """``discover()`` diffed against the last snapshot.

    Additive changes flow to Pulse as capture events; **breaking changes pause
    dependent syncs and open a Reviewer task** rather than silently corrupting
    the Lake.
    """

    __tablename__ = "helix_schema_drift_events"

    connection_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    object_name: Mapped[str] = mapped_column(Text, nullable=False)
    change_kind: Mapped[str] = mapped_column(Text, nullable=False)
    detail: Mapped[dict | None] = mapped_column(JSONBType)
    breaking: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    queue_item_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    paused_syncs: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )

    __table_args__ = (
        tenant_unique("helix_schema_drift_events"),
        tenant_fk(
            table="helix_schema_drift_events",
            column="connection_id",
            parent="helix_connections",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "change_kind IN ('object_added','object_removed','column_added',"
            "'column_removed','column_retyped','key_changed')",
            name="change_kind",
        ),
    )


class ChangeEvent(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """The one normalized envelope every tier emits.

    The connector's only job is translating the source's dialect into this
    shape; from here Pulse neither knows nor cares where a change came from.
    """

    __tablename__ = "helix_change_events"

    connection_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    lake_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    entity: Mapped[str] = mapped_column(Text, nullable=False)
    op: Mapped[str | None] = mapped_column(Text)
    cursor: Mapped[str | None] = mapped_column(Text)
    observed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    #: A POINTER to staged detail, never inline bulk data.
    payload_ref: Mapped[str | None] = mapped_column(Text)
    #: Dedupe on redelivery. At-least-once delivery without this is
    #: at-least-once *derivation*, which double-counts.
    idempotency_key: Mapped[str] = mapped_column(Text, nullable=False)
    capture_tier: Mapped[str | None] = mapped_column(Text)
    detail: Mapped[dict] = mapped_column(
        JSONBType, nullable=False, server_default=text("'{}'::jsonb")
    )
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Independent from ``processed_at``: planning a derivation is not proof
    #: that changed document bytes reached the evidence/passages layer.
    evidence_applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    dead_lettered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        tenant_unique("helix_change_events"),
        tenant_fk(
            table="helix_change_events",
            column="connection_id",
            parent="helix_connections",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "kind IN ('row_change','schema_change','doc_added','doc_modified','doc_removed')",
            name="kind",
        ),
        UniqueConstraint(
            "org_id", "connection_id", "idempotency_key", name="uq_helix_change_events_idem"
        ),
        Index(
            "ix_helix_change_events_unprocessed",
            "org_id",
            "connection_id",
            "captured_at",
            postgresql_where=text("processed_at IS NULL AND dead_lettered_at IS NULL"),
        ),
    )


class CaptureWatermark(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """The cursor per connection per entity. The framework owns it, not the
    connector — that is what makes T4 polling uniform across dialects."""

    __tablename__ = "helix_capture_watermarks"

    connection_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    entity: Mapped[str] = mapped_column(Text, nullable=False)
    cursor: Mapped[str | None] = mapped_column(Text)
    last_captured_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    content_hash: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        tenant_unique("helix_capture_watermarks"),
        tenant_fk(
            table="helix_capture_watermarks",
            column="connection_id",
            parent="helix_connections",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "org_id", "connection_id", "entity", name="uq_helix_capture_watermarks"
        ),
    )


class DerivationJob(TenantMixin, ProductScopeMixin, TimestampMixin, DataClassMixin, HelixBase):
    """Re-derive only what a change actually touches.

    **Debounced**: ten thousand row-changes in one table collapse into one
    refresh. And the gate that matters — *data-level* changes flow
    automatically; *meaning-level* changes create a review task.

    `product_id` says which layer this derivation rewrites. NULL means the
    lake-shared overlay and **never "every layer"** — a job that re-derived
    every product because the change arrived without a scope is the failure
    this column exists to make impossible.

    Note the asymmetry with `ChangeEvent` above, which is deliberately
    product-blind: a change event is one physical fact about a source, and
    three products reading that source do not each get a copy of it. The
    *decision to re-derive meaning* is per layer, so scope lands here rather
    than on the event.
    """

    __tablename__ = "helix_derivation_jobs"

    lake_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    connection_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    trigger_kind: Mapped[str] = mapped_column(Text, nullable=False)
    event_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    trigger_event_ids: Mapped[list] = mapped_column(
        JSONBType, nullable=False, server_default=text("'[]'::jsonb")
    )
    affected_concept_ids: Mapped[list | None] = mapped_column(JSONBType)

    #: TRUE routes to a human. The whole philosophy in one column.
    meaning_level: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    queue_item_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)

    state: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'queued'"))
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    run_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    dead_lettered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    git_commit_sha: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        tenant_unique("helix_derivation_jobs"),
        tenant_fk(table="helix_derivation_jobs", column="lake_id", parent="helix_lakes"),
        tenant_fk(
            table="helix_derivation_jobs",
            column="product_id",
            parent="helix_context_products",
        ),
        CheckConstraint(
            "trigger_kind IN ('change_event','schema_drift','document','reconcile_sweep',"
            "'manual','embedding_refresh')",
            name="trigger_kind",
        ),
        CheckConstraint(
            "state IN ('queued','running','completed','failed','gated')", name="state"
        ),
        # A meaning-level job is never silently completed: it waits for a human.
        CheckConstraint(
            "NOT meaning_level OR state <> 'completed' OR queue_item_id IS NOT NULL",
            name="meaning_waits_for_a_human",
        ),
        Index("ix_helix_derivation_jobs_state", "org_id", "lake_id", "product_id", "state"),
    )


class FreshnessSlo(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """The promised tier and the ACHIEVED lag, side by side.

    Analytics reports actual achieved freshness per lake. Publishing both is the
    point — auditors and buyers reward the honesty, and a "live" badge over a
    daily snapshot is the thing that destroys trust when discovered.
    """

    __tablename__ = "helix_freshness_slos"

    connection_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    lake_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    declared_tier: Mapped[str] = mapped_column(Text, nullable=False)
    target_seconds: Mapped[int | None] = mapped_column(Integer)
    observed_p50_seconds: Mapped[int | None] = mapped_column(Integer)
    observed_p95_seconds: Mapped[int | None] = mapped_column(Integer)
    measured_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    breaching: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )

    __table_args__ = (
        tenant_unique("helix_freshness_slos"),
        tenant_fk(
            table="helix_freshness_slos",
            column="connection_id",
            parent="helix_connections",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "declared_tier IN ('T1','T2','T3','T4','T5','T6')", name="declared_tier"
        ),
    )
