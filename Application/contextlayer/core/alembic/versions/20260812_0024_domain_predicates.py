"""Domain predicates: the verb vocabulary opens, and stays governed.

The seven built-in edge families are all *platform* families — grounding,
structure, governance, time, quality, expertise, consumption. Every one of them
describes how the knowledge layer relates to itself. None of them describes how
a **business** relates to itself, so a model asked to say "this employment
belongs to that department" had to reach for `maps_via` or `part_of` and mean
something neither verb says.

That is the flaw the reviewer's document names in §24: a graph whose predicates
are all `RELATED_TO` represents no business meaning. Helix's version of that
failure was subtler — the predicates were meaningful, they just belonged to a
different subject.

So: an eighth family, `domain`, whose members are **not** built in. They are
proposed by the ontology engine from the estate in front of it, and registered
only when a steward accepts them. HR ends up with `reports_to`; supply chain
ends up with `supplied_by`; neither word appears anywhere in this codebase.

`inverse_label` is what makes such an edge readable from the other end. A graph
that can only render "Department ← part_of ← Employee" forces the reader to
mentally reverse every arrow; carrying "has member" alongside "part of" is the
difference between a diagram that reads as English and one that reads as a
schema dump.

Revision ID: 0024_domain_predicates
Revises: 0023_product_ownership
"""
from __future__ import annotations

from alembic import op

revision = "0024_domain_predicates"
down_revision = "0023_product_ownership"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.get_bind().exec_driver_sql(
        """
        ALTER TABLE helix_edge_type_registry
            DROP CONSTRAINT IF EXISTS ck_helix_edge_type_registry_family;

        ALTER TABLE helix_edge_type_registry
            ADD CONSTRAINT ck_helix_edge_type_registry_family
            CHECK (family IN ('grounding','structure','governance','time','quality',
                              'expertise','consumption','domain'));

        ALTER TABLE helix_edge_type_registry
            ADD COLUMN IF NOT EXISTS inverse_label text;

        COMMENT ON COLUMN helix_edge_type_registry.inverse_label IS
        'How this edge reads from the target end: part_of / "has part". Without '
        'it a canvas can only render the forward direction and every inbound '
        'arrow has to be mentally reversed by the reader.';
        """
    )


def downgrade() -> None:
    op.get_bind().exec_driver_sql(
        """
        -- Domain edges must go before the family they belong to, or the CHECK
        -- fails on rows that were legal when written.
        DELETE FROM helix_edges WHERE family = 'domain';
        DELETE FROM helix_edge_type_registry WHERE family = 'domain';

        ALTER TABLE helix_edge_type_registry
            DROP CONSTRAINT IF EXISTS ck_helix_edge_type_registry_family;

        ALTER TABLE helix_edge_type_registry
            ADD CONSTRAINT ck_helix_edge_type_registry_family
            CHECK (family IN ('grounding','structure','governance','time','quality',
                              'expertise','consumption'));

        ALTER TABLE helix_edge_type_registry DROP COLUMN IF EXISTS inverse_label;
        """
    )
