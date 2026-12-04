"""The constraint layer — **advisory in the Lake, blocking at the gate**.

Constraints are properties of the *concept*; what is staged is *enforcement*.
The same rule set governs authoring gently and release strictly:

* **In the Lake: advisory.** Flagged, never blocked. Half-built concepts are
  normal while authoring, and a validator that refuses a save teaches people to
  work outside the editor — which loses far more than it protects.
* **At Test → Prod: blocking.** Violations are conformance-gate inputs. Nothing
  ungoverned reaches a consumer.

The same function evaluates both. A second implementation for "strict mode"
would drift from the first, and the drift would only surface at a release.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any, Iterable

from sqlalchemy import text as sqltext

from ..db.session import TenantSession

SEVERITY_ERROR = "error"
SEVERITY_WARNING = "warning"


@dataclass
class Violation:
    concept_id: uuid.UUID
    concept_path: str
    constraint_key: str
    message: str
    severity: str = SEVERITY_ERROR
    #: What the author should do, not just what is wrong. Validation that only
    #: states the problem is a complaint.
    remediation: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "concept_id": str(self.concept_id), "concept_path": self.concept_path,
            "constraint_key": self.constraint_key, "message": self.message,
            "severity": self.severity, "remediation": self.remediation,
        }


def evaluate_concept(
    scoped: TenantSession,
    *,
    lake_id: uuid.UUID,
    concept_id: uuid.UUID,
    product_id: uuid.UUID | None = None,
) -> list[Violation]:
    """Every constraint on one concept's type.

    Used both by validation-as-you-type in the Atlas editors and by the
    promotion gate, so a Creator sees at authoring time exactly what would block
    a release later — rather than discovering it at the gate, which is the
    experience the staged model exists to avoid.
    """
    row = scoped.session.execute(
        sqltext(
            """
            SELECT c.id, c.path, c.frontmatter, c.sensitivity, c.owner_user_id,
                   c.node_type_id, nt.key AS node_type
            FROM helix_concepts c
            JOIN helix_node_type_registry nt ON nt.id = c.node_type_id
            WHERE c.id = :id AND c.recorded_to IS NULL
            """
        ),
        {"id": concept_id},
    ).first()
    if row is None:
        return []

    constraints = scoped.session.execute(
        sqltext(
            """
            SELECT key, kind, spec, message, severity
            FROM helix_type_constraints WHERE node_type_id = :nt
            """
        ),
        {"nt": row.node_type_id},
    ).all()

    violations: list[Violation] = []
    for c in constraints:
        v = _check(scoped, lake_id=lake_id, concept=row, constraint=c, product_id=product_id)
        if v:
            violations.append(v)

    # Sensitivity inheritance is a constraint rather than a default: a concept
    # derived from pii grounding cannot be public without a RECORDED steward
    # override naming an actor. Making it a default would let it happen quietly.
    inherited = _sensitivity_inheritance(scoped, lake_id=lake_id, concept=row)
    if inherited:
        violations.append(inherited)

    return violations


def _check(scoped, *, lake_id, concept, constraint, product_id) -> Violation | None:
    spec = constraint.spec or {}
    kind = constraint.kind

    if kind == "required_edge":
        edge = spec.get("edge")
        direction = spec.get("direction", "out")
        minimum = int(spec.get("min", 1))
        column = "from_concept_id" if direction == "out" else "to_concept_id"

        count = scoped.session.execute(
            sqltext(
                f"""
                SELECT count(*) FROM helix_edges e
                JOIN helix_edge_type_registry et ON et.id = e.edge_type_id
                WHERE e.{column} = :cid AND et.key = :edge
                  AND e.recorded_to IS NULL AND e.proposal_state = 'accepted'
                """
            ),
            {"cid": concept.id, "edge": edge},
        ).scalar_one()

        if count < minimum:
            return Violation(
                concept.id, concept.path, constraint.key, constraint.message,
                constraint.severity,
                remediation=(
                    f"Add {minimum - count} more `{edge}` "
                    f"{'outgoing' if direction == 'out' else 'incoming'} edge(s)."
                ),
            )
        return None

    if kind == "required_frontmatter":
        fm = concept.frontmatter or {}
        missing = [f for f in (spec.get("fields") or []) if not fm.get(f)]
        # `owner` lives in a column as well as frontmatter; a concept with a
        # column owner satisfies the rule regardless of what frontmatter says.
        if "owner" in missing and concept.owner_user_id:
            missing.remove("owner")
        if missing:
            return Violation(
                concept.id, concept.path, constraint.key, constraint.message,
                constraint.severity,
                remediation=f"Set: {', '.join(missing)}.",
            )
        return None

    if kind == "value_predicate":
        fm = concept.frontmatter or {}
        field = spec.get("field")
        allowed = spec.get("in")
        value = fm.get(field)
        if allowed and value is not None and value not in allowed:
            return Violation(
                concept.id, concept.path, constraint.key, constraint.message,
                constraint.severity,
                remediation=f"`{field}` must be one of: {', '.join(map(str, allowed))}.",
            )
        return None

    return None


def _sensitivity_inheritance(scoped, *, lake_id, concept) -> Violation | None:
    if concept.sensitivity != "public":
        return None

    grounded_pii = scoped.session.execute(
        sqltext(
            """
            SELECT count(*) FROM helix_edges e
            JOIN helix_edge_type_registry et ON et.id = e.edge_type_id
            JOIN helix_concepts src ON src.id = e.to_concept_id AND src.recorded_to IS NULL
            WHERE e.from_concept_id = :cid AND et.key IN ('grounded_in','derived_from')
              AND e.recorded_to IS NULL AND e.proposal_state = 'accepted'
              AND src.sensitivity IN ('pii','confidential')
            """
        ),
        {"cid": concept.id},
    ).scalar_one()

    if not grounded_pii:
        return None

    override = scoped.session.execute(
        sqltext(
            """
            SELECT override_by FROM helix_constraint_violations
            WHERE concept_id = :cid AND constraint_key = 'sensitivity_inheritance'
              AND override_by IS NOT NULL
            """
        ),
        {"cid": concept.id},
    ).first()
    if override:
        return None

    return Violation(
        concept.id, concept.path, "sensitivity_inheritance",
        "This concept is public but derives from confidential or pii grounding.",
        SEVERITY_ERROR,
        remediation=(
            "Raise its sensitivity, or record a steward override naming who "
            "accepted the exposure and why."
        ),
    )


def evaluate_lake(
    scoped: TenantSession, *, lake_id: uuid.UUID, product_id: uuid.UUID | None = None,
    persist: bool = True,
) -> dict[str, Any]:
    """Every active concept in a lake. The gate's input.

    Only ``active`` concepts are checked: a product version includes only active
    concepts, so **drafts must not fail coverage**. Blocking a release on a
    half-written draft nobody is shipping is exactly the noise that makes a gate
    get bypassed.
    """
    ids = scoped.session.execute(
        sqltext(
            """
            SELECT id FROM helix_concepts
            WHERE lake_id = :lake AND recorded_to IS NULL AND lifecycle = 'active'
              AND product_id IS NOT DISTINCT FROM :pid
            """
        ),
        {"lake": lake_id, "pid": product_id},
    ).scalars().all()

    all_violations: list[Violation] = []
    for cid in ids:
        all_violations.extend(
            evaluate_concept(scoped, lake_id=lake_id, concept_id=cid, product_id=product_id)
        )

    if persist:
        scoped.session.execute(
            sqltext(
                "UPDATE helix_constraint_violations SET resolved_at = now() "
                "WHERE lake_id = :lake AND resolved_at IS NULL"
            ),
            {"lake": lake_id},
        )
        for v in all_violations:
            scoped.session.execute(
                sqltext(
                    """
                    INSERT INTO helix_constraint_violations
                      (id, org_id, lake_id, product_id, concept_id, constraint_key,
                       message, severity, data_class)
                    VALUES (:id, :org, :lake, :pid, :cid, :key, :msg, :sev,
                            'operational_metadata')
                    """
                ),
                {
                    "id": uuid.uuid4(), "org": scoped.org_id, "lake": lake_id,
                    "pid": product_id, "cid": v.concept_id, "key": v.constraint_key,
                    "msg": v.message, "sev": v.severity,
                },
            )

    errors = [v for v in all_violations if v.severity == SEVERITY_ERROR]
    return {
        "lake_id": str(lake_id),
        "checked": len(ids),
        "violations": [v.as_dict() for v in all_violations],
        "error_count": len(errors),
        "warning_count": len(all_violations) - len(errors),
        # The same list, read two ways. In the Lake this is information; at the
        # gate it is a refusal -- and the report a steward sees matches exactly
        # what the gate would block, so nothing is discovered at release.
        "advisory_in_lake": True,
        "would_block_promotion": len(errors) > 0,
    }
