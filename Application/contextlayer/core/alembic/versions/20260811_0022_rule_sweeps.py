"""Rule sweeps — a decision rule that patrols the data instead of waiting to be asked.

`helix_decision_rules` made a Business Rule executable, but only *reactively*:
somebody supplies values, the rule answers. Nothing walks the connected sources
asking "where is this rule being broken right now?" — which is the question a
clinician, an auditor and a renewal deck all actually have. The violations table
exists for graph shapes (`helix_constraint_violations`); nothing equivalent
exists for data.

Three additions:

* **`sweep` on `helix_decision_rules`** — the binding that turns a rule into a
  patrol: which sources to read (plural, because the join that matters most is
  the one SQL cannot make — the EHR and the formulary are different databases),
  how the rowsets join, how joined columns map to rule inputs, and which
  matched actions count as breaches.
* **`helix_rule_sweeps`** — one receipt per patrol: candidates read, evaluated,
  breaches found/new/cleared, and — first-class, not a footnote — how many rows
  **could not be evaluated** and why. A sweep that silently drops the
  prescriptions naming agents the formulary discontinued is lying about
  coverage.
* **`helix_rule_violations`** — every current breach with the evidence rows the
  evaluator actually read, deduplicated on a stable evidence key so a re-sweep
  updates `last_seen_at` rather than duplicating, and an adjudication lifecycle
  (`open → real_issue | data_error | accepted_exception → resolved`) because a
  breach list nobody can disposition is an alarm nobody can silence.

An evaluation receipt records *what the rule said about these values*; a
violation records *that the estate contains these values at all*. Different
questions, different lifetimes — which is why this is not a view over
`helix_decision_evaluations`.

Revision ID: 0022_rule_sweeps
Revises: 0021_method_evaluations
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0022_rule_sweeps"
down_revision = "0021_method_evaluations"
branch_labels = None
depends_on = None


DDL = """
ALTER TABLE helix_decision_rules
    ADD COLUMN IF NOT EXISTS sweep jsonb;

COMMENT ON COLUMN helix_decision_rules.sweep IS
'The patrol binding: sources (each a read-only SELECT against a named '
'connection), in-process equality joins across them, joined-column -> rule '
'input mapping, closed-vocabulary derivations (map / product), and which '
'matched actions count as breaches. NULL means the rule answers only when '
'asked.';

