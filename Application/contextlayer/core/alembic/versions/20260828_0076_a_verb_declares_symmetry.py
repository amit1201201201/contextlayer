"""Most verbs cannot run both ways between the same two things. Say which can.

The reference product's graph holds both of these::

    Executive Committee          owned_by  Talent and Performance Council
    Talent and Performance Council  owned_by  Executive Committee

Only one can be true. Nothing refused the second: the registry declares
`owned_by` as Entity -> Entity, which both satisfy, and the existing inverse
check only fires when two DIFFERENT verbs are registered as each other's
inverse. The same verb reversed is not an inverse pair, so it went straight
through.

`inverse_label` cannot answer this. `same_as`, `contradicts` and `duplicates`
carry no inverse because they are mutual; `feeds` carries none because nobody
filled it in, and `feeds` is emphatically not mutual. Absence of an inverse is
missing data, not a claim of symmetry -- so symmetry is declared explicitly.

Default FALSE, because it is the rarer property: of the platform's builtins only
a handful express a mutual relation. A domain verb the engine mints is
asymmetric unless a steward says otherwise, which is the safe direction -- a
wrongly-asymmetric verb refuses a real edge and says so, while a wrongly-
symmetric one silently admits a contradiction.

Domain-neutral: `same_as` is mutual in a finance estate for the same reason it
is here, and the column says nothing about what any verb relates.

Revision ID: 0076_a_verb_declares_symmetry

KEPT UNDER 32 CHARACTERS -- `alembic_version_helix.version_num` is varchar(32).
Revises: 0075_canonical_concept_paths
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0076_a_verb_declares_symmetry"
down_revision = "0075_canonical_concept_paths"
branch_labels = None
depends_on = None

TABLE = "helix_edge_type_registry"

#: The mutual builtins. A relation R is symmetric when `a R b` entails `b R a`
#: -- "is the same as", "contradicts", "duplicates", "is related to". Everything
#: else in the shipped vocabulary has a direction, including the ones whose
#: `inverse_label` was simply never filled in.
SYMMETRIC = ("same_as", "relates_to", "contradicts", "duplicates", "conflicts_with")


def upgrade() -> None:
    # `is_symmetric`, not `symmetric`. SYMMETRIC is a reserved word in
    # PostgreSQL (`BETWEEN SYMMETRIC`), so the bare name has to be quoted at
    # every use -- and the one place it will not be quoted is the ad-hoc query
    # somebody writes in a year.
    op.add_column(
        TABLE,
        sa.Column("is_symmetric", sa.Boolean(), nullable=False,
                  server_default=sa.text("false")),
    )
    op.execute(
        f"""
        UPDATE {TABLE}
           SET is_symmetric = true
         WHERE key IN ({', '.join(f"'{k}'" for k in SYMMETRIC)})
        """
    )
    op.execute("SELECT helix_reconcile_grants()")


def downgrade() -> None:
    op.drop_column(TABLE, "is_symmetric")
    op.execute("SELECT helix_reconcile_grants()")
