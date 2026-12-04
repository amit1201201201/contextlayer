"""The Helix core HTTP surface, mounted at ``/helix/api/v1``.

The prefix is served in full because nginx proxies ``location /helix/api/``
without rewriting the URI — so FastAPI must own the whole path or every route
404s behind the reverse proxy while working perfectly in development.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import text as sqltext
from fastapi import APIRouter, Body, Depends, Query
from pydantic import BaseModel, Field

from .. import ledger
from ..atlas import proposals as atlas_proposals
from ..atlas import queue as atlas_queue
from ..autopilot import governance, plan as plan_service, threads as thread_service
from ..db.session import Principal, TenantSession
from ..graph import api as graph_api
from ..graph import constraints as constraint_service
from ..graph import inference as inference_service
from ..graph.asof import coordinate_from_request
from ..learn import engine as learn_engine
from ..okf import trust
from ..retrieval import pipeline
from .deps import CapabilitiesClient, get_capabilities, get_principal, get_scoped, requires

router = APIRouter(prefix="/helix/api/v1")


def _actor(principal: Principal) -> ledger.Actor:
    return ledger.Actor.user(principal.user_id) if principal.user_id else ledger.Actor.process("api")


# --------------------------------------------------------------------------- #
#  Graph
# --------------------------------------------------------------------------- #
@router.get("/lakes/{lake_id}/graph/neighborhood", tags=["graph"])
def get_neighborhood(
    lake_id: uuid.UUID,
    seeds: list[uuid.UUID] = Query(default=[]),
    depth: int = Query(default=2, le=3, description="Capped at 3 for retrieval."),
    valid_at: date | None = None,
    recorded_at: datetime | None = None,
    product_version_id: uuid.UUID | None = None,
    #: Which meaning layer to walk. Omitted = the lake's SHARED layer only.
    #:
    #: This was missing, and it made the Business Graph on every concept drawer
    #: render empty for any product that owns its meaning layer: the concepts
    #: are real, their edges are real, but they carry a `product_id` and a walk
    #: that does not name the product cannot see them. The drawer showed
    #: "EDGES · 1" from a product-scoped query directly above a canvas drawing
    #: nothing, which is the two-screens-disagree failure this parameter exists
    #: to prevent. `graph_api.neighborhood` has always taken it — the gateway
    #: passes `grant.product_id` — only this route dropped it.
    product_id: uuid.UUID | None = None,
    #: `out` follows edges from the seed; `both` follows either end.
    #:
    #: A drawer asking "what relates to this concept" needs `both`, and did not
    #: have it: `measures`, `governs` and `sliced_by` all point AT a concept, so
    #: the canvas drew the two outbound edges of a six-edge concept and looked
    #: like a projection that had lost four of them.
    direction: str = Query(default="out", pattern="^(out|both)$"),
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    coord = coordinate_from_request(
        scoped, valid_at=valid_at, recorded_at=recorded_at,
        product_version_id=product_version_id,
    )
    result = graph_api.neighborhood(
        scoped, lake_id=lake_id, product_id=product_id,
        seeds=seeds, depth=depth, coord=coord, direction=direction,
    )
    return {
        "nodes": [
            {"id": str(n.id), "path": n.path, "title": n.title, "type": n.node_type,
             "sensitivity": n.sensitivity}
            for n in result.nodes
        ],
        "edges": [
            {"from": str(e.from_id), "edge_type": e.edge_type, "to": str(e.to_id),
             "family": e.family}
            for e in result.edges
        ],
        "truncated": result.truncated,
        "truncation_reason": result.truncation_reason,
        # Every response echoes the coordinate it resolved at, so a client can
        # PROVE which graph produced its answer rather than inferring it.
        "resolved_at": result.resolved_at,
        "hop_ms": result.hop_ms,
    }


@router.get("/lakes/{lake_id}/graph/impact", tags=["graph"])
def get_impact(
    lake_id: uuid.UUID,
    concept_ids: list[uuid.UUID] = Query(default=[]),
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Blast radius. **Deliberately unbounded** — see ``impacted_by``."""
    return graph_api.impacted_by(scoped, lake_id=lake_id, concept_ids=concept_ids)


