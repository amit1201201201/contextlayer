"""Ontology packs — a starting ontology, reviewed rather than assumed.

Today a domain expert building Patients-360 creates `Patient` in one form,
`Visit` in another, and the edge between them as a third action — then repeats
that fourteen times. The type registry has always been able to *express* the
result; there has never been a way to *author* it at a sensible speed. That gap
is why Compose feels thin: Compose is a pipeline runner, and it has been standing
in for a modelling surface that does not exist.

A pack is **concepts and the typed edges between them**, which is the whole
distinction from a glossary import. A list of terms produces a vocabulary; the
edges are what make it an ontology, and they are the part nobody wants to type.

Three properties the DDL enforces rather than documents:

1. **A pack is a catalogue artifact, not lake content.** `helix_ontology_packs`
   is org-scoped and has no `lake_id`: the same Healthcare pack is offered to
   every lake, and accepting it into one must not consume it for the others.

2. **Edges are declared by PATH, never by id.** A pack item referencing another
   concept's UUID could only ever be imported once, into one lake. Paths resolve
   at import time against whatever that lake already holds — which is also what
   makes a re-import an *update* rather than a duplicate.

3. **Import is propose-only, and the schema cannot express anything else.**
   `helix_pack_imports` records the proposal batch; nothing here writes a
   concept. A pack that installed itself would be a hardcoded ontology with
   extra steps, and the review queue is where the human decision already lives.

Revision ID: 0010_ontology_packs
Revises: 0009_embedding_align
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0010_ontology_packs"
down_revision = "0009_embedding_align"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE helix_ontology_packs (
            id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            org_id        uuid NOT NULL,
            key           text NOT NULL,
            title         text NOT NULL,
            domain        text NOT NULL,
            description   text NOT NULL,
            version       text NOT NULL DEFAULT '1.0.0',

            -- Where the content came from. A pack asserting `Patient` means
            -- something is making a claim, and a steward is entitled to know
            -- whether it rests on a published vocabulary or on our opinion.
            provenance    text NOT NULL,
            source_urls   jsonb NOT NULL DEFAULT '[]'::jsonb,

            -- Counts, denormalised. The browse screen shows "14 concepts, 11
            -- relationships" for every pack in a list, and computing that per
            -- card is a query per card.
            concept_count integer NOT NULL DEFAULT 0,
            edge_count    integer NOT NULL DEFAULT 0,

            enabled       boolean NOT NULL DEFAULT true,
            created_at    timestamptz NOT NULL DEFAULT now(),
            updated_at    timestamptz NOT NULL DEFAULT now(),
            data_class    text NOT NULL DEFAULT 'operational_metadata',

            -- The target of every composite FK below. A composite FK requires a
            -- matching UNIQUE on the parent, and the primary key alone is on
            -- `id` — which is what a single-column FK would reference, and a
            -- single-column FK into a tenant table is checked in a context that
            -- BYPASSES row-level security.
            CONSTRAINT uq_helix_ontology_packs_org_id UNIQUE (org_id, id),
            CONSTRAINT uq_helix_ontology_packs_key UNIQUE (org_id, key),
            CONSTRAINT ck_helix_ontology_packs_provenance CHECK (
                provenance IN ('builtin', 'imported_okf', 'imported_rdf', 'tenant'))
        )
        """
    )

    op.execute(
        """
        CREATE TABLE helix_pack_items (
            id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            org_id      uuid NOT NULL,
            pack_id     uuid NOT NULL,

            -- 'concept' or 'edge'. One table rather than two because an import
            -- must apply them in one ordered pass: an edge whose endpoints are
            -- in the same batch has to be resolvable, and two tables would mean
            -- two passes and a window where a half-imported pack exists.
            item_kind   text NOT NULL,
            ordinal     integer NOT NULL,

            -- ---- concept fields ----
            node_type   text,
            path        text,
            title       text,
            description text,
            body_md     text,
            frontmatter jsonb NOT NULL DEFAULT '{}'::jsonb,
            sensitivity text,

            -- ---- edge fields, BY PATH ----
            edge_type   text,
            from_path   text,
            to_path     text,

            notes       text,
            created_at  timestamptz NOT NULL DEFAULT now(),
            data_class  text NOT NULL DEFAULT 'operational_metadata',

            CONSTRAINT fk_helix_pack_items_pack
                FOREIGN KEY (org_id, pack_id)
                REFERENCES helix_ontology_packs (org_id, id) ON DELETE CASCADE,

            CONSTRAINT uq_helix_pack_items_ordinal UNIQUE (org_id, pack_id, ordinal),

            CONSTRAINT ck_helix_pack_items_kind CHECK (item_kind IN ('concept', 'edge')),

            -- The shape of a row follows from its kind. Without this a pack can
            -- carry an "edge" with no endpoints, which imports as nothing and
            -- reports success.
            CONSTRAINT ck_helix_pack_items_shape CHECK (
                (item_kind = 'concept'
                 AND node_type IS NOT NULL AND path IS NOT NULL AND title IS NOT NULL
                 AND edge_type IS NULL AND from_path IS NULL AND to_path IS NULL)
                OR
                (item_kind = 'edge'
                 AND edge_type IS NOT NULL AND from_path IS NOT NULL AND to_path IS NOT NULL
                 AND node_type IS NULL AND path IS NULL)
            ),

            -- An edge from a concept to itself is never meaningful in this
            -- model and is always a typo in a pack definition.
            CONSTRAINT ck_helix_pack_items_no_self_edge CHECK (
                item_kind <> 'edge' OR from_path <> to_path)
        )
        """
    )
    op.execute("CREATE INDEX ix_helix_pack_items_pack ON helix_pack_items (org_id, pack_id, ordinal)")

    op.execute(
        """
        CREATE TABLE helix_pack_imports (
            id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            org_id      uuid NOT NULL,
            pack_id     uuid NOT NULL,
            lake_id     uuid NOT NULL,
            product_id  uuid,

            -- The batch this import raised. ONE proposal for the pack, never
            -- one per concept: a fourteen-concept pack arriving as fourteen
            -- queue items is how a review queue loses its audience.
            proposal_id uuid,

            state       text NOT NULL DEFAULT 'proposed',
            requested_by uuid,
            decided_by  uuid,
            decided_at  timestamptz,

            -- What the preview said BEFORE the decision. Kept because a
            -- steward accepted a specific impact, and "what did I approve?"
            -- must be answerable from the record rather than recomputed
            -- against a lake that has since moved.
            preview     jsonb NOT NULL DEFAULT '{}'::jsonb,

            created_at  timestamptz NOT NULL DEFAULT now(),
            updated_at  timestamptz NOT NULL DEFAULT now(),
            data_class  text NOT NULL DEFAULT 'operational_metadata',

            CONSTRAINT fk_helix_pack_imports_pack
                FOREIGN KEY (org_id, pack_id)
                REFERENCES helix_ontology_packs (org_id, id) ON DELETE CASCADE,
            CONSTRAINT ck_helix_pack_imports_state CHECK (
                state IN ('proposed', 'accepted', 'rejected', 'partially_accepted')),
            -- A decision needs a decider. Half a decision recorded is a record
            -- that cannot answer "who accepted this?".
            CONSTRAINT ck_helix_pack_imports_decided CHECK (
                (decided_at IS NULL AND decided_by IS NULL)
                OR (decided_at IS NOT NULL AND decided_by IS NOT NULL))
        )
        """
    )
    op.execute(
        "CREATE INDEX ix_helix_pack_imports_lake ON helix_pack_imports (org_id, lake_id, state)"
    )

    for table in ("helix_ontology_packs", "helix_pack_items", "helix_pack_imports"):
        op.execute(f"SELECT helix_apply_tenancy('{table}'::regclass)")

    op.execute(
        """
        COMMENT ON TABLE helix_ontology_packs IS
        'A starting ontology: concepts AND the typed edges between them. Offered '
        'to every lake in the org; accepting into one does not consume it. Import '
        'is always propose-only.'
        """
    )

    conn = op.get_bind()
    n = conn.execute(sa.text("SELECT helix_reconcile_grants()")).scalar_one()
    if not n:
        raise RuntimeError("helix_reconcile_grants() touched no relations")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS helix_pack_imports")
    op.execute("DROP TABLE IF EXISTS helix_pack_items")
    op.execute("DROP TABLE IF EXISTS helix_ontology_packs")
