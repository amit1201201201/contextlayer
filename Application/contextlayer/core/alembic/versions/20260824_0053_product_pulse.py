"""Product Pulse — a policy per product, and a run per refresh.

Pulse already captured change and planned derivations PER CONNECTION. What no
table could express is the thing a steward actually wants: *this product* should
stay true to its sources, on a schedule, without anybody clicking through
Compose → Generate → Build a Model → upload → sync every time a column appears.

Two tables, and the split matters.

`helix_pulse_policies` is the standing intent — enabled, how it is triggered,
which of the three layers it may refresh, and whether a human gates the swap.
One row per product, so "what is this product's policy" is a lookup and not a
scan of run history.

`helix_pulse_runs` is one attempt. It carries `detected` (what changed),
`plan` (which stages will run) and `skipped` (which will NOT, and why) as
separate columns rather than one blob, because the skipped list is the entire
cost argument: a run that refreshed nothing because nothing changed and a run
that refreshed nothing because it was misconfigured look identical without it.

`generation_before` / `generation_after` are what make the approval honest. The
served bundle is the highest `helix_okf_bundles.generation`, so recording the
generation the run started against — and the one it produced — is how a reviewer
sees that approving this swapped exactly one bundle for exactly one other, and
how a run that produced no new generation is visibly distinct from one that did.

NO VERSION IS CUT HERE, deliberately. `helix_product_versions` is a freeze; a
Pulse refresh is the same version with newer content underneath it. Nothing in
this migration touches that table, and nothing in the runtime above it may.

Revision ID: 0053_product_pulse
Revises: 0052_procedures_may_govern
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0053_product_pulse"
down_revision = "0052_procedures_may_govern"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "helix_pulse_policies",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("org_id", pg.UUID(as_uuid=True), nullable=False,
                  server_default=sa.text("helix_current_org()")),
        sa.Column("lake_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("product_id", pg.UUID(as_uuid=True), nullable=False),

        sa.Column("enabled", sa.Boolean(), nullable=False,
                  server_default=sa.text("false")),
        sa.Column("trigger_mode", sa.Text(), nullable=False,
                  server_default=sa.text("'manual'")),
        #: Whole days. The unit people actually say — "refresh the context every
        #: two days" — and a unit no daylight-saving change can make ambiguous.
        sa.Column("interval_days", sa.Integer(), nullable=True),
        sa.Column("cron", sa.Text(), nullable=True),

        #: Which of the three layers this policy may refresh. A product whose
        #: meaning is hand-curated wants its technical layer to follow its
        #: sources and its ontology left alone, and that is a supported
        #: position rather than a misconfiguration.
        sa.Column("scopes", pg.JSONB(), nullable=False, server_default=sa.text(
            """'{"technical": true, "meaning": true, "context": true}'::jsonb""")),

        #: THE ONE HUMAN GATE. False means the swap happens unattended, which is
        #: a deliberate choice a steward can make and not the default.
        sa.Column("require_approval", sa.Boolean(), nullable=False,
                  server_default=sa.text("true")),

        #: Refuse to run against a product that has never been published. A
        #: refresh of a draft is just a build, and it should be started from the
        #: builder's screen where its cost is visible.
        sa.Column("min_stage", sa.Text(), nullable=False,
                  server_default=sa.text("'dev'")),

        sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", pg.UUID(as_uuid=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("data_class", sa.Text(), nullable=False,
                  server_default=sa.text("'operational_metadata'")),

        sa.CheckConstraint(
            "trigger_mode IN ('manual', 'interval', 'cron', 'api')",
            name="ck_helix_pulse_policies_trigger_mode",
        ),
        sa.CheckConstraint(
            # Superseded by 0054, which swaps 'test' for the word the release
            # console actually shows. Left as written so a replay of 0053 alone
            # still produces the schema 0053 produced.
            "min_stage IN ('draft', 'dev', 'test', 'prod')",
            name="ck_helix_pulse_policies_min_stage",
        ),
        # An `interval` policy with no interval, or a `cron` policy with no
        # expression, is a policy that silently never fires. Refused here so it
        # cannot be saved rather than discovered by nothing happening for a week.
        sa.CheckConstraint(
            "trigger_mode <> 'interval' OR (interval_days IS NOT NULL "
            "AND interval_days BETWEEN 1 AND 365)",
            name="ck_helix_pulse_policies_interval_set",
        ),
        sa.CheckConstraint(
            "trigger_mode <> 'cron' OR (cron IS NOT NULL AND length(btrim(cron)) > 0)",
            name="ck_helix_pulse_policies_cron_set",
        ),
    )
    op.create_index(
        "uq_helix_pulse_policies_product", "helix_pulse_policies",
        ["org_id", "product_id"], unique=True,
    )
    # The sweep's only query: enabled policies whose time has come. Partial, so
    # it stays the size of the schedule rather than the size of the estate.
    op.create_index(
        "ix_helix_pulse_policies_due", "helix_pulse_policies",
        ["next_run_at"],
        postgresql_where=sa.text("enabled AND next_run_at IS NOT NULL"),
    )

    op.create_table(
        "helix_pulse_runs",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("org_id", pg.UUID(as_uuid=True), nullable=False,
                  server_default=sa.text("helix_current_org()")),
        sa.Column("lake_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("product_id", pg.UUID(as_uuid=True), nullable=False),

        sa.Column("state", sa.Text(), nullable=False,
                  server_default=sa.text("'detecting'")),
        sa.Column("trigger", sa.Text(), nullable=False,
                  server_default=sa.text("'manual'")),

        #: What moved, since the last run's watermark.
        sa.Column("detected", pg.JSONB(), nullable=False,
                  server_default=sa.text("'{}'::jsonb")),
        #: Which stages will run, each with the change that justifies it.
        sa.Column("plan", pg.JSONB(), nullable=False,
                  server_default=sa.text("'[]'::jsonb")),
        #: Which stages will NOT, each with the reason. The cost argument.
        sa.Column("skipped", pg.JSONB(), nullable=False,
                  server_default=sa.text("'[]'::jsonb")),
        sa.Column("narration", pg.JSONB(), nullable=False,
                  server_default=sa.text("'[]'::jsonb")),
        sa.Column("job_ids", pg.JSONB(), nullable=False,
                  server_default=sa.text("'[]'::jsonb")),

        #: The bundle this run started against, and the one it produced. Equal
        #: (or `after` null) means nothing was swapped.
        sa.Column("generation_before", sa.Integer(), nullable=True),
        sa.Column("generation_after", sa.Integer(), nullable=True),

        sa.Column("watermark", sa.DateTime(timezone=True), nullable=True),
        sa.Column("requested_by", pg.UUID(as_uuid=True), nullable=True),
        sa.Column("decided_by", pg.UUID(as_uuid=True), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decision_note", sa.Text(), nullable=True),

        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("data_class", sa.Text(), nullable=False,
                  server_default=sa.text("'operational_metadata'")),

        sa.CheckConstraint(
            "state IN ('detecting', 'planning', 'no_changes', 'running', "
            "'awaiting_approval', 'applying', 'complete', 'failed', "
            "'rejected', 'cancelled')",
            name="ck_helix_pulse_runs_state",
        ),
        sa.CheckConstraint(
            "trigger IN ('manual', 'interval', 'cron', 'api')",
            name="ck_helix_pulse_runs_trigger",
        ),
        # A decided run must say who decided it. The same shape the context
        # registry uses, for the same reason: an approval nobody signed is not
        # an approval.
        sa.CheckConstraint(
            "state NOT IN ('complete', 'rejected') OR decided_by IS NOT NULL "
            "OR trigger <> 'manual'",
            name="ck_helix_pulse_runs_decided",
        ),
    )
    op.create_index(
        "ix_helix_pulse_runs_product", "helix_pulse_runs",
        ["org_id", "product_id", sa.text("started_at DESC")],
    )
    # SINGLE FLIGHT. Two refreshes of one product write the same layer twice,
    # and the second would be approving a diff the first had already moved. A
    # partial unique index is the guard; the API turns it into a sentence.
    op.create_index(
        "uq_helix_pulse_runs_single_flight", "helix_pulse_runs",
        ["org_id", "product_id"], unique=True,
        postgresql_where=sa.text(
            "state IN ('detecting', 'planning', 'running', "
            "'awaiting_approval', 'applying')"
        ),
    )

    for table in ("helix_pulse_policies", "helix_pulse_runs"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"""
            CREATE POLICY {table}_tenant ON {table}
                USING (org_id = helix_current_org())
                WITH CHECK (org_id = helix_current_org())
            """
        )


def downgrade() -> None:
    op.drop_table("helix_pulse_runs")
    op.drop_table("helix_pulse_policies")
