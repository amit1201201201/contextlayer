"""Seed a working lake: registry, two sources, meaning, edges.

Idempotent. Builds the graph the way the product builds it — through the
concept-write service and the edge vocabulary, not by inserting rows — so that
what the tests exercise is the real write path rather than a fixture-shaped
shortcut.

Usage::

    python scripts/seed_lake.py            # seed
    python scripts/seed_lake.py --reset    # supersede everything first
"""
from __future__ import annotations

import argparse
import json
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import text as sqltext

CORE_ROOT = Path(__file__).resolve().parents[1]
if str(CORE_ROOT) not in sys.path:
    sys.path.insert(0, str(CORE_ROOT))

from app import ledger  # noqa: E402
from app.db.session import Principal, request_session  # noqa: E402
from app.graph.registry_seed import (  # noqa: E402
    BUILTIN_EDGE_TYPES,
    BUILTIN_NODE_TYPES,
    CERTIFICATION_MONTHS,
)
from app.graph.repository import ConceptWrite, write_concept, write_edge  # noqa: E402
from tests.fixtures import hr_lake  # noqa: E402

ORG_ID = uuid.UUID("aaaaaaaa-0000-4000-8000-000000000001")
WORKSPACE_ID = uuid.UUID("aaaaaaaa-1111-4000-8000-000000000001")
LAKE_ID = uuid.UUID("aaaaaaaa-2222-4000-8000-000000000001")
STEWARD_ID = uuid.UUID("aaaaaaaa-3333-4000-8000-000000000001")

WORKDAY_CONN = uuid.UUID("aaaaaaaa-4444-4000-8000-000000000001")
PAYROLL_CONN = uuid.UUID("aaaaaaaa-4444-4000-8000-000000000002")


def _principal() -> Principal:
    return Principal(
        user_id=STEWARD_ID, org_id=ORG_ID,
        scope_paths=("org_a", "org_a.hr"), actor_kind="user",
    )


def seed_registry(scoped) -> dict[str, uuid.UUID]:
    """The governed type registry. Built-ins only; custom types need approval."""
    node_ids: dict[str, uuid.UUID] = {}

    for spec in BUILTIN_NODE_TYPES:
        existing = scoped.session.execute(
            sqltext("SELECT id FROM helix_node_type_registry WHERE key = :k"),
            {"k": spec["key"]},
        ).first()
        if existing:
            node_ids[spec["key"]] = existing.id
            continue

        nid = uuid.uuid4()
        scoped.session.execute(
            sqltext(
                """
                INSERT INTO helix_node_type_registry
                  (id, org_id, key, label, description, builtin,
                   required_frontmatter, template, version, data_class)
                VALUES (:id, :org, :k, :l, :d, true, CAST(:rf AS jsonb),
                        CAST(:tpl AS jsonb), 1, 'operational_metadata')
                """
            ),
            {
                "id": nid, "org": ORG_ID, "k": spec["key"], "l": spec["label"],
                "d": spec["description"],
                "rf": json.dumps(spec.get("required_frontmatter") or []),
                # A template so a new concept of this type opens pre-structured
                # rather than blank -- a blank form is where curation stalls.
                "tpl": json.dumps({"frontmatter": spec.get("required_frontmatter") or []}),
            },
        )
        node_ids[spec["key"]] = nid

        for c in spec.get("constraints", []):
            scoped.session.execute(
                sqltext(
                    """
                    INSERT INTO helix_type_constraints
                      (id, org_id, node_type_id, key, kind, spec, message, severity,
                       data_class)
                    VALUES (:id, :org, :nt, :k, :kind, CAST(:spec AS jsonb), :msg,
                            :sev, 'operational_metadata')
                    """
                ),
                {
                    "id": uuid.uuid4(), "org": ORG_ID, "nt": nid, "k": c["key"],
                    "kind": c["kind"], "spec": json.dumps(c["spec"]),
                    "msg": c["message"], "sev": c["severity"],
                },
            )

    for spec in BUILTIN_EDGE_TYPES:
        exists = scoped.session.execute(
            sqltext("SELECT 1 FROM helix_edge_type_registry WHERE key = :k"),
            {"k": spec["key"]},
        ).first()
        if exists:
            # Already registered, but possibly from a build that predates a
            # field. Backfilling the reverse reading is safe and idempotent:
            # it changes how the canvas LABELS an inbound arrow and asserts
            # nothing new about the graph. Skipping it would leave every lake
            # seeded before this release rendering half its edges unreadably.
            # Guarded in Python, not in SQL. `... AND :inv IS NOT NULL` reads
            # naturally and PostgreSQL rejects it: a bare parameter on its own
            # in `IS NOT NULL` has no inferable type, so the statement fails to
            # prepare with `could not determine data type of parameter $1`.
            if spec.get("inverse_label"):
                scoped.session.execute(
                    sqltext(
                        "UPDATE helix_edge_type_registry SET inverse_label = :inv "
                        " WHERE key = :k AND inverse_label IS NULL"
                    ),
                    {"k": spec["key"], "inv": spec["inverse_label"]},
                )
            continue
        scoped.session.execute(
            sqltext(
                """
                INSERT INTO helix_edge_type_registry
                  (id, org_id, key, family, label, description, builtin,
                   allowed_source_types, allowed_target_types, cardinality,
                   inferable, propose_only, inverse_label, data_class)
                VALUES (:id, :org, :k, :f, :l, :d, true,
                        CAST(:src AS jsonb), CAST(:tgt AS jsonb), :card,
                        :inf, :po, :inv, 'operational_metadata')
                """
            ),
            {
                "id": uuid.uuid4(), "org": ORG_ID, "k": spec["key"],
                "f": spec["family"], "l": spec["label"], "d": spec["description"],
                "src": json.dumps(spec["allowed_source_types"]) if spec["allowed_source_types"] else None,
                "tgt": json.dumps(spec["allowed_target_types"]) if spec["allowed_target_types"] else None,
                "card": spec["cardinality"], "inf": spec["inferable"],
                "po": spec["propose_only"], "inv": spec.get("inverse_label"),
            },
        )

    for node_type, months in CERTIFICATION_MONTHS.items():
        if node_type == "_default":
            continue
        scoped.session.execute(
            sqltext(
                """
                INSERT INTO helix_certification_policies
                  (id, org_id, node_type_key, months, data_class)
                VALUES (:id, :org, :k, :m, 'operational_metadata')
                ON CONFLICT (org_id, node_type_key) DO NOTHING
                """
            ),
            {"id": uuid.uuid4(), "org": ORG_ID, "k": node_type, "m": months},
        )

    return node_ids


