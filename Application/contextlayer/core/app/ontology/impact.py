"""What a change to shared meaning does to every product that inherits it.

A lake-shared concept is inherited by every product that has not forked it. So
editing one is not a local act: it can silently change what a released product
answers, and the person making the edit is usually not the person who owns the
product it reaches.

This is the report that makes that visible before the change ships. It is
assembled from mechanisms that already exist rather than measured again:

* `modules.dirty_set` — which layers moved, and what depends on them;
* `evaluate.gate_report` — whether each product can still answer its own
  questions;
* `shapes.validate` — whether its concepts still satisfy their node types;
* `helix_semantic_mappings` — which physical columns the affected concepts read.

**The verdict is advisory and says so.** Blocking a shared edit on a downstream
product's competency failure would let any product veto the lake, and the person
editing usually cannot fix the product that objects. What they can do is see it
first, which is the whole difference between a change that lands and one that is
discovered.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import text as sqltext

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession

#: Ordered least-to-most serious. A report over several products takes the
#: maximum, never the average — one product losing an answer is not softened by
#: three that are fine.
VERDICTS = ("unaffected", "review", "answers_lost")


def products_inheriting(
    scoped: "TenantSession", *, lake_id: uuid.UUID
) -> list[dict[str, Any]]:
    """Products that resolve the lake's shared layer.

    Every product in the lake inherits it — that is what shared means — so the
    list is not filtered by whether they have forked anything. A product that
    has forked one concept still inherits the rest.
    """
    return [
        {"id": r.id, "name": r.name}
        for r in scoped.session.execute(
            sqltext(
                "SELECT id, name FROM helix_context_products "
                " WHERE org_id = :org AND lake_id = :lake ORDER BY name"
            ),
            {"org": scoped.org_id, "lake": lake_id},
        ).all()
    ]


def for_product(
    scoped: "TenantSession",
    *,
    lake_id: uuid.UUID,
    product_id: uuid.UUID,
    changed_namespaces: list[str] | None = None,
) -> dict[str, Any]:
    """What the change means for ONE product. Assembled, not re-measured."""
    from ..compile import evaluate  # noqa: PLC0415
    from ..graph import shapes  # noqa: PLC0415

    findings: list[str] = []
    verdict = "unaffected"

    # 1 · Does it still answer its own questions?
    try:
        gate = evaluate.gate_report(scoped, lake_id=lake_id, product_id=product_id)
    except Exception as exc:  # noqa: BLE001
        gate = {"ran": False, "reason": f"{type(exc).__name__}: {exc}"}

    if gate.get("ran") and gate.get("failed"):
        verdict = "answers_lost"
        findings.extend(
            f"cannot answer: {f['question']}" for f in gate["failed"][:5]
        )
    elif not gate.get("ran"):
        # No questions is not "fine" — it is unmeasured, and reporting it as
        # unaffected would let a product with no tests look safest.
        findings.append(
            "no competency questions, so nothing verified this product still "
            "answers what it is for"
        )
        verdict = _worse(verdict, "review")

    # 2 · Do its concepts still satisfy their shapes?
    try:
        report = shapes.validate(scoped, lake_id=lake_id, product_id=product_id)
        blocking = [v for v in report.violations if v.severity == "Violation"]
        if blocking:
            verdict = _worse(verdict, "review")
            findings.extend(
                f"{v.concept_title}: {v.shape_path}" for v in blocking[:5]
            )
    except Exception as exc:  # noqa: BLE001
        findings.append(f"shape check could not run: {type(exc).__name__}")
        verdict = _worse(verdict, "review")

    # 3 · Which physical columns the affected concepts read.
    #
    # Through the mapping index rather than by name, so a rename between a
    # table and its concept does not hide the dependency — which is the defect
    # the blast-radius seed was rebuilt to fix.
    columns = _columns_touched(
        scoped, lake_id=lake_id, product_id=product_id,
        namespaces=changed_namespaces or [],
    )
    if columns:
        verdict = _worse(verdict, "review")

    return {
        "product_id": str(product_id),
        "verdict": verdict,
        "competency": {
            "ran": bool(gate.get("ran")),
            "passed": gate.get("passed", 0),
            "labelled": gate.get("labelled", 0),
            "failed": len(gate.get("failed") or []),
        },
        "columns_touched": columns[:20],
        "findings": findings[:10],
        # Said on every report, because a reader deciding whether to ship needs
        # to know the gate is not going to stop them.
        "advisory": (
            "Advisory. A downstream product cannot block a shared change — the "
            "person making it usually cannot fix the product that objects — but "
            "they can see it before it ships."
        ),
    }


def _worse(a: str, b: str) -> str:
    return a if VERDICTS.index(a) >= VERDICTS.index(b) else b


def _columns_touched(
    scoped: "TenantSession",
    *,
    lake_id: uuid.UUID,
    product_id: uuid.UUID,
    namespaces: list[str],
) -> list[str]:
    """Physical columns the changed namespaces' concepts read, in this product."""
    if not namespaces:
        return []

    return [
        f"{r.object_name}.{r.column_name}"
        for r in scoped.session.execute(
            sqltext(
                """
                SELECT DISTINCT m.object_name, m.column_name
                  FROM helix_semantic_mappings m
                  JOIN helix_concepts c
                    ON c.id = m.concept_id AND c.org_id = m.org_id
                   AND c.recorded_to IS NULL
                 WHERE m.org_id = :org AND m.lake_id = :lake
                   AND m.product_id IS NOT DISTINCT FROM :pid
                   AND m.state = 'active'
                   AND COALESCE(c.namespace, '') = ANY(:ns)
                 ORDER BY 1, 2
                """
            ),
            {"org": scoped.org_id, "lake": lake_id, "pid": product_id,
             "ns": namespaces},
        ).all()
    ]


def report(
    scoped: "TenantSession",
    *,
    lake_id: uuid.UUID,
    changed_namespaces: list[str] | None = None,
) -> dict[str, Any]:
    """The whole picture: every product that inherits, and one overall verdict.

    The overall verdict is the WORST across products. A change that costs one
    product an answer is not made acceptable by three products being fine, and
    an average would hide exactly the case the report exists to surface.
    """
    products = products_inheriting(scoped, lake_id=lake_id)
    per_product = [
        for_product(
            scoped, lake_id=lake_id, product_id=p["id"],
            changed_namespaces=changed_namespaces,
        )
        | {"product_name": p["name"]}
        for p in products
    ]

    overall = "unaffected"
    for r in per_product:
        overall = _worse(overall, r["verdict"])

    return {
        "lake_id": str(lake_id),
        "changed_namespaces": sorted(changed_namespaces or []),
        "products": per_product,
        "verdict": overall,
        "summary": (
            f"{len(per_product)} product(s) inherit this layer; "
            f"{sum(1 for r in per_product if r['verdict'] != 'unaffected')} "
            f"need a look."
        ),
    }
