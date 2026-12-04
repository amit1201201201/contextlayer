"""Inference rules — the graph starts working for us, **explainably**.

No black-box graph ML anywhere in the trust path. Every rule is a traversal a
human can follow, and every output is a **proposed** edge or flag naming the
rule that produced it.

> **Propose-only is permanent, not a phase.** Explainability is the brand, and
> an inferred edge that goes live unasked is indistinguishable to a reader from
> one a human drew.

The database enforces this as well: an edge with ``provenance='inferred'``
cannot be ``accepted`` without a named ``accepted_by``, so a bug in this module
cannot make the graph assert something nobody agreed to.
"""
from __future__ import annotations

import re

import logging
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Iterable

from sqlalchemy import text as sqltext

from .. import ledger
from ..db.session import TenantSession

log = logging.getLogger("helix.graph.inference")


@dataclass
class Inference:
    """One proposed fact, with the rule that produced it."""

    rule: str
    kind: str
    subject_id: uuid.UUID
    object_id: uuid.UUID | None
    edge_type: str | None
    explanation: str
    confidence: float
    evidence: dict[str, Any]


RULES: dict[str, str] = {
    "R1_impact_propagation": "Traverse the grounding closure from a change event.",
    "R2_downstream_impact": "Traverse the consumption family to dashboards, agents, products.",
    "R3_sensitivity_inheritance": "A concept derived from pii grounding cannot be public.",
    "R4_contradiction": "Two active rules constrain the same entity incompatibly.",
    "R5_gap_detection": "Entity with no metrics; table with no coverage; rule with no owner.",
    "R6_rollup_consistency": "part_of hierarchies where child metrics should aggregate.",
    "R7_duplicate_candidates": "Two concepts of one type with near-identical definitions.",
}


