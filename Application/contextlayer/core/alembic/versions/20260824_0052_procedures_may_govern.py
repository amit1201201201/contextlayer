"""A Process may govern what it operates on.

`governs` and `constrains` were widened in 0048 for `Policy` and `Guardrail`,
which covered six of the nine context kinds. The other three land on node types
that already existed — `procedure` becomes a `Process`, `terminology` a
`Glossary Term`, `anti_pattern` an `Anti-Pattern` — and only the last of those
was ever a permitted source.

So the first real publish wrote 344 edges and REFUSED 78, all of them the same
two sentences:

    A 'constrains' edge cannot start at a 'Process'
    A 'constrains' edge cannot start at a 'Glossary Term'

The sync retries a refused verb with a fallback, and the fallback was
`constrains` — the verb being refused. Every retry failed the same way, and 78
relationships were dropped from a graph the user had just been told was written.

Only `Process` is widened here, and only on `governs`. A procedure DOES govern
the data it produces: "payslips are not released without payslip_lines" is a
constraint on `payslips` in every sense the graph means. A `Glossary Term`
governs nothing — it names things — so the fix for terminology is a better verb
(`synonym_of`, which accepts any source), not a wider schema. Widening a
constraint to accommodate a bad verb choice would make the schema stop meaning
anything.

Reversible: the down path restores 0048's lists exactly.

Revision ID: 0052_procedures_may_govern
Revises: 0051_reference_conflict_type
"""
from alembic import op

revision = "0052_procedures_may_govern"
down_revision = "0051_reference_conflict_type"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Rewritten rather than appended: `allowed_source_types` is a jsonb array
    # and every org carries its own row, so a set is the only form that lands
    # the same way on a fresh install and on one that ran 0048.
    op.execute(
        """
        UPDATE helix_edge_type_registry
           SET allowed_source_types =
                 to_jsonb(ARRAY['Business Rule','Policy','Guardrail','Process']),
               updated_at = now()
         WHERE key = 'governs'
        """
    )
    # `constrains` for the same reason, and because it is the only verb whose
    # TARGETS are unrestricted — a procedure about `payslips` reaches a
    # `Source Table`, which `governs` does not accept as a target.
    op.execute(
        """
        UPDATE helix_edge_type_registry
           SET allowed_source_types =
                 to_jsonb(ARRAY['Business Rule','Anti-Pattern','Policy',
                                'Guardrail','Process']),
               updated_at = now()
         WHERE key = 'constrains'
        """
    )


def downgrade() -> None:
    op.execute(
        """
        UPDATE helix_edge_type_registry
           SET allowed_source_types =
                 to_jsonb(ARRAY['Business Rule','Policy','Guardrail']),
               updated_at = now()
         WHERE key = 'governs'
        """
    )
    op.execute(
        """
        UPDATE helix_edge_type_registry
           SET allowed_source_types =
                 to_jsonb(ARRAY['Business Rule','Anti-Pattern','Policy','Guardrail']),
               updated_at = now()
         WHERE key = 'constrains'
        """
    )
