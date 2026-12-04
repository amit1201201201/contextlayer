"""
SHACL shapes — the constraints the editors already enforce, written down where
anyone can read them.

The Atlas editors refuse to save a Metric with no unit and a Business Rule with
no effective date. That knowledge currently lives in TypeScript, which means an
ontology team cannot audit it, a customer cannot extend it, and an import that
bypasses the UI bypasses it entirely.

Shapes fix all three: they are **data**, they are a **published standard**, and
they run on the **server**, so an RDF import and a form submission meet the same
wall.

Two engines, deliberately:

* **Native** — a small evaluator over the same shape data, always available, no
  RDF round trip. This is what runs on every save, because a form that waits for
  a graph projection is a form that feels broken.
* **pyshacl** — the reference implementation, run on demand over the Turtle
  projection. This is what an ontology team points at when they want to know
  whether our shapes are *really* SHACL or merely SHACL-shaped.

The native engine is checked against pyshacl by a test rather than trusted. Two
implementations of one rule drift, and the only question is whether you find out
from a test or from a customer.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from sqlalchemy import text as sqltext

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession

SH = "http://www.w3.org/ns/shacl#"

#: Shape paths the exporter deliberately emits under standard vocabulary.
#:
#: Not a workaround — using `skos:definition` for a definition is the RIGHT
#: choice for an interoperable projection, and the shapes naming
#: `helix:description` is what makes the two fail to meet. Recorded here so the
#: reference run can tell "exported under a better name" from "not exported",
#: which are different problems with different fixes.
_STANDARD_ALIASES: dict[str, tuple[str, ...]] = {
    "description": ("skos:definition", "rdfs:comment"),
    "title": ("rdfs:label", "skos:prefLabel"),
}

#: Severity, using SHACL's own vocabulary so an export is a real SHACL file.
#: Mapped onto the platform's three tiers: Violation blocks, Warning scores,
#: Info raises a queue item.
SEVERITY_TIER = {
    "Violation": "tier1_blocking",
    "Warning": "tier2_scoring",
    "Info": "tier3_review",
}


#: One shape per node type. Expressed as data because that is the entire point —
#: a customer adding a node type needs to add a shape, not a pull request.
#:
#: `min_length` on a description rather than merely `required`: a Metric whose
#: definition is "the metric" satisfies presence and communicates nothing, and
#: presence checks are how a catalogue fills with empty rows that look complete.
SHAPES: dict[str, list[dict[str, Any]]] = {
    "Metric": [
        {"path": "description", "min_length": 30, "severity": "Violation",
         "message": "A metric needs a definition long enough to settle a "
                    "borderline case — what it counts, and what it excludes."},
        {"path": "unit", "min_count": 1, "severity": "Warning",
         "message": "A metric without a unit is a number nobody can compare. "
                    "State it even if it is 'count' or 'percent'."},
        {"path": "grounded_in", "min_count": 1, "kind": "edge", "severity": "Warning",
         "message": "A metric grounded in nothing cannot be computed, only "
                    "quoted."},
    ],
    "Business Rule": [
        {"path": "description", "min_length": 40, "severity": "Violation",
         "message": "A rule needs its condition and its consequence in plain "
                    "language, or the reader has to guess which is which."},
        {"path": "effective_from", "min_count": 1, "severity": "Warning",
         "message": "A rule with no start date cannot be evaluated as at a "
                    "past date, so a historical decision cannot be defended."},
        {"path": "owner_user_id", "min_count": 1, "severity": "Info",
         "message": "A rule with no owner has nobody to ask when it is wrong."},
    ],
    "Glossary Term": [
        {"path": "description", "min_length": 20, "severity": "Violation",
         "message": "A glossary term is its definition. Without one there is "
                    "nothing to disagree with, which is worse than a wrong one."},
    ],
    "Entity": [
        {"path": "description", "min_length": 15, "severity": "Warning",
         "message": "An entity with no description is a table name wearing a "
                    "concept's clothes."},
    ],
    "Skill": [
        {"path": "description", "min_length": 40, "severity": "Violation",
         "message": "A Skill is a reasoning playbook. Without a body it is a "
                    "label."},
        {"path": "invokes", "min_count": 1, "kind": "edge", "severity": "Violation",
         "message": "A Skill must invoke at least one deterministic artifact. "
                    "Markdown carries the when and why; the bound artifact "
                    "carries the how — that split is what preserves the "
                    "no-LLM-math law."},
    ],
    "Document": [
        {"path": "grounded_in", "min_count": 0, "kind": "edge", "severity": "Info",
         "message": "A document nothing cites is retrievable but load-bearing "
                    "for nothing."},
    ],
}


@dataclass
class Violation:
    """One failed constraint, in a form a steward can act on."""

    concept_path: str
    concept_title: str
    node_type: str
    shape_path: str
    severity: str
    tier: str
    message: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "concept_path": self.concept_path, "concept_title": self.concept_title,
            "node_type": self.node_type, "shape_path": self.shape_path,
            "severity": self.severity, "tier": self.tier, "message": self.message,
        }


@dataclass
class ShapeReport:
    checked: int = 0
    violations: list[Violation] = field(default_factory=list)
    engine: str = "native"

    @property
    def blocking(self) -> list[Violation]:
        return [v for v in self.violations if v.severity == "Violation"]

    @property
    def ok(self) -> bool:
        return not self.blocking

    def as_dict(self) -> dict[str, Any]:
        by_sev: dict[str, int] = {}
        for v in self.violations:
            by_sev[v.severity] = by_sev.get(v.severity, 0) + 1
        return {
            "engine": self.engine, "concepts_checked": self.checked,
            "ok": self.ok, "counts": by_sev,
            "violations": [v.as_dict() for v in self.violations],
        }


# ---------------------------------------------------------------------------
#  The native engine — runs on every save
# ---------------------------------------------------------------------------
def validate(
    scoped: "TenantSession",
    *,
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None = None,
    limit: int = 2000,
) -> ShapeReport:
    """Check the concepts in THIS SCOPE against their node types' shapes.

    **Scoped, because a shape report is about an artifact somebody ships.**
    This validated every concept in the lake regardless of layer, so a
    product's report counted violations belonging to a sibling product — a
    steward could be blocked by, and unable to fix, a concept they cannot see.
    The overlay is the same one every other product-scoped read walks.
    """
    from .api import _layer_predicate  # noqa: PLC0415

    report = ShapeReport()
    layer_sql, layer_params = _layer_predicate(product_id, alias="c")

    rows = scoped.session.execute(
        sqltext(
            f"""
            SELECT c.id, c.path, c.title, c.description, c.frontmatter,
                   c.effective_from, c.owner_user_id, nt.key AS node_type,
                   (SELECT count(*) FROM helix_edges e
                     JOIN helix_edge_type_registry r
                       ON r.id = e.edge_type_id AND r.org_id = e.org_id
                    WHERE e.org_id = c.org_id AND e.from_concept_id = c.id
                      AND e.recorded_to IS NULL AND r.key = 'grounded_in') AS grounded_in,
                   -- `invokes`, and it must be `invokes`.
                   --
                   -- This counted `applies_to` and aliased the result
                   -- `invokes`. Both are real, distinct edge types in the
                   -- registry, so the Skill shape — "a Skill must invoke at
                   -- least one deterministic artifact", the rule that keeps
                   -- the no-LLM-math split honest — was reading a different
                   -- relationship entirely. A Skill bound to its artifact and
                   -- applying to nothing was reported as violating it; one
                   -- that applied to something and invoked nothing passed.
                   (SELECT count(*) FROM helix_edges e
                     JOIN helix_edge_type_registry r
                       ON r.id = e.edge_type_id AND r.org_id = e.org_id
                    WHERE e.org_id = c.org_id AND e.from_concept_id = c.id
                      AND e.recorded_to IS NULL AND r.key = 'invokes') AS invokes
              FROM helix_concepts c
              JOIN helix_node_type_registry nt
                ON nt.id = c.node_type_id AND nt.org_id = c.org_id
             WHERE c.org_id = :org AND c.lake_id = :lake AND c.recorded_to IS NULL
               AND {layer_sql}
             LIMIT :lim
            """
        ),
        {"org": scoped.org_id, "lake": lake_id, "lim": limit, **layer_params},
    ).all()

    for r in rows:
        report.checked += 1
        for shape in SHAPES.get(r.node_type, []):
            value = _read(r, shape)
            if _satisfied(value, shape):
                continue
            report.violations.append(Violation(
                concept_path=r.path, concept_title=r.title, node_type=r.node_type,
                shape_path=shape["path"], severity=shape["severity"],
                tier=SEVERITY_TIER[shape["severity"]], message=shape["message"],
            ))

    return report


def _read(row: Any, shape: dict[str, Any]) -> Any:
    """The value a shape constrains, from the column or the frontmatter."""
    path = shape["path"]
    if shape.get("kind") == "edge":
        return getattr(row, path, 0) or 0
    if hasattr(row, path):
        return getattr(row, path)
    return (row.frontmatter or {}).get(path)


def _satisfied(value: Any, shape: dict[str, Any]) -> bool:
    if shape.get("kind") == "edge":
        return int(value or 0) >= int(shape.get("min_count", 1))
    if "min_length" in shape:
        return bool(value) and len(str(value).strip()) >= shape["min_length"]
    if shape.get("min_count", 0) >= 1:
        return value is not None and str(value).strip() != ""
    return True


# ---------------------------------------------------------------------------
#  SHACL out — the shapes as a real SHACL file
# ---------------------------------------------------------------------------
def to_shacl() -> str:
    """The shapes as Turtle, so an ontology team can audit or extend them.

    This is what makes the claim checkable. Shapes that only exist as Python
    dicts are "SHACL-inspired"; shapes a reference implementation can execute
    are SHACL.
    """
    lines = [
        "@prefix sh:    <http://www.w3.org/ns/shacl#> .",
        "@prefix helix: <https://helix.pwc.com/ns/> .",
        "@prefix xsd:   <http://www.w3.org/2001/XMLSchema#> .",
        "",
    ]
    for node_type, shapes in SHAPES.items():
        slug = node_type.replace(" ", "")
        lines.append(f"helix:{slug}Shape a sh:NodeShape ;")
        lines.append(f"    sh:targetClass helix:{slug} ;")
        for i, shape in enumerate(shapes):
            end = ";" if i < len(shapes) - 1 else "."
            lines.append("    sh:property [")
            lines.append(f"        sh:path helix:{shape['path']} ;")
            if "min_length" in shape:
                lines.append(f"        sh:minLength {shape['min_length']} ;")
            if shape.get("min_count"):
                lines.append(f"        sh:minCount {shape['min_count']} ;")
            lines.append(f"        sh:severity sh:{shape['severity']} ;")
            msg = shape["message"].replace('"', '\\"')
            lines.append(f'        sh:message "{msg}" ;')
            lines.append(f"    ] {end}")
        lines.append("")
    return "\n".join(lines) + "\n"


def validate_with_pyshacl(
    scoped: "TenantSession", *, lake_id: uuid.UUID, product_id: uuid.UUID | None = None
) -> dict[str, Any]:
    """Run the reference implementation over the RDF projection.

    Slower and heavier than the native engine, and that is fine — this is the
    call an ontology team makes to check that our shapes are genuinely SHACL,
    not the call a form makes on save.
    """
    try:
        from pyshacl import validate as shacl_validate  # noqa: PLC0415
    except ImportError:
        return {"available": False,
                "note": "pyshacl is not installed; the native engine still runs."}

    from . import rdf_export  # noqa: PLC0415

    data_ttl, _ = rdf_export.to_turtle(
        scoped, lake_id=lake_id, product_id=product_id
    )
    conforms, _graph, text = shacl_validate(
        data_ttl, shacl_graph=to_shacl(),
        data_graph_format="turtle", shacl_graph_format="turtle",
        inference="rdfs", advanced=False, abort_on_first=False,
    )

    # WHICH SHAPE PATHS THE PROJECTION CANNOT CARRY.
    #
    # Measured against this lake: the native engine reported 0 violations while
    # pyshacl reported 5, all of them `A rule with no owner`. Both engines were
    # right. The rules DO have owners — the native engine reads the column — and
    # the RDF projection emits **no owner triple at all**, so a `sh:minCount 1`
    # on `helix:owner_user_id` is correctly unsatisfied in a graph that does not
    # contain the property.
    #
    # The shapes and the exporter disagree about vocabulary, and until they
    # agree the reference run reports a false violation for every constrained
    # property the export omits. Presenting those as findings would send an
    # ontology team to fix concepts that are not broken — so they are separated
    # out. **A property the projection does not carry has not failed; it was
    # never evaluated**, which is the same distinction this codebase draws
    # between `fail` and `errored` everywhere else.
    emitted = {m.group(1) for m in re.finditer(r"\bhelix:(\w+)\b", data_ttl)}
    constrained = {
        s["path"] for rules in SHAPES.values() for s in rules
        if s.get("kind") != "edge"
    }

    # A path may be exported under STANDARD vocabulary while the shape names the
    # platform's own. `description` is the live example: the projection emits
    # `skos:definition`, the shape declares `sh:path helix:description`, and
    # pyshacl matches on the predicate rather than on the meaning. Saying "the
    # export drops your descriptions" would be a false alarm about a property
    # that is right there under a better name — so the two cases are reported
    # separately, because they have different fixes: one is a rename, the other
    # is a missing triple.
    aliased = {
        p for p in constrained
        if p not in emitted and any(
            std in data_ttl for std in _STANDARD_ALIASES.get(p, ())
        )
    }
    absent = sorted(constrained - emitted - aliased)

    notes: list[str] = []
    if aliased:
        notes.append(
            f"{', '.join(sorted(aliased))} IS exported, under standard "
            f"vocabulary ({', '.join(sorted(a for p in aliased for a in _STANDARD_ALIASES.get(p, ())))}), "
            f"while the shape names helix:<name>. pyshacl matches predicates, "
            f"not meanings, so it reports these as missing. The fix is the "
            f"shape path or an owl:equivalentProperty, not the concept."
        )
    if absent:
        notes.append(
            f"{', '.join(absent)} is not in the projection at all, so every "
            f"shape constraining one reports a violation the native engine does "
            f"not — the property is absent from the graph, not from the concept."
        )

    return {
        "available": True,
        "conforms": bool(conforms),
        "report": text[:6000],
        # The caveat travels with the result rather than living in a comment.
        "not_evaluable": {"aliased": sorted(aliased), "absent": absent},
        "caveat": (
            " ".join(notes) + " Compare severities, not totals."
            if notes else
            "Every constrained property is present in the projection under the "
            "predicate its shape names, so the two engines are comparable."
        ),
    }
