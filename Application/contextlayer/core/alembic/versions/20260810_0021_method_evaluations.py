"""Measuring which representation actually answers a corpus best.

The whole argument for a pluggable compilation layer is that the right
representation is an empirical question. Without a measurement the layer is
decoration and the default is somebody's preference wearing a justification.

**Two tables, because a question set and a run are different lifetimes.** The
questions a team agrees are representative outlive any single comparison — they
get refined, argued over and re-used. A run is a dated fact about one corpus at
one moment.

**Ground truth is optional and its absence is reported, not filled in.** With
labelled expectations we can score precision, recall and MRR and name a winner.
Without them we can still measure latency and coverage — and must say plainly
that accuracy was not measured, rather than passing off agreement between
methods as correctness. Three methods agreeing on the wrong answer is not
evidence of anything.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0021_method_evaluations"
down_revision = "0020_okf_bundles"
branch_labels = None
depends_on = None


DDL = """
CREATE TABLE IF NOT EXISTS helix_evaluation_questions (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id      uuid NOT NULL,
    lake_id     uuid NOT NULL,
    product_id  uuid,

    question    text NOT NULL,
    -- Concept paths a good answer must surface. Empty means unlabelled: the
    -- question still measures latency and coverage, and is excluded from every
    -- accuracy figure rather than counted as a miss.
    expected    jsonb NOT NULL DEFAULT '[]'::jsonb,
    note        text,

    added_by    uuid,
    data_class  text NOT NULL DEFAULT 'content',
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz,

    CONSTRAINT uq_helix_evaluation_questions_org UNIQUE (org_id, id),
    CONSTRAINT uq_helix_evaluation_questions_text
        UNIQUE (org_id, lake_id, product_id, question)
);

CREATE INDEX IF NOT EXISTS ix_helix_evaluation_questions_scope
    ON helix_evaluation_questions (org_id, lake_id, product_id);

CREATE TABLE IF NOT EXISTS helix_method_evaluations (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id        uuid NOT NULL,
    lake_id       uuid NOT NULL,
    product_id    uuid,

    -- Which methods took part. Recorded because a run that could only reach
    -- two of four is a different fact from one that compared all four.
    methods       jsonb NOT NULL DEFAULT '[]'::jsonb,
    questions     integer NOT NULL DEFAULT 0,
    labelled      integer NOT NULL DEFAULT 0,

    -- 'mrr' | 'precision_at_k' | 'latency_ms'. Named on the row so a winner is
    -- never a bare claim -- 'best' is meaningless without saying at what.
    metric        text NOT NULL,
    winner        text,
    -- Per method: score, latency, coverage, per-question detail.
    results       jsonb NOT NULL DEFAULT '{}'::jsonb,
    -- Why no winner, when there is none. An empty winner with no explanation
    -- reads as a failed run rather than an honest 'not measurable'.
    inconclusive_reason text,

    measured_at   timestamptz NOT NULL DEFAULT now(),
    measured_by   uuid,
    data_class    text NOT NULL DEFAULT 'operational_metadata',
    created_at    timestamptz NOT NULL DEFAULT now(),
    updated_at    timestamptz,

    CONSTRAINT uq_helix_method_evaluations_org UNIQUE (org_id, id),
    CONSTRAINT ck_helix_method_evaluations_metric
        CHECK (metric IN ('mrr', 'precision_at_k', 'latency_ms')),
    -- A winner without a score to point at is an assertion.
    CONSTRAINT ck_helix_method_evaluations_winner_has_results
        CHECK (winner IS NULL OR results <> '{}'::jsonb),
    CONSTRAINT ck_helix_method_evaluations_explains_itself
        CHECK (winner IS NOT NULL OR inconclusive_reason IS NOT NULL)
);

CREATE INDEX IF NOT EXISTS ix_helix_method_evaluations_recent
    ON helix_method_evaluations (org_id, lake_id, product_id, measured_at DESC);

ALTER TABLE helix_evaluation_questions DROP CONSTRAINT IF EXISTS fk_helix_evaluation_questions_lake;
ALTER TABLE helix_evaluation_questions
    ADD CONSTRAINT fk_helix_evaluation_questions_lake
    FOREIGN KEY (org_id, lake_id) REFERENCES helix_lakes (org_id, id) ON DELETE CASCADE;

ALTER TABLE helix_method_evaluations DROP CONSTRAINT IF EXISTS fk_helix_method_evaluations_lake;
ALTER TABLE helix_method_evaluations
    ADD CONSTRAINT fk_helix_method_evaluations_lake
    FOREIGN KEY (org_id, lake_id) REFERENCES helix_lakes (org_id, id) ON DELETE CASCADE;
"""


def upgrade() -> None:
    op.get_bind().exec_driver_sql(DDL)
    for t in ("helix_evaluation_questions", "helix_method_evaluations"):
        op.execute(f"SELECT helix_apply_tenancy('{t}'::regclass)")
    op.execute(
        """
        COMMENT ON TABLE helix_method_evaluations IS
        'One comparison of compilation methods over one corpus. `metric` names '
        'what `winner` won at; an unlabelled question set yields latency and '
        'coverage only, and says so in inconclusive_reason rather than passing '
        'agreement between methods off as correctness.'
        """
    )
    n = op.get_bind().execute(sa.text("SELECT helix_reconcile_grants()")).scalar_one()
    if not n:
        raise RuntimeError("helix_reconcile_grants() touched no relations")


def downgrade() -> None:
    op.get_bind().exec_driver_sql(
        "DROP TABLE IF EXISTS helix_method_evaluations; "
        "DROP TABLE IF EXISTS helix_evaluation_questions;"
    )
