"""A frozen version records the machine that froze it.

`manifest_digest` says *what* was compiled. Nothing said *with what* — which
Python, which model, which parser, which optional extras were installed on the
box that produced it. So two releases of the same product could differ because
`sqlglot` was present for one and absent for the other, and there was no
artefact anywhere that could tell you so afterwards.

That is not hypothetical in this codebase. Column-level lineage is parsed only
when the `graph` extra is installed; document text is extracted only when the
matching parser is; and until very recently a missing extra reported itself as
*"SQL did not parse"* — an error blaming the operator's query. A release cut on
that machine is quietly thinner than one cut next to it, and looks identical.

So freeze now captures the environment alongside the digest:

* interpreter and platform;
* the installed VERSIONS of the packages that change semantic output — not the
  pyproject floors, which are an intention rather than a fact;
* the deployment feature matrix summary, so "four capabilities were disabled
  when this was cut" survives;
* whether the model service, control plane and object store were configured.

**No secrets and no endpoints.** The record answers "was it configured", never
"what was it" — a release artefact is read by more people than a `.env` is, and
an internal hostname leaking through a compliance export is a worse outcome
than the reader not knowing the bucket name. `app/deployment.environment()` is
the single producer, and a conformance test asserts the shape carries no URL,
DSN or key.

JSONB rather than columns because the set will grow: P3 adds normalization
transform versions, P6 adds the ontology profile revision, and neither should
need a migration to be recorded.
"""

from __future__ import annotations

from alembic import op

revision = "0026_version_build_record"
down_revision = "0025_scope_model_bindings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()

    # Nullable with no default, deliberately. Every version frozen BEFORE this
    # column existed genuinely has no build record, and backfilling one from
    # today's machine would be a fabricated provenance claim — precisely the
    # thing this column exists to prevent. NULL means "not recorded", which is
    # true and distinguishable from "recorded as empty".
    conn.exec_driver_sql(
        """
        ALTER TABLE helix_product_versions
            ADD COLUMN IF NOT EXISTS build_record jsonb NULL;
        """
    )

    # A GIN index so "which releases were cut without pyshacl?" is answerable
    # over a real release history rather than by scanning and parsing in Python.
    # This is the question a compliance review actually asks.
    conn.exec_driver_sql(
        """
        CREATE INDEX IF NOT EXISTS ix_helix_product_versions_build_record
            ON helix_product_versions USING gin (build_record jsonb_path_ops);
        """
    )


def downgrade() -> None:
    conn = op.get_bind()
    conn.exec_driver_sql(
        """
        DROP INDEX IF EXISTS ix_helix_product_versions_build_record;
        ALTER TABLE helix_product_versions DROP COLUMN IF EXISTS build_record;
        """
    )