CREATE TABLE IF NOT EXISTS helix_rule_sweeps (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id          uuid NOT NULL,
    lake_id         uuid NOT NULL,
    product_id      uuid,
    rule_id         uuid NOT NULL,

    started_at      timestamptz NOT NULL DEFAULT now(),
    finished_at     timestamptz,

    -- The honest ledger of coverage. `unevaluable` is a first-class count with
    -- samples, because "we checked everything" and "we checked everything we
    -- could read" are different claims and only one of them is usually true.
    candidates      integer NOT NULL DEFAULT 0,
    evaluated       integer NOT NULL DEFAULT 0,
    matched_ok      integer NOT NULL DEFAULT 0,
    violations_found integer NOT NULL DEFAULT 0,
    violations_new  integer NOT NULL DEFAULT 0,
    violations_cleared integer NOT NULL DEFAULT 0,
    unevaluable     integer NOT NULL DEFAULT 0,
    unevaluable_samples jsonb NOT NULL DEFAULT '[]'::jsonb,

    -- Per-source receipts: connection, row count, and the SQL that actually
    -- ran -- visible rather than described, same law as the metric preview.
    sources         jsonb NOT NULL DEFAULT '[]'::jsonb,

    outcome         text NOT NULL DEFAULT 'ok',
    detail          text,
    triggered_by    uuid,
    ledger_entry_id uuid,
    data_class      text NOT NULL DEFAULT 'content',
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz,

    CONSTRAINT ck_helix_rule_sweeps_outcome
        CHECK (outcome IN ('ok', 'failed', 'refused')),
    CONSTRAINT uq_helix_rule_sweeps_org UNIQUE (org_id, id),
    CONSTRAINT fk_helix_rule_sweeps_rule
        FOREIGN KEY (org_id, rule_id)
        REFERENCES helix_decision_rules (org_id, id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_helix_rule_sweeps_rule
    ON helix_rule_sweeps (org_id, rule_id, started_at DESC);

CREATE TABLE IF NOT EXISTS helix_rule_violations (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id          uuid NOT NULL,
    lake_id         uuid NOT NULL,
    product_id      uuid,
    rule_id         uuid NOT NULL,
    sweep_id        uuid,

    -- Stable identity of the breach, built from the rule's declared evidence
    -- key columns. A re-sweep must recognise the breach it already reported;
    -- otherwise every patrol doubles the list and the queue is unworkable.
    dedup_key       text NOT NULL,

    -- The values the evaluator read and the rows that prove it. Stored, not
    -- referenced: the source row will change and the receipt must not.
    inputs          jsonb NOT NULL DEFAULT '{}'::jsonb,
    evidence        jsonb NOT NULL DEFAULT '{}'::jsonb,
    matched_tier    integer,
    action          text,
    severity        text NOT NULL DEFAULT 'violation',
    explanation     text,

    -- Adjudication. A human dispositions the breach; the machine only reports
    -- it. `accepted_exception` requires a note -- an exception with no
    -- rationale is indistinguishable from looking away.
    status          text NOT NULL DEFAULT 'open',
    adjudicated_by  uuid,
    adjudicated_at  timestamptz,
    adjudication_note text,

    first_seen_at   timestamptz NOT NULL DEFAULT now(),
    last_seen_at    timestamptz NOT NULL DEFAULT now(),
    cleared_at      timestamptz,

    data_class      text NOT NULL DEFAULT 'content',
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz,

    CONSTRAINT ck_helix_rule_violations_status
        CHECK (status IN ('open', 'real_issue', 'data_error',
                          'accepted_exception', 'resolved')),
    CONSTRAINT ck_helix_rule_violations_exception_has_note
        CHECK (status <> 'accepted_exception'
               OR (adjudication_note IS NOT NULL
                   AND length(adjudication_note) > 0)),
    CONSTRAINT uq_helix_rule_violations_org UNIQUE (org_id, id),
    CONSTRAINT uq_helix_rule_violations_dedup
        UNIQUE (org_id, rule_id, dedup_key),
    CONSTRAINT fk_helix_rule_violations_rule
        FOREIGN KEY (org_id, rule_id)
        REFERENCES helix_decision_rules (org_id, id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_helix_rule_violations_product
    ON helix_rule_violations (org_id, product_id, status, last_seen_at DESC);
CREATE INDEX IF NOT EXISTS ix_helix_rule_violations_lake
    ON helix_rule_violations (org_id, lake_id, status);
"""


def upgrade() -> None:
    op.get_bind().exec_driver_sql(DDL)

    for table in ("helix_rule_sweeps", "helix_rule_violations"):
        op.execute(f"SELECT helix_apply_tenancy('{table}'::regclass)")

    op.execute(
        """
        COMMENT ON TABLE helix_rule_violations IS
        'Every current breach of an executable rule against live source data, '
        'with the evidence rows the evaluator read, deduplicated across sweeps, '
        'and a human adjudication lifecycle. The machine reports; a person '
        'dispositions.'
        """
    )

    conn = op.get_bind()
    n = conn.execute(sa.text("SELECT helix_reconcile_grants()")).scalar_one()
    if not n:
        raise RuntimeError("helix_reconcile_grants() touched no relations")


def downgrade() -> None:
    op.get_bind().exec_driver_sql(
        "DROP TABLE IF EXISTS helix_rule_violations; "
        "DROP TABLE IF EXISTS helix_rule_sweeps; "
        "ALTER TABLE helix_decision_rules DROP COLUMN IF EXISTS sweep;"
    )
