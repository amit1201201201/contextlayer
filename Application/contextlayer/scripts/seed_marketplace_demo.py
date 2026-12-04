"""Seed two reversible published products for Marketplace UI review.

Run from ``contextlayer/core``::

    .venv/Scripts/python.exe ../scripts/seed_marketplace_demo.py
    .venv/Scripts/python.exe ../scripts/seed_marketplace_demo.py --delete

The script targets the tenant from the most recently issued active platform
session. It refuses non-local databases and uses stable keys so it is safe to
run repeatedly.
"""
from __future__ import annotations

import argparse
import uuid
from dataclasses import dataclass
from urllib.parse import urlparse

from sqlalchemy import create_engine, text

from app.config import get_settings


KEY_PREFIX = "marketplace-demo-"


@dataclass(frozen=True)
class DemoProduct:
    key: str
    name: str
    description: str
    version: str
    days_ago: int


PRODUCTS = (
    DemoProduct(
        key=f"{KEY_PREFIX}customer-360",
        name="Customer 360 Intelligence",
        description=(
            "A governed customer view that unifies identity, account, engagement, and "
            "service signals for relationship teams and customer-facing agents."
        ),
        version="v24",
        days_ago=3,
    ),
    DemoProduct(
        key=f"{KEY_PREFIX}risk-signals",
        name="Enterprise Risk Signals",
        description=(
            "Curated operational risk indicators with common definitions, ownership, "
            "and production-ready context for monitoring and decision workflows."
        ),
        version="v18",
        days_ago=11,
    ),
)


def stable_id(org_id: uuid.UUID, value: str) -> uuid.UUID:
    return uuid.uuid5(uuid.NAMESPACE_URL, f"context-helix:{org_id}:{value}")


def require_local_database(url: str) -> None:
    parsed = urlparse(url.replace("postgresql+psycopg", "postgresql", 1))
    if parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise SystemExit("Refusing to seed Marketplace demo data into a non-local database.")


def active_context(conn):
    context = conn.execute(
        text(
            """
            SELECT s.org_id, s.user_id, p.workspace_id,
                   COALESCE(p.display_name, pp.display_name, p.email) AS owner_name
              FROM platform_sessions s
              JOIN platform_principals p
                ON p.id = s.user_id AND p.org_id = s.org_id
              LEFT JOIN platform_persons pp ON pp.id = p.person_id
             WHERE s.revoked_at IS NULL
               AND s.expires_at > now()
             ORDER BY s.issued_at DESC
             LIMIT 1
            """
        )
    ).mappings().first()
    if not context:
        # Local development sessions can expire while the browser remains open
        # on an already-rendered page. The most recently issued session still
        # identifies the tenant the developer is reviewing; it grants no
        # authority because this script is already running with the local DB
        # owner's connection.
        context = conn.execute(
            text(
                """
                SELECT s.org_id, s.user_id, p.workspace_id,
                       COALESCE(p.display_name, pp.display_name, p.email) AS owner_name
                  FROM platform_sessions s
                  JOIN platform_principals p
                    ON p.id = s.user_id AND p.org_id = s.org_id
                  LEFT JOIN platform_persons pp ON pp.id = p.person_id
                 ORDER BY s.issued_at DESC
                 LIMIT 1
                """
            )
        ).mappings().first()
    if not context:
        raise SystemExit("No platform session exists. Sign in to Context Helix and retry.")
    return context


