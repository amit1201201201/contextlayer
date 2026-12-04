"""Ledger, retrieval traces, embeddings, jobs — the spine under everything.

Two tables here carry rules that are easy to erode:

**The ledger is hash-chained and append-only.** Its immutability is enforced two
ways — a revoked privilege and a trigger — because a revoke can be re-granted by
an operator and a trigger can be disabled by one, but doing *both* leaves a
trail. It also means **no new columns, ever**: the chain covers a fixed payload,
so extensions go in ``payload`` jsonb. That is why ``feedback_event`` is a
payload extension rather than a DDL change.

**Embeddings are a finding aid over governed concepts**, not a chunk store.
There is no separate vector database; pgvector lives in the same database as
everything else. The retrieved units are always whole, typed, human-curated
concepts with their edges — the only RAG-like component is the seeding.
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
    LargeBinary,
    Numeric,
    Text,
    UniqueConstraint,
    text,
)
from pgvector.sqlalchemy import Vector
from sqlalchemy.orm import Mapped, mapped_column

from ..db.base import HelixBase
from ..db.types import EMBEDDING_DIM, JSONBType, UUIDType
from ._mixins import (
    DataClassMixin,
    ProductScopeMixin,
    TenantMixin,
    TimestampMixin,
    tenant_fk,
    tenant_unique,
)


class LedgerEntry(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """Append-only, hash-chained. What the platform *said* and *did*.

    Governance-class events chain **synchronously**, so an auditor can verify
    the chain row by row rather than trusting an async writer that may have
    dropped one.
    """

    __tablename__ = "helix_ledger_entries"

    seq: Mapped[int] = mapped_column(BigInteger, nullable=False)
    event_type: Mapped[str] = mapped_column(Text, nullable=False)
    lake_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    product_version_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    subject_kind: Mapped[str | None] = mapped_column(Text)
    subject_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)

    #: Dual attribution: one human, one delegate, never anonymous.
    #: "Maya (via Autopilot)" is actor_type='autopilot' + on_behalf_of_user_id.
    actor_type: Mapped[str] = mapped_column(Text, nullable=False)
    actor_id: Mapped[str | None] = mapped_column(Text)
    on_behalf_of_user_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    binding_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)

    #: Extensions go HERE, never as new columns -- the hash chain covers a fixed
    #: payload shape and adding a column would break every prior link.
    payload: Mapped[dict] = mapped_column(
        JSONBType, nullable=False, server_default=text("'{}'::jsonb")
    )

    prev_hash: Mapped[bytes | None] = mapped_column(LargeBinary)
    entry_hash: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    correlation_id: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        tenant_unique("helix_ledger_entries"),
        UniqueConstraint("org_id", "seq", name="uq_helix_ledger_entries_seq"),
        CheckConstraint(
            "actor_type IN ('user','service_account','autopilot','process','system','root')",
            name="actor_type",
        ),
        # An autopilot entry always names the human it acted for. An
        # unattributable AI act is exactly what dual attribution prevents.
        CheckConstraint(
            "actor_type <> 'autopilot' OR on_behalf_of_user_id IS NOT NULL",
            name="autopilot_entry_is_attributable",
        ),
        Index("ix_helix_ledger_entries_chain", "org_id", text("seq DESC")),
        Index("ix_helix_ledger_entries_subject", "org_id", "subject_kind", "subject_id"),
        Index("ix_helix_ledger_entries_type", "org_id", "event_type", text("created_at DESC")),
        # The activity feed: "what happened here lately", unfiltered by type.
        # Every ledger surface in the product is ordered by recency, and without
        # this the only recency index is the per-type one -- which does not help
        # a query that does not name a type.
        Index("ix_helix_ledger_entries_recent", "org_id", text("created_at DESC")),
        {"comment": "Append-only and hash-chained. Extend via payload, never via DDL."},
    )


class ConceptEmbedding(
    TenantMixin, ProductScopeMixin, TimestampMixin, DataClassMixin, HelixBase
):
    """A finding aid over governed concepts. Same database, no second store.

    Two scopes, and the second is the interesting one: a ``neighborhood``
    embedding covers the concept *plus its depth-1 neighbours' titles and
    types*, so "bonus payouts" can seed a table whose own text never says
    "bonus".

    Versioned by record time like everything else, so a frozen product version's
    seed set is reproducible rather than drifting under it.
    """

    __tablename__ = "helix_concept_embeddings"

    lake_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    concept_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    scope: Mapped[str] = mapped_column(Text, nullable=False)
    embedding: Mapped[list[float]] = mapped_column(Vector(EMBEDDING_DIM), nullable=False)
    model_id: Mapped[str] = mapped_column(Text, nullable=False)
    dim: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1536"))

    #: sha256 of the embedding INPUT. A refresh that finds an unchanged hash
    #: exits without calling the model -- the single largest cost control in
    #: the retrieval path.
    content_hash: Mapped[str] = mapped_column(Text, nullable=False)

    recorded_from: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    recorded_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        tenant_unique("helix_concept_embeddings"),
        tenant_fk(table="helix_concept_embeddings", column="lake_id", parent="helix_lakes"),
        CheckConstraint("scope IN ('node','neighborhood')", name="scope"),
        Index(
            "helix_concept_embeddings_live_uk",
            "org_id",
            "concept_id",
            "scope",
            unique=True,
            postgresql_where=text("recorded_to IS NULL"),
        ),
        # HNSW over cosine distance. Created in the migration rather than here,
        # because index build parameters (m, ef_construction) are not
        # expressible in the model and matter for recall.
        {"comment": "pgvector, same database. No separate vector store."},
    )


class RetrievalTrace(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """Per-question instrumentation, and the honesty check on the seeder.

    The headline number is ``cited_not_seeded``: **how often the answer's cited
    concepts included something the seeder did not find.** A high value means
    the edges are carrying the seeder, which is fine. A *rising* value means
    seeding is degrading — and without this column that degradation is invisible
    until someone complains.
    """

    __tablename__ = "helix_retrieval_traces"

    lake_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    request_id: Mapped[str | None] = mapped_column(Text)
    product_version_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    question_hash: Mapped[str | None] = mapped_column(Text)

    seeder: Mapped[str | None] = mapped_column(Text)
    #: [{concept_id, score, why}] -- `why` names the term that matched and the
    #: glossary expansion that fired. Retrieval that cannot explain itself
    #: cannot be tuned.
    seeds: Mapped[dict | None] = mapped_column(JSONBType)
    expansions_fired: Mapped[dict | None] = mapped_column(JSONBType)

    valid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    recorded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    hop_ms: Mapped[dict | None] = mapped_column(JSONBType)
    node_count: Mapped[int | None] = mapped_column(Integer)
    #: Truncation is ALWAYS reported. A silently partial answer is worse than a
    #: slow one, because nothing downstream can tell.
    truncated: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    #: How many concepts entered by attachment rather than ranking.
    pinned_count: Mapped[int | None] = mapped_column(Integer)
    cited_not_seeded: Mapped[int | None] = mapped_column(Integer)

    __table_args__ = (
        tenant_unique("helix_retrieval_traces"),
        tenant_fk(table="helix_retrieval_traces", column="lake_id", parent="helix_lakes"),
        Index("ix_helix_retrieval_traces_recent", "org_id", "lake_id", text("created_at DESC")),
    )


class ConceptUtilization(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """Retrieved versus actually cited, rolled up nightly.

    Feeds three consumers from data already stored: the dead-weight queue,
    certification priority, and the seed multiplier. **Volume-gated, not
    time-gated** — a rarely-seeded concept must not be flagged as dead weight
    for being rare, which is why the minimum retrieval count matters.
    """

    __tablename__ = "helix_concept_utilization"

    lake_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    concept_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    retrieved_count: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default=text("0")
    )
    cited_count: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default=text("0")
    )
    cited_ratio: Mapped[float | None] = mapped_column(Numeric)
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    window_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (
        tenant_unique("helix_concept_utilization"),
        tenant_fk(table="helix_concept_utilization", column="lake_id", parent="helix_lakes"),
        UniqueConstraint(
            "org_id", "lake_id", "concept_id", "window_start",
            name="uq_helix_concept_utilization_window",
        ),
    )


class LakeRetrievalConfig(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """Per-lake retrieval configuration.

    The seeder is selected **by configuration, per lake**, so swapping lexical
    for hybrid is a config change and not a refactor — and a single tenant can
    be switched for an A/B without a deploy.

    Edge weights are a **version-pinned promotable artifact**, read once per
    serving index and never hot-reloaded: a live tuning knob on retrieval is
    exactly the ungated learning channel the Learn spine refuses.
    """

    __tablename__ = "helix_lake_retrieval_config"

    lake_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    seeder: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'lexical'"))
    edge_weights: Mapped[dict | None] = mapped_column(JSONBType)
    max_depth: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("3"))
    max_frontier: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("400")
    )
    max_nodes: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("120"))
    seed_limit: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("8"))
    token_budget: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("24000")
    )
    #: 3-6, not 15-20. Returns diminish fast and irrelevant examples actively
    #: mislead by pulling the model toward the wrong shape. Helix needs fewer
    #: than most: governing rules are already in context via `governs` edges, so
    #: an exemplar no longer has to carry them.
    exemplar_budget: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("4")
    )
    #: `warn` or `refuse` past stale_after. Default warn -- except for
    #: confidential/pii concepts, where the gate defaults to refuse.
    staleness_policy: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'warn'")
    )
    pinned_version: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("1")
    )

    __table_args__ = (
        tenant_unique("helix_lake_retrieval_config"),
        tenant_fk(table="helix_lake_retrieval_config", column="lake_id", parent="helix_lakes"),
        UniqueConstraint("org_id", "lake_id", name="uq_helix_lake_retrieval_config"),
        CheckConstraint("seeder IN ('lexical','vector','hybrid')", name="seeder"),
        CheckConstraint("staleness_policy IN ('warn','refuse')", name="staleness_policy"),
        # The depth cap is a retrieval budget, not a graph limit. impacted_by()
        # is deliberately unbounded and does not read this.
        CheckConstraint("max_depth BETWEEN 1 AND 3", name="retrieval_depth_capped"),
    )


class Job(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """Queued work. Compiles, sweeps, embeds, snapshots.

    Leased with ``SKIP LOCKED`` rather than a separate broker: the schema
    already specifies it, and one fewer moving part is worth more at this scale
    than a message bus would be.
    """

    __tablename__ = "helix_jobs"

    kind: Mapped[str] = mapped_column(Text, nullable=False)
    lake_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    #: Product-scoped work — a Dev pack compile — names its product.
    product_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    payload: Mapped[dict] = mapped_column(
        JSONBType, nullable=False, server_default=text("'{}'::jsonb")
    )

    #: The RUN identity, distinct from the job id and stable across retries.
    #: The console addresses a run (`/compile/{runId}`) while the queue
    #: addresses a job; keeping them separate is what lets a retry produce a new
    #: attempt without invalidating every link somebody already shared.
    run_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, nullable=False, server_default=text("gen_random_uuid()")
    )

    state: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'queued'"))
    priority: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("100"))
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("3"))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    leased_by: Mapped[str | None] = mapped_column(Text)
    #: Last sign of life from the worker holding the lease. A lease that expires
    #: without a heartbeat is a crashed worker; one that expires with a recent
    #: heartbeat is a slow phase, and reclaiming those are different decisions.
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    run_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    #: The phase currently executing, and the highest job-event seq written.
    #: `last_event_seq` is what an SSE reconnect compares Last-Event-ID against
    #: without scanning the event table first.
    phase: Mapped[str | None] = mapped_column(Text)
    last_event_seq: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default=text("0")
    )

    #: Set when execution PAUSES at a mediation checkpoint. `blocked` is not a
    #: failure: nothing unresolved is ever guessed, so the run waits for a human
    #: and resume is refused with a typed envelope while unresolved > 0.
    checkpoint_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    blocked_reason: Mapped[str | None] = mapped_column(Text)

    #: The exception CLASS of a failed phase, kept beside the message so a
    #: failure is classifiable rather than a string somebody has to parse.
    error: Mapped[str | None] = mapped_column(Text)
    error_class: Mapped[str | None] = mapped_column(Text)
    correlation_id: Mapped[str | None] = mapped_column(Text)
    #: The acting human, carried through so a job's writes stay attributable.
    acting_user_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)

    __table_args__ = (
        tenant_unique("helix_jobs"),
        CheckConstraint(
            "state IN ('queued','leased','running','blocked','completed','failed','dead')",
            name="state",
        ),
        # A blocked job always says WHAT it is blocked on, in a column or in the
        # payload. A run that stops with no checkpoint to open is indisting-
        # uishable from one that hung.
        CheckConstraint(
            "state <> 'blocked' OR checkpoint_id IS NOT NULL "
            "OR jsonb_exists(payload, 'checkpoint_id')",
            name="blocked_names_its_checkpoint",
        ),
        Index(
            "ix_helix_jobs_claimable",
            "state",
            "priority",
            "run_after",
            postgresql_where=text("state = 'queued'"),
        ),
        # The console addresses runs, not jobs.
        Index("ix_helix_jobs_run", "org_id", "run_id"),
        Index("ix_helix_jobs_listing", "org_id", "kind", "state", text("created_at DESC")),
    )


class ObjectStoreRef(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """Uploaded files and spilled payloads. The bytes live in blob storage."""

    __tablename__ = "helix_object_store_refs"

    bucket: Mapped[str] = mapped_column(Text, nullable=False)
    object_key: Mapped[str] = mapped_column(Text, nullable=False)
    content_type: Mapped[str | None] = mapped_column(Text)
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    sha256: Mapped[str | None] = mapped_column(Text)
    original_filename: Mapped[str | None] = mapped_column(Text)
    uploaded_by: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    purpose: Mapped[str | None] = mapped_column(Text)

    #: One multipart POST /uploads writes several rows; this groups them, so the
    #: connection created from that batch can name the prefix it was given
    #: rather than guessing which files arrived together.
    upload_request_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    #: The per-request scoped prefix every key in the batch sits under. Stored
    #: rather than parsed back out of `object_key`, because the parse is the
    #: kind of thing that works until a filename contains a slash.
    scoped_prefix: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        tenant_unique("helix_object_store_refs"),
        UniqueConstraint("org_id", "bucket", "object_key", name="uq_helix_object_store_refs"),
        Index(
            "ix_helix_object_store_refs_batch",
            "org_id",
            "upload_request_id",
            postgresql_where=text("upload_request_id IS NOT NULL"),
        ),
    )