def seed_lake_and_connections(scoped) -> None:
    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_lakes
              (id, org_id, workspace_id, key, name, description, scope_path,
               owner_user_id, steward_user_id, status, data_class)
            VALUES (:id, :org, :ws, 'hr-operations-india',
                    'HR Operations · India',
                    'Workday, the India payroll interface, and the HR policy library.',
                    text2ltree('org_a.hr.hr_operations_india'), :u, :u, 'active',
                    'operational_metadata')
            ON CONFLICT DO NOTHING
            """
        ),
        {"id": LAKE_ID, "org": ORG_ID, "ws": WORKSPACE_ID, "u": STEWARD_ID},
    )

    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_lake_retrieval_config
              (id, org_id, lake_id, seeder, token_budget, data_class)
            VALUES (:id, :org, :lake, 'lexical', 24000, 'operational_metadata')
            ON CONFLICT (org_id, lake_id) DO NOTHING
            """
        ),
        {"id": uuid.uuid4(), "org": ORG_ID, "lake": LAKE_ID},
    )

    for conn_id, name, kind in (
        (WORKDAY_CONN, "Workday", "workday"),
        (PAYROLL_CONN, "India Payroll", "postgres"),
    ):
        scoped.session.execute(
            sqltext(
                """
                INSERT INTO helix_connections
                  (id, org_id, workspace_id, key, name, connector_kind,
                   connector_version, capabilities, capture_tier,
                   permitted_operations, read_only_verified, status, data_class)
                VALUES (:id, :org, :ws, :key, :name, :kind, '1.0.0',
                        CAST(:caps AS jsonb), 'T4',
                        CAST('["select"]' AS jsonb), true, 'active',
                        'operational_metadata')
                ON CONFLICT DO NOTHING
                """
            ),
            {
                "id": conn_id, "org": ORG_ID, "ws": WORKSPACE_ID,
                "key": name.lower().replace(" ", "-"), "name": name, "kind": kind,
                "caps": json.dumps(
                    {"incremental": True, "change_feed": False,
                     # Declared honestly: a watermark poll cannot see deletions.
                     "deletes_detectable": False, "schema_evolution": True}
                ),
            },
        )

    for conn_id, objects in ((WORKDAY_CONN, hr_lake.WORKDAY_OBJECTS),
                             (PAYROLL_CONN, hr_lake.PAYROLL_OBJECTS)):
        for obj in objects:
            scoped.session.execute(
                sqltext(
                    """
                    INSERT INTO helix_discovered_objects
                      (id, org_id, connection_id, object_kind, schema_name,
                       object_name, columns, declared_foreign_keys,
                       row_count_estimate, suggested_sensitivity, first_seen_at,
                       last_seen_at, data_class)
                    VALUES (:id, :org, :c, :kind, :schema, :name,
                            CAST(:cols AS jsonb), CAST(:fks AS jsonb), :rows,
                            :sens, now(), now(), 'operational_metadata')
                    ON CONFLICT (org_id, connection_id, schema_name, object_name)
                    DO NOTHING
                    """
                ),
                {
                    "id": uuid.uuid4(), "org": ORG_ID, "c": conn_id,
                    "kind": obj["object_kind"], "schema": obj["schema_name"],
                    "name": obj["object_name"], "cols": json.dumps(obj["columns"]),
                    "fks": json.dumps(obj["declared_foreign_keys"]),
                    "rows": obj["row_count_estimate"],
                    # Suggested at discover time from column names, surfaced for
                    # steward confirmation rather than applied silently.
                    "sens": _suggest_sensitivity(obj),
                },
            )


