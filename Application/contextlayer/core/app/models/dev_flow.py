"""The tables the Dev flow adds: test diagnostics, job narration, document
extractions, the Dev briefing pack, sessions, and Playground answers.

Six tables, and each exists because something in the flow was otherwise being
kept in memory, in a log line, or in a response body that nobody could re-read.

**A connection test is a record, not a toast.** The POC returned
``{ok: false}`` to a modal and forgot it. The one moment a customer most needs
to send something to their DBA — *"here is exactly what failed, here is the
grant script that fixes it"* — produced nothing shareable. So a test writes a
row with a URL.

**Job narration is persisted, not streamed-and-lost.** "This continues if you
close this page" is either literally true or it is a lie printed on the screen.
It is true only if the events survive the socket, which is what
:class:`JobEvent` is for: the SSE endpoint replays from ``Last-Event-ID``
against this table, so a refresh resumes rather than restarts.

**Document meaning lands as a proposal.** :class:`DocumentExtraction` is the
holding pen between "the model read a policy document" and "the graph asserts
a rule". Nothing here is a concept until a human decides it is, and the row
keeps the page and character range so the decision is made against the source
text rather than against a summary of it.

**The Dev pack is keyed by its manifest digest.** Readiness is evaluated
against a digest; if the inputs move, the digest moves, and a readiness result
computed against the old one is invalid rather than quietly reused. That is the
whole reason the pack is stored keyed rather than recomputed on read.

**A session is a row, not a JWT nobody can revoke.** Signing out, revoking, and
step-up all need somewhere to write; a stateless token has nowhere.

**A Playground answer goes through the same door as a consumer's**, and its row
records what was *masked from the acting identity* — not merely what was
omitted. An answer that silently drops what the tester could not see teaches the
tester that the product works.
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
from sqlalchemy.orm import Mapped, mapped_column

from ..db.base import HelixBase
from ..db.types import JSONBType, UUIDType
from ._mixins import (
    DataClassMixin,
    TenantMixin,
    TimestampMixin,
    tenant_fk,
    tenant_unique,
)

#: Why a connection test failed, in the vocabulary the remediation is written
#: against. ``permission`` and ``auth`` are separated deliberately: "your
#: credentials are wrong" and "your credentials are right and may not read this"
#: send an operator to two different people.
FAILURE_CLASSES = ("network", "auth", "permission", "tls", "quota", "timeout", "unknown")

#: What a model claimed to find in a document. Structural kinds only — a
#: taxonomy of *claim shapes*, never of industries. ``other`` exists so an
#: extraction is never dropped for failing to fit.
EXTRACTION_KINDS = (
    "definition",
    "business_rule",
    "entitlement",
    "metric",
    "entity",
    "relationship",
    "other",
)


# --------------------------------------------------------------------------- #
#  Connect — the diagnostic record
# --------------------------------------------------------------------------- #
class ConnectionTest(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """One execution of ``test()``, kept so it can be linked to and argued with.

    ``read_only_verified`` is a **measured** fact: the connector attempts a
    write inside a transaction it rolls back and records the refusal. Inferring
    it from a connection string is how a product ships a read-only badge over a
    account that can drop tables.
    """

    __tablename__ = "helix_connection_tests"

    connection_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)

    ok: Mapped[bool] = mapped_column(Boolean, nullable=False)
    latency_ms: Mapped[int | None] = mapped_column(Integer)

    #: Measured, never assumed. NULL means the probe did not run — which is a
    #: third state and must not read as "verified false".
    read_only_verified: Mapped[bool | None] = mapped_column(Boolean)

    failure_class: Mapped[str | None] = mapped_column(Text)
    failure_detail: Mapped[str | None] = mapped_column(Text)
    reason_code: Mapped[str | None] = mapped_column(Text)
    remediation: Mapped[str | None] = mapped_column(Text)

    #: The SQL an operator hands to their DBA. The single most useful artefact a
    #: failed permission test can produce, and the reason this table has a route.
    grant_script: Mapped[str | None] = mapped_column(Text)

    server_version: Mapped[str | None] = mapped_column(Text)
    #: Per-probe results: reachability, auth, catalogue read, write refusal.
    #: Structure and outcomes only — never sampled values.
    probes: Mapped[dict | None] = mapped_column(JSONBType)

    #: For document sources: how many files were readable, and which were not,
    #: BY NAME. "3 of 41 files unreadable" with no names is not a diagnosis.
    readable_count: Mapped[int | None] = mapped_column(Integer)
    unreadable: Mapped[dict | None] = mapped_column(JSONBType)

    correlation_id: Mapped[str | None] = mapped_column(Text)
    tested_by: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    #: Who ran this probe. `manual` is a human on the Test button; `scheduled`
    #: is the Pulse sweep re-reading a source on its Sync frequency interval.
    #: The sweep only writes a row on a state transition (see
    #: `pulse/sweep.py::_rediscover`), never once per tick, so this column is
    #: never the majority of rows even on a source polled every 15 minutes.
    trigger: Mapped[str] = mapped_column(Text, nullable=False, server_default="manual")

    __table_args__ = (
        tenant_unique("helix_connection_tests"),
        tenant_fk(
            table="helix_connection_tests",
            column="connection_id",
            parent="helix_connections",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "failure_class IS NULL OR failure_class IN "
            "('network','auth','permission','tls','quota','timeout','unknown')",
            name="failure_class",
        ),
        CheckConstraint("trigger IN ('manual', 'scheduled')", name="trigger"),
        # A failure that cannot say what class it was is the exact hole this
        # table exists to close: it sends the operator nowhere.
        CheckConstraint("ok OR failure_class IS NOT NULL", name="failure_names_its_class"),
        CheckConstraint("NOT ok OR failure_class IS NULL", name="success_has_no_failure_class"),
        Index(
            "ix_helix_connection_tests_recent",
            "org_id",
            "connection_id",
            text("created_at DESC"),
        ),
    )


# --------------------------------------------------------------------------- #
#  Jobs — narration that survives the socket
# --------------------------------------------------------------------------- #
class JobEvent(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """One narrated step of a job. Append-only in practice, replayable by ``seq``.

    ``seq`` is dense per job and allocated under the job row's lock, so
    ``Last-Event-ID`` maps to it exactly. A gap in ``seq`` is a lost event, and
    that is detectable — which a timestamp-ordered event log is not.
    """

    __tablename__ = "helix_job_events"

    job_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    seq: Mapped[int] = mapped_column(BigInteger, nullable=False)

    #: EXTRACT / RECONCILE / MEDIATE / UNIFY, or whatever the dispatched kind
    #: declares. Not constrained here: the phase vocabulary belongs to the job
    #: kind, and a CHECK would make adding a stage to one pipeline a migration
    #: for all of them.
    phase: Mapped[str | None] = mapped_column(Text)
    event_type: Mapped[str] = mapped_column(Text, nullable=False)
    level: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'info'"))
    message: Mapped[str | None] = mapped_column(Text)
    payload: Mapped[dict] = mapped_column(
        JSONBType, nullable=False, server_default=text("'{}'::jsonb")
    )

    #: A failed phase records the exception CLASS and the phase, never a
    #: stringified exception swallowed into a message field.
    error_class: Mapped[str | None] = mapped_column(Text)
    correlation_id: Mapped[str | None] = mapped_column(Text)

    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )

    __table_args__ = (
        tenant_unique("helix_job_events"),
        tenant_fk(
            table="helix_job_events",
            column="job_id",
            parent="helix_jobs",
            ondelete="CASCADE",
        ),
        CheckConstraint("level IN ('debug','info','warn','error')", name="level"),
        CheckConstraint("seq > 0", name="seq_is_positive"),
        # The replay path AND the uniqueness guarantee in one index. Resume
        # reads (org_id, job_id, seq > :last) and this is what it walks.
        Index("ix_helix_job_events_job_seq", "org_id", "job_id", "seq", unique=True),
    )


# --------------------------------------------------------------------------- #
#  Documents — meaning waits for a human
# --------------------------------------------------------------------------- #
class DocumentExtraction(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """A claim a model found in a document, held until somebody decides.

    Nothing in this table is asserted by the graph. A row becomes a concept only
    through :attr:`state` moving to ``accepted`` by a named human, and until then
    it is visible, correctable and rejectable — which is what "data flows;
    meaning waits for a human" means in a table.
    """

    __tablename__ = "helix_document_extractions"

    lake_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)

    #: The addressable document this came out of — the id the
    #: ``/documents/{docId}`` route is keyed by. Deliberately without a foreign
    #: key: a document may be a discovered object, an uploaded blob, or a
    #: Document concept, and pinning one of the three here would make the other
    #: two unrepresentable. ``document_kind`` says which it is.
    document_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    document_kind: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'discovered_object'")
    )
    #: The Document concept once one exists, so the extraction and the concept
    #: it grounded are joinable in both directions.
    document_concept_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)

    source_object_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    connection_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    #: Which ingest run produced it. A soft reference: jobs are prunable and an
    #: extraction must outlive the job that found it.
    job_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)

    extraction_kind: Mapped[str] = mapped_column(Text, nullable=False)
    title: Mapped[str | None] = mapped_column(Text)
    claim_md: Mapped[str | None] = mapped_column(Text)
    #: The structured shape this would become — typed frontmatter, never a
    #: regex over a markdown body.
    proposed_frontmatter: Mapped[dict | None] = mapped_column(JSONBType)
    confidence: Mapped[float | None] = mapped_column(Numeric)

    #: {connection_id, object_key, sha256, page, char_range} — carried on EVERY
    #: derived claim. The columns below duplicate the addressable parts so the
    #: "open the source at this page" route is an indexed read.
    provenance: Mapped[dict] = mapped_column(
        JSONBType, nullable=False, server_default=text("'{}'::jsonb")
    )
    page: Mapped[int | None] = mapped_column(Integer)
    char_start: Mapped[int | None] = mapped_column(Integer)
    char_end: Mapped[int | None] = mapped_column(Integer)
    source_sha256: Mapped[str | None] = mapped_column(Text)

    state: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'proposed'")
    )
    #: The review item this opened. A proposed extraction with no queue item is
    #: an extraction nobody will ever see.
    queue_item_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    resulting_concept_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)

    #: The five-strategy merge decision when this re-states something already in
    #: the graph: version_link / supersede / amend / partial / add_new.
    merge_strategy: Mapped[str | None] = mapped_column(Text)
    semantic_diff: Mapped[dict | None] = mapped_column(JSONBType)

    decided_by: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decision_reason: Mapped[str | None] = mapped_column(Text)
    #: A steward's edit of the claim before accepting it. Kept separate from the
    #: model's own text so "what did the machine actually say?" stays answerable.
    correction: Mapped[dict | None] = mapped_column(JSONBType)

    __table_args__ = (
        tenant_unique("helix_document_extractions"),
        tenant_fk(
            table="helix_document_extractions",
            column="lake_id",
            parent="helix_lakes",
        ),
        tenant_fk(
            table="helix_document_extractions",
            column="source_object_id",
            parent="helix_discovered_objects",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "document_kind IN ('discovered_object','object_store_ref','concept')",
            name="document_kind",
        ),
        CheckConstraint(
            "extraction_kind IN ('definition','business_rule','entitlement','metric',"
            "'entity','relationship','other')",
            name="extraction_kind",
        ),
        CheckConstraint(
            "state IN ('proposed','accepted','rejected','corrected','parked')",
            name="state",
        ),
        CheckConstraint(
            "merge_strategy IS NULL OR merge_strategy IN "
            "('version_link','supersede','amend','partial','add_new')",
            name="merge_strategy",
        ),
        # Nothing is accepted anonymously. This is the whole gate.
        CheckConstraint(
            "state NOT IN ('accepted','rejected','corrected') OR decided_by IS NOT NULL",
            name="a_decision_names_its_human",
        ),
        CheckConstraint(
            "char_end IS NULL OR char_start IS NULL OR char_end >= char_start",
            name="char_range_ordered",
        ),
        # Required by the document route: every extraction for one document.
        Index("ix_helix_document_extractions_doc", "org_id", "document_id"),
        # The meaning-changes queue: what is still waiting on a human.
        Index(
            "ix_helix_document_extractions_open",
            "org_id",
            "lake_id",
            postgresql_where=text("state = 'proposed'"),
        ),
    )


# --------------------------------------------------------------------------- #
#  Products — the Dev briefing pack, keyed by digest
# --------------------------------------------------------------------------- #
class ProductDevPack(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """The compiled Dev pack, stored against the digest of what produced it.

    **Dev is not a version.** ``helix_product_versions`` refuses ``stage='dev'``
    because Dev is the Lake's own working compile — so the Dev artefact hangs
    off the product, here, and the product carries the pointer
    (``dev_manifest_digest``). Freezing to Test is a separate, later act that
    creates the first ``ProductVersion`` row.

    Keying by digest is what makes readiness honest: a readiness verdict is
    recorded against a digest, and if a concept, a source binding or a slot
    mapping moves underneath, the recomputed digest no longer matches and the
    verdict is invalid rather than silently reused.
    """

    __tablename__ = "helix_product_dev_packs"

    product_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    lake_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)

    #: Canonicalised hash of {concept ids + revision ids, source bindings,
    #: task-slot mappings, reference-tool versions}.
    manifest_digest: Mapped[str] = mapped_column(Text, nullable=False)
    manifest: Mapped[dict | None] = mapped_column(JSONBType)

    #: The pack itself: metrics with their attested SQL, glossary, business
    #: rules, entity/table scope, anti-patterns. Assembled from typed
    #: frontmatter — never regex-parsed out of a markdown body.
    pack: Mapped[dict] = mapped_column(
        JSONBType, nullable=False, server_default=text("'{}'::jsonb")
    )
    #: What the selector actually resolved to, and what it refused to include.
    #: Stored because "why is this concept missing from my product?" must be
    #: answerable after the fact, not only during the preview.
    resolved_concept_ids: Mapped[list | None] = mapped_column(JSONBType)
    excluded_by_sensitivity: Mapped[list | None] = mapped_column(JSONBType)

    token_estimate: Mapped[int | None] = mapped_column(Integer)
    concept_count: Mapped[int | None] = mapped_column(Integer)

    #: The last readiness evaluation computed against THIS digest, in the shared
    #: per-check shape {key, state, detail, drill_route, count}.
    readiness: Mapped[dict | None] = mapped_column(JSONBType)
    readiness_evaluated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    job_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    compiled_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    compiled_by: Mapped[uuid.UUID | None] = mapped_column(UUIDType)

    __table_args__ = (
        tenant_unique("helix_product_dev_packs"),
        tenant_fk(
            table="helix_product_dev_packs",
            column="product_id",
            parent="helix_context_products",
            ondelete="CASCADE",
        ),
        tenant_fk(
            table="helix_product_dev_packs",
            column="lake_id",
            parent="helix_lakes",
        ),
        # Recompiling identical inputs is idempotent by construction.
        UniqueConstraint(
            "org_id", "product_id", "manifest_digest", name="uq_helix_dev_packs_digest"
        ),
        CheckConstraint("length(btrim(manifest_digest)) > 0", name="digest_not_blank"),
        Index(
            "ix_helix_product_dev_packs_recent",
            "org_id",
            "product_id",
            text("compiled_at DESC"),
        ),
    )


# --------------------------------------------------------------------------- #
#  Auth — a session is a row
# --------------------------------------------------------------------------- #
class AuthSession(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """An issued session. Revocable, because a stateless token is not.

    No credential material lands here. ``token_id`` is the JWT ``jti`` — an
    identifier, not a secret — and the refresh token is stored only as a hash,
    so a leaked database dump is not a leaked credential set.
    """

    __tablename__ = "helix_auth_sessions"

    user_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    #: The IdP's subject claim, when there is one. NULL in dev.
    subject: Mapped[str | None] = mapped_column(Text)
    issuer: Mapped[str | None] = mapped_column(Text)
    auth_method: Mapped[str] = mapped_column(Text, nullable=False)

    #: The `jti`. An identifier, never the token.
    token_id: Mapped[str] = mapped_column(Text, nullable=False)
    #: sha256 of the refresh token. Never the token itself.
    refresh_token_hash: Mapped[str | None] = mapped_column(Text)

    state: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'active'"))
    role: Mapped[str | None] = mapped_column(Text)
    #: The ltree prefixes this session may act under, resolved at sign-in.
    scope_paths: Mapped[list] = mapped_column(
        JSONBType, nullable=False, server_default=text("'[]'::jsonb")
    )
    #: Bumped when a binding changes, so a client holding a stale capability set
    #: can be told to refetch instead of rendering a control it may not use.
    cap_epoch: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default=text("1"))

    issued_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_reason: Mapped[str | None] = mapped_column(Text)

    #: Step-up, for credential reveal and break-glass. An assertion with no
    #: expiry is not a step-up; it is a permanent elevation acquired once.
    step_up_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    step_up_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    step_up_method: Mapped[str | None] = mapped_column(Text)

    #: Hashed, not stored. An audit trail does not require re-identifying a
    #: network address, only recognising that it changed.
    ip_hash: Mapped[str | None] = mapped_column(Text)
    user_agent: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        tenant_unique("helix_auth_sessions"),
        UniqueConstraint("org_id", "token_id", name="uq_helix_auth_sessions_token_id"),
        CheckConstraint(
            "auth_method IN ('password','oidc','saml','dev','service_account')",
            name="auth_method",
        ),
        CheckConstraint("state IN ('active','revoked','expired')", name="state"),
        CheckConstraint("expires_at > issued_at", name="expiry_after_issue"),
        CheckConstraint(
            "state <> 'revoked' OR revoked_at IS NOT NULL", name="revoked_records_when"
        ),
        # An elevation that never expires is not an elevation.
        CheckConstraint(
            "step_up_at IS NULL OR step_up_expires_at IS NOT NULL",
            name="step_up_expires",
        ),
        Index(
            "ix_helix_auth_sessions_live",
            "org_id",
            "user_id",
            postgresql_where=text("state = 'active'"),
        ),
        Index(
            "ix_helix_auth_sessions_expiry",
            "expires_at",
            postgresql_where=text("state = 'active'"),
        ),
        {"comment": "No credential material. token_id is a jti; refresh is a hash."},
    )


# --------------------------------------------------------------------------- #
#  Playground — evaluate as a consumer, ledgered
# --------------------------------------------------------------------------- #
class PlaygroundRun(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """One Playground question, answered through the consumer policy door.

    The Playground is not a shortcut into the Lake: it asks as a *grant*, which
    is why ``grant_id`` is here and why the default acting identity is the
    synthetic Dev grant rather than "as yourself" — testing as yourself proves
    nothing, because you can see everything.

    ``masked_fields`` is the column that makes the difference visible. An answer
    that merely omits what the acting identity could not read teaches the tester
    that the product works; one that *states* what was masked teaches them what
    their consumer will actually get.
    """

    __tablename__ = "helix_playground_runs"

    product_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    lake_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    grant_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    #: The Dev pack this was asked against, so an answer stays reproducible
    #: after the pack is recompiled.
    manifest_digest: Mapped[str | None] = mapped_column(Text)

    question: Mapped[str | None] = mapped_column(Text)
    question_hash: Mapped[str | None] = mapped_column(Text)
    answer_md: Mapped[str | None] = mapped_column(Text)
    citations: Mapped[list | None] = mapped_column(JSONBType)
    #: {items with inclusion_reason, pinned, redacted} — the assembled package,
    #: kept because "why was this concept in the context?" is the question the
    #: Playground exists to answer.
    package: Mapped[dict | None] = mapped_column(JSONBType)
    masked_fields: Mapped[list | None] = mapped_column(JSONBType)

    outcome: Mapped[str | None] = mapped_column(Text)
    refusal_reason: Mapped[str | None] = mapped_column(Text)
    error_class: Mapped[str | None] = mapped_column(Text)

    depth: Mapped[int | None] = mapped_column(Integer)
    valid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    budget_ms: Mapped[int | None] = mapped_column(Integer)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    token_count: Mapped[int | None] = mapped_column(Integer)

    #: Written whether the answer succeeded, was refused, or errored.
    ledger_entry_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    retrieval_trace_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    acting_user_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)

    feedback_verdict: Mapped[str | None] = mapped_column(Text)
    feedback_note: Mapped[str | None] = mapped_column(Text)
    feedback_queue_item_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)

    __table_args__ = (
        tenant_unique("helix_playground_runs"),
        tenant_fk(
            table="helix_playground_runs",
            column="product_id",
            parent="helix_context_products",
            ondelete="CASCADE",
        ),
        tenant_fk(
            table="helix_playground_runs",
            column="grant_id",
            parent="helix_consumption_grants",
        ),
        CheckConstraint(
            "outcome IS NULL OR outcome IN ('answered','refused','errored')", name="outcome"
        ),
        CheckConstraint(
            "feedback_verdict IS NULL OR feedback_verdict IN ('up','down')",
            name="feedback_verdict",
        ),
        # The always-write contract, as a constraint rather than a convention: a
        # run that reached an outcome without a ledger entry did not happen in a
        # way anyone can audit, so the database refuses to record it that way.
        CheckConstraint(
            "outcome IS NULL OR ledger_entry_id IS NOT NULL",
            name="an_answer_is_always_ledgered",
        ),
        CheckConstraint(
            "outcome <> 'refused' OR refusal_reason IS NOT NULL",
            name="a_refusal_states_its_reason",
        ),
        Index(
            "ix_helix_playground_runs_recent",
            "org_id",
            "product_id",
            text("created_at DESC"),
        ),
    )


__all__ = [
    "EXTRACTION_KINDS",
    "FAILURE_CLASSES",
    "AuthSession",
    "ConnectionTest",
    "DocumentExtraction",
    "JobEvent",
    "PlaygroundRun",
    "ProductDevPack",
]