@router.get("/lakes/{lake_id}/graph/paths", tags=["graph"])
def get_paths(
    lake_id: uuid.UUID,
    from_id: uuid.UUID,
    to_id: uuid.UUID,
    max_depth: int = 4,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    walks = graph_api.paths(
        scoped, lake_id=lake_id, from_id=from_id, to_id=to_id, max_depth=max_depth
    )
    return {"paths": walks, "count": len(walks)}


@router.get("/lakes/{lake_id}/constraints", tags=["graph"])
def get_constraints(
    lake_id: uuid.UUID, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    """Advisory here; the same list is what the gate would block."""
    return constraint_service.evaluate_lake(scoped, lake_id=lake_id, persist=False)


@router.post("/lakes/{lake_id}/inference:run", tags=["graph"], dependencies=[Depends(requires("compile.run"))])
def run_inference(
    lake_id: uuid.UUID,
    principal: Principal = Depends(get_principal),
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Propose-only, permanently. ``auto_applied`` is always 0."""
    return inference_service.propose_all(
        scoped, lake_id=lake_id, actor=_actor(principal)
    )


# --------------------------------------------------------------------------- #
#  Retrieval
# --------------------------------------------------------------------------- #
class RetrieveRequest(BaseModel):
    question: str
    depth: int = Field(default=2, le=3)
    valid_at: date | None = None
    recorded_at: datetime | None = None
    product_version_id: uuid.UUID | None = None
    #: WITHOUT THIS THE ROUTE COULD NOT SEE A PRODUCT'S OWN MEANING.
    #:
    #: `pipeline.retrieve` has always accepted a product, and this route never
    #: passed one — so the layer predicate resolved to `product_id IS NULL` and
    #: only the lake-shared layer was searched. A product that compiles its own
    #: meaning layer therefore matched NOTHING, and the endpoint reported "no
    #: concept matched this question, a coverage-gap item was raised" — which
    #: reads as an empty product rather than as a bug, and files a coverage gap
    #: against content that was there all along.
    #:
    #: The identical defect was found and fixed inside `gateway.modes.ask`; this
    #: is the second copy of the same omission, on the internal route.
    product_id: uuid.UUID | None = None


@router.post("/lakes/{lake_id}/retrieve", tags=["retrieval"], dependencies=[Depends(requires("lake.read"))])
def retrieve(
    lake_id: uuid.UUID,
    body: RetrieveRequest,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    coord = coordinate_from_request(
        scoped, valid_at=body.valid_at, recorded_at=body.recorded_at,
        product_version_id=body.product_version_id,
    )
    result = pipeline.retrieve(
        scoped, question=body.question, lake_id=lake_id, coord=coord,
        depth=body.depth, product_id=body.product_id,
    )
    return {
        "concepts": [
            {
                "path": i.node.path, "title": i.node.title, "type": i.node.node_type,
                "inclusion_reason": i.inclusion_reason,
                # Surfaced so a caller can SEE which material was mandatory.
                "pinned": i.is_pinned,
                "redacted": i.redacted,
            }
            for i in result.package.items
        ],
        "citation_path": result.package.citation_path,
        "resolved_at": result.package.resolved_at,
        "truncated": result.package.truncated,
        "pinned_count": result.package.pinned_count,
        "seeds": [
            {"concept_id": str(s.concept_id), "score": s.score, "why": s.why}
            for s in result.seeds
        ],
        "budget": result.budget_report(),
        "warnings": result.warnings,
    }


# --------------------------------------------------------------------------- #
#  Atlas
# --------------------------------------------------------------------------- #
@router.get("/atlas/queue", tags=["atlas"])
def get_queue(
    lake_id: uuid.UUID | None = None,
    assignee_id: uuid.UUID | None = None,
    state: str = "open",
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    return atlas_queue.inbox(
        scoped, lake_id=lake_id, assignee_id=assignee_id, state=state
    )


@router.get("/atlas/concepts/{lake_id}/load-bearing", tags=["atlas"])
def get_load_bearing(
    lake_id: uuid.UUID, path: str, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    """So the editor renders "Propose change" versus "Save" without guessing."""
    depending = atlas_proposals.is_load_bearing(
        scoped, lake_id=lake_id, concept_path=path
    )
    return {
        "load_bearing": bool(depending),
        "depended_on_by": depending,
        "explain": (
            "The edit does not change what Prod serves — the next promotion "
            "does. The gate is anticipatory: reviewing this now, while the diff "
            "is one concept, beats discovering it at release."
        ) if depending else None,
    }


class ProposalApproval(BaseModel):
    approver_id: uuid.UUID


@router.post("/atlas/proposals/{proposal_id}:approve", tags=["atlas"], dependencies=[Depends(requires("proposal.gate"))])
def approve_proposal(
    proposal_id: uuid.UUID,
    body: ProposalApproval,
    principal: Principal = Depends(get_principal),
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    return atlas_proposals.approve(
        scoped, proposal_id=proposal_id, approver_id=body.approver_id,
        actor=_actor(principal),
    )


# --------------------------------------------------------------------------- #
#  Autopilot
# --------------------------------------------------------------------------- #
class ThreadOpen(BaseModel):
    #: Optional. Derived from the lake when omitted — the workspace is a property
    #: of the lake, and asking the client for it only invited a wrong guess.
    workspace_id: uuid.UUID | None = None
    title: str | None = None
    if_absent: bool = True
    #: Which LAYER the conversation belongs to. NULL is the lake-shared thread.
    #:
    #: On the body rather than the path because this route is mounted under
    #: `/lakes/{lake_id}/...` and a product is not a path segment here. That is
    #: the same shape the audit rejected for `BriefPost` — the difference is
    #: that a brief can DERIVE its product from the thread it is posted to,
    #: whereas opening a thread is the moment the layer is chosen and there is
    #: nothing to derive it from.
    product_id: uuid.UUID | None = None


@router.get("/lakes/{lake_id}/autopilot/thread", tags=["autopilot"])
def get_thread(
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None = None,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """The lake's live thread, or `{thread: null}`. **Reads; never creates.**

    The counterpart POST is get-or-create, which cannot be called on mount: it
    would turn opening a tab into a write and would 403 for a reader. Without
    this route the Compose tab had no way to find the thread it had just been
    using, so switching tabs and back reported "No thread open on this lake"
    over a thread that was very much open.
    """
    return {
        "thread": thread_service.current_thread(
            scoped, lake_id=lake_id, product_id=product_id
        )
    }


@router.post("/lakes/{lake_id}/autopilot/thread", tags=["autopilot"])
def open_thread(
    lake_id: uuid.UUID,
    body: ThreadOpen,
    principal: Principal = Depends(get_principal),
    caps: CapabilitiesClient = Depends(get_capabilities),
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Idempotent. Capability comes from the **request principal**, every time."""
    acting = governance.resolve(principal, capabilities_client=caps)
    governance.check(acting, "open_thread")

    # The workspace is a property of the LAKE, not something a caller supplies.
    # Requiring it made every client guess, and a wrong guess produced a 422 with
    # no way to tell which field was wrong.
    workspace_id = body.workspace_id or scoped.session.execute(
        sqltext("SELECT workspace_id FROM helix_lakes WHERE id = :l"), {"l": lake_id}
    ).scalar_one_or_none()
    if workspace_id is None:
        raise not_found(message="No such lake.")

    return thread_service.open_thread(
        scoped, lake_id=lake_id, workspace_id=workspace_id,
        owner_user_id=principal.user_id, actor=_actor(principal),
        if_absent=body.if_absent, title=body.title,
        product_id=body.product_id,
    )


class BriefPost(BaseModel):
    prose: str
    uploaded_file_refs: list[dict[str, Any]] = Field(default_factory=list)


@router.post("/lakes/{lake_id}/autopilot/thread/{thread_id}/brief", tags=["autopilot"])
def post_brief(
    lake_id: uuid.UUID,
    thread_id: uuid.UUID,
    body: BriefPost,
    principal: Principal = Depends(get_principal),
    caps: CapabilitiesClient = Depends(get_capabilities),
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    acting = governance.resolve(principal, capabilities_client=caps)
    governance.check(acting, "post_brief")

    from ..autopilot.extract import extract_brief, slot_extractor

    return thread_service.post_brief(
        scoped, thread_id=thread_id, lake_id=lake_id, prose=body.prose,
        actor=_actor(principal), created_by=principal.user_id,
        # The model is bound HERE rather than inside the extractor, so the
        # extractor stays a pure function that a test can drive with no
        # database. Passing it at all is the fix for a real defect: every
        # caller previously took the `llm=None` default, which made the
        # gap-filling path unreachable and left the pattern set as the entire
        # extractor. A brief written in ordinary English extracted to nothing.
        extract=lambda prose: extract_brief(prose, llm=slot_extractor(scoped)),
        uploaded_file_refs=body.uploaded_file_refs,
    )


class MessagePost(BaseModel):
    prose: str
    #: The open question this answers, when the user clicked one rather than
    #: typing free-form. Carried so the reply lands ON the question in the plan
    #: instead of floating in a transcript somebody has to correlate by hand.
    answers_question: str | None = None


@router.post("/lakes/{lake_id}/autopilot/thread/{thread_id}/message", tags=["autopilot"], dependencies=[Depends(requires("compile.run"))])
def post_thread_message(
    lake_id: uuid.UUID,
    thread_id: uuid.UUID,
    body: MessagePost,
    principal: Principal = Depends(get_principal),
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Say something in the thread, and get an answer.

    **This route did not exist.** `api.postMessage` had been in the client
    calling it for some time with nothing serving it, so the Autopilot could
    ask an open question -- *"which column is the grain?"* -- and the person
    reading it had nowhere to reply. A conversation with no inbound half is a
    notification.

    The reply is a real model call through the `autopilot.chat` slot, given the
    thread so far. With no model bound it degrades to an acknowledgement that
    says so, rather than silence that reads as the message being lost.
    """
    from ..autopilot import threads as thread_service  # noqa: PLC0415
    from ..graph.induct import completer  # noqa: PLC0415

    user_msg = thread_service.post_message(
        scoped,
        thread_id=thread_id,
        role="user",
        content_md=body.prose,
        attachments={"answers_question": body.answers_question}
        if body.answers_question
        else None,
    )

    history = thread_service.read_messages(scoped, thread_id=thread_id)[-12:]
    transcript = "\n".join(
        f"{m['role']}: {m['content_md']}" for m in history if m.get("content_md")
    )

    reply_text: str
    answered_by = "acknowledgement"
    complete = completer(scoped, "autopilot.chat", fallback="")
    if complete is None:
        reply_text = (
            "Noted, and recorded on this thread. No model is bound to the "
            "`autopilot.chat` slot, so I cannot reason about it yet -- bind one "
            "in the Model catalogue and I will answer properly. Your answer is "
            "kept either way and the next plan revision will use it."
        )
    else:
        try:
            reply_text = complete(
                "You are the Helix Autopilot, helping a data steward compose a "
                "context product. Answer in at most three sentences, plainly.\n"
                "You may propose; you never apply. If the steward has answered an "
                "open question about a schema, confirm what you now understand and "
                "say it will be carried into the next plan revision.\n\n"
                f"Conversation so far:\n{transcript}\n\nassistant:"
            ).strip()
            answered_by = "autopilot.chat"
        except Exception as exc:  # noqa: BLE001
            reply_text = (
                f"Your message is recorded, but I could not reach the model: "
                f"{str(exc)[:160]}"
            )
            answered_by = "model_error"

    # `autopilot`, not `assistant`. The schema's CHECK spells the roles
    # ('user','autopilot','system','tool') and it is the right word here: the
    # ledger attributes these acts to the Autopilot on behalf of a human, and a
    # generic 'assistant' would lose that distinction at the storage layer.
    assistant_msg = thread_service.post_message(
        scoped, thread_id=thread_id, role="autopilot", content_md=reply_text
    )
    scoped.session.commit()
    # The service returns identity only ({id, role, seq}). The caller renders
    # both halves immediately, so the CONTENT has to come back too — without it
    # the screen appends two empty bubbles and the exchange looks lost until a
    # refetch.
    return {
        "posted": {**user_msg, "content_md": body.prose,
                   "attachments": {"answers_question": body.answers_question}
                   if body.answers_question else None},
        "reply": {**assistant_msg, "content_md": reply_text},
        "answered_by": answered_by,
    }


@router.get("/lakes/{lake_id}/autopilot/thread/{thread_id}/messages", tags=["autopilot"])
def get_messages(
    lake_id: uuid.UUID,
    thread_id: uuid.UUID,
    after_seq: int = 0,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    return {"messages": thread_service.read_messages(
        scoped, thread_id=thread_id, after_seq=after_seq
    )}


@router.get("/lakes/{lake_id}/autopilot/thread/{thread_id}/memory", tags=["autopilot"])
def get_memory(
    lake_id: uuid.UUID,
    thread_id: uuid.UUID,
    kind: str | None = None,
    as_of: datetime | None = None,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """``as_of`` makes *"what did we decide in August?"* answerable."""
    return {"memory": thread_service.resolve_memory(
        scoped, thread_id=thread_id, kind=kind, as_of=as_of
    )}


class PlanApproval(BaseModel):
    expected_version: int


class PlanStrike(BaseModel):
    """Remove proposed items before approving."""

    item_ids: list[uuid.UUID]
    #: Required. It lands in the new version's `will_not_do`, which is where a
    #: reader six months later looks to find out why a table was left out.
    reason: str = Field(min_length=3)
    expected_version: int


@router.post("/lakes/{lake_id}/autopilot/plan/{plan_id}:strike", tags=["autopilot"])
def strike_plan_items(
    lake_id: uuid.UUID,
    plan_id: uuid.UUID,
    body: PlanStrike,
    principal: Principal = Depends(get_principal),
    caps: CapabilitiesClient = Depends(get_capabilities),
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Strike items out — the control every plan item's rationale promises.

    Returns the **new** plan version. The struck items remain readable on the
    superseded one, because a plan is a record of what was decided and not only
    of what survived.
    """
    acting = governance.resolve(principal, capabilities_client=caps)
    governance.check(acting, "revise_plan", owns_resource=True)

    return plan_service.strike(
        scoped, plan_id=plan_id, lake_id=lake_id, item_ids=body.item_ids,
        reason=body.reason, expected_version=body.expected_version,
        actor=_actor(principal),
    )


@router.post("/lakes/{lake_id}/autopilot/plan/{plan_id}:approve", tags=["autopilot"])
def approve_plan(
    lake_id: uuid.UUID,
    plan_id: uuid.UUID,
    body: PlanApproval,
    principal: Principal = Depends(get_principal),
    caps: CapabilitiesClient = Depends(get_capabilities),
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Self-approval **succeeds** here — see ``plan.approve`` for why."""
    acting = governance.resolve(principal, capabilities_client=caps)
    governance.check(acting, "approve_plan", owns_resource=True)

    return plan_service.approve(
        scoped, plan_id=plan_id, approving_user_id=principal.user_id,
        expected_version=body.expected_version, actor=_actor(principal),
        lake_id=lake_id,
    )


@router.get("/lakes/{lake_id}/autopilot/plan/{plan_id}/diff", tags=["autopilot"])
def plan_diff(
    lake_id: uuid.UUID,
    plan_id: uuid.UUID,
    against: int,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Keyed on ``(kind, name)``, so a re-order does not read as a rewrite."""
    return plan_service.diff(scoped, plan_id=plan_id, against_version=against)


# --------------------------------------------------------------------------- #
#  Learn
# --------------------------------------------------------------------------- #
@router.get("/learn/health", tags=["learn"])
def learn_health(
    lake_id: uuid.UUID | None = None, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    """*"Of everything we shipped, what fraction measurably improved?"*"""
    return learn_engine.health(scoped, lake_id=lake_id)


# --------------------------------------------------------------------------- #
#  Ledger
# --------------------------------------------------------------------------- #
@router.get("/ledger/verify", tags=["ledger"])
def verify_ledger(
    limit: int | None = None, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    """Walk the hash chain. Reports **where** it broke, not just that it did."""
    return ledger.verify_chain(scoped, limit=limit)
