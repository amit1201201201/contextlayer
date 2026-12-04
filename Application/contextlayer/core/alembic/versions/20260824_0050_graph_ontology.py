"""The agreed schema a context graph is built to, and the graph it was built into.

**Why an ontology needs a table of its own.** The Neo4j flow asks a human to
agree a schema BEFORE anything is extracted, and then extracts strictly within
it. That agreement has to survive a page reload, a second reviewer, and the gap
between proposing and building — none of which a proposal held in a browser tab
does. It also has to be readable at build time, because it is what constrains
the extraction.

**`state` is the gate, not a label.** A build refuses a `draft`. The freeze is
the moment a person takes responsibility for what the graph will assert, and
having it recorded is what makes "who agreed to this schema, and when" a
question the database can answer rather than one somebody reconstructs.

**`graph_id` is the operator's own name for the graph**, carried into Neo4j so
they can find it in Browser without knowing our ids. It is NOT the isolation
boundary: `neo4j_store.scope_key()` still prefixes every node with the lake and
product, so two products that pick the same graph name cannot write into each
other. A name people choose is a label; a tenant boundary derived from ids is a
control, and conflating the two is how a shared instance leaks.

**One live ontology per scope.** The unique index is partial — superseded rows
are kept for the record, so "what schema was version 3 built to?" stays
answerable after the schema moves on.
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0050_graph_ontology"
down_revision = "0049_authoring_narration"
branch_labels = None
depends_on = None

TABLE = "helix_graph_ontologies"


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False,
                  server_default=sa.text("helix_current_org()")),
        sa.Column("lake_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("product_id", postgresql.UUID(as_uuid=True), nullable=True),

        #: The operator's name for this graph inside Neo4j. Defaulted from the
        #: product on first proposal and editable until the freeze, after which
        #: it is the address of something that exists.
        sa.Column("graph_id", sa.Text(), nullable=False),

        sa.Column("state", sa.Text(), nullable=False, server_default="draft"),

        #: `[{key, label, description, properties: [{name, type, description}]}]`
        #:
        #: JSONB rather than two relational tables, deliberately. This document
        #: is written whole, read whole, and validated as a unit — a partial
        #: ontology is not a smaller ontology, it is an invalid one. Splitting it
        #: would buy per-row queries nothing here asks for, and cost the
        #: atomicity that makes "the schema I froze is the schema it built to"
        #: true without a join.
        sa.Column("entities", postgresql.JSONB(), nullable=False,
                  server_default=sa.text("'[]'::jsonb")),

        #: `[{key, label, from, to, description}]` — `from`/`to` name entity
        #: keys. Validated on write, so a relationship can never point at an
        #: entity the ontology does not define.
        sa.Column("relationships", postgresql.JSONB(), nullable=False,
                  server_default=sa.text("'[]'::jsonb")),

        #: Which model proposed it, and which built with it. Recorded because a
        #: schema is a model's output, and "why does this ontology look
        #: different from last month's" is unanswerable without it.
        sa.Column("proposed_by_model", sa.Text(), nullable=True),
        sa.Column("built_by_model", sa.Text(), nullable=True),

        #: Provenance of the freeze. The whole point of the gate.
        sa.Column("frozen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("frozen_by", postgresql.UUID(as_uuid=True), nullable=True),

        #: The last successful build into Neo4j, so the screen can say whether
        #: the graph reflects THIS ontology or an older one.
        sa.Column("built_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("build_stats", postgresql.JSONB(), nullable=False,
                  server_default=sa.text("'{}'::jsonb")),

        sa.Column("superseded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("data_class", sa.Text(), nullable=False,
                  server_default="operational_metadata"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=True),

        sa.CheckConstraint(
            "state IN ('draft','frozen')", name=f"ck_{TABLE}_state",
        ),
        # A frozen row must carry its provenance. Without this the gate is a
        # string somebody can set without anybody's name on it.
        sa.CheckConstraint(
            "state <> 'frozen' OR (frozen_at IS NOT NULL AND frozen_by IS NOT NULL)",
            name=f"ck_{TABLE}_frozen_has_provenance",
        ),
        sa.CheckConstraint(
            "length(btrim(graph_id)) > 0", name=f"ck_{TABLE}_graph_id_present",
        ),
    )

    # ONE LIVE ONTOLOGY PER SCOPE, enforced by the database.
    #
    # Partial, on `superseded_at IS NULL`: re-proposing supersedes rather than
    # deletes, so the schema a past build used stays readable. A plain unique
    # constraint would have forced a destructive update to keep that invariant.
    op.execute(
        f"CREATE UNIQUE INDEX uq_{TABLE}_live "
        f"ON {TABLE} (org_id, lake_id, COALESCE(product_id, '00000000-0000-0000-0000-000000000000'::uuid)) "
        f"WHERE superseded_at IS NULL"
    )
    op.create_index(f"ix_{TABLE}_scope", TABLE, ["lake_id", "product_id", "created_at"])

    # RLS, the same shape every other Helix table uses.
    op.execute(f"ALTER TABLE {TABLE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {TABLE} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {TABLE}_tenant ON {TABLE} "
        "USING (org_id = helix_current_org()) "
        "WITH CHECK (org_id = helix_current_org())"
    )

    # PROGRAMME RULE: every migration ends by reconciling its own grants, so a
    # new table cannot ship readable by the deploy role and by nobody else.
    op.execute("SELECT helix_reconcile_grants();")


def downgrade() -> None:
    op.execute(f"DROP POLICY IF EXISTS {TABLE}_tenant ON {TABLE}")
    op.drop_table(TABLE)