def detect_contradictions(
    scoped: TenantSession, *, lake_id: uuid.UUID, product_id: uuid.UUID | None = None
) -> list[Inference]:
    """**R4** — the rule that catches Basic-versus-Gross before a dispute.

    Two active Business Rules that ``govern`` or ``constrain`` the same concept
    are candidates. The real-world case this exists for: a Leave Policy that
    encashes earned leave on **Basic** and an F&F Settlement SOP written two
    years earlier by a different team that computes it on **Gross**. That
    inconsistency exists in real companies and normally surfaces only when an
    exiting employee disputes their settlement.

    Here it lands in a reviewer's queue *before* anyone exits.
    """
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT a.id AS a_id, a.title AS a_title, a.body_md AS a_body,
                   b.id AS b_id, b.title AS b_title, b.body_md AS b_body,
                   t.id AS target_id, t.title AS target_title
            FROM helix_edges ea
            JOIN helix_edge_type_registry eta ON eta.id = ea.edge_type_id
            JOIN helix_concepts a ON a.id = ea.from_concept_id AND a.recorded_to IS NULL
            JOIN helix_concepts t ON t.id = ea.to_concept_id AND t.recorded_to IS NULL
            JOIN helix_edges eb ON eb.to_concept_id = ea.to_concept_id AND eb.id <> ea.id
            JOIN helix_edge_type_registry etb ON etb.id = eb.edge_type_id
            JOIN helix_concepts b ON b.id = eb.from_concept_id AND b.recorded_to IS NULL
            JOIN helix_node_type_registry nta ON nta.id = a.node_type_id
            JOIN helix_node_type_registry ntb ON ntb.id = b.node_type_id
            WHERE ea.lake_id = :lake
              AND ea.product_id IS NOT DISTINCT FROM :pid
              AND eta.key IN ('governs','constrains')
              AND etb.key IN ('governs','constrains')
              AND nta.key = 'Business Rule' AND ntb.key = 'Business Rule'
              AND a.lifecycle = 'active' AND b.lifecycle = 'active'
              AND a.id < b.id
              AND ea.recorded_to IS NULL AND eb.recorded_to IS NULL
            """
        ),
        {"lake": lake_id, "pid": product_id},
    ).all()

    # THE TENANT'S OWN OPPOSING TERMS.
    #
    # `_opposing_pairs` has always read `naming_conventions["opposing_terms"]`
    # off an ontology profile, and the comment above it asserts the value IS
    # read from `helix_ontology_profiles`. It was not, on any live path: the one
    # call site below passed no profile, so `_BUILTIN_OPPOSING` — a short
    # English list — was the only vocabulary that ever ran.
    #
    # A tenant whose two rules disagree on their OWN pair of terms got no
    # contradiction raised, and a comment telling the next reader that their
    # configuration applied.
    from ..ontology import active_profile  # noqa: PLC0415

    onto_profile = active_profile(scoped, lake_id=lake_id, product_id=product_id)

    out: list[Inference] = []
    for r in rows:
        conflict = _incompatible(r.a_body or "", r.b_body or "", profile=onto_profile)
        if not conflict:
            continue
        out.append(
            Inference(
                rule="R4_contradiction",
                kind="contradiction",
                subject_id=r.a_id,
                object_id=r.b_id,
                edge_type="contradicts",
                explanation=(
                    f"'{r.a_title}' and '{r.b_title}' both govern "
                    f"'{r.target_title}' but appear to disagree on {conflict}."
                ),
                confidence=0.6,
                evidence={
                    "shared_target": str(r.target_id),
                    "basis": conflict,
                    "note": (
                        "Detected from opposing terms in the two rule bodies. "
                        "A human decides whether this is a genuine conflict or "
                        "two rules that apply in different circumstances."
                    ),
                },
            )
        )
    return out


#: Opposing pairs that indicate two rules computing the same thing differently.
#:
#: **DOMAIN CONTENT, and therefore the customer's to declare.** This shipped as a
#: fixed list naming a salary base, a tax regime and an attrition convention —
#: which made a generic platform carry one industry's semantics, and gave the
#: next customer in a different industry nothing. A term that opposes another is
#: exactly the kind of knowledge a steward has and a product cannot.
#:
#: Read from `helix_ontology_profiles.naming_conventions["opposing_terms"]`:
#:
#:     [{"left": ["net"], "right": ["gross"], "label": "which base"}, ...]
#:
#: The built-ins below stay ONLY as the fallback when no profile declares any,
#: so existing lakes keep detecting what they detect today. A profile that
#: declares its own REPLACES them rather than adding to them: a customer who has
#: stated their vocabulary should not also inherit somebody else's.
_BUILTIN_OPPOSING = [
    ({"calendar day", "calendar days"}, {"working day", "working days"}, "day counting"),
]


def _opposing_pairs(profile=None):
    """The pairs this scope compares by. Profile first, built-ins otherwise."""
    declared = ((profile.naming_conventions if profile else None) or {}).get(
        "opposing_terms") or []
    pairs = []
    for d in declared:
        # A MALFORMED ENTRY IS SKIPPED, NOT RAISED.
        #
        # This called `d.get(...)` on whatever the list held. That was safe
        # while the only writer was a pack import; it stopped being safe the
        # moment a steward could author this field through the API, where
        # `[["net", "gross"]]` is an obvious and wrong first guess at the shape.
        # An AttributeError here does not fail validation — it fails
        # `detect_contradictions`, which is a background inference pass, so the
        # visible symptom is contradictions quietly no longer being found.
        if not isinstance(d, dict):
            log.warning(
                "ignoring a malformed opposing_terms entry (%s, expected an "
                "object with `left` and `right`)", type(d).__name__
            )
            continue
        left = {str(t).lower() for t in (d.get("left") or []) if str(t).strip()}
        right = {str(t).lower() for t in (d.get("right") or []) if str(t).strip()}
        if left and right:
            pairs.append((left, right, str(d.get("label") or "a stated distinction")))
    return pairs or _BUILTIN_OPPOSING


def _incompatible(a_body: str, b_body: str, profile=None) -> str | None:
    a, b = a_body.lower(), b_body.lower()
    for left, right, label in _opposing_pairs(profile):
        a_left = any(t in a for t in left)
        a_right = any(t in a for t in right)
        b_left = any(t in b for t in left)
        b_right = any(t in b for t in right)
        if (a_left and b_right and not a_right) or (a_right and b_left and not a_left):
            return label
    return None


def detect_gaps(
    scoped: TenantSession, *, lake_id: uuid.UUID, product_id: uuid.UUID | None = None
) -> list[Inference]:
    """**R5** — coverage gaps, as queue items rather than a dashboard number.

    A scorecard saying "grounding coverage 72%" is a complaint. The list of the
    28% is a tool.
    """
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT c.id, c.title, c.path, nt.key AS node_type,
                   c.owner_user_id,
                   (SELECT count(*) FROM helix_edges e
                    JOIN helix_edge_type_registry et ON et.id = e.edge_type_id
                    WHERE e.from_concept_id = c.id AND e.recorded_to IS NULL
                      AND et.key IN ('grounded_in','derived_from')) AS grounding,
                   (SELECT count(*) FROM helix_edges e
                    JOIN helix_edge_type_registry et ON et.id = e.edge_type_id
                    WHERE e.to_concept_id = c.id AND e.recorded_to IS NULL
                      AND et.key = 'measures') AS measured_by
            FROM helix_concepts c
            JOIN helix_node_type_registry nt ON nt.id = c.node_type_id
            WHERE c.lake_id = :lake AND c.recorded_to IS NULL
              AND c.lifecycle = 'active'
              AND c.product_id IS NOT DISTINCT FROM :pid
            """
        ),
        {"lake": lake_id, "pid": product_id},
    ).all()

    out: list[Inference] = []
    for r in rows:
        if r.node_type == "Entity" and r.measured_by == 0:
            out.append(_gap(r, "no metric measures this entity",
                            "Nothing quantifies it, so no question about it can be answered "
                            "with a number."))
        if r.node_type in ("Metric", "Business Rule") and r.grounding == 0:
            out.append(_gap(r, "no grounding",
                            "It cites nothing, so an answer using it cannot show its source."))
        if r.node_type == "Business Rule" and r.owner_user_id is None:
            out.append(_gap(r, "no owner",
                            "Nobody is accountable for keeping it correct."))
    return out