def _suggest_sensitivity(obj) -> str | None:
    from app.connect.spi import DiscoveredObject, classify_columns

    level, _ = classify_columns(
        DiscoveredObject(
            object_kind=obj["object_kind"], object_name=obj["object_name"],
            columns=obj["columns"],
        )
    )
    return level


def seed_meaning(scoped, actor: ledger.Actor) -> dict[str, uuid.UUID]:
    """Glossary, rules, metrics, Skills — written through the real write path."""
    ids: dict[str, uuid.UUID] = {}

    for c in hr_lake.all_concepts():
        fm = dict(c.frontmatter)
        fm.setdefault(
            "generated",
            {"by": "process:seed", "at": datetime.now(timezone.utc).isoformat()},
        )
        # A steward verified these, so the derived tier is human-reviewed. The
        # `human:` prefix is load-bearing -- without it the tier drops to
        # machine-confirmed with no other change.
        fm.setdefault("verified", [{"by": "human:maya.sharma@pwc.test",
                                    "at": datetime.now(timezone.utc).isoformat()}])

        ids[c.path] = write_concept(
            scoped, lake_id=LAKE_ID,
            spec=ConceptWrite(
                path=c.path, node_type=c.node_type, title=c.title,
                description=c.description, body_md=c.body,
                namespace=c.namespace, lifecycle=c.lifecycle,
                sensitivity=c.sensitivity, owner_user_id=STEWARD_ID,
                steward_user_id=STEWARD_ID, frontmatter=fm,
                not_definitions=c.not_definitions or None,
                effective_from=c.effective_from, effective_to=c.effective_to,
            ),
            actor=actor, reason="fixture seed",
        )

    return ids


def seed_edges(scoped, ids: dict[str, uuid.UUID], actor: ledger.Actor) -> int:
    written = 0
    for src, tgt, edge_type in hr_lake.SEED_EDGES:
        if src in ids and tgt in ids:
            try:
                write_edge(
                    scoped, lake_id=LAKE_ID, from_id=ids[src], to_id=ids[tgt],
                    edge_type=edge_type, actor=actor,
                )
                written += 1
            except Exception as exc:  # noqa: BLE001
                print(f"  ! {src} -{edge_type}-> {tgt}: {exc}")

    # Synonyms are approved edges. "churn" finds "attrition" BECAUSE a steward
    # approved that edge -- which is the auditability an embedding cannot offer.
    for term, target_path in hr_lake.SYNONYMS:
        if target_path not in ids:
            continue
        term_path = f"glossary/{term}"
        term_id = write_concept(
            scoped, lake_id=LAKE_ID,
            spec=ConceptWrite(
                path=term_path, node_type="Glossary Term", title=term.title(),
                description=f"Colloquial term. A steward approved it as a synonym.",
                lifecycle="active", owner_user_id=STEWARD_ID,
            ),
            actor=actor, reason="synonym seed",
        )
        try:
            write_edge(
                scoped, lake_id=LAKE_ID, from_id=term_id, to_id=ids[target_path],
                edge_type="synonym_of", actor=actor,
            )
            written += 1
        except Exception as exc:  # noqa: BLE001
            print(f"  ! synonym {term}: {exc}")

    return written


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--reset", action="store_true",
                    help="supersede existing concepts before seeding")
    args = ap.parse_args()

    principal = _principal()
    actor = ledger.Actor.user(STEWARD_ID)

    with request_session(principal) as scoped:
        if args.reset:
            # Supersede, never delete: DELETE is revoked, and that is the point.
            scoped.session.execute(
                sqltext(
                    "UPDATE helix_concepts SET recorded_to = now() "
                    "WHERE lake_id = :l AND recorded_to IS NULL"
                ),
                {"l": LAKE_ID},
            )
            print("· superseded existing concepts")

        print("· seeding type registry")
        seed_registry(scoped)

        print("· seeding lake and connections")
        seed_lake_and_connections(scoped)

        print("· seeding meaning")
        ids = seed_meaning(scoped, actor)
        print(f"  {len(ids)} concepts")

        print("· seeding edges")
        n = seed_edges(scoped, ids, actor)
        print(f"  {n} edges")

    print(f"\nLake ready: {LAKE_ID}")
    print(f"Org:        {ORG_ID}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
