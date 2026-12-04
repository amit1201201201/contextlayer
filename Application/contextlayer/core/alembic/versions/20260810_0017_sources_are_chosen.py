"""A lake reads nothing until somebody chooses it.

**The concept this restores.** The Catalogue is the foundational layer: a
Workspace Admin approves connectors, models, tools and MCP servers there, and
that is the *supply*. A Creator building a Context Lake then **picks from that
shelf** — the lake states its *demand*. Approving a connector for a department
is not the same act as deciding a particular lake reads it, and collapsing the
two means a Workspace Admin cannot widen the catalogue without silently
widening every lake in it.

`0014` and `0016` got this backwards. They treated "no rows" as *read
everything in the workspace*, so a Creator who made a brand-new lake found six
databases already attached to it. That is auto-attachment wearing a catalogue's
clothes.

After this migration the ladder terminates at **nothing**:

    product's own choice   →  else its lake's choice  →  else NOTHING

An unchosen lake is not broken, it is *unconfigured*, and the screens say so
with a picker rather than a number. The Autopilot already refuses a brief
against a lake with no sources (`autopilot.brief.no_sources`), which is exactly
the right behaviour and was previously unreachable because every lake silently
had all of them.

**Existing lakes are backfilled rather than emptied.** A lake that was
effectively reading every source yesterday keeps reading them today — the
implicit choice is materialised as an explicit one, attributed to the lake's
owner. Flipping a default is a decision about *new* objects; applying it
retroactively would be a silent scope change to work already done.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0017_sources_are_chosen"
down_revision = "0016_scope_source_bindings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()

    # Materialise the old implicit "all" for lakes that never chose. Scoped to
    # the lake's own workspace, because that was the ceiling the resolver
    # applied — backfilling more than a lake could previously see would widen
    # it under the guise of preserving it.
    result = conn.execute(
        sa.text(
            """
            INSERT INTO helix_source_bindings
                (org_id, lake_id, product_id, connection_id, bound_by, unbound_reason)
            SELECT l.org_id, l.id, NULL, c.id, l.owner_user_id,
                   NULL
              FROM helix_lakes l
              JOIN helix_connections c
                ON c.org_id = l.org_id
               AND c.workspace_id = l.workspace_id
               AND c.status = 'active'
             WHERE l.owner_user_id IS NOT NULL
               AND NOT EXISTS (
                    SELECT 1 FROM helix_source_bindings b
                     WHERE b.org_id = l.org_id AND b.lake_id = l.id
                       AND b.product_id IS NULL AND b.unbound_at IS NULL)
            RETURNING 1
            """
        )
    ).rowcount

    op.execute(
        f"""
        COMMENT ON TABLE helix_source_bindings IS
        'Which sources a compile scope reads, CHOSEN from the workspace''s '
        'catalogue. product_id NULL is the lake''s choice; set, it is that '
        'product''s. Resolution is product, then lake, then NOTHING — a scope '
        'that has chosen nothing reads nothing, because approving a connector '
        'for a workspace is not the same act as binding it to a lake. '
        'Backfilled {result} row(s) at 0017 for lakes that predate the choice.'
        """
    )


def downgrade() -> None:
    # Nothing to undo structurally — the change is one of interpretation. The
    # backfilled rows are left in place deliberately: they now encode a real
    # decision, and deleting them would empty lakes that are reading fine.
    pass
