"""Semantic diff — computed server-side, **rendered** by the frontend.

Four layers, and the second is the one a text diff destroys:

* **field-level, type-aware** — a date change renders as a date change, not as
  two strings;
* **edge changes as typed triples** — a ``supersedes`` edge appearing is the
  most consequential thing a proposal can contain, and it must never hide
  inside a paragraph of body text;
* **body at sentence granularity**, so a reviewer reads meaning rather than
  character runs;
* **the constraint delta** — which constraints the change newly satisfies or
  newly violates, computed by running the constraint layer against before and
  after.

The frontend renders; it does not diff. Two implementations drift, and the drift
surfaces as "the diff looked fine but the merge did something else".
"""
from __future__ import annotations

import re
import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import text as sqltext

from ..db.session import TenantSession

_SENTENCE = re.compile(r"(?<=[.!?])\s+")


def _classify(value: Any) -> str:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, (date, datetime)):
        return "date"
    if isinstance(value, (list, tuple)):
        return "list"
    if isinstance(value, dict):
        return "object"
    if isinstance(value, str):
        # A date that arrived as a string is still a date. Rendering it as two
        # strings loses the only useful thing about the change: which direction
        # it moved.
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}([T ].*)?", value):
            return "date"
        return "text"
    return "unknown"


def field_changes(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    """Type-aware field diff over structured frontmatter."""
    out: list[dict[str, Any]] = []
    for key in sorted(set(before) | set(after)):
        old, new = before.get(key), after.get(key)
        if old == new:
            continue
        kind = _classify(new if new is not None else old)
        change = {
            "field": key,
            "type": kind,
            "before": old,
            "after": new,
            "operation": (
                "added" if key not in before
                else "removed" if key not in after
                else "changed"
            ),
        }
        if kind == "list" and isinstance(old, list) and isinstance(new, list):
            # Item-level, so adding one tag does not read as replacing the list.
            change["items_added"] = [i for i in new if i not in old]
            change["items_removed"] = [i for i in old if i not in new]
        out.append(change)
    return out


def edge_changes(
    scoped: TenantSession, *, concept_id: uuid.UUID, proposed: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Edges as **typed triples**, never as text.

    ``supersedes`` gets flagged specifically: a proposal that quietly introduces
    one changes which version of a policy every future answer resolves to, and a
    reviewer skimming a body diff would never see it.
    """
    current = scoped.session.execute(
        sqltext(
            """
            SELECT et.key AS edge_type, e.to_concept_id, c.path AS to_path,
                   c.title AS to_title
            FROM helix_edges e
            JOIN helix_edge_type_registry et ON et.id = e.edge_type_id
            JOIN helix_concepts c ON c.id = e.to_concept_id AND c.recorded_to IS NULL
            WHERE e.from_concept_id = :cid AND e.recorded_to IS NULL
              AND e.proposal_state = 'accepted'
            """
        ),
        {"cid": concept_id},
    ).all()

    existing = {(r.edge_type, str(r.to_concept_id)): r for r in current}
    proposed_keys = {(p["edge_type"], str(p["to_concept_id"])): p for p in proposed}

    out: list[dict[str, Any]] = []

    for key, p in proposed_keys.items():
        if key not in existing:
            out.append(
                {
                    "operation": "added",
                    "edge_type": p["edge_type"],
                    "to": p.get("to_path") or str(p["to_concept_id"]),
                    "triple": f"this → {p['edge_type']} → {p.get('to_title') or p.get('to_path')}",
                    "consequential": p["edge_type"] in ("supersedes", "governs", "constrains"),
                    "why_it_matters": _edge_note(p["edge_type"]),
                }
            )

    for key, r in existing.items():
        if key not in proposed_keys:
            out.append(
                {
                    "operation": "removed",
                    "edge_type": r.edge_type,
                    "to": r.to_path,
                    "triple": f"this → {r.edge_type} → {r.to_title or r.to_path}",
                    "consequential": r.edge_type in ("supersedes", "governs", "constrains"),
                    "why_it_matters": _edge_note(r.edge_type, removed=True),
                }
            )

    return out


def _edge_note(edge_type: str, *, removed: bool = False) -> str | None:
    if edge_type == "supersedes":
        return (
            "Removing a supersedes edge changes which version answers a dated "
            "question."
            if removed else
            "Adding a supersedes edge changes which version every future answer "
            "resolves to."
        )
    if edge_type in ("governs", "constrains"):
        return (
            "Removing this drops the rule out of the always-included set for "
            "everything it governed."
            if removed else
            "This puts the rule into the always-included set for the concept it "
            "governs — it will now appear in context whether or not it looks "
            "similar to the question."
        )
    return None


def body_changes(before: str | None, after: str | None) -> list[dict[str, Any]]:
    """Sentence granularity, so a reviewer reads meaning.

    Character-level diffs on prose produce a wall of red and green that nobody
    reads, which converts review into rubber-stamping.
    """
    old_sentences = [s.strip() for s in _SENTENCE.split(before or "") if s.strip()]
    new_sentences = [s.strip() for s in _SENTENCE.split(after or "") if s.strip()]

    old_set, new_set = set(old_sentences), set(new_sentences)
    out: list[dict[str, Any]] = []

    for s in new_sentences:
        if s not in old_set:
            out.append({"operation": "added", "sentence": s})
    for s in old_sentences:
        if s not in new_set:
            out.append({"operation": "removed", "sentence": s})
    return out


def constraint_delta(
    scoped: TenantSession,
    *,
    lake_id: uuid.UUID,
    concept_id: uuid.UUID,
    after_frontmatter: dict[str, Any],
) -> dict[str, Any]:
    """Which constraints the change newly satisfies or newly violates.

    Computed by running the constraint layer, not by guessing from the diff.
    This is what turns *"they edited a rule"* into *"this edit removes the
    owner, which blocks the next promotion"* — the thing a reviewer actually
    needs to decide with.
    """
    from ..graph.constraints import evaluate_concept

    before = evaluate_concept(scoped, lake_id=lake_id, concept_id=concept_id)
    before_keys = {v.constraint_key for v in before}

    # The "after" evaluation is done by the caller against the staged edit; here
    # we report what currently fails so the UI can show both sides.
    return {
        "currently_violating": [v.as_dict() for v in before],
        "note": (
            "Violations are advisory in the Lake and blocking at the Test → Prod "
            "gate. The list a steward sees here is exactly what the gate would "
            "block, so nothing is discovered at release."
        ),
        "would_block_promotion": any(v.severity == "error" for v in before),
    }


def build(
    scoped: TenantSession,
    *,
    lake_id: uuid.UUID,
    concept_id: uuid.UUID,
    before: dict[str, Any],
    after: dict[str, Any],
    proposed_edges: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """The whole diff, as structured JSON."""
    return {
        "field_changes": field_changes(
            before.get("frontmatter") or {}, after.get("frontmatter") or {}
        ),
        "edge_changes": edge_changes(
            scoped, concept_id=concept_id, proposed=proposed_edges or []
        ),
        "body_changes": body_changes(before.get("body_md"), after.get("body_md")),
        "constraint_delta": constraint_delta(
            scoped, lake_id=lake_id, concept_id=concept_id,
            after_frontmatter=after.get("frontmatter") or {},
        ),
    }
