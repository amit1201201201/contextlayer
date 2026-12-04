"""The context layer becomes part of the model.

Approved instructions from the Context Studio are written into `helix_concepts`
as first-class nodes, so that they appear in the repository, in the Atlas and in
the exported bundle beside the technical and business layers. Two things have to
exist first.

**Two node types.** `Policy` and `Guardrail`. They are deliberately not filed
under `Business Rule`: a rule the semantic build derived from the data and a
policy a person approved from a PDF answer different questions, and a reader who
cannot tell them apart can audit neither. `layers.node_layer` reads exactly
these two keys to draw the third graph.

**Two widened verbs.** `governs` and `constrains` are validated against
`allowed_source_types`, which listed only `Business Rule` and `Anti-Pattern`. A
`Policy` reaching for either was refused at the door — so every relationship the
sync exists to create would have been rejected, and the artifacts would have
landed as nodes hanging off nothing. `governs` also gains `Glossary Term` and
`Business Rule` as targets, because policies are routinely about a defined term
or about another rule, and the alternative was silently downgrading those edges.

`ensure_registry` seeds the same two types for orgs created from now on. This
backfills the ones that already exist — the two here, and any created between
releases.

Reversible. The down path removes the types only where nothing uses them, since
dropping a node type out from under live concepts would orphan them.
"""
from alembic import op

revision = "0048_context_layer_types"
down_revision = "0047_context_registry"
branch_labels = None
depends_on = None


NEW_TYPES = (
    (
        "Policy",
        "An approved instruction that conditions access or action — who may do "
        "what, under which circumstances, cited to the sentence it came from. "
        "Enforced at runtime by the Context Resolver.",
    ),
    (
        "Guardrail",
        "An absolute prohibition. Beats every policy and every exception, and "
        "nothing written later reverses it.",
    ),
)


def upgrade() -> None:
    # ---- the node types, for every org that already exists ------------------
    #
    # The org list comes from the REGISTRY, not from the platform's org table.
    # Two reasons: this migration then depends on nothing outside its own
    # subsystem, and the set it produces is exactly the set that needs
    # backfilling — an org with no registry yet gets every type, these two
    # included, from `ensure_registry` on its first lake.
    #
    # `WHERE NOT EXISTS` on (org_id, key) rather than a plain insert: an org
    # created after this release ships already has them, and a duplicate-key
    # failure here would block the whole migration for everybody else.
    for key, description in NEW_TYPES:
        op.execute(
            f"""
            INSERT INTO helix_node_type_registry
                (id, org_id, key, label, description, builtin,
                 required_frontmatter, created_at, updated_at)
            SELECT gen_random_uuid(), o.org_id, '{key}', '{key}',
                   '{description.replace("'", "''")}', true,
                   '["type","title","description"]'::jsonb, now(), now()
              FROM (SELECT DISTINCT org_id FROM helix_node_type_registry) o
             WHERE NOT EXISTS (
                   SELECT 1 FROM helix_node_type_registry n
                    WHERE n.org_id = o.org_id AND n.key = '{key}')
            """
        )

    # ---- the verbs those types need to be allowed to use --------------------
    #
    # Widened, never narrowed: every source and target that was legal before is
    # still legal. A migration that tightened this would refuse edges that
    # already exist in customers' graphs on the next write.
    op.execute(
        """
        UPDATE helix_edge_type_registry
           SET allowed_source_types =
                 to_jsonb(ARRAY['Business Rule','Policy','Guardrail']),
               allowed_target_types =
                 to_jsonb(ARRAY['Metric','Entity','Process','Glossary Term',
                                'Business Rule']),
               updated_at = now()
         WHERE key = 'governs'
        """
    )
    op.execute(
        """
        UPDATE helix_edge_type_registry
           SET allowed_source_types =
                 to_jsonb(ARRAY['Business Rule','Anti-Pattern','Policy',
                                'Guardrail']),
               updated_at = now()
         WHERE key = 'constrains'
        """
    )


def downgrade() -> None:
    op.execute(
        """
        UPDATE helix_edge_type_registry
           SET allowed_source_types =
                 to_jsonb(ARRAY['Business Rule']),
               allowed_target_types =
                 to_jsonb(ARRAY['Metric','Entity','Process']),
               updated_at = now()
         WHERE key = 'governs'
        """
    )
    op.execute(
        """
        UPDATE helix_edge_type_registry
           SET allowed_source_types =
                 to_jsonb(ARRAY['Business Rule','Anti-Pattern']),
               updated_at = now()
         WHERE key = 'constrains'
        """
    )
    # ONLY WHERE UNUSED. Dropping a node type that live concepts point at would
    # orphan them, and a downgrade that loses governed content is not a
    # downgrade.
    op.execute(
        """
        DELETE FROM helix_node_type_registry n
         WHERE n.key IN ('Policy', 'Guardrail')
           AND NOT EXISTS (SELECT 1 FROM helix_concepts c
                            WHERE c.node_type_id = n.id)
        """
    )
