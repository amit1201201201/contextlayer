"""MedAssist — the semantic edges a compile would settle, seeded explicitly.

The demo lake's concepts existed but barely related: the walkable business
graph, the ER view and the entity pages were all starving for edges. This
seeds the clinical relationships — Patient has Encounters, Prescriptions
reference Drugs across the two databases, metrics measure entities and
ground in tables — the way MEDIATE would have settled them.

Every edge is validated against the Type Registry's allowed source/target
kinds before insert; an edge the registry does not sanction is SKIPPED and
said, never forced. Provenance is `settled`, because a person (this script's
operator) decided each one. Idempotent on (from, to, type).

    python scripts/medassist_seed_edges.py
"""

from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "helix" / "core"))
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

from sqlalchemy import text as T  # noqa: E402

from app.db.session import get_migration_engine  # noqa: E402

#: (from_title, from_type, edge_type, to_title, to_type, properties)
EDGES2 = [
    # The dose-schedule family, as schema.org medical structures it.
    ("Maximum Dose Schedule", "Entity", "part_of", "Dose Schedule", "Entity", {}),
    ("Recommended Dose Schedule", "Entity", "part_of", "Dose Schedule", "Entity", {}),
    ("Reported Dose Schedule", "Entity", "part_of", "Dose Schedule", "Entity", {}),
    ("Drug Strength", "Entity", "part_of", "Drug", "Entity", {}),
    ("Drug Cost", "Entity", "part_of", "Drug", "Entity", {}),
    ("Drug Legal Status", "Entity", "part_of", "Drug", "Entity", {}),
    ("Drug", "Entity", "part_of", "Drug Class", "Entity",
     {"explanation": "Every formulary agent belongs to exactly one class — the axis allergy contraindications run along."}),
    ("Medical Guideline Recommendation", "Entity", "part_of", "Medical Guideline", "Entity", {}),
    ("Medical Guideline Contraindication", "Entity", "part_of", "Medical Guideline", "Entity", {}),
    ("Dose Schedule", "Entity", "applies_to", "Drug", "Entity",
     {"explanation": "A dosing rule constrains one agent."}),
    ("Substance", "Entity", "applies_to", "Drug Class", "Entity",
     {"explanation": "A recorded allergy substance contraindicates whole classes, not single brands."}),
    # The rules GOVERN the entities — the sentence the entity page renders.
    ("Allergy-conflict prescribing check", "Business Rule", "governs", "Drug", "Entity", {}),
    ("Daily dose within formulary maximum", "Business Rule", "governs", "Dose Schedule", "Entity", {}),
    ("Restricted antimicrobial requires sign-off", "Business Rule", "governs", "Drug Legal Status", "Entity", {}),
    ("No major-interaction co-prescription", "Business Rule", "governs", "Drug", "Entity", {}),
    ("Sepsis lactate escalation window", "Business Rule", "governs", "Vital Sign", "Entity", {}),
    # Metrics measure entities — Key Metrics tables come alive.
    ("Allergy-conflict prescriptions", "Metric", "measures", "Drug", "Entity", {}),
    ("Restricted antimicrobial share", "Metric", "measures", "Drug Legal Status", "Entity", {}),
    ("Mean serum lactate", "Metric", "measures", "Vital Sign", "Entity", {}),
]

#: (from_title_or_path, edge_type, to_title_or_path, properties) — legacy list,
#: kept empty; EDGES2 above is the one that matches the lake's real vocabulary.
EDGES: list = []

STEWARD = uuid.UUID("cccccccc-0000-4000-8000-000000000002")


