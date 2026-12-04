"""one approval record for Helix, mirroring agentcore_approval_request

Revision ID: 0047_approval_request
Revises: 0046_playground_sessions
Create Date: 2026-08-21

HELIX-RBAC-PLAN.md PART 6.3, PHASE A. Helix records approval on nine different
tables -- terms, decision rules, ontology profiles, composition plans,
synthesis packs, consumption grants, service accounts, pack imports and product
versions -- and every one of them records only `approved_by`, after the fact.

SO HELIX CANNOT ANSWER "WHAT IS WAITING FOR ME?" It can answer "what did I
approve", which is the same question asked too late to act on. AgentCore can,
because `agentcore_approval_request` names the approver when the request is
MADE: `requested_by` -> `request_to` -> `reviewed_by`. `request_to` is the
column this table exists for; everything else here is bookkeeping around it.

NOTHING WRITES THIS YET, deliberately. Phase A is the record; Phase D moves the
nine surfaces onto it, most dangerous first. Creating it empty means the shape
can be reviewed before nine call sites depend on it.

THE ONE DIVERGENCE FROM AGENTCORE, and it is forced. AgentCore approves ONE
kind of thing, so its record carries real foreign keys -- `agent_id`,
`deployment_id`. Helix approves nine, so the subject is polymorphic:

    subject_type text  -- CHECK-constrained to the nine
    subject_id   uuid

The CHECK list is what keeps that honest. Without it a typo'd subject_type is a
row nobody can find and no query counts; with it, the write fails at the
statement that made the mistake.

THE NINE `approved_by` COLUMNS ARE NOT TOUCHED. They are the outcome recorded
on the row that carries it, and every existing read of them keeps working. This
table routes and audits the DECISION; the row keeps the RESULT. Moving the fact
before anything reads it from its new home is exactly the mistake the
membership tables taught -- see mb1bindings01, which projected first and cut
over second.

`helix_consumption_grants` ALREADY HAS `approval_request_id`, a bare uuid with
no foreign key and nothing to point at. This gives it a target; the constraint
is added in Phase D, when that surface is actually routed, rather than now
while every value in the column is NULL.

FOUR EYES LIVES HERE NOW. The CHECK at the bottom says it once:
`request_to <> requested_by` unless `self_approved`. Nine surfaces each
re-implementing that rule is nine chances to get it wrong, and
`helix_product_versions` and `helix_consumption_grants` are the only two that
express it at all today.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0047_approval_request"
down_revision = "0046_playground_sessions"
branch_labels = None
depends_on = None

TABLE = "helix_approval_request"

#: The nine surfaces that record an approval today, measured against the live
#: schema rather than listed from memory: every helix_* table carrying
#: approved_by, requested_by, reviewed_by, promoted_by or self_approved.
SUBJECT_TYPES = (
    "term",
    "decision_rule",
    "ontology_profile",
    "composition_plan",
    "synthesis_pack",
    "consumption_grant",
    "service_account",
    "pack_import",
    "product_version",
)

DECISIONS = ("pending", "approved", "rejected", "withdrawn")


def upgrade() -> None:
    subjects = ", ".join(f"'{s}'" for s in SUBJECT_TYPES)
    decisions = ", ".join(f"'{d}'" for d in DECISIONS)

    op.create_table(
        TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        # `helix_current_org()`, not `app_current_org()`. Helix has its own
        # tenancy function and its own policy name; using the control plane's
        # would read the wrong setting and raise on every insert.
        sa.Column("org_id", sa.Uuid(), nullable=False,
                  server_default=sa.text("helix_current_org()")),

        sa.Column("subject_type", sa.Text(), nullable=False),
        sa.Column("subject_id", sa.Uuid(), nullable=False),

        # WHERE IN THE TREE. `scope_path` is what a binding resolves against,
        # so the approver lookup needs it on the request rather than having to
        # walk back to the subject to find out where it lives.
        sa.Column("scope_id", sa.Uuid(), nullable=True),
        sa.Column("scope_path", sa.Text(), nullable=True),

        sa.Column("requested_by", sa.Uuid(), nullable=False),
        # THE COLUMN THIS TABLE EXISTS FOR. Nullable ONLY so a request can be
        # recorded when no approver is bound at the scope -- that is a real
        # state (a workspace mid-handover) and the queue should show it as
        # unassigned rather than refuse to record the request at all.
        sa.Column("request_to", sa.Uuid(), nullable=True),
        sa.Column("reviewed_by", sa.Uuid(), nullable=True),

        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),

        sa.Column("decision", sa.Text(), nullable=False,
                  server_default=sa.text("'pending'")),
        sa.Column("justification", sa.Text(), nullable=True),

        # Set only when maker and approver are the same person. Phase C gates
        # WHO may set it; the constraint below governs WHEN it must be set.
        sa.Column("self_approved", sa.Boolean(), nullable=False,
                  server_default=sa.text("false")),

        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("data_class", sa.Text(), nullable=False,
                  server_default=sa.text("'operational_metadata'")),
    )

    op.execute(
        f"ALTER TABLE {TABLE} ADD CONSTRAINT ck_{TABLE}_subject_type "
        f"CHECK (subject_type IN ({subjects}))")
    op.execute(
        f"ALTER TABLE {TABLE} ADD CONSTRAINT ck_{TABLE}_decision "
        f"CHECK (decision IN ({decisions}))")

    # FOUR EYES, SAID ONCE. A request may not be addressed to the person who
    # made it unless it is explicitly flagged as a self-approval -- the same
    # shape as `ck_helix_consumption_grants_four_eyes`, which migration 0043
    # relaxed rather than dropped for exactly this reason: an accidental
    # self-approval must still be refused, and a deliberate one must be
    # queryable afterwards.
    op.execute(
        f"ALTER TABLE {TABLE} ADD CONSTRAINT ck_{TABLE}_four_eyes CHECK ("
        f"  self_approved OR request_to IS NULL OR request_to <> requested_by)")

    # A DECIDED REQUEST NAMES ITS REVIEWER. Without this, `decision='approved'`
    # with `reviewed_by` NULL is representable, and an access review cannot
    # tell an approval from a default.
    op.execute(
        f"ALTER TABLE {TABLE} ADD CONSTRAINT ck_{TABLE}_decided_has_reviewer CHECK ("
        f"  decision = 'pending' OR (reviewed_by IS NOT NULL AND reviewed_at IS NOT NULL))")

    # ONE LIVE REQUEST PER SUBJECT. Two pending requests for the same thing is
    # two people deciding it independently, and whichever lands second silently
    # wins. Partial, so decided requests accumulate as history.
    op.execute(
        f"CREATE UNIQUE INDEX uq_{TABLE}_one_pending_per_subject "
        f"ON {TABLE} (org_id, subject_type, subject_id) "
        f"WHERE decision = 'pending'")

    # THE INBOX QUERY. "What awaits my decision" is the reason the table
    # exists, so it gets the index rather than a sequential scan per page load.
    op.create_index(f"ix_{TABLE}_inbox", TABLE,
                    ["org_id", "request_to", "requested_at"],
                    postgresql_where=sa.text("decision = 'pending'"))
    op.create_index(f"ix_{TABLE}_subject", TABLE,
                    ["org_id", "subject_type", "subject_id"])
    op.create_index(f"ix_{TABLE}_requester", TABLE,
                    ["org_id", "requested_by", "requested_at"])

    # TENANT ISOLATION, matching helix_consumption_grants exactly. FORCE, so
    # the table owner is bound by it too -- four helix tables currently have no
    # RLS at all, and an approval queue must not become the fifth.
    op.execute(f"ALTER TABLE {TABLE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {TABLE} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON {TABLE} "
        f"USING (org_id = helix_current_org())")

    op.execute(f"GRANT SELECT ON {TABLE} TO helix_app_ro")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {TABLE} TO helix_app_rw")


def downgrade() -> None:
    op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {TABLE}")
    op.drop_index(f"ix_{TABLE}_requester", table_name=TABLE)
    op.drop_index(f"ix_{TABLE}_subject", table_name=TABLE)
    op.drop_index(f"ix_{TABLE}_inbox", table_name=TABLE)
    op.execute(f"DROP INDEX IF EXISTS uq_{TABLE}_one_pending_per_subject")
    op.drop_table(TABLE)
