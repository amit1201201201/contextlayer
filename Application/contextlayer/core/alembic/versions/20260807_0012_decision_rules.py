"""Executable decision rules — a Business Rule that can be evaluated, not only read.

Today a `Business Rule` concept is prose. A consumer can retrieve *"room rent is
capped at 1% of sum insured"* and must then do the arithmetic itself, which
means a model does the arithmetic, which is the one thing the no-LLM-math law
exists to prevent.

These two tables give a rule an evaluator:

* **`helix_decision_rules`** — the trigger, the tiers, the exceptions, the
  authority chain and the effective dates, all structured.
* **`helix_decision_evaluations`** — every evaluation, with the inputs it read
  and the action it produced, so *"why did it say that in March?"* is answerable
  from the record rather than by re-running today's rule against today's data.

Four decisions worth stating.

**`invokes` and `overridden_by` are columns, not prose.** Rules compose in the
real world — a room-rent cap sits under a policy-level sub-limit which sits
under a statutory ceiling — and without explicit composition two rules that
contradict each other both return an answer and neither knows about the other.

**Tiers are ordered and stored as an array.** A condition→action band is an
ordered structure; storing it as free text means the evaluator parses prose at
runtime, which is where an evaluator stops being deterministic.

**Effective dates are on the rule, not on a wrapper.** A rule that changed on
1 April must evaluate as it stood on the date in question, and bolting valid
time on later would mean re-deriving every historical evaluation.

**An evaluation records its inputs.** Not a reference to where the inputs came
from — the values themselves. A source row changes; a receipt must not.

Revision ID: 0012_decision_rules
Revises: 0011_queue_pack_kind
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0012_decision_rules"
down_revision = "0011_queue_pack_kind"
branch_labels = None
depends_on = None


DDL = """
CREATE TABLE IF NOT EXISTS helix_decision_rules (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id          uuid NOT NULL,
    lake_id         uuid NOT NULL,
    product_id      uuid,

    -- The Business Rule concept this makes executable. A rule with no concept
    -- is an orphan calculation nobody can find, cite or certify.
    concept_id      uuid NOT NULL,
    key             text NOT NULL,
    title           text NOT NULL,
    description     text,

    -- Predicates over GOVERNED metrics, never raw columns. A rule reading a
    -- column directly bypasses the metric's definition, its units and its
    -- certification -- which is how two rules end up disagreeing about what
    -- "length of stay" counts.
    trigger         jsonb NOT NULL DEFAULT '{}'::jsonb,

    -- Ordered condition -> action bands. Array, because order decides which
    -- band wins and a set has no order.
    tiers           jsonb NOT NULL DEFAULT '[]'::jsonb,

    -- Typed references to concepts that override this rule in stated cases.
    exceptions      jsonb NOT NULL DEFAULT '[]'::jsonb,

    -- Who may propose and who may approve, as references to org concepts.
    authority       jsonb NOT NULL DEFAULT '{}'::jsonb,

    -- Composition. `invokes` runs another rule as part of this one;
    -- `overridden_by` names a rule that wins where both apply.
    invokes         jsonb NOT NULL DEFAULT '[]'::jsonb,
    overridden_by   jsonb NOT NULL DEFAULT '[]'::jsonb,

    -- Valid time. A rule evaluates as it stood on the date in question.
    effective_from  date NOT NULL DEFAULT CURRENT_DATE,
    effective_to    date,

    state           text NOT NULL DEFAULT 'draft',
    created_by      uuid,
    approved_by     uuid,
    approved_at     timestamptz,
    data_class      text NOT NULL DEFAULT 'content',
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz,

    CONSTRAINT ck_helix_decision_rules_state
        CHECK (state IN ('draft', 'active', 'suspended', 'retired')),
    CONSTRAINT ck_helix_decision_rules_tiers_is_array
        CHECK (jsonb_typeof(tiers) = 'array'),
    -- An active rule with no tiers evaluates to nothing while looking
    -- operational, which is worse than a draft.
    CONSTRAINT ck_helix_decision_rules_active_has_tiers
        CHECK (state <> 'active' OR jsonb_array_length(tiers) > 0),
    CONSTRAINT ck_helix_decision_rules_dates
        CHECK (effective_to IS NULL OR effective_to >= effective_from),
    CONSTRAINT uq_helix_decision_rules_org UNIQUE (org_id, id),
    CONSTRAINT uq_helix_decision_rules_key UNIQUE (org_id, lake_id, key),
    -- Composite FK. A single-column FK is checked in a context that BYPASSES
    -- RLS, so it leaks existence across tenants through referential errors.
    CONSTRAINT fk_helix_decision_rules_lake
        FOREIGN KEY (org_id, lake_id) REFERENCES helix_lakes (org_id, id)
        ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_helix_decision_rules_lake
    ON helix_decision_rules (org_id, lake_id, state);
CREATE INDEX IF NOT EXISTS ix_helix_decision_rules_concept
    ON helix_decision_rules (org_id, concept_id);

CREATE TABLE IF NOT EXISTS helix_decision_evaluations (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id          uuid NOT NULL,
    lake_id         uuid NOT NULL,
    rule_id         uuid NOT NULL,

    -- The values the evaluation actually read, stored rather than referenced.
    -- A source row changes; a receipt must not.
    inputs          jsonb NOT NULL DEFAULT '{}'::jsonb,
    valid_at        date NOT NULL DEFAULT CURRENT_DATE,

    matched_tier    integer,
    action          text,
    outcome         text NOT NULL,

    -- Every exception the evaluator checked, including the ones that did not
    -- fire. "Which exceptions were considered?" is the first question an
    -- auditor asks, and a list of only the ones that fired cannot answer it.
    exceptions_checked jsonb NOT NULL DEFAULT '[]'::jsonb,
    authority_chain jsonb NOT NULL DEFAULT '[]'::jsonb,
    invoked         jsonb NOT NULL DEFAULT '[]'::jsonb,
    explanation     text,

    evaluated_by    uuid,
    ledger_entry_id uuid,
    data_class      text NOT NULL DEFAULT 'content',
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz,

    CONSTRAINT ck_helix_decision_evaluations_outcome
        CHECK (outcome IN ('matched', 'no_match', 'overridden',
                           'out_of_effect', 'refused')),
    CONSTRAINT uq_helix_decision_evaluations_org UNIQUE (org_id, id),
    CONSTRAINT fk_helix_decision_evaluations_rule
        FOREIGN KEY (org_id, rule_id)
        REFERENCES helix_decision_rules (org_id, id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_helix_decision_evaluations_rule
    ON helix_decision_evaluations (org_id, rule_id, created_at DESC);

"""


def upgrade() -> None:
    # `exec_driver_sql`, not a naive split on ';'. A semicolon inside a comment
    # or a string breaks the split, and it is one round trip rather than twenty.
    op.get_bind().exec_driver_sql(DDL)

    # RLS through the platform helper rather than hand-written policies, so
    # these two tables get exactly what every other tenant table gets — FORCE,
    # the same predicate, and any future change to the convention.
    for table in ("helix_decision_rules", "helix_decision_evaluations"):
        op.execute(f"SELECT helix_apply_tenancy('{table}'::regclass)")

    op.execute(
        """
        COMMENT ON TABLE helix_decision_rules IS
        'A Business Rule made executable: trigger predicates over governed '
        'metrics, ordered condition tiers, typed exceptions and an authority '
        'chain. Rules compose through invokes/overridden_by rather than '
        'contradicting each other silently.'
        """
    )

    conn = op.get_bind()
    n = conn.execute(sa.text("SELECT helix_reconcile_grants()")).scalar_one()
    if not n:
        raise RuntimeError("helix_reconcile_grants() touched no relations")


def downgrade() -> None:
    op.get_bind().exec_driver_sql(
        "DROP TABLE IF EXISTS helix_decision_evaluations; "
        "DROP TABLE IF EXISTS helix_decision_rules;"
    )
