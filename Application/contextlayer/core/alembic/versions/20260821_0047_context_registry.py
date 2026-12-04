"""The Context Registry: what governs the meaning, beside what the meaning is.

The Semantic Model answers *what the enterprise knows* — Employee, Compensation,
Headcount, "an active employee must hold an active assignment". It is deliberately
situation-free, and that is what makes it portable.

It cannot answer *"can Pranjal see Ritesh's salary?"*, and no amount of further
semantic extraction will make it able to. That question needs who is asking, what
authority they hold, which policy version is in force today, and what the
classification of the attribute is. Those are different facts with a different
lifecycle: a salary band changes when Finance decides, an access policy changes
when Legal decides, and neither should force the other to be recompiled.

So this is a REGISTRY BESIDE THE MODEL, not more rows inside it.

WHY NOT `helix_concepts`
------------------------
A Business Rule concept is a statement about the world that a person may read.
A context artifact is an instruction to the RUNTIME, evaluated before data is
fetched, whose failure mode is a disclosure rather than a wrong sentence. Three
concrete reasons they cannot share a table:

* **Precedence.** Two concepts never "beat" each other; two policies do — a
  jurisdiction policy overrides a global one, an exception overrides both. That
  needs `scope`, `priority`, `overrides_id` and `authority`, which mean nothing
  on a concept and would sit NULL on 1,700 rows.
* **A different clock.** A concept's `effective_from` is when the meaning became
  true. A policy's is when it came INTO FORCE, and the pair
  (effective_from, effective_to) is load-bearing at every single request: "which
  policy applied on the day of this decision" is the question an auditor asks.
* **Approval means something else.** An unapproved concept is a draft nobody has
  read. An unapproved policy is one that must NOT be enforced, and enforcing it
  by accident is the entire risk this feature exists to remove.

BOUND TO THE MODEL, ALWAYS
--------------------------
`helix_context_bindings` is what stops this being another document store. A
policy that says "Associates may not read Partner compensation" is worth nothing
until `Compensation` resolves to a concept in this product and `Associate`
resolves to a role. An artifact whose bindings do not resolve is reported as
unbound rather than approved — because at runtime it would silently never match,
which reads exactly like permission being granted.

NOTHING IS ENFORCED UNTIL A HUMAN SAYS SO
-----------------------------------------
`state` starts `proposed`. An uploaded PDF becoming live access policy without a
person agreeing is how an extraction bug becomes an outage or a leak. The same
argument the reconciliation surface already makes about identity questions.

Revision ID: 0047_context_registry
Revises: 0046_playground_sessions
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0047_context_registry"
# CHAINED AFTER `0047_approval_request`, NOT beside it.
#
# Both branches added a revision on top of `0046_playground_sessions`, which
# git merges cleanly -- different files -- and alembic then refuses with
# "Multiple head revisions are present". The failure surfaces at deploy, not at
# merge, which is what makes it worth naming here.
#
# OURS GOES FIRST because deployments have already applied it: their
# `alembic_version_helix` reads `0047_approval_request`. Chaining the other way
# round would leave those databases sitting on what alembic considers the head,
# and 0047_context_registry / 0048 / 0049 would never run on them.
#
# The two are independent -- this creates the context registry, that creates
# helix_approval_request -- so the order is free and only the existing
# deployments constrain it.
down_revision = "0047_approval_request"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ----------------------------------------------------------------- runs
    #
    # One row per authoring pass. Without it the registry is a pile of
    # artifacts with no answer to "where did these seventeen come from, and
    # what did the run that produced them skip?" — which is the first question
    # asked when one of them is wrong.
    op.create_table(
        "helix_context_authoring_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False,
                  server_default=sa.text("helix_current_org()")),
        sa.Column("lake_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("product_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("state", sa.Text(), nullable=False, server_default="running"),
        #: What it was asked to read, and what each agent produced. Kept as the
        #: run's own record rather than derived, because documents are
        #: re-uploaded and the set that produced THIS run must stay knowable.
        sa.Column("documents", postgresql.JSONB(), nullable=False,
                  server_default=sa.text("'[]'::jsonb")),
        sa.Column("agent_reports", postgresql.JSONB(), nullable=False,
                  server_default=sa.text("'{}'::jsonb")),
        sa.Column("artifacts_proposed", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("skipped", postgresql.JSONB(), nullable=False,
                  server_default=sa.text("'[]'::jsonb")),
        sa.Column("degraded", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("started_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.CheckConstraint(
            "state IN ('running','complete','failed')",
            name="ck_helix_context_authoring_runs_state",
        ),
    )
    op.create_index(
        "ix_helix_context_authoring_runs_scope",
        "helix_context_authoring_runs", ["lake_id", "product_id", "started_at"],
    )

    # ------------------------------------------------------------ artifacts
    op.create_table(
        "helix_context_artifacts",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False,
                  server_default=sa.text("helix_current_org()")),
        sa.Column("lake_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("product_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=True),

        #: WHAT KIND OF INSTRUCTION THIS IS. The runtime dispatches on it, so it
        #: is a CHECK rather than free text: an artifact of an unknown kind is
        #: one the resolver silently ignores, which presents as a policy that
        #: does not apply and is indistinguishable from permission.
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        #: The sentence a person reads and approves. Kept verbatim from the
        #: source wherever possible — this is what an auditor is shown.
        sa.Column("statement", sa.Text(), nullable=False),

        #: The machine-evaluable half. `condition` is what must hold for this
        #: artifact to apply; `effect` is what follows. Both JSON because the
        #: shape differs by kind and a column per kind would be forty columns
        #: that are NULL for thirty-nine of them.
        sa.Column("condition", postgresql.JSONB(), nullable=False,
                  server_default=sa.text("'{}'::jsonb")),
        sa.Column("effect", postgresql.JSONB(), nullable=False,
                  server_default=sa.text("'{}'::jsonb")),

        # ---- precedence: which instruction wins when two disagree ----------
        #
        # A global policy, a jurisdiction policy and an emergency exception can
        # all match one request. Without an explicit ordering the answer depends
        # on row order, which is the same as having no policy at all.
        sa.Column("scope", sa.Text(), nullable=False, server_default="global"),
        sa.Column("jurisdiction", sa.Text(), nullable=True),
        #: Higher wins. Explicit rather than derived from `scope` so a specific
        #: artifact can be promoted without inventing a new scope tier.
        sa.Column("priority", sa.Integer(), nullable=False, server_default="0"),
        #: The named authority behind it — "Remuneration Committee", "Legal".
        #: Not decoration: two policies of equal scope are resolved by who is
        #: entitled to set them, and an artifact with no authority is one nobody
        #: can be asked about.
        sa.Column("authority", sa.Text(), nullable=True),
        sa.Column("overrides_id", postgresql.UUID(as_uuid=True), nullable=True),

        # ---- valid time: when it is IN FORCE -------------------------------
        sa.Column("effective_from", sa.Date(), nullable=True),
        sa.Column("effective_to", sa.Date(), nullable=True),

        # ---- record time: when we came to believe it ------------------------
        sa.Column("recorded_from", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("recorded_to", sa.DateTime(timezone=True), nullable=True),
        sa.Column("superseded_by_id", postgresql.UUID(as_uuid=True), nullable=True),

        # ---- provenance -----------------------------------------------------
        #
        # An artifact that cannot name the sentence it came from cannot be
        # defended when it refuses somebody, and "the AI said so" is not an
        # answer an enterprise accepts.
        sa.Column("source_document", sa.Text(), nullable=True),
        sa.Column("source_passage_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("quote", sa.Text(), nullable=True),
        sa.Column("extracted_by", sa.Text(), nullable=True),
        sa.Column("confidence", sa.Float(), nullable=True),

        # ---- approval -------------------------------------------------------
        sa.Column("state", sa.Text(), nullable=False, server_default="proposed"),
        sa.Column("decided_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decision_reason", sa.Text(), nullable=True),

        sa.CheckConstraint(
            "kind IN ('policy','guardrail','authority','exception','procedure',"
            "'terminology','temporal','anti_pattern','approval')",
            name="ck_helix_context_artifacts_kind",
        ),
        sa.CheckConstraint(
            "state IN ('proposed','approved','rejected','superseded')",
            name="ck_helix_context_artifacts_state",
        ),
        sa.CheckConstraint(
            "scope IN ('global','jurisdiction','department','role','product')",
            name="ck_helix_context_artifacts_scope",
        ),
        #: An approved artifact names who approved it. The column pair is the
        #: only evidence that a human ever saw this before it started refusing
        #: people.
        sa.CheckConstraint(
            "state <> 'approved' OR (decided_by IS NOT NULL AND decided_at IS NOT NULL)",
            name="ck_helix_context_artifacts_approved_has_decider",
        ),
        sa.CheckConstraint(
            "effective_to IS NULL OR effective_from IS NULL "
            "OR effective_to >= effective_from",
            name="ck_helix_context_artifacts_effective_order",
        ),
    )
    #: THE INDEX THE RESOLVER ACTUALLY USES. Every request asks the same
    #: question — "approved, live, in force today, for this product" — and it
    #: asks it before any data is fetched, so it is on the latency path of
    #: every governed answer.
    op.create_index(
        "ix_helix_context_artifacts_live",
        "helix_context_artifacts",
        ["lake_id", "product_id", "state", "kind"],
        postgresql_where=sa.text("recorded_to IS NULL"),
    )
    op.create_index(
        "ix_helix_context_artifacts_run",
        "helix_context_artifacts", ["run_id"],
    )

    # ------------------------------------------------------------- bindings
    #
    # What stops this being a document store. An artifact is only enforceable
    # against concepts the product actually models.
    op.create_table(
        "helix_context_bindings",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False,
                  server_default=sa.text("helix_current_org()")),
        sa.Column("artifact_id", postgresql.UUID(as_uuid=True), nullable=False),
        #: NULLABLE on purpose. An unresolved binding is a FINDING — "this
        #: policy talks about TravelRequest and this product has no such
        #: concept" — and deleting it would hide the gap. `mention` keeps what
        #: the extractor saw so a steward can bind it by hand.
        sa.Column("concept_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("mention", sa.Text(), nullable=False),
        #: Which side of the sentence this concept plays: who is acting, what is
        #: acted on, which attribute is at stake. The resolver matches on the
        #: role, not merely on presence.
        sa.Column("role", sa.Text(), nullable=False, server_default="subject"),
        sa.Column("recorded_from", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.CheckConstraint(
            "role IN ('subject','object','attribute','actor','resource')",
            name="ck_helix_context_bindings_role",
        ),
        sa.ForeignKeyConstraint(
            ["artifact_id"], ["helix_context_artifacts.id"], ondelete="CASCADE",
        ),
    )
    op.create_index(
        "ix_helix_context_bindings_artifact",
        "helix_context_bindings", ["artifact_id"],
    )
    op.create_index(
        "ix_helix_context_bindings_concept",
        "helix_context_bindings", ["concept_id"],
    )

    # ---------------------------------------------------------- resolutions
    #
    # Every runtime decision, kept. Not a log line: the reason a refusal is
    # defensible is that the artifacts it consulted can be named months later,
    # and `applied` records the precedence outcome, not merely the verdict.
    op.create_table(
        "helix_context_resolutions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False,
                  server_default=sa.text("helix_current_org()")),
        sa.Column("product_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("actor", postgresql.JSONB(), nullable=False,
                  server_default=sa.text("'{}'::jsonb")),
        sa.Column("question", sa.Text(), nullable=True),
        sa.Column("intent", postgresql.JSONB(), nullable=False,
                  server_default=sa.text("'{}'::jsonb")),
        sa.Column("subjects", postgresql.JSONB(), nullable=False,
                  server_default=sa.text("'[]'::jsonb")),
        #: Every artifact that MATCHED, with why it did or did not win. A
        #: decision that records only the winner cannot answer "was the
        #: exception considered?", which is the question asked when the answer
        #: turns out to be wrong.
        sa.Column("considered", postgresql.JSONB(), nullable=False,
                  server_default=sa.text("'[]'::jsonb")),
        sa.Column("applied", postgresql.JSONB(), nullable=False,
                  server_default=sa.text("'[]'::jsonb")),
        sa.Column("decision", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("valid_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.CheckConstraint(
            "decision IN ('allow','deny','allow_masked')",
            name="ck_helix_context_resolutions_decision",
        ),
    )
    op.create_index(
        "ix_helix_context_resolutions_product",
        "helix_context_resolutions", ["product_id", "valid_at"],
    )

    # RLS, the same shape every other Helix table uses. A context artifact is
    # among the most tenant-sensitive rows in the product: it names who may see
    # what inside one organisation.
    for table in (
        "helix_context_authoring_runs",
        "helix_context_artifacts",
        "helix_context_bindings",
        "helix_context_resolutions",
    ):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_tenant ON {table} "
            "USING (org_id = helix_current_org()) "
            "WITH CHECK (org_id = helix_current_org())"
        )


def downgrade() -> None:
    for table in (
        "helix_context_resolutions",
        "helix_context_bindings",
        "helix_context_artifacts",
        "helix_context_authoring_runs",
    ):
        op.execute(f"DROP POLICY IF EXISTS {table}_tenant ON {table}")
        op.drop_table(table)
