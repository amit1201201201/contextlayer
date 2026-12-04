"""Attested Computation — OKF v0.2 §10, the fifth question.

Helix could already say *"here is the answer, here is the query that produced
it, here are the citations."* It could not say *"and I can prove the query that
actually ran is the sanctioned one, not something the model improvised."*

**A citation attached to improvised SQL is not evidence. It is decoration.**

A computation is **its own concept**, not a field on a metric, for three reasons
that are inherited rather than invented: ``runtime`` decides what ``parameters``
even mean (a bind variable, a dbt var, a Python argument); one computation backs
many consumers; and trust state is per computation, so revenue, profit and
margin verify and attest independently.

The receipt is **a runtime artifact and never stored in the bundle** — it goes
to the ledger. A receipt carrying ``result`` may contain confidential values, so
it inherits the ledger's retention and masking rules rather than the graph's.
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
from sqlalchemy.orm import Mapped, mapped_column

from ..db.base import HelixBase
from ..db.types import JSONBType, UUIDType
from ._mixins import (
    DataClassMixin,
    ProductScopeMixin,
    TenantMixin,
    TimestampMixin,
    tenant_fk,
    tenant_unique,
)

#: OKF v0.2 §10.2. `postgres` is built here; the rest are registered so adding
#: one later is registration rather than redesign.
RUNTIMES = ("postgres", "bigquery", "dbt", "python", "looker")


class AttestedComputation(
    TenantMixin, ProductScopeMixin, TimestampMixin, DataClassMixin, HelixBase
):
    """The sanctioned computation and its contract."""

    __tablename__ = "helix_attested_computations"

    lake_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)

    #: The Attested Computation concept this contract belongs to. One concept,
    #: one contract -- the concept carries the prose, this carries the surface.
    concept_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)

    #: REQUIRED for this type. Validation refuses a computation without it,
    #: because `parameters` is meaningless until you know what binds them.
    runtime: Mapped[str] = mapped_column(Text, nullable=False)

    #: The typed, named holes: [{name, type, required}]. THE ONLY SURFACE AN
    #: AGENT MAY TOUCH. The agent may supply values; it MUST NOT author or edit
    #: the computation, and the Autopilot tool belt exposes no path that could.
    parameters: Mapped[list] = mapped_column(
        JSONBType, nullable=False, server_default=text("'[]'::jsonb")
    )

    #: Two forms, never both (§10.3): a short computation reviewed alongside its
    #: contract lives inline; a long, generated or already-shared one lives at a
    #: path. Supplying both is ambiguous about which one is sanctioned, so it is
    #: rejected rather than resolved by precedence.
    computation_inline: Mapped[str | None] = mapped_column(Text)
    computation_path: Mapped[str | None] = mapped_column(Text)

    #: How it runs, and what evidence a run must return.
    executor_resource: Mapped[str | None] = mapped_column(Text)
    receipt_fields: Mapped[list | None] = mapped_column(JSONBType)

    #: Deterministic, no-LLM code that judges a receipt. Resolved through the
    #: bundle's references/ convention.
    attester_resource: Mapped[str | None] = mapped_column(Text)

    #: The connection the grounded_in edge names. Reads are read-only and run
    #: under the caller's masking policy.
    connection_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)

    #: Deprecation REMOVES the sanctioned computation -- "when it was retired,
    #: its SQL was deleted from the sanctioned set." A deprecated metric must
    #: not remain attestable, or a retired definition keeps producing numbers
    #: that look governed.
    detached_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    detached_reason: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        tenant_unique("helix_attested_computations"),
        tenant_fk(table="helix_attested_computations", column="lake_id", parent="helix_lakes"),
        tenant_fk(
            table="helix_attested_computations",
            column="concept_id",
            parent="helix_concepts",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "runtime IN ('postgres','bigquery','dbt','python','looker')",
            name="runtime_registered",
        ),
        # Exactly one source of truth for what is sanctioned.
        CheckConstraint(
            "(computation_inline IS NOT NULL) <> (computation_path IS NOT NULL)",
            name="one_computation_source",
        ),
        Index("ix_helix_attested_computations_concept", "org_id", "concept_id"),
    )


class AttestationVerdict(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """One verdict, pass or fail. Written for **every** run, never only failures.

    A loop that logs failures and shows the number anyway is worthless, so this
    table is what the display gate reads before a value may reach a payload.

    ``data_class`` defaults to ``content`` on this table specifically because
    ``receipt_result`` can contain the confidential value that was computed —
    which is why the receipt lives here under ledger retention rather than in
    the exported bundle.
    """

    __tablename__ = "helix_attestation_verdicts"

    computation_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    lake_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    request_id: Mapped[str | None] = mapped_column(Text)
    ledger_entry_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)

    ok: Mapped[bool] = mapped_column(Boolean, nullable=False)
    #: A distinct, human-readable, NON-ACCUSATORY reason. A semantically
    #: equivalent rewrite failing attestation is a refusal, not fraud, and the
    #: message has to say which check failed rather than implying intent --
    #: otherwise users learn to ignore the badge.
    reason: Mapped[str | None] = mapped_column(Text)
    failed_check: Mapped[str | None] = mapped_column(Text)
    details: Mapped[dict | None] = mapped_column(JSONBType)

    #: Read back from the ENGINE's own view, never echoed from what the caller
    #: says it sent. A test tampers with the sent SQL and asserts the receipt
    #: still shows what actually ran.
    executed_sql: Mapped[str | None] = mapped_column(Text)
    #: 'engine' when the database reported it; 'driver' when only the client's
    #: last statement was available. Recorded so a weaker guarantee is visible
    #: rather than silently equivalent.
    readback: Mapped[str | None] = mapped_column(Text)
    job_id: Mapped[str | None] = mapped_column(Text)
    receipt_result: Mapped[dict | None] = mapped_column(JSONBType)
    claimed_value: Mapped[str | None] = mapped_column(Text)

    attested_by: Mapped[str | None] = mapped_column(Text)
    duration_ms: Mapped[int | None] = mapped_column(Integer)

    __table_args__ = (
        tenant_unique("helix_attestation_verdicts"),
        tenant_fk(
            table="helix_attestation_verdicts",
            column="computation_id",
            parent="helix_attested_computations",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "ok OR failed_check IS NOT NULL",
            name="failure_names_its_check",
        ),
        CheckConstraint(
            "readback IS NULL OR readback IN ('engine','driver')",
            name="readback_kind",
        ),
        Index(
            "ix_helix_attestation_verdicts_recent",
            "org_id",
            "computation_id",
            text("created_at DESC"),
        ),
        Index(
            "ix_helix_attestation_verdicts_failures",
            "org_id",
            "lake_id",
            postgresql_where=text("NOT ok"),
        ),
    )
