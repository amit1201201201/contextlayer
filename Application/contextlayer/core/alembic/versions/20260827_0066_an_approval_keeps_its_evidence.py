"""An approval keeps its evidence, on the spine, for every surface.

`helix_approval_request` is where the platform answers *"what was approved, by
whom, and why"* — and it had nowhere to put the **proof**. `justification` held
the sentence; the screenshot, the signed mail, the PDF had no column at all.

Gate 5 works around this by writing `platform_model_registry.review_attachments`,
which is a *model* column: it stores evidence for exactly one surface and
nothing else can use it. The release gate has no equivalent table to abuse, so
without this its evidence would simply be dropped — a reviewer attaches the
approval mail, the endpoint accepts it, and nothing keeps it.

So the column goes on the SPINE. Every surface that decides anything writes
here already; now they can all keep what they were shown.

**What is stored is a manifest, not the bytes.** The files are written under
`HELIX_EVIDENCE_ROOT/<org>/<request_id>/` and this records name, size, type and
the stored path. Bytes in a row would put an unbounded blob on the hot path of
every approval query, and TOAST-compressing a JPEG buys nothing.

`jsonb`, not `json`: this gets queried ("which approvals have evidence?") far
more than it gets written, and jsonb is the one that can be indexed.

Revision ID: 0066_approval_keeps_evidence
Revises: 0065_type_key_is_immutable
"""
import sqlalchemy as sa
from alembic import op

revision = "0066_approval_keeps_evidence"
down_revision = "0065_type_key_is_immutable"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE helix_approval_request "
        "  ADD COLUMN IF NOT EXISTS attachments jsonb"
    )
    # Partial, because the interesting question is "which decisions carry
    # proof", and the overwhelming majority of rows will carry none.
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_helix_approval_request_with_evidence "
        "  ON helix_approval_request ((attachments IS NOT NULL)) "
        "  WHERE attachments IS NOT NULL"
    )
    op.execute("SELECT helix_reconcile_grants()")


def downgrade() -> None:
    # Evidence is audit. Dropping a column that holds the proof somebody
    # attached to a governance decision is not a rollback, it is a deletion —
    # so it is refused while any row carries some, exactly as 0059 refuses to
    # drop approval records.
    n = op.get_bind().execute(
        sa.text("SELECT count(*) FROM helix_approval_request "
                " WHERE attachments IS NOT NULL")
    ).scalar()
    if n:
        raise RuntimeError(
            f"{n} approval(s) carry attached evidence; dropping the column "
            "would delete the proof behind a governance decision."
        )
    op.execute("DROP INDEX IF EXISTS ix_helix_approval_request_with_evidence")
    op.execute("ALTER TABLE helix_approval_request DROP COLUMN IF EXISTS attachments")
