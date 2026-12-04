"""Close three tenancy gaps the conformance suite reports (SDK plan, Phase 5).

1. `helix_playground_sessions` carries `org_id` but never had RLS, and `helix_app_rw` could only SELECT it, so the
   playground's session writes worked only as the superuser. It gets the standard tenancy.
2. `helix_ci_dev_shaped_as_a_version` was rebuilt by 0068 without `security_invoker`, so it read every org's
   versions as its owner.
3. Twenty foreign keys into tenant tables were single-column. FK checks bypass RLS, so a child pointing at another
   org's parent leaked that the parent exists. Each becomes (org_id, x) -> (org_id, id). The two version junction
   tables had no org_id (tenancy came through the version); they get one, filled from the version, and the
   standard policy, which the composite key keeps equal to the version's org.

`helix_models` (a view over the platform's model registry) is left as it is: making it security_invoker needs a
grant on a platform table, which the cross-product rule forbids.

Revision ID: 0087_tenant_keys_composite
Revises: 0086_token_lookups_as_app_role
"""
from __future__ import annotations

from alembic import op

revision = "0087_tenant_keys_composite"
down_revision = "0086_token_lookups_as_app_role"
branch_labels = None
depends_on = None

JUNCTIONS = ("helix_product_version_concepts", "helix_product_version_edges")
#: Parents that had no unique (org_id, id) for a composite key to reference.
NEW_KEYS = ("helix_graph_chats", "helix_context_artifacts", "helix_playground_sessions")

#: name, child, column, parent, ON DELETE
FKS = [
    *[(f"fk_{t}_workspace_org_unit", t, "workspace_id", "platform_org_units", "RESTRICT") for t in (
        "helix_autopilot_threads", "helix_connections", "helix_consumers", "helix_context_products", "helix_lakes",
        "helix_learning_channels", "helix_queue_assignment_rules", "helix_service_accounts", "helix_sla_policies",
        "helix_task_slot_mappings")],
    ("fk_helix_context_bindings_artifact_id", "helix_context_bindings", "artifact_id", "helix_context_artifacts",
     "CASCADE"),
    ("fk_helix_graph_chat_turns_chat_id", "helix_graph_chat_turns", "chat_id", "helix_graph_chats", "CASCADE"),
    ("fk_helix_model_bindings_endpoint", "helix_model_bindings", "model_endpoint_id", "platform_model_registry",
     "RESTRICT"),
    ("fk_hpvc_concept", "helix_product_version_concepts", "concept_id", "helix_concepts", "RESTRICT"),
    ("fk_hpvc_version", "helix_product_version_concepts", "version_id", "helix_product_versions", "CASCADE"),
    ("fk_hpve_edge", "helix_product_version_edges", "edge_id", "helix_edges", "RESTRICT"),
    ("fk_hpve_version", "helix_product_version_edges", "version_id", "helix_product_versions", "CASCADE"),
    ("fk_playground_runs_session", "helix_playground_runs", "session_id", "helix_playground_sessions", "CASCADE"),
    ("helix_context_products_current_uat_version_id_fkey", "helix_context_products", "current_uat_version_id",
     "helix_product_versions", "NO ACTION"),
    ("helix_product_versions_bundle_id_fkey", "helix_product_versions", "bundle_id", "helix_okf_bundles",
     "NO ACTION"),
]


def upgrade() -> None:
    op.execute("SELECT helix_apply_tenancy('helix_playground_sessions')")
    op.execute("ALTER VIEW helix_ci_dev_shaped_as_a_version SET (security_invoker = true)")

    for table in NEW_KEYS:
        op.execute(f"ALTER TABLE {table} ADD CONSTRAINT uq_{table}_org_id UNIQUE (org_id, id)")

    for table in JUNCTIONS:
        op.execute(f"ALTER TABLE {table} ADD COLUMN org_id uuid")
        op.execute(f"UPDATE {table} j SET org_id = v.org_id FROM helix_product_versions v WHERE v.id = j.version_id")
        op.execute(f"ALTER TABLE {table} ALTER COLUMN org_id SET DEFAULT helix_current_org()")
        op.execute(f"ALTER TABLE {table} ALTER COLUMN org_id SET NOT NULL")
        op.execute(f"DROP POLICY {table}_tenant ON {table}")
        op.execute(f"SELECT helix_apply_tenancy('{table}')")

    for name, child, col, parent, on_delete in FKS:
        op.execute(f"ALTER TABLE {child} DROP CONSTRAINT {name}")
        op.execute(f"ALTER TABLE {child} ADD CONSTRAINT {name} FOREIGN KEY (org_id, {col}) "
                   f"REFERENCES {parent} (org_id, id) ON DELETE {on_delete}")


def downgrade() -> None:
    for name, child, col, parent, on_delete in FKS:
        op.execute(f"ALTER TABLE {child} DROP CONSTRAINT {name}")
        op.execute(f"ALTER TABLE {child} ADD CONSTRAINT {name} FOREIGN KEY ({col}) "
                   f"REFERENCES {parent} (id) ON DELETE {on_delete}")

    for table in JUNCTIONS:
        op.execute(f"DROP POLICY tenant_isolation ON {table}")
        op.execute(f"ALTER TABLE {table} DROP COLUMN org_id")
        op.execute(f"""
            CREATE POLICY {table}_tenant ON {table}
                USING (EXISTS (SELECT 1 FROM helix_product_versions v
                                WHERE v.id = {table}.version_id AND v.org_id = helix_current_org()))
                WITH CHECK (EXISTS (SELECT 1 FROM helix_product_versions v
                                     WHERE v.id = {table}.version_id AND v.org_id = helix_current_org()))
        """)

    for table in NEW_KEYS:
        op.execute(f"ALTER TABLE {table} DROP CONSTRAINT uq_{table}_org_id")

    op.execute("ALTER VIEW helix_ci_dev_shaped_as_a_version RESET (security_invoker)")
    op.execute("DROP POLICY tenant_isolation ON helix_playground_sessions")
    op.execute("ALTER TABLE helix_playground_sessions NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE helix_playground_sessions DISABLE ROW LEVEL SECURITY")
    op.execute("REVOKE INSERT, UPDATE, DELETE ON helix_playground_sessions FROM helix_app_rw")