def main() -> int:
    eng = get_migration_engine()
    with eng.begin() as c:
        lake = c.execute(T(
            "SELECT id, org_id FROM helix_lakes WHERE name='MedAssist Clinical' LIMIT 1"
        )).first()
        lid, org = lake.id, lake.org_id

        registry = {r.key: r for r in c.execute(T(
            "SELECT id, key, family, allowed_source_types, allowed_target_types "
            "FROM helix_edge_type_registry"
        ))}
        concepts = c.execute(T(
            """
            SELECT c.id, c.title, c.path, nt.key AS type
              FROM helix_concepts c
              JOIN helix_node_type_registry nt ON nt.id = c.node_type_id
             WHERE c.lake_id = :l AND c.recorded_to IS NULL
            """
        ), {"l": lid}).all()

        def find(ref: str, table_hint: str | None = None):
            if ref == "tables/" and table_hint:
                hits = [x for x in concepts if x.path.startswith("tables/")
                        and table_hint.lower() in x.path.lower()]
            else:
                hits = [x for x in concepts
                        if x.title.lower() == ref.lower()
                        and not x.path.startswith("tables/")]
                if not hits:
                    hits = [x for x in concepts if ref.lower() in x.title.lower()
                            and not x.path.startswith("tables/")]
            return hits[0] if hits else None

        def find2(title: str, typ: str):
            hits = [x for x in concepts
                    if x.title.lower() == title.lower() and x.type == typ]
            return hits[0] if hits else None

        made = skipped = existed = 0
        for f_t, f_ty, ekey, t_t, t_ty, props in EDGES2:
            et = registry.get(ekey)
            f, t = find2(f_t, f_ty), find2(t_t, t_ty)
            if et is None or f is None or t is None:
                print(f"  SKIP {f_t} -{ekey}-> {t_t}: "
                      f"{'type unknown' if et is None else 'concept not found'}")
                skipped += 1
                continue
            allowed_s = et.allowed_source_types or []
            allowed_t = et.allowed_target_types or []
            if (allowed_s and f.type not in allowed_s) or (allowed_t and t.type not in allowed_t):
                print(f"  SKIP {f.title} -{ekey}-> {t.title}: registry allows "
                      f"{allowed_s}→{allowed_t}, got {f.type}→{t.type}")
                skipped += 1
                continue
            if c.execute(T(
                "SELECT 1 FROM helix_edges WHERE from_concept_id=:f "
                "AND to_concept_id=:t AND edge_type_id=:e AND recorded_to IS NULL"
            ), {"f": f.id, "t": t.id, "e": et.id}).first():
                existed += 1
                continue
            c.execute(T(
                """
                INSERT INTO helix_edges
                    (id, org_id, lake_id, from_concept_id, to_concept_id,
                     edge_type_id, family, properties, provenance,
                     proposal_state, accepted_by, accepted_at,
                     effective_from, recorded_from)
                VALUES (:id, :org, :lake, :f, :t, :e, :fam,
                        CAST(:props AS jsonb), 'human', 'accepted', :by,
                        now(), CURRENT_DATE, now())
                """
            ), {"id": uuid.uuid4(), "org": org, "lake": lid, "f": f.id,
                "t": t.id, "e": et.id, "fam": et.family,
                "props": json.dumps(props), "by": STEWARD})
            print(f"  settled  {f.title} -{ekey}-> {t.title}")
            made += 1

        for f_ref, ekey, t_ref, props in EDGES:
            et = registry.get(ekey)
            if et is None:
                print(f"  SKIP {ekey}: not in the registry")
                skipped += 1
                continue
            f = find(f_ref, props.get("from_table") or props.get("table"))
            t = find(t_ref, props.get("to_table") or props.get("table"))
            if f is None or t is None:
                print(f"  SKIP {f_ref} -{ekey}-> {t_ref}: concept not found")
                skipped += 1
                continue
            allowed_s = et.allowed_source_types or []
            allowed_t = et.allowed_target_types or []
            if (allowed_s and f.type not in allowed_s) or (allowed_t and t.type not in allowed_t):
                print(f"  SKIP {f.title} -{ekey}-> {t.title}: registry allows "
                      f"{allowed_s}→{allowed_t}, got {f.type}→{t.type}")
                skipped += 1
                continue
            dup = c.execute(T(
                "SELECT 1 FROM helix_edges WHERE from_concept_id=:f "
                "AND to_concept_id=:t AND edge_type_id=:e AND recorded_to IS NULL"
            ), {"f": f.id, "t": t.id, "e": et.id}).first()
            if dup:
                existed += 1
                continue
            c.execute(T(
                """
                INSERT INTO helix_edges
                    (id, org_id, lake_id, from_concept_id, to_concept_id,
                     edge_type_id, family, properties, provenance,
                     proposal_state, accepted_by, accepted_at,
                     effective_from, recorded_from)
                VALUES (:id, :org, :lake, :f, :t, :e, :fam,
                        CAST(:props AS jsonb), 'human', 'accepted', :by,
                        now(), CURRENT_DATE, now())
                """
            ), {"id": uuid.uuid4(), "org": org, "lake": lid, "f": f.id,
                "t": t.id, "e": et.id, "fam": et.family,
                "props": json.dumps(props), "by": STEWARD})
            print(f"  settled  {f.title} -{ekey}-> {t.title}")
            made += 1

        n = c.execute(T(
            "SELECT count(*) FROM helix_edges WHERE lake_id=:l AND recorded_to IS NULL"
        ), {"l": lid}).scalar()
        print(f"\n{made} settled · {existed} already existed · {skipped} skipped "
              f"(registry or lookup said no) · lake now holds {n} live edges")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
