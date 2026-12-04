"""Every Helix model, registered on the **private** ``helix_metadata``.

Importing this module is what populates the metadata Alembic compares against.
It must never import ``sqlmodel``, directly or transitively: AgentCore walks
``SQLModel.metadata`` at boot and creates whatever it finds, outside anyone's
migrations, and then halts start-up because the database no longer matches its
expectations. ``tests/conformance/test_no_sqlmodel.py`` fails the build on that.
"""
from __future__ import annotations

from .atlas import (  # noqa: F401
    QUEUE_KINDS,
    AiAssistEvent,
    BulkOperation,
    BulkOperationItem,
    Certification,
    CertificationPolicy,
    ConstraintViolation,
    DriftItem,
    GlossaryEngagement,
    Proposal,
    ProposalChange,
    ProposalComment,
    QualitySnapshot,
    QueueAssignmentRule,
    ReviewQueueItem,
    SavedGraphView,
    SlaPolicy,
)
from .attest import RUNTIMES, AttestationVerdict, AttestedComputation  # noqa: F401
from .autopilot import (  # noqa: F401
    DETERMINISTIC_KINDS,
    PLAN_ITEM_KINDS,
    THREAD_STATES,
    AutopilotBrief,
    AutopilotMemory,
    AutopilotMessage,
    AutopilotThread,
    CompositionPlan,
    MediationCheckpoint,
    PlanItem,
    TaskSlotMapping,
    ToolInvocation,
)
from .classification import (  # noqa: F401
    MATCH_KINDS,
    RULE_PROVENANCE,
    SENSITIVITY_VALUES,
    ClassificationRule,
)
from .connect import (  # noqa: F401
    CAPTURE_TIERS,
    CaptureWatermark,
    ChangeEvent,
    Connection,
    DerivationJob,
    DiscoveredObject,
    FreshnessSlo,
    ProfileSample,
    SchemaDriftEvent,
)
from .credentials import ConnectionCredential
from .modelreg import ModelRegistration
from .dev_flow import (  # noqa: F401
    EXTRACTION_KINDS,
    FAILURE_CLASSES,
    AuthSession,
    ConnectionTest,
    DocumentExtraction,
    JobEvent,
    PlaygroundRun,
    ProductDevPack,
)
from .gateway import Consumer, ConsumptionGrant  # noqa: F401
from .graph import (  # noqa: F401
    CONSUMPTION_FAMILY,
    EDGE_FAMILIES,
    MANDATORY_INBOUND,
    MANDATORY_OUTBOUND,
    Concept,
    ConceptRevision,
    ConceptSource,
    Edge,
    EdgeTypeRegistry,
    NodeTypeRegistry,
    TypeConstraint,
)
from .infra import (  # noqa: F401
    ConceptEmbedding,
    ConceptUtilization,
    Job,
    LakeRetrievalConfig,
    LedgerEntry,
    ObjectStoreRef,
    RetrievalTrace,
)
from .learn import (  # noqa: F401
    ORIGIN_SIGNALS,
    SIGNAL_CADENCE,
    ImprovementProposal,
    LearningChannel,
    PreferencePair,
)
from .lifecycle import (  # noqa: F401
    ContextProduct,
    InstanceSourceBinding,
    Lake,
    ProductVersion,
)
from .reconcile import (  # noqa: F401
    CONFLICT_TYPES,
    AuthoritativeAssignment,
    GraphProposal,
    MappingRule,
    ReconciliationDecision,
    ReconciliationRun,
    SubOntology,
)

#: Tables the application role may never DELETE from: rows here are superseded,
#: never removed. Retention is a privilege, not a convention -- the migration
#: calls helix_forbid_delete() on each, and helix_reconcile_grants() honours the
#: registry rather than handing DELETE straight back.
RETAINED_TABLES = (
    "helix_concepts",
    "helix_edges",
    "helix_concept_revisions",
    "helix_ledger_entries",
    "helix_attestation_verdicts",
    "helix_reconciliation_decisions",
)

__all__ = [
    "RETAINED_TABLES",
    # lifecycle
    "Lake", "ContextProduct", "ProductVersion", "InstanceSourceBinding",
    # graph
    "NodeTypeRegistry", "EdgeTypeRegistry", "TypeConstraint",
    "Concept", "ConceptRevision", "ConceptSource", "Edge",
    "EDGE_FAMILIES", "MANDATORY_INBOUND", "MANDATORY_OUTBOUND", "CONSUMPTION_FAMILY",
    # attestation
    "AttestedComputation", "AttestationVerdict", "RUNTIMES",
    # reconciliation
    "SubOntology", "ReconciliationRun", "GraphProposal", "AuthoritativeAssignment",
    "MappingRule", "ReconciliationDecision", "CONFLICT_TYPES",
    # atlas
    "SlaPolicy", "ReviewQueueItem", "QueueAssignmentRule", "Proposal", "ProposalChange",
    "ProposalComment", "CertificationPolicy", "Certification", "DriftItem",
    "BulkOperation", "BulkOperationItem", "GlossaryEngagement", "AiAssistEvent",
    "QualitySnapshot", "ConstraintViolation", "SavedGraphView", "QUEUE_KINDS",
    # autopilot
    "AutopilotThread", "AutopilotMessage", "AutopilotBrief", "AutopilotMemory",
    "CompositionPlan", "PlanItem", "MediationCheckpoint", "ToolInvocation",
    "TaskSlotMapping", "THREAD_STATES", "PLAN_ITEM_KINDS", "DETERMINISTIC_KINDS",
    # connect + pulse
    "Connection", "DiscoveredObject", "ProfileSample", "SchemaDriftEvent",
    "ChangeEvent", "CaptureWatermark", "DerivationJob", "FreshnessSlo", "CAPTURE_TIERS",
    # classification -- tenant-owned rules. Ships EMPTY; an empty ruleset
    # suggests nothing rather than falling back to a label nobody chose.
    "ClassificationRule", "MATCH_KINDS", "RULE_PROVENANCE", "SENSITIVITY_VALUES",
    # infra
    "LedgerEntry", "ConceptEmbedding", "RetrievalTrace", "ConceptUtilization",
    "LakeRetrievalConfig", "Job", "ObjectStoreRef",
    # gateway
    "Consumer", "ConsumptionGrant",
    # learn
    "LearningChannel", "ImprovementProposal", "PreferencePair",
    "ORIGIN_SIGNALS", "SIGNAL_CADENCE",
    # dev flow
    "ConnectionTest", "JobEvent", "DocumentExtraction", "ProductDevPack",
    "AuthSession", "PlaygroundRun", "FAILURE_CLASSES", "EXTRACTION_KINDS",
    # credentials -- wrapped material, read only by the connect layer
    "ConnectionCredential",
    # model catalogue -- a registration is a vendor decision
    "ModelRegistration",
]
