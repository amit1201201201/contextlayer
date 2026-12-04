"""The OKF bundle a compile renders, and the generation stamp behind it.

**One archive per compile, not one row per file.** A 20k–50k concept bundle at
2–20 KB of markdown each is 100–500 MB. One object per concept means 50k writes
per compile; a row per concept duplicates `helix_concepts`, which is the
system of record — two stores for one content, guaranteed to drift.

So the bundle is rendered from the concepts and kept as a single archive with a
manifest row beside it. `write_bundle()` can unpack it to a real directory
whenever one is wanted: for download, for git, for a customer taking their
meaning with them when they stop paying us. That portability is the entire
argument for the OKF representation, and it survives being stored this way.

**`source_digest` is what stops a silent lie.** A rendered bundle is a snapshot.
Concepts move afterwards. Recomputing the digest costs one aggregate and turns
"this graph might be old" into a fact the reader is told, rather than a
discrepancy they find later between two screens.

**The archive is bytea here, and that is a documented compromise.** The right
home is object storage — `helix_object_store_refs` exists for exactly this and
has no backend implementation yet. Bytea works at the scale a demo and a
mid-size lake reach, and the manifest already carries `object_ref_id` so moving
the bytes out later is a backfill rather than a redesign. `MAX_INLINE_BYTES` in
`app/compile/method_okf.py` refuses rather than silently truncating.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0020_okf_bundles"
down_revision = "0019_compilation_method"
branch_labels = None
depends_on = None


DDL = """
CREATE TABLE IF NOT EXISTS helix_okf_bundles (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id         uuid NOT NULL,
    lake_id        uuid NOT NULL,
    -- NULL is the lake's shared bundle; set is that product's own.
    product_id     uuid,

    -- Monotonic per (lake, product). A recompile supersedes rather than
    -- overwrites, so "what did the bundle say last Tuesday" stays answerable.
    generation     bigint NOT NULL,

    -- sha256 over every contributing concept's content hash. Compared on read:
    -- a mismatch means the concepts moved since this was rendered.
    source_digest  text NOT NULL,
    bundle_digest  text NOT NULL,

    concepts       integer NOT NULL DEFAULT 0,
    relationships  integer NOT NULL DEFAULT 0,
    files          integer NOT NULL DEFAULT 0,
    warnings       jsonb NOT NULL DEFAULT '[]'::jsonb,

    -- The zip. Nullable because the manifest is the record and the bytes are
    -- an optimisation -- a bundle whose archive was evicted is still a true
    -- statement about what was compiled, and can be re-rendered.
    archive        bytea,
    archive_bytes  bigint NOT NULL DEFAULT 0,
    -- Reserved for the object-store backend that does not exist yet. Present
    -- so moving the bytes out is a backfill, not a schema change.
    object_ref_id  uuid,

    job_id         uuid,
    compiled_by    uuid,
    data_class     text NOT NULL DEFAULT 'content',
    created_at     timestamptz NOT NULL DEFAULT now(),
    updated_at     timestamptz,

    CONSTRAINT uq_helix_okf_bundles_org UNIQUE (org_id, id),
    CONSTRAINT uq_helix_okf_bundles_generation
        UNIQUE (org_id, lake_id, product_id, generation),
    -- Bytes and their length agree, or the size shown to an operator is
    -- decoration rather than a fact.
    CONSTRAINT ck_helix_okf_bundles_archive_size
        CHECK ((archive IS NULL AND archive_bytes = 0)
               OR (archive IS NOT NULL AND archive_bytes = length(archive)))
);

CREATE INDEX IF NOT EXISTS ix_helix_okf_bundles_latest
    ON helix_okf_bundles (org_id, lake_id, product_id, generation DESC);

ALTER TABLE helix_okf_bundles DROP CONSTRAINT IF EXISTS fk_helix_okf_bundles_lake;
ALTER TABLE helix_okf_bundles
    ADD CONSTRAINT fk_helix_okf_bundles_lake
    FOREIGN KEY (org_id, lake_id) REFERENCES helix_lakes (org_id, id) ON DELETE CASCADE;

ALTER TABLE helix_okf_bundles DROP CONSTRAINT IF EXISTS fk_helix_okf_bundles_product;
ALTER TABLE helix_okf_bundles
    ADD CONSTRAINT fk_helix_okf_bundles_product
    FOREIGN KEY (org_id, product_id)
    REFERENCES helix_context_products (org_id, id) ON DELETE CASCADE;
"""


def upgrade() -> None:
    op.get_bind().exec_driver_sql(DDL)
    op.execute("SELECT helix_apply_tenancy('helix_okf_bundles'::regclass)")
    op.execute(
        """
        COMMENT ON TABLE helix_okf_bundles IS
        'One rendered OKF v0.2 bundle per compile generation. The manifest is '
        'the record; the archive is an optimisation that can be evicted and '
        're-rendered. source_digest is compared on read so a stale bundle is '
        'reported rather than served as current.'
        """
    )
    n = op.get_bind().execute(sa.text("SELECT helix_reconcile_grants()")).scalar_one()
    if not n:
        raise RuntimeError("helix_reconcile_grants() touched no relations")


def downgrade() -> None:
    op.get_bind().exec_driver_sql("DROP TABLE IF EXISTS helix_okf_bundles;")
