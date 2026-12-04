"""Spell the concept paths that are left the way the writers now spell them.

`0074_merge_split_concepts` merged the titles that existed under BOTH spellings.
It could not touch the ones that existed under only the hyphenated one, because
there was nothing to merge them with -- 2,460 of them, 116 in the reference
product.

Those are not harmless. Every writer now emits the underscore spelling, so the
next build writes `entities/career_coach` beside the surviving
`entities/career-coach` and opens a fresh split -- and 0074 has already run.
Renaming them now is what makes the fix hold rather than merely stop getting
worse.

WHAT IS DELIBERATELY LEFT ALONE
-------------------------------
* `%--%` paths. A source table is `<connection>/tables/<schema>--<object>` and
  that double hyphen is a STRUCTURAL separator, not a slug. Rewriting it would
  rename every table concept to something no reader constructs.
* `helix_concept_revisions`. It records what a concept's path WAS. Rewriting a
  history table to agree with the present is how history stops being evidence.
* Any rename that would collide with an existing concept. 0074 merged those;
  one arriving here means two rows the merge deliberately kept apart, and a
  rename would silently destroy one.

`helix_bulk_operation_items`, `helix_proposal_changes` and `helix_pack_items`
also carry paths as text and were checked: zero rows reference a hyphenated
leaf, so nothing in flight is re-pointed by this.

Domain-neutral: a string rule over a path column.

Revision ID: 0075_canonical_concept_paths

KEPT UNDER 32 CHARACTERS -- `alembic_version_helix.version_num` is varchar(32).
Revises: 0074_merge_split_concepts
"""

from __future__ import annotations

from alembic import op

revision = "0075_canonical_concept_paths"
down_revision = "0074_merge_split_concepts"
branch_labels = None
depends_on = None

#: folder + canonical leaf, matching `graph/naming.concept_slug`'s separator.
CANONICAL = (
    "regexp_replace(c.path, '/[^/]*$', '') || '/' || "
    "replace(regexp_replace(c.path, '^.*/', ''), '-', '_')"
)


def upgrade() -> None:
    op.execute(
        f"""
        UPDATE helix_concepts c
           SET path = {CANONICAL},
               updated_at = now()
         WHERE c.recorded_to IS NULL
           AND c.path NOT LIKE '%--%'
           AND regexp_replace(c.path, '^.*/', '') LIKE '%-%'
           AND NOT EXISTS (
               SELECT 1 FROM helix_concepts o
                WHERE o.org_id = c.org_id
                  AND o.product_id IS NOT DISTINCT FROM c.product_id
                  AND o.recorded_to IS NULL
                  AND o.id <> c.id
                  AND o.path = {CANONICAL}
           )
        """
    )
    op.execute("SELECT helix_reconcile_grants()")


def downgrade() -> None:
    # Not reversible: the hyphenated spelling is not recoverable from the
    # underscored one, because a title may legitimately contain a hyphen and
    # both fold to the same key.
    pass
