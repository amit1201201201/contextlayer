"""What a model costs, so token counts can become money.

`helix_model_calls` has recorded provider, model, product, slot and token counts
since the day models were wired in. Nothing has ever been able to say what any
of it COST, because a price is not a fact about a call — it is a commercial term
somebody negotiated, and it changes.

**The price is dated, and rows supersede rather than update.** A bill for August
must use August's rate even if the contract changed in September, so the table
keeps every rate ever entered with the date it took effect and the cost of a
call is the rate in force when the call happened. Overwriting in place would
silently restate history, which on a cost report is the worst thing it could do.

**Per million, because that is how every provider quotes.** Storing per-token
would mean the number a person types is not the number that is stored, and the
first time somebody checks the arithmetic against an invoice they would find a
figure they cannot reconcile.

`numeric`, never `float`: money in binary floating point is money that does not
add up, and this table exists to be added up.

Revision ID: 0062_what_a_model_costs
Revises: 0061_pulse_where_released
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0062_what_a_model_costs"
down_revision = "0061_pulse_where_released"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "helix_model_prices",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("org_id", pg.UUID(as_uuid=True), nullable=False,
                  server_default=sa.text("helix_current_org()")),
        #: Matched against `helix_model_calls.provider` / `.model_name`, which
        #: is what the runtime actually recorded — NOT against a catalogue row
        #: id. A model can be registered twice, renamed, or called before it was
        #: ever registered, and a price keyed on a registration would miss all
        #: three.
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("model_name", sa.Text(), nullable=False),
        #: `llm` or `embedding`. An embedding model has no output tokens, and
        #: saying so here lets the form stop asking for a rate that cannot apply.
        sa.Column("model_type", sa.Text(), nullable=False,
                  server_default=sa.text("'llm'")),
        sa.Column("input_per_million", sa.Numeric(14, 6), nullable=False),
        #: Null for an embedding model — it produces no completion. Zero would
        #: be a claim that output is free rather than absent.
        sa.Column("output_per_million", sa.Numeric(14, 6), nullable=True),
        sa.Column("currency", sa.Text(), nullable=False,
                  server_default=sa.text("'USD'")),
        #: THE RATE IS DATED. A call is costed at the rate in force when it
        #: happened, so changing a price never restates last month's bill.
        sa.Column("effective_from", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("set_by", pg.UUID(as_uuid=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("data_class", sa.Text(), nullable=False,
                  server_default=sa.text("'operational_metadata'")),
        sa.CheckConstraint("input_per_million >= 0",
                           name="ck_helix_model_prices_input_not_negative"),
        sa.CheckConstraint(
            "output_per_million IS NULL OR output_per_million >= 0",
            name="ck_helix_model_prices_output_not_negative"),
        sa.CheckConstraint("model_type IN ('llm', 'embedding')",
                           name="ck_helix_model_prices_type"),
        # One rate per model per moment. Two rows claiming to take effect at the
        # same instant would make the cost of a call depend on which one the
        # planner happened to read first.
        sa.UniqueConstraint("org_id", "provider", "model_name", "effective_from",
                            name="uq_helix_model_prices_at"),
    )
    op.create_index(
        "ix_helix_model_prices_lookup", "helix_model_prices",
        ["org_id", "provider", "model_name", sa.text("effective_from DESC")],
    )

    op.execute("ALTER TABLE helix_model_prices ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE helix_model_prices FORCE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY helix_model_prices_tenant ON helix_model_prices
            USING (org_id = helix_current_org())
            WITH CHECK (org_id = helix_current_org())
        """
    )
    op.execute("SELECT helix_reconcile_grants()")


def downgrade() -> None:
    op.drop_table("helix_model_prices")
