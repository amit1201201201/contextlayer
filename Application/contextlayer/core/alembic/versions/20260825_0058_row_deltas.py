"""What a row said before, and what it says now.

Pulse could tell you that `employees` changed. It could not tell you that
`E-1005`'s `work_email` went from `sunita.kapoor@example.com` to
`sunita.kapoor@northwind.example.com` — and that is the question people actually
ask when a figure moves.

The information already existed at capture time. `events.poll_watermark` reads
each changed record in full and stored `{"schema_name": ...}` from it. The delta
was in hand and discarded.

**Two tables, and the split is the whole design.**

`helix_row_snapshots` holds the LAST SEEN value of each captured row, keyed by
its declared key column. Without it there is no "before": watermark polling
returns rows past a cursor and has no idea what they used to say. This is a
shadow copy of the source rows a steward has explicitly declared for capture —
nothing is copied that nobody asked to capture.

`helix_row_deltas` holds one row per change: the before, the after, and the
columns that actually moved.

**`data_class` is `content`, not `operational_metadata`, and that is load-
bearing.** These tables hold real source values — salaries, dates of birth,
email addresses. Classifying them as metadata would exempt them from the
handling every other table of content gets. They are content that happens to be
about change.

**Capture is not the access control.** The Context Layer already decides who may
read what: "an Associate may not view the compensation of another employee" is
an approved artifact with a condition the resolver evaluates. Deltas are read
through that same resolver, so the policy is a CHECK ON READING rather than a
reason to capture less. Building the redaction into capture instead would have
produced a second, weaker copy of the rules, drifting from the one the product
actually enforces.

Retention is deliberately short by default and set per connection, because a
shadow copy with no expiry is a second database nobody agreed to run.

Revision ID: 0058_row_deltas
Revises: 0057_merge_graph_and_pulse
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0058_row_deltas"
down_revision = "0057_merge_graph_and_pulse"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ---- the shadow copy, so there is a "before" at all -------------------
    op.create_table(
        "helix_row_snapshots",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("org_id", pg.UUID(as_uuid=True), nullable=False,
                  server_default=sa.text("helix_current_org()")),
        sa.Column("connection_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("entity", sa.Text(), nullable=False),
        sa.Column("schema_name", sa.Text(), nullable=True),
        #: The row's identity, as text. The declared key column's value.
        sa.Column("row_key", sa.Text(), nullable=False),
        #: Every column, as last seen.
        sa.Column("values", pg.JSONB(), nullable=False),
        sa.Column("seen_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("data_class", sa.Text(), nullable=False,
                  server_default=sa.text("'content'")),
    )
    op.create_index(
        "uq_helix_row_snapshots_row", "helix_row_snapshots",
        ["org_id", "connection_id", "entity", "row_key"], unique=True,
    )

    # ---- the deltas themselves --------------------------------------------
    op.create_table(
        "helix_row_deltas",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("org_id", pg.UUID(as_uuid=True), nullable=False,
                  server_default=sa.text("helix_current_org()")),
        sa.Column("connection_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("lake_id", pg.UUID(as_uuid=True), nullable=True),
        sa.Column("entity", sa.Text(), nullable=False),
        sa.Column("schema_name", sa.Text(), nullable=True),
        sa.Column("row_key", sa.Text(), nullable=False),
        sa.Column("op", sa.Text(), nullable=False),
        #: Null on an insert; the previous values on an update or delete.
        sa.Column("before", pg.JSONB(), nullable=True),
        #: Null on a delete; the new values otherwise.
        sa.Column("after", pg.JSONB(), nullable=True),
        #: Only the columns that actually moved. The reason a reader can scan a
        #: hundred deltas without opening any of them.
        sa.Column("changed_columns", pg.ARRAY(sa.Text()), nullable=False,
                  server_default=sa.text("'{}'::text[]")),
        sa.Column("change_event_id", pg.UUID(as_uuid=True), nullable=True),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("data_class", sa.Text(), nullable=False,
                  server_default=sa.text("'content'")),
        sa.CheckConstraint("op IN ('insert', 'update', 'delete')",
                           name="ck_helix_row_deltas_op"),
        # An update with nothing changed is not a delta; it is a poll that saw
        # the same row again. Refused so the table cannot fill with noise.
        sa.CheckConstraint(
            "op <> 'update' OR array_length(changed_columns, 1) > 0",
            name="ck_helix_row_deltas_update_changed_something",
        ),
    )
    op.create_index(
        "ix_helix_row_deltas_entity", "helix_row_deltas",
        ["org_id", "connection_id", "entity", sa.text("captured_at DESC")],
    )
    op.create_index(
        "ix_helix_row_deltas_key", "helix_row_deltas",
        ["org_id", "connection_id", "entity", "row_key",
         sa.text("captured_at DESC")],
    )

    # ---- how long a shadow copy may live ----------------------------------
    #
    # Per connection, because the answer differs: a payroll table's history is
    # regulated and a reference table's is not. Thirty days is a default that
    # answers "what changed last month" and does not quietly become an archive.
    op.execute(
        "ALTER TABLE helix_connections "
        "  ADD COLUMN IF NOT EXISTS delta_retention_days integer NOT NULL DEFAULT 30"
    )

    for table in ("helix_row_snapshots", "helix_row_deltas"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"""
            CREATE POLICY {table}_tenant ON {table}
                USING (org_id = helix_current_org())
                WITH CHECK (org_id = helix_current_org())
            """
        )

    # THE LAST STATEMENT OF EVERY MIGRATION IN THIS LINEAGE. Creating a table
    # grants nothing to `helix_app_rw`/`helix_app_ro`, so without this the API
    # cannot read its own new tables — and the failure is a permission denied at
    # runtime rather than anything at migration time. `helix_ci_tables_without_
    # grants` is the CI view that catches the omission; this one was caught by
    # it, which is what it is for.
    op.execute("SELECT helix_reconcile_grants()")


def downgrade() -> None:
    op.execute("ALTER TABLE helix_connections DROP COLUMN IF EXISTS delta_retention_days")
    op.drop_table("helix_row_deltas")
    op.drop_table("helix_row_snapshots")
