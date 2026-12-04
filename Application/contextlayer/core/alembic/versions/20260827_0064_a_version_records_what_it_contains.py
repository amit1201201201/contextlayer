"""A version records what it contains, instead of re-deriving it every read.

**The defect this exists to close.** A frozen version pins one timestamp,
`pinned_recorded_at`, and every reader is expected to filter the bitemporal
tables to that instant. That is an *implicit* join: it works only while every
reader remembers a predicate. They do not — this tree holds roughly 230
hardcoded ``recorded_to IS NULL`` predicates across ~70 modules against six
uses of ``asof.temporal_sql`` — so a forgotten filter silently returns today's
concepts under a frozen version's name, and nothing looks wrong. The OKF
bundle exporter does exactly that today.

So membership becomes a **stated fact** rather than a derived one. A version
names its rows; reading it is a join. A join cannot be forgotten: omit it and
you get nothing, which is a loud failure rather than a quiet wrong answer.

**Nothing is copied.** The member tables hold ids. `helix_concepts.id` is per
REVISION — an edit closes the old row and inserts a new one — so a list of ids
is already an exact snapshot. `helix_edges` likewise carries revision ids on
both endpoints, so pinning the concepts makes their edges determinate.
Measured on the reference lake: 41 concepts + 134 edges, ~175 rows per version.

`ON DELETE RESTRICT` is the point of the exercise. Erasing a concept a frozen
version depends on becomes an error at the moment of deletion, rather than
that version quietly returning fewer concepts from then on — which is what a
timestamp gives you, with no signal at all.

`pinned_recorded_at` is NOT removed and is not deprecated. It stays as
provenance, it is how the member list is computed at freeze, and it still
answers "what did the Lake believe at that instant" for audit. What it stops
being is the thing readers join on.

**This migration is purely additive.** It creates tables and columns and
widens one CHECK. Nothing reads the new structures yet, so applying it changes
no behaviour — which is deliberate: the mechanism switch lands separately, on
foundations already proven.

Also here, because they are the same act of "record what this version is":

* ``bundle_id`` — the version's compiled bytes. `helix_okf_bundles.archive`
  already stores them per generation and every row is populated, but NOTHING
  joined a version to one. The right generation was *inferrable* ("the highest
  created before frozen_at") and that inference is fragile: `pulse/refresh.py`
  DELETEs generations when a run is rejected, so it can shift or vanish.
* ``graph_snapshot_id`` / ``graph_pinned_at`` — the Neo4j method copies the
  graph under a version-scoped name at freeze, and that name was DERIVED from
  `(live graph_id, version string)` at read time. Both inputs can move — a
  promote that changes the version, a rebuild that mints a new graph_id — and
  either silently resolves to a graph that was never created. The snapshot is
  also best-effort by design, and its outcome lived only in an HTTP response,
  so the database could not answer "is this version's graph actually frozen?"
* ``uat`` as a real stage, and ``current_uat_version_id`` beside the existing
  ``current_prod_version_id``. The UI has always said UAT; the CHECK allowed
  only test/prod.

**No new approval surface is needed.** The release gate approves a VERSION,
and ``product_version`` is already one of the eleven `subject_type` values
`helix_approval_request` accepts — declared when the table was built and never
used (0 rows). The gate populates a surface that was reserved and left empty,
which is why this migration touches that CHECK not at all.

Revision ID: 0064_version_records_contents
Revises: 0063_graph_chat
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0064_version_records_contents"
down_revision = "0063_graph_chat"
branch_labels = None
depends_on = None

def upgrade() -> None:
    # ---- what a version contains ------------------------------------------
    #
    # No `org_id` on these two. They are pure junction tables between rows that
    # both already carry it, both sides are tenant-scoped by their own RLS, and
    # a third copy of the tenant is a third place for it to disagree. The FKs
    # are what keep them honest.
    op.create_table(
        "helix_product_version_concepts",
        sa.Column("version_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("concept_id", pg.UUID(as_uuid=True), nullable=False),
        sa.PrimaryKeyConstraint("version_id", "concept_id",
                                name="pk_helix_product_version_concepts"),
        sa.ForeignKeyConstraint(
            ["version_id"], ["helix_product_versions.id"],
            name="fk_hpvc_version", ondelete="CASCADE",
        ),
        # RESTRICT, and this is the whole reason the table exists: a concept a
        # frozen version names cannot be erased without someone being told.
        sa.ForeignKeyConstraint(
            ["concept_id"], ["helix_concepts.id"],
            name="fk_hpvc_concept", ondelete="RESTRICT",
        ),
    )
    # The read this table exists to serve is "every concept in version X", so
    # the PK's leading column already covers it. This one serves the opposite
    # question — "which versions still need this concept?" — which is what
    # anyone investigating a RESTRICT refusal will ask.
    op.create_index(
        "ix_hpvc_concept", "helix_product_version_concepts", ["concept_id"],
    )

    op.create_table(
        "helix_product_version_edges",
        sa.Column("version_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("edge_id", pg.UUID(as_uuid=True), nullable=False),
        sa.PrimaryKeyConstraint("version_id", "edge_id",
                                name="pk_helix_product_version_edges"),
        sa.ForeignKeyConstraint(
            ["version_id"], ["helix_product_versions.id"],
            name="fk_hpve_version", ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["edge_id"], ["helix_edges.id"],
            name="fk_hpve_edge", ondelete="RESTRICT",
        ),
    )
    op.create_index(
        "ix_hpve_edge", "helix_product_version_edges", ["edge_id"],
    )

    for table in ("helix_product_version_concepts", "helix_product_version_edges"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        # Tenancy is inherited through the version, which is the only way in.
        # A junction row whose version is not visible must not be visible.
        op.execute(
            f"""
            CREATE POLICY {table}_tenant ON {table}
                USING (EXISTS (SELECT 1 FROM helix_product_versions v
                                WHERE v.id = {table}.version_id
                                  AND v.org_id = helix_current_org()))
                WITH CHECK (EXISTS (SELECT 1 FROM helix_product_versions v
                                     WHERE v.id = {table}.version_id
                                       AND v.org_id = helix_current_org()))
            """
        )

    # ---- what else a version pins -----------------------------------------
    op.execute(
        "ALTER TABLE helix_product_versions "
        "  ADD COLUMN IF NOT EXISTS bundle_id uuid REFERENCES helix_okf_bundles(id)"
    )
    op.execute(
        "ALTER TABLE helix_product_versions "
        "  ADD COLUMN IF NOT EXISTS graph_snapshot_id text"
    )
    op.execute(
        "ALTER TABLE helix_product_versions "
        "  ADD COLUMN IF NOT EXISTS graph_pinned_at timestamptz"
    )

    # ---- UAT is a stage, not a word on a screen ---------------------------
    #
    # THE REAL CONSTRAINT IS A DOMAIN, NOT THE TABLE. `stage` is typed
    # `helix_stage_t`, a domain whose own CHECK allowed only dev/test/prod, and
    # widening the table's CHECK alone left the domain refusing the value:
    #
    #     CheckViolation: value for domain helix_stage_t violates check
    #                     constraint "helix_stage_t_check"
    #
    # on the first UPDATE that tried to write it. Caught by running the gate
    # end to end, not by reading — the table constraint looked like the whole
    # story and both had to move.
    #
    # The domain is shared by seven columns, `helix_consumption_grants.stage`
    # and `platform_model_invocations.stage` among them. Widening it there is
    # correct rather than collateral: a grant pinned to UAT and an invocation
    # recorded against UAT are both things that now exist.
    op.execute("ALTER DOMAIN helix_stage_t DROP CONSTRAINT helix_stage_t_check")
    op.execute(
        "ALTER DOMAIN helix_stage_t ADD CONSTRAINT helix_stage_t_check "
        "  CHECK (VALUE IN ('dev', 'test', 'uat', 'prod'))"
    )
    # THERE WERE THREE CONSTRAINTS ON `stage`, NOT TWO. Besides the domain and
    # `ck_..._stage`, the table also carried `ck_..._stage_not_dev` — whose
    # name says "not dev" and whose body enumerated `('test','prod')`. Widening
    # the other two left it refusing `uat` on the first UPDATE, after the first
    # fix had already been applied and re-tested.
    #
    # It is rewritten to say what its name says. A constraint that enumerates
    # every allowed value is a constraint that must be edited every time one is
    # added, and the second copy is exactly what got missed here. The domain
    # enumerates; this expresses the rule that is specific to versions.
    op.execute(
        "ALTER TABLE helix_product_versions "
        "  DROP CONSTRAINT IF EXISTS ck_helix_product_versions_stage_not_dev"
    )
    op.execute(
        "ALTER TABLE helix_product_versions "
        "  ADD CONSTRAINT ck_helix_product_versions_stage_not_dev "
        "  CHECK (stage <> 'dev')"
    )

    # The TABLE stays stricter than the domain, deliberately: `dev` is a legal
    # stage for a grant and never for a version row, because Dev is the Lake
    # itself and has no version. That distinction predates this migration.
    op.execute(
        "ALTER TABLE helix_product_versions "
        "  DROP CONSTRAINT IF EXISTS helix_product_versions_stage_check"
    )
    op.execute(
        "ALTER TABLE helix_product_versions "
        "  DROP CONSTRAINT IF EXISTS ck_helix_product_versions_stage"
    )
    op.execute(
        "ALTER TABLE helix_product_versions "
        "  ADD CONSTRAINT ck_helix_product_versions_stage "
        "  CHECK (stage IN ('test', 'uat', 'prod'))"
    )
    # `test` KEEPS ITS MEANING: a candidate nobody has approved. Existing rows
    # are deliberately not migrated to `uat` — promoting them would manufacture
    # an approval that never happened.
    op.execute(
        "ALTER TABLE helix_context_products "
        "  ADD COLUMN IF NOT EXISTS current_uat_version_id uuid "
        "  REFERENCES helix_product_versions(id)"
    )

    # `helix_approval_request` is deliberately untouched: `product_version` is
    # already one of its allowed `subject_type` values.

    # THE LAST STATEMENT OF EVERY MIGRATION IN THIS LINEAGE. Creating a table
    # grants nothing to `helix_app_rw`/`helix_app_ro`; without this the API
    # cannot read its own new tables, and the failure is a permission denied at
    # runtime rather than anything at migration time.
    op.execute("SELECT helix_reconcile_grants()")


def downgrade() -> None:
    bind = op.get_bind()

    # A version that has actually been approved to UAT blocks the rollback:
    # dropping the stage would have to rewrite it to one it never was. The same
    # rule 0059 applies to an approval record — audit is not deletable to make
    # a rollback convenient.
    # EVERY column on the domain, not just versions — narrowing a shared domain
    # while any of its columns holds the value fails at ALTER time with a
    # message about the domain rather than about the row, which is a bad way to
    # find out. Asked here, by name, so the refusal says which table.
    for table in ("helix_product_versions", "helix_consumption_grants",
                  "platform_model_invocations"):
        n = bind.execute(
            sa.text(f"SELECT count(*) FROM {table} WHERE stage = 'uat'")  # noqa: S608
        ).scalar()
        if n:
            raise RuntimeError(
                f"{n} row(s) in {table} are at stage 'uat'; rolling back would "
                "have to rewrite them to a stage they were never in."
            )

    op.execute(
        "ALTER TABLE helix_context_products DROP COLUMN IF EXISTS current_uat_version_id"
    )
    op.execute(
        "ALTER TABLE helix_product_versions "
        "  DROP CONSTRAINT IF EXISTS ck_helix_product_versions_stage"
    )
    op.execute(
        "ALTER TABLE helix_product_versions "
        "  ADD CONSTRAINT ck_helix_product_versions_stage "
        "  CHECK (stage IN ('test', 'prod'))"
    )
    op.execute(
        "ALTER TABLE helix_product_versions "
        "  DROP CONSTRAINT IF EXISTS ck_helix_product_versions_stage_not_dev"
    )
    op.execute(
        "ALTER TABLE helix_product_versions "
        "  ADD CONSTRAINT ck_helix_product_versions_stage_not_dev "
        "  CHECK (stage IN ('test', 'prod'))"
    )
    op.execute("ALTER DOMAIN helix_stage_t DROP CONSTRAINT helix_stage_t_check")
    op.execute(
        "ALTER DOMAIN helix_stage_t ADD CONSTRAINT helix_stage_t_check "
        "  CHECK (VALUE IN ('dev', 'test', 'prod'))"
    )
    for col in ("graph_pinned_at", "graph_snapshot_id", "bundle_id"):
        op.execute(f"ALTER TABLE helix_product_versions DROP COLUMN IF EXISTS {col}")

    op.drop_table("helix_product_version_edges")
    op.drop_table("helix_product_version_concepts")
    op.execute("SELECT helix_reconcile_grants()")