def ensure_demo_lakes(conn, context):
    workspace_id = stable_id(context["org_id"], "marketplace-demo-workspace")
    conn.execute(
        text(
            """
            INSERT INTO platform_org_units
                (id, org_id, kind, key, name, scope_path, status, created_by)
            VALUES
                (:id, :org, 'workspace', 'marketplace-demo',
                 'Marketplace Demo', 'marketplace_demo', 'active', :owner)
            ON CONFLICT (org_id, kind, key) DO NOTHING
            """
        ),
        {"id": workspace_id, "org": context["org_id"], "owner": context["user_id"]},
    )
    workspace_id = conn.execute(
        text(
            "SELECT id FROM platform_org_units "
            "WHERE org_id = :org AND kind = 'workspace' AND key = 'marketplace-demo'"
        ),
        {"org": context["org_id"]},
    ).scalar_one()

    lake_specs = (
        ("marketplace-demo-customer", "Customer Intelligence", "marketplace_demo.customer", 14),
        ("marketplace-demo-risk", "Enterprise Risk", "marketplace_demo.risk", 9),
    )
    node_type_id = conn.execute(
        text(
            "SELECT id FROM helix_node_type_registry "
            "WHERE org_id = :org ORDER BY builtin DESC, created_at LIMIT 1"
        ),
        {"org": context["org_id"]},
    ).scalar_one_or_none()
    if not node_type_id:
        node_type_id = stable_id(context["org_id"], "marketplace-demo-concept-type")
        conn.execute(
            text(
                """
                INSERT INTO helix_node_type_registry
                    (id, org_id, key, label, description, builtin)
                VALUES
                    (:id, :org, 'marketplace-demo-entity', 'Demo entity',
                     'Temporary concept type for Marketplace UI review.', false)
                ON CONFLICT (org_id, key) DO NOTHING
                """
            ),
            {"id": node_type_id, "org": context["org_id"]},
        )
        node_type_id = conn.execute(
            text(
                "SELECT id FROM helix_node_type_registry "
                "WHERE org_id = :org AND key = 'marketplace-demo-entity'"
            ),
            {"org": context["org_id"]},
        ).scalar_one()

    lakes = []
    for key, name, scope_path, concept_count in lake_specs:
        lake_id = stable_id(context["org_id"], key)
        conn.execute(
            text(
                """
                INSERT INTO helix_lakes
                    (id, org_id, workspace_id, key, name, description, scope_path,
                     discoverability, owner_user_id, status)
                VALUES
                    (:id, :org, :workspace, :key, :name, :description, CAST(:scope AS ltree),
                     'discoverable', :owner, 'active')
                ON CONFLICT (org_id, workspace_id, key) DO UPDATE SET
                    name = EXCLUDED.name,
                    description = EXCLUDED.description,
                    owner_user_id = EXCLUDED.owner_user_id,
                    status = 'active'
                """
            ),
            {
                "id": lake_id,
                "org": context["org_id"],
                "workspace": workspace_id,
                "key": key,
                "name": name,
                "description": "Temporary governed context for Marketplace UI review.",
                "scope": scope_path,
                "owner": context["user_id"],
            },
        )
        lake_id = conn.execute(
            text(
                "SELECT id FROM helix_lakes "
                "WHERE org_id = :org AND workspace_id = :workspace AND key = :key"
            ),
            {"org": context["org_id"], "workspace": workspace_id, "key": key},
        ).scalar_one()

        for number in range(1, concept_count + 1):
            concept_id = stable_id(context["org_id"], f"{key}:concept:{number}")
            conn.execute(
                text(
                    """
                    INSERT INTO helix_concepts
                        (id, org_id, lake_id, namespace, path, title, node_type_id,
                         body_md, lifecycle, certification, owner_user_id)
                    VALUES
                        (:id, :org, :lake, 'marketplace-demo', :path, :title, :type,
                         :body, 'active', 'certified', :owner)
                    ON CONFLICT (id) DO NOTHING
                    """
                ),
                {
                    "id": concept_id,
                    "org": context["org_id"],
                    "lake": lake_id,
                    "path": f"demo/{key}/{number:02d}",
                    "title": f"Governed demo concept {number:02d}",
                    "type": node_type_id,
                    "body": "Temporary certified concept used to preview Marketplace trust signals.",
                    "owner": context["user_id"],
                },
            )
        lakes.append(
            {"id": lake_id, "workspace_id": workspace_id, "name": name, "concept_count": concept_count}
        )
    return lakes


def candidate_lakes(conn, org_id: uuid.UUID, preferred_workspace: uuid.UUID | None):
    return conn.execute(
        text(
            """
            SELECT l.id, l.workspace_id, l.name,
                   count(c.id) FILTER (
                     WHERE c.recorded_to IS NULL AND c.lifecycle <> 'retired'
                   ) AS concept_count
              FROM helix_lakes l
              LEFT JOIN helix_concepts c ON c.lake_id = l.id AND c.org_id = l.org_id
             WHERE l.org_id = :org
               AND l.status = 'active'
             GROUP BY l.id, l.workspace_id, l.name
             ORDER BY (l.workspace_id = :workspace) DESC,
                      concept_count DESC,
                      l.created_at DESC
             LIMIT 2
            """
        ),
        {"org": org_id, "workspace": preferred_workspace},
    ).mappings().all()


