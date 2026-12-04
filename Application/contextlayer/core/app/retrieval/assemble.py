"""Assembly and trimming — where constraint completeness is made structural.

**The firm rule.** Any governing rule attached to a concept in play is *always*
in the context, and is never ranked out for looking dissimilar to the question.
This is not a scoring preference. It is a structural guarantee, because the rule
that must veto an answer rarely shares vocabulary with the question:

> *"Never pause payroll runs without approval"* has no lexical or semantic
> overlap with *"can we hold this month's run while finance reconciles?"* —
> similarity search drops it every time, and the answer is confidently wrong.

**Implementation posture: attachment, not ranking.** Rules and Skills arrive
through a separate, unranked channel and are marked ``rank is None``. The
trimming loop below iterates ``rankable`` only and **has no code path that
reaches ``pinned``**. That is deliberate: a trimmer with an ``if pinned:
continue`` guard is one refactor away from dropping a rule, and the failure is
silent.

If the pinned set alone exceeds the budget, the request **fails** rather than
returning a partial package. A failed answer is recoverable; a confidently
ungoverned one is not.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Sequence

from ..errors import context_budget_exceeded
from ..graph.api import GraphEdge, GraphNode

#: Order matters for the model and must be deterministic for the test.
#: Governing rules first: a model reading rules before facts applies them; one
#: reading them after has already formed an answer.
ASSEMBLY_ORDER = [
    "Business Rule", "Anti-Pattern", "Skill", "Glossary Term", "Entity",
    "Metric", "Attested Computation", "Source Table", "Process",
    "Few-Shot Example", "Document",
]

#: Roughly four characters per token. Deliberately crude: the budget is a
#: guard-rail, and precision here would imply a guarantee the tokenizer does not
#: actually give us across models.
CHARS_PER_TOKEN = 4


@dataclass
class ContextItem:
    node: GraphNode
    body: str
    #: `None` on a pinned item. THE marker the trimmer keys on.
    rank: float | None
    inclusion_reason: str
    #: A masked rule becomes a stub: the model must know a governing rule exists
    #: even when it cannot read it, so the answer can say so rather than
    #: proceeding as though the rule were absent.
    redacted: bool = False

    @property
    def is_pinned(self) -> bool:
        return self.rank is None

    def estimated_tokens(self) -> int:
        return max(1, len(self.body) // CHARS_PER_TOKEN)


@dataclass
class ContextPackage:
    items: list[ContextItem]
    citation_path: list[dict[str, Any]] = field(default_factory=list)
    resolved_at: dict[str, Any] = field(default_factory=dict)
    truncated: bool = False
    trimmed_items: list[str] = field(default_factory=list)
    pinned_count: int = 0
    total_tokens: int = 0

    def to_prompt_context(self) -> str:
        parts: list[str] = []
        for item in self.items:
            header = f"## {item.node.title or item.node.path} ({item.node.node_type})"
            if item.is_pinned:
                # Marked in the prompt itself. A model that can see which
                # material is mandatory treats it differently from material that
                # merely scored well.
                header += "  [GOVERNING — always included]"
            if item.redacted:
                header += "  [REDACTED — you may not read this, but it exists]"
            parts.append(f"{header}\n{item.body}")
        return "\n\n".join(parts)


def assemble(
    *,
    walked: Sequence[GraphNode],
    pinned: Sequence[GraphNode],
    bodies: dict[uuid.UUID, str],
    edges: Sequence[GraphEdge],
    token_budget: int,
    resolved_at: dict[str, Any],
    masking: Any | None = None,
) -> ContextPackage:
    """Build the package, then trim **only what may be trimmed**.

    The partition happens first and the loop below never sees the pinned list.
    """
    pinned_ids = {n.id for n in pinned}

    pinned_items: list[ContextItem] = []
    rankable_items: list[ContextItem] = []

    for node in pinned:
        body = bodies.get(node.id, "")
        redacted = False
        if masking is not None and not masking.may_read(node):
            # A redaction STUB, not an omission: id, title and sensitivity
            # survive so the model knows a governing rule applies and the answer
            # can say it could not read it.
            body = (
                f"[Redacted — {node.sensitivity}. A governing rule applies here "
                f"that your grant does not permit reading. Its identity is "
                f"'{node.title or node.path}'.]"
            )
            redacted = True
        pinned_items.append(
            ContextItem(node=node, body=body, rank=None,
                        inclusion_reason="constraint_completeness", redacted=redacted)
        )

    for node in walked:
        if node.id in pinned_ids:
            continue
        rankable_items.append(
            ContextItem(
                node=node, body=bodies.get(node.id, ""),
                rank=node.rank if node.rank is not None else 0.0,
                inclusion_reason=node.inclusion_reason,
            )
        )

    pinned_tokens = sum(i.estimated_tokens() for i in pinned_items)

    if pinned_tokens > token_budget:
        # REFUSE. Never a partial package: dropping a governing rule to make
        # room is the exact failure this whole design exists to prevent, and
        # doing it quietly would be worse than failing loudly.
        raise context_budget_exceeded(
            details={
                "pinned_tokens": pinned_tokens,
                "token_budget": token_budget,
                "pinned_concepts": [
                    {"id": str(i.node.id), "path": i.node.path,
                     "title": i.node.title, "type": i.node.node_type}
                    for i in pinned_items
                ],
            }
        )

    _order(rankable_items)
    remaining = token_budget - pinned_tokens
    kept: list[ContextItem] = []
    trimmed: list[str] = []

    # THE TRIMMING LOOP. It iterates `rankable_items` and nothing else. There is
    # no branch here that could reach a pinned item, which is what makes the
    # guarantee structural rather than conditional.
    for item in rankable_items:
        cost = item.estimated_tokens()
        if cost <= remaining:
            kept.append(item)
            remaining -= cost
        else:
            trimmed.append(item.node.path)

    ordered = _order([*pinned_items, *kept])

    return ContextPackage(
        items=ordered,
        citation_path=[
            {"from": str(e.from_id), "edge_type": e.edge_type, "to": str(e.to_id)}
            for e in edges
        ],
        resolved_at=resolved_at,
        truncated=bool(trimmed),
        trimmed_items=trimmed,
        pinned_count=len(pinned_items),
        total_tokens=sum(i.estimated_tokens() for i in ordered),
    )


def _order(items: list[ContextItem]) -> list[ContextItem]:
    """Deterministic order. Governing material first.

    Determinism matters beyond tidiness: the constraint-completeness test
    compares packages, and an order that varies between runs makes every
    comparison unreliable.
    """
    def key(item: ContextItem) -> tuple:
        try:
            type_rank = ASSEMBLY_ORDER.index(item.node.node_type)
        except ValueError:
            type_rank = len(ASSEMBLY_ORDER)
        return (
            0 if item.is_pinned else 1,
            type_rank,
            -(item.rank or 0.0),
            item.node.path,
        )

    items.sort(key=key)
    return items


def assert_on_egress(package: ContextPackage, expected_pinned: Sequence[GraphNode]) -> None:
    """Recompute the mandatory set and raise if any member is missing.

    **This runs in production, not only in tests.** Every other protection here
    is a property of code that could be refactored; this is a check on the
    actual outgoing payload, and it is the last thing standing between a
    refactor and a confidently ungoverned answer.
    """
    present = {i.node.id for i in package.items}
    missing = [n for n in expected_pinned if n.id not in present]
    if missing:
        raise context_budget_exceeded(
            message=(
                "A governing rule attached to this question is absent from the "
                "outgoing context package. The answer was not sent."
            ),
            details={
                "missing": [
                    {"id": str(n.id), "path": n.path, "title": n.title} for n in missing
                ],
                "note": (
                    "This is the egress assertion, not a budget failure. It "
                    "means something removed a pinned concept after assembly."
                ),
            },
        )


def build_citation_paths(
    edges: Sequence[GraphEdge], nodes: Sequence[GraphNode]
) -> list[dict[str, Any]]:
    """Typed triples, resolved to titles.

    So a citation renders as *"Bonus → measures → Compensation Rule v2.1"*
    rather than four disconnected chips — which is the difference between an
    answer a reader can check and one they must take on trust.
    """
    by_id = {n.id: n for n in nodes}
    out: list[dict[str, Any]] = []
    for e in edges:
        src, tgt = by_id.get(e.from_id), by_id.get(e.to_id)
        if not src or not tgt:
            continue
        out.append(
            {
                "from": src.title or src.path,
                "from_id": str(src.id),
                "edge_type": e.edge_type,
                "to": tgt.title or tgt.path,
                "to_id": str(tgt.id),
                "render": f"{src.title or src.path} → {e.edge_type} → {tgt.title or tgt.path}",
            }
        )
    return out