def _gap(row, basis: str, why: str) -> Inference:
    return Inference(
        rule="R5_gap_detection", kind="gap", subject_id=row.id, object_id=None,
        edge_type=None,
        explanation=f"'{row.title or row.path}' has {basis}. {why}",
        confidence=0.9,
        evidence={"basis": basis, "node_type": row.node_type},
    )


#: How alike two titles must be before a duplicate is worth a person's time.
#:
#: The same floor `reconcile._name_similarity` uses, and reused rather than
#: chosen again: two thresholds for one judgement drift, and a reviewer who sees
#: a pair here that reconciliation did not raise has no way to tell which is
#: right. `Grade` against `Pay Grade` scores 0.769; `Grade` against
#: `Time in grade` scores 0.625 and correctly stays out.
DUPLICATE_FLOOR = 0.72

#: Types where one thing under two names is a defect. NOT Business Rule: a
#: product carries hundreds of rules and near-identical titles are legitimate
#: among them — five pay bands with five different figures differ only in a
#: number, and "merging" them would delete the numbers.
DUPLICATE_TYPES = ("Entity", "Glossary Term", "Metric", "Attribute")


def detect_duplicate_candidates(
    scoped: TenantSession, *, lake_id: uuid.UUID, product_id: uuid.UUID | None = None
) -> list[Inference]:
    """**R7** — one thing modelled twice under two names.

    Declared in `RULES` since this module was written and never implemented:
    `propose_all` called two detectors and R7 was a string in a dict. So the
    reference product carried `Pay Grade` as an Entity and `Grade` as a Glossary
    Term, 0.769 alike, and nothing anywhere asked whether they were the same
    thing — which is the reviewer document's own worked example.

    Compared on the TITLE, not the definition the rule text describes. Two
    definitions of one concept are usually written differently — that is what
    makes them two concepts — while the names collide.

    ── EMBEDDING DISTANCE WAS TRIED AND IS WORSE. MEASURED. ─────────────────
    The obvious improvement is to confirm each pair by cosine distance. On the
    reference product it INVERTS the ranking: the true positive `Pay Grade` /
    `Grade` scores 0.640 while the false positive `Annual Leave` / `Casual
    Leave` scores 0.710, and `Maternity Leave` / `Paternity Leave` scores 0.689.
    Sibling values of one category are written alike and mean alike; that is
    what makes them siblings. Adding a vector floor would have dropped the pair
    this rule exists to find and kept the ones it should not. Recorded here so
    the next person does not spend an afternoon re-deriving it.

    ── WHAT DOES CARRY SIGNAL: crossing a node type ─────────────────────────
    Two Glossary Terms with similar names are usually two entries in one list —
    Maternity and Paternity, Annual and Casual. A Glossary Term and an ENTITY
    with similar names are usually one thing modelled twice, because the two
    halves of the pipeline named it independently. Both true positives on the
    reference product are cross-type; most false positives are not. Ranked
    rather than filtered: it is a prior, not a proof.

    ── AND WHY THIS DOES NOT DECIDE ─────────────────────────────────────────
    `Grade` / `Pay Grade` and `Payslip` / `Payslip Line` are structurally
    identical — one title contains the other plus a word — and the first is a
    duplicate while the second is a composition. No string or vector measure
    separates them, and this rule does not pretend to. It produces a short
    ranked list for a person; the dismissals are cheap and the queue is the
    product, not the verdict.
    """
    from difflib import SequenceMatcher

    rows = scoped.session.execute(
        sqltext(
            """
            SELECT c.id, c.title, c.path, nt.key AS node_type
              FROM helix_concepts c
              JOIN helix_node_type_registry nt ON nt.id = c.node_type_id
             WHERE c.lake_id = :lake
               AND c.recorded_to IS NULL
               AND c.lifecycle <> 'retired'
               -- CAST ON BOTH, and `CAST(... AS uuid)` rather than `::uuid`:
               -- SQLAlchemy's `text()` reads `:pid::uuid` as a parameter named
               -- `pid` followed by stray colons, and PostgreSQL infers a
               -- parameter's type from where it sits, so one cast and one bare
               -- reference deduces two types and refuses the statement.
               AND (CAST(:pid AS uuid) IS NULL OR c.product_id = CAST(:pid AS uuid))
               AND nt.key = ANY(:kinds)
             ORDER BY c.path
            """
        ),
        {"lake": lake_id, "pid": product_id, "kinds": list(DUPLICATE_TYPES)},
    ).all()

    def norm(s: str) -> str:
        return re.sub(r"[^a-z0-9]+", "", (s or "").lower())

    out: list[Inference] = []
    for i, left in enumerate(rows):
        for right in rows[i + 1:]:
            a, b = norm(left.title), norm(right.title)
            if not a or not b:
                continue
            score = SequenceMatcher(None, a, b).ratio()
            if score < DUPLICATE_FLOOR:
                continue

            # IDENTICAL ONCE NORMALISED is a different claim from "alike".
            # `Lines of Service` and `Line of Service` differ by a plural; there
            # is no reading on which they are two things.
            identical = a.rstrip("s") == b.rstrip("s")
            cross_type = left.node_type != right.node_type
            rank = score + (0.10 if cross_type else 0.0) + (0.20 if identical else 0.0)
            out.append(
                Inference(
                    rule="R7_duplicate_candidates",
                    kind="duplicate_candidate",
                    subject_id=left.id,
                    # NO EDGE. `same_as` would assert the merge this is asking
                    # about — the queue item is the question, and writing the
                    # answer alongside it would make the review a formality.
                    object_id=None,
                    edge_type=None,
                    explanation=(
                        f"“{left.title}” ({left.node_type}) and “{right.title}” "
                        f"({right.node_type}) may be one concept."
                    ),
                    confidence=round(min(rank, 0.99), 3),
                    evidence={
                        "left": {"path": left.path, "title": left.title,
                                 "node_type": left.node_type},
                        "right": {"path": right.path, "title": right.title,
                                  "node_type": right.node_type},
                        # The components, not just the total. A reviewer
                        # dismissing a pair should be able to see WHY it was
                        # raised, and a single blended number hides that the
                        # boost came from crossing a type rather than from the
                        # names being alike.
                        "title_similarity": round(score, 3),
                        "identical_normalised": identical,
                        "crosses_node_type": cross_type,
                    },
                )
            )
    return out