def delete_demo(conn, org_id: uuid.UUID) -> int:
    product_ids = list(
        conn.execute(
            text(
                "SELECT id FROM helix_context_products "
                "WHERE org_id = :org AND key LIKE :prefix"
            ),
            {"org": org_id, "prefix": f"{KEY_PREFIX}%"},
        ).scalars()
    )
    if not product_ids:
        product_ids = []
    conn.execute(
        text("DELETE FROM helix_concepts WHERE org_id = :org AND namespace = 'marketplace-demo'"),
        {"org": org_id},
    )
    if product_ids:
        conn.execute(
            text(
                "UPDATE helix_context_products SET current_prod_version_id = NULL "
                "WHERE org_id = :org AND id = ANY(:ids)"
            ),
            {"org": org_id, "ids": product_ids},
        )
        conn.execute(
            text("DELETE FROM helix_product_versions WHERE org_id = :org AND product_id = ANY(:ids)"),
            {"org": org_id, "ids": product_ids},
        )
        conn.execute(
            text("DELETE FROM helix_context_products WHERE org_id = :org AND id = ANY(:ids)"),
            {"org": org_id, "ids": product_ids},
        )
    conn.execute(
        text("DELETE FROM helix_lakes WHERE org_id = :org AND key LIKE 'marketplace-demo-%'"),
        {"org": org_id},
    )
    conn.execute(
        text(
            "DELETE FROM helix_node_type_registry "
            "WHERE org_id = :org AND key = 'marketplace-demo-entity'"
        ),
        {"org": org_id},
    )
    conn.execute(
        text(
            "DELETE FROM platform_org_units "
            "WHERE org_id = :org AND kind = 'workspace' AND key = 'marketplace-demo'"
        ),
        {"org": org_id},
    )
    return len(product_ids)


def seed_demo(conn, context, lakes) -> list[tuple[str, str, str, int]]:
    results: list[tuple[str, str, str, int]] = []
    for index, product in enumerate(PRODUCTS):
        lake = lakes[index % len(lakes)]
        product_id = stable_id(context["org_id"], product.key)
        version_id = stable_id(context["org_id"], f"{product.key}:{product.version}")

        conn.execute(
            text(
                """
                INSERT INTO helix_context_products
                    (id, org_id, workspace_id, lake_id, key, name, description,
                     owner_user_id, listing_state)
                VALUES
                    (:id, :org, :workspace, :lake, :key, :name, :description,
                     :owner, 'published')
                ON CONFLICT (org_id, workspace_id, key) DO UPDATE SET
                    name = EXCLUDED.name,
                    description = EXCLUDED.description,
                    owner_user_id = EXCLUDED.owner_user_id,
                    listing_state = 'published'
                """
            ),
            {
                "id": product_id,
                "org": context["org_id"],
                "workspace": lake["workspace_id"],
                "lake": lake["id"],
                "key": product.key,
                "name": product.name,
                "description": product.description,
                "owner": context["user_id"],
            },
        )
        product_id = conn.execute(
            text(
                "SELECT id FROM helix_context_products "
                "WHERE org_id = :org AND workspace_id = :workspace AND key = :key"
            ),
            {
                "org": context["org_id"],
                "workspace": lake["workspace_id"],
                "key": product.key,
            },
        ).scalar_one()

        conn.execute(
            text(
                """
                INSERT INTO helix_product_versions
                    (id, org_id, product_id, lake_id, version, stage,
                     approved_at, approved_by, promoted_at, promoted_by, created_by,
                     self_approved)
                VALUES
                    (:id, :org, :product, :lake, :version, 'prod',
                     now() - make_interval(days => :approved_days), :owner,
                     now() - make_interval(days => :days), :owner, :owner, true)
                ON CONFLICT (org_id, product_id, version) DO NOTHING
                """
            ),
            {
                "id": version_id,
                "org": context["org_id"],
                "product": product_id,
                "lake": lake["id"],
                "version": product.version,
                "approved_days": product.days_ago + 2,
                "days": product.days_ago,
                "owner": context["user_id"],
            },
        )
        version_id = conn.execute(
            text(
                "SELECT id FROM helix_product_versions "
                "WHERE org_id = :org AND product_id = :product AND version = :version"
            ),
            {
                "org": context["org_id"],
                "product": product_id,
                "version": product.version,
            },
        ).scalar_one()
        conn.execute(
            text(
                "UPDATE helix_context_products SET current_prod_version_id = :version "
                "WHERE org_id = :org AND id = :product"
            ),
            {"version": version_id, "org": context["org_id"], "product": product_id},
        )
        results.append((product.name, lake["name"], product.version, int(lake["concept_count"])))
    return results


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--delete", action="store_true", help="remove the demo products")
    args = parser.parse_args()

    database_url = get_settings().database_url
    require_local_database(database_url)
    engine = create_engine(database_url)
    with engine.begin() as conn:
        context = active_context(conn)
        if args.delete:
            deleted = delete_demo(conn, context["org_id"])
            print(f"Removed {deleted} Marketplace demo product(s).")
            return
        lakes = candidate_lakes(conn, context["org_id"], context["workspace_id"])
        if not lakes:
            lakes = ensure_demo_lakes(conn, context)
        results = seed_demo(conn, context, lakes)

    print(f"Seeded {len(results)} published Marketplace products for {context['owner_name']}:")
    for name, lake, version, concept_count in results:
        print(f"- {name} · {lake} · {version} · {concept_count} governed concepts")
    print("Refresh Marketplace in the browser. Remove later with --delete.")


if __name__ == "__main__":
    main()
