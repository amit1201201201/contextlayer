"""A product version is `v1`, `v2`, `v3` — not a semantic version.

**This gives something up, and it is worth writing down.** `helix_semver_t`
existed so that versions of MEANING could be compared: a consumer pinned to
`1.2.x` could be told that `2.0.0` was a breaking redefinition rather than
merely a later one, and a MAJOR bump was a human decision taken at the release
gate because only a person can say a definition changed incompatibly.

`v1` cannot say that. Every release now looks the same size as every other, and
the "is this breaking?" question has to be answered somewhere else — in the
release reason, or by a person reading the diff. That was the owner's explicit
decision, taken with the trade-off in front of them.

What it buys is that the number matches what people say out loud. A product's
second release is "v2" in every conversation about it, and `0.2.0` was a third
thing to translate.

**The domain is replaced, not dropped.** `helix_version_t` keeps the column
constrained — `^v[0-9]+$` and nothing else — so a stray `0.1.0`, a `v1.2` or an
empty string is still refused by the database rather than by whoever notices.

Existing rows are rewritten in place: `0.1.0` -> `v1`, `0.2.0` -> `v2`. The
MINOR component was what `_next_version` bumped, so it is the number that
carries the release count.

Revision ID: 0068_a_version_is_a_number
Revises: 0067_a_product_can_be_stopped
"""
import sqlalchemy as sa
from alembic import op

revision = "0068_a_version_is_a_number"
down_revision = "0067_a_product_can_be_stopped"
branch_labels = None
depends_on = None

#: `0.2.0` -> `v2`. MINOR is what `_next_version` incremented, so it is the
#: release count; MAJOR was only ever bumped by hand and never was here.
_TO_V = (
    "'v' || (CASE WHEN version ~ '^[0-9]+\\.[0-9]+\\.[0-9]+' "
    "             THEN split_part(version, '.', 2) ELSE '1' END)"
)


#: `helix_ci_dev_shaped_as_a_version` is a VIEW over the same column, not a
#: second table — Postgres refuses to retype a column a view depends on. It is
#: a conformance view (a Dev row must never be shaped like a version), so it is
#: dropped and rebuilt around the change rather than worked around.
_VIEW = (
    "CREATE VIEW helix_ci_dev_shaped_as_a_version AS "
    " SELECT id, product_id, version, stage FROM helix_product_versions "
    "  WHERE stage::text <> ALL (ARRAY['test'::text, 'prod'::text])"
)


def upgrade() -> None:
    bind = op.get_bind()

    op.execute("DROP VIEW IF EXISTS helix_ci_dev_shaped_as_a_version")

    # The domain constrains the column, so the column has to leave the domain
    # before its values can stop being semver.
    op.execute("ALTER TABLE helix_product_versions ALTER COLUMN version TYPE text")
    op.execute(f"UPDATE helix_product_versions SET version = {_TO_V}")

    # Refuse anything that is not `v<n>`. Without this the column is free text
    # and the next bad write is found by a sort that returns nonsense.
    op.execute("DROP DOMAIN IF EXISTS helix_version_t")
    op.execute("CREATE DOMAIN helix_version_t AS text CHECK (VALUE ~ '^v[0-9]+$')")
    op.execute("ALTER TABLE helix_product_versions "
               "  ALTER COLUMN version TYPE helix_version_t")
    op.execute(_VIEW)

    # `helix_semver_t` is left in place. Nothing uses it now, and dropping a
    # domain is not this migration's job — a later one can, once it is certain
    # no branch still creates a column on it.
    left = bind.execute(
        sa.text("SELECT count(*) FROM helix_product_versions WHERE version !~ '^v[0-9]+$'")
    ).scalar()
    if left:
        raise RuntimeError(f"{left} version(s) did not convert")


def downgrade() -> None:
    # `v2` -> `0.2.0`. Lossless for anything this migration wrote, because the
    # minor component is exactly what it encoded.
    op.execute("DROP VIEW IF EXISTS helix_ci_dev_shaped_as_a_version")
    op.execute("ALTER TABLE helix_product_versions ALTER COLUMN version TYPE text")
    op.execute(
        "UPDATE helix_product_versions SET version = "
        "  '0.' || substring(version from 2) || '.0' "
        " WHERE version ~ '^v[0-9]+$'"
    )
    op.execute("ALTER TABLE helix_product_versions "
               "  ALTER COLUMN version TYPE helix_semver_t")
    op.execute(_VIEW)
    op.execute("DROP DOMAIN IF EXISTS helix_version_t")