def propose_all(
    scoped: TenantSession,
    *,
    lake_id: uuid.UUID,
    actor: ledger.Actor,
    product_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Run the rules and write **proposals**. Nothing here goes live.

    Edge-shaped inferences become ``proposed`` edges naming their rule;
    flag-shaped ones become review-queue items. Both wait for a human.
    """
    from .repository import write_edge

    inferences = [
        *detect_contradictions(scoped, lake_id=lake_id, product_id=product_id),
        *detect_gaps(scoped, lake_id=lake_id, product_id=product_id),
        *detect_duplicate_candidates(scoped, lake_id=lake_id, product_id=product_id),
    ]

    edges_proposed = 0
    queue_items = 0

    for inf in inferences:
        if inf.edge_type and inf.object_id:
            write_edge(
                scoped, lake_id=lake_id, product_id=product_id,
                from_id=inf.subject_id, to_id=inf.object_id,
                edge_type=inf.edge_type, actor=actor,
                provenance="inferred",
                # Every inferred fact names the rule that produced it. Without
                # this an accepted edge is unexplainable a year later.
                inferred_by_rule=inf.rule,
                confidence=inf.confidence,
                properties={"explanation": inf.explanation, **inf.evidence},
            )
            edges_proposed += 1
        else:
            _enqueue(scoped, lake_id=lake_id, product_id=product_id, inference=inf)
            queue_items += 1

    ledger.write(
        scoped, event_type="inference.completed", actor=actor,
        subject_kind="lake", subject_id=lake_id, lake_id=lake_id,
        payload={"edges_proposed": edges_proposed, "queue_items": queue_items,
                 "rules": sorted({i.rule for i in inferences})},
    )

    return {
        "edges_proposed": edges_proposed,
        "queue_items": queue_items,
        "inferences": [
            {"rule": i.rule, "kind": i.kind, "explanation": i.explanation,
             "confidence": i.confidence}
            for i in inferences
        ],
        # Stated in the return value because it is the property the whole module
        # exists to preserve, and a caller should be able to assert it.
        "auto_applied": 0,
    }


def _enqueue(scoped, *, lake_id, product_id, inference: Inference) -> None:
    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_review_queue_items
              (id, org_id, lake_id, product_id, kind, dedupe_key, subject_kind,
               subject_id, title, summary, origin_signal, channel, evidence_refs,
               confidence, state, data_class)
            VALUES (:id, :org, :lake, :pid, 'inference', :dedupe, 'concept',
                    :sid, :title, :summary, 'contradiction', 'context_edit',
                    CAST(:ev AS jsonb), :conf, 'open', 'operational_metadata')
            ON CONFLICT DO NOTHING
            """
        ),
        {
            "id": uuid.uuid4(), "org": scoped.org_id, "lake": lake_id, "pid": product_id,
            "dedupe": f"{inference.rule}:{inference.subject_id}",
            "sid": inference.subject_id,
            "title": inference.explanation[:200],
            "summary": inference.explanation,
            "ev": __import__("json").dumps(inference.evidence, default=str),
            "conf": inference.confidence,
        },
    )
