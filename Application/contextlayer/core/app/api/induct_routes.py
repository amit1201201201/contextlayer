"""Induction — proposing meaning from the customer's own data.

The Ontology Hub answers *"where do I start?"*. This answers *"what does MY data
mean?"*, which is the question a catalogue of borrowed vocabularies cannot.

Two runs, and they degrade independently — which matters, because one is free.

* **From schemas** compares embeddings that already exist, so it costs **zero
  model calls** and works whether or not a model is bound. With no model, this
  is still a working feature rather than a disabled button.
* **From passages** asks a bound model which passages define which of a supplied
  list of concepts. If nothing is bound, that half reports itself unavailable
  and the schema half still runs.

Everything lands in the **existing** review queue as `ai_authored_verify`.
Nothing writes a concept or an edge.
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from ..db.session import Principal, TenantSession
from ..graph import induct
from .deps import get_principal, get_scoped, requires

router = APIRouter(prefix="/helix/api/v1", tags=["induction"])


class InductBody(BaseModel):
    #: Both by default. A steward running induction wants everything the data
    #: can tell them, and splitting it into two buttons makes the free half look
    #: like it costs something.
    from_schemas: bool = True
    from_passages: bool = True
    max_passages: int = Field(default=12, ge=1, le=60)
    max_concepts: int = Field(default=40, ge=1, le=120)
    #: Preview by default. An induction run that queues 60 items on first click
    #: teaches a team to ignore the queue permanently.
    dry_run: bool = True


@router.post("/lakes/{lake_id}/induct", dependencies=[Depends(requires("compile.run"))])
def run_induction(
    lake_id: uuid.UUID,
    body: InductBody,
    scoped: TenantSession = Depends(get_scoped),
    principal: Principal = Depends(get_principal),
) -> dict[str, Any]:
    """Propose links and definitions. Writes no concepts, ever."""
    proposals: list[induct.Proposal] = []
    notes: list[str] = []

    if body.from_schemas:
        found = induct.from_schemas(scoped, lake_id=lake_id)
        proposals.extend(found)
        notes.append(
            f"{len(found)} schema match(es), measured by cosine distance between "
            f"stored embeddings — no model was called."
        )

    if body.from_passages:
        complete = induct.completer(scoped)
        if complete is None:
            # Reported, never silent. A steward who sees only schema matches
            # must know whether the document half found nothing or never ran.
            notes.append(
                "Document induction did not run: no model is bound to the "
                "'graph.induct' slot. Bind one in the model catalogue."
            )
        else:
            try:
                found = induct.from_passages(
                    scoped, lake_id=lake_id, complete=complete,
                    max_passages=body.max_passages, max_concepts=body.max_concepts,
                )
                proposals.extend(found)
                notes.append(
                    f"{len(found)} document definition(s), each citing the page "
                    f"and heading that justified it."
                )
            except induct.ModelUnavailable as exc:
                notes.append(str(exc))

    result: dict[str, Any] = {
        "proposals": [p.as_dict() for p in proposals],
        "count": len(proposals),
        "notes": notes,
        "dry_run": body.dry_run,
        "concepts_written": 0,
    }

    if not body.dry_run and proposals:
        result.update(induct.enqueue(scoped, lake_id=lake_id, proposals=proposals))
    elif body.dry_run:
        result["queued"] = 0
        result["note"] = (
            f"Dry run — nothing was queued. {len(proposals)} proposal(s) would "
            f"be raised for review."
        )

    return result
