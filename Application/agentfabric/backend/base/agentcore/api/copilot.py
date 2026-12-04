"""Agent Copilot — a context-aware build assistant embedded in the Agent Builder.

Additive and read-only with respect to the canvas: these endpoints resolve an
LLM from the model registry and return a chat reply grounded in the user's
current flow. Nothing here mutates a flow, creates an agent, or writes to any
other module's tables.

TWO ENDPOINTS, ONE RESOLVER. ``GET /copilot/models`` fills the picker and
``POST /copilot/chat`` runs the assistant, and both go through
``_allowed_llm_models()``. That is deliberate: if the picker and the runner
resolved visibility separately, a client could post any registry id it liked
and run a model the user was never offered. The chat endpoint re-checks the
id against the same allowed set rather than trusting the request body.
"""

from __future__ import annotations

import logging
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlmodel import select

from agentcore.api.utils import CurrentActiveUser, DbSession
from agentcore.services.database.models.model_registry.model import ModelRegistry

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/copilot", tags=["Copilot"])

# Bounds. The copilot is a side panel, not a document processor -- these keep a
# runaway client (or a very large canvas) from turning one request into a
# six-figure token bill.
MAX_HISTORY = 12  # last N turns kept
MAX_MESSAGE_CHARS = 8_000  # per message
MAX_NODES_IN_CONTEXT = 80  # nodes described to the model
MAX_EDGES_IN_CONTEXT = 120  # connections described to the model

# ---------------------------------------------------------------------------
# Platform knowledge — kept accurate to what THIS builder actually exposes, so
# the copilot gives grounded guidance instead of inventing components. When the
# palette or toolbar changes, change this text with it.
# ---------------------------------------------------------------------------
PLATFORM_KNOWLEDGE = """\
ABOUT THE PLATFORM
Agent Fabric is a visual platform for building, testing, publishing and governing AI
agents. An agent is built as a flow (a graph) on a drag-and-drop canvas in the Agent
Builder. A flow is a set of component nodes wired together; data travels along the
connections from inputs to outputs.

THE AGENT BUILDER — TOP TOOLBAR
- Back: return to the project / agents list.
- Undo / Redo, Zoom in / Zoom out: canvas controls.
- Templates: insert a prebuilt starter flow.
- Create Custom: build a reusable custom component.
- Save: persist the flow (auto-save may also be enabled; the toolbar shows the state).
- Playground: open a chat panel to run and test the agent interactively.
- Publish: deploy the agent and expose it (for example as an API endpoint).
- Teams: manage sharing and collaboration.

THE LEFT SIDEBAR — COMPONENT PALETTE (drag a component onto the canvas)
- Input / Output: Chat Input, Chat Output, Text Input, Text Output. The entry and exit
  points of a flow.
- Node: the core agent components — Agent, Supervisor Agent, Collaborative Agent,
  A2A Agents and A2A Client (agent-to-agent peer networks), Worker Node.
- MCP: MCP Connector — use tools from a registered Model Context Protocol server.
- Context Product: connect a governed Helix Context Product as a source.
- Models Catalog: Large Language Model (the LLM that powers an agent) and Embeddings
  Model (for vector search). Both read from the platform's Model Registry, so a model
  must be onboarded and visible to the user before it appears in the dropdown.
- Knowledge Bases: attach a managed knowledge base for retrieval.
- Vector DB: vector stores for RAG retrieval — Pinecone and Azure AI Search.
- Processing: data prep — Text Splitter (chunking), Parser, Prompt Template,
  Structured Output, Batch Run.
- Logic: control flow — If-Else, Condition, Loop, Run a Child Agent.
- Triggers: start a flow from an external event, for example File Trigger.
- Tools: capabilities an agent can call — Calculator, API Request, Database Connector,
  Talk to Data (NL->SQL), Data Visualizer, Web Search, Memory, Knowledge Base,
  Directory, Outlook Mail, SharePoint Documents, Smart Router.
- Guardrails: safety and compliance checks — NeMo Guardrails.
- Human in the Loop: Human Approval — pause for human review before a critical action.
- GraphRAG: knowledge-graph RAG — Graph Schema Config, Graph Entity Extractor, Graph
  Transformer, Entity Resolver, Neo4j Graph Store, Graph RAG Retriever.
- OCR: Document OCR Extractor — pull text out of scanned documents and images.
- Saved: components the user has saved for reuse.

HOW TO BUILD OR EDIT A FLOW
1. Open a palette category on the left and drag a component onto the canvas, or start
   from Templates.
2. Connect nodes by dragging from a node's output port (right side) to another node's
   input port (left side). Required inputs are marked with an asterisk (*).
3. Configure a node by editing the fields on the node card — pick a model on the Large
   Language Model node, set the system prompt on an Agent, choose an MCP server on the
   MCP Connector, and so on.
4. Test in the Playground, then Save and Publish.

COMMON TASKS
- "Add a model": open Models Catalog, drag a Large Language Model node onto the canvas,
  connect it to the Agent's language-model input, then pick the model in its dropdown.
- "Add knowledge / RAG": add a Vector DB node plus an Embeddings Model, prepare the
  documents with Parser and Text Splitter, and connect retrieval into the Agent.
- "Add a tool": open Tools, drag the tool onto the canvas, and connect it to the
  Agent's tools input.
- "Use an MCP server": open MCP, drag MCP Connector, and choose a registered server
  from its MCP Server dropdown. Servers are registered in the MCP registry first.
- "Require approval": add a Human Approval node from Human in the Loop before the
  action that needs sign-off.
"""


class ChatMessage(BaseModel):
    role: str  # "user" | "assistant"
    content: str


class FlowNodeSummary(BaseModel):
    id: str = ""
    name: str = ""
    type: str = ""


class FlowContext(BaseModel):
    agent_name: str = ""
    description: str = ""
    nodes: list[FlowNodeSummary] = []
    edges: list[str] = []  # human-readable "Source -> Target" strings


class CopilotChatRequest(BaseModel):
    messages: list[ChatMessage]
    model_id: str  # registry model id used to RUN the assistant
    flow: FlowContext = FlowContext()


class CopilotChatResponse(BaseModel):
    reply: str
    model_id: str
    model_display_name: str = ""


class CopilotModel(BaseModel):
    """One LLM the current user may run the copilot on."""

    id: str
    display_name: str
    provider: str = ""
    model_name: str = ""
    description: str | None = None


# ---------------------------------------------------------------------------
# Model resolution
# ---------------------------------------------------------------------------


async def _allowed_llm_models(
    session: DbSession, current_user: CurrentActiveUser
) -> list[tuple[ModelRegistry, dict]]:
    """Return the active Agent Fabric LLMs this user is allowed to run.

    Pairs each ORM row with the registry dict it came from, because the caller
    needs ``provider`` / ``model`` from the registry to build the chat model and
    the ORM row to apply visibility.

    Visibility is delegated to model_registry's own helpers rather than
    reimplemented -- the copilot picker must show exactly what the Model
    Catalogue would show this user, and two copies of that rule is one copy
    too many.
    """
    from agentcore.api.model_registry import _can_access_model, _get_scope_memberships
    from agentcore.services.model_service_client import fetch_registry_models_async

    rows = await fetch_registry_models_async(
        model_type="llm", active_only=True, products="agentfabric"
    )
    if not rows:
        return []

    by_id: dict[str, dict] = {}
    for raw in rows:
        raw_id = str(raw.get("id") or "").strip()
        if raw_id:
            by_id[raw_id] = raw

    model_ids: list[UUID] = []
    for raw_id in by_id:
        try:
            model_ids.append(UUID(raw_id))
        except ValueError:
            continue
    if not model_ids:
        return []

    db_rows = (
        await session.exec(select(ModelRegistry).where(ModelRegistry.id.in_(model_ids)))
    ).all()
    org_ids, dept_pairs = await _get_scope_memberships(session, current_user.id)

    allowed: list[tuple[ModelRegistry, dict]] = []
    for row in db_rows:
        if not row.is_active:
            continue
        if (row.model_type or "llm") != "llm":
            continue
        if not _can_access_model(row, current_user, org_ids, dept_pairs):
            continue
        raw = by_id.get(str(row.id))
        if raw is None:
            continue
        allowed.append((row, raw))

    allowed.sort(
        key=lambda pair: str(pair[0].display_name or pair[0].model_name or "").strip().lower()
    )
    return allowed


@router.get("/models", response_model=list[CopilotModel])
async def list_copilot_models(
    session: DbSession,
    current_user: CurrentActiveUser,
) -> list[CopilotModel]:
    """LLMs onboarded on the platform that this user may run the copilot on.

    Intentionally NOT gated on the model-catalogue permissions. Anyone who can
    open the Agent Builder needs a copilot model; administering the catalogue is
    a separate right. Visibility still applies -- the list is the user's own
    private, department and organization models, nothing wider.
    """
    try:
        allowed = await _allowed_llm_models(session, current_user)
    except Exception:
        logger.exception("Copilot model listing failed")
        raise HTTPException(
            status_code=502, detail="Could not load models for the copilot."
        ) from None

    return [
        CopilotModel(
            id=str(row.id),
            display_name=str(row.display_name or row.model_name or "Model"),
            provider=str(row.provider or ""),
            model_name=str(row.model_name or ""),
            description=row.description,
        )
        for row, _raw in allowed
    ]


# ---------------------------------------------------------------------------
# Prompt assembly
# ---------------------------------------------------------------------------


def _flow_block(flow: FlowContext) -> str:
    lines: list[str] = []
    lines.append(f"Agent name: {flow.agent_name or '(untitled)'}")
    if flow.description:
        lines.append(f"Description: {flow.description}")

    nodes = flow.nodes[:MAX_NODES_IN_CONTEXT]
    if nodes:
        lines.append(f"\nNodes on canvas ({len(flow.nodes)}):")
        for n in nodes:
            type_part = f" [{n.type}]" if n.type else ""
            lines.append(f"  - {n.name or n.id}{type_part}")
        if len(flow.nodes) > len(nodes):
            lines.append(f"  ... and {len(flow.nodes) - len(nodes)} more")
    else:
        lines.append("\nThe canvas is currently empty (no nodes added yet).")

    edges = flow.edges[:MAX_EDGES_IN_CONTEXT]
    if edges:
        lines.append("\nConnections:")
        for e in edges:
            lines.append(f"  - {e}")
        if len(flow.edges) > len(edges):
            lines.append(f"  ... and {len(flow.edges) - len(edges)} more")
    elif nodes:
        lines.append("\nNo connections yet — the nodes on the canvas are not wired together.")
    return "\n".join(lines)


def _build_messages(body: CopilotChatRequest):
    from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

    system = (
        "You are Agent Copilot, an expert assistant embedded inside the Agent Fabric "
        "visual agent builder. You help users design, connect, configure and debug the "
        "agent flows they build on the canvas, and answer questions about the platform.\n\n"
        "Use the PLATFORM KNOWLEDGE below as your source of truth about features and "
        "components — do not invent components, buttons or categories that are not "
        "listed. If you are unsure whether something exists, say so rather than "
        "guessing.\n\n"
        "=== PLATFORM KNOWLEDGE ===\n"
        f"{PLATFORM_KNOWLEDGE}\n"
        "=== END PLATFORM KNOWLEDGE ===\n\n"
        "GUIDELINES\n"
        "- Be concise and practical. Prefer short paragraphs and numbered steps.\n"
        "- Ground answers in the user's CURRENT FLOW below; reference their real node "
        "names.\n"
        "- To add a component, name the exact palette category to open, the component "
        "to drag, and which ports to connect.\n"
        "- If the canvas is empty, suggest a starting point or a matching template.\n"
        "- You guide the user; you cannot edit the canvas yourself.\n"
        "- If asked something unrelated to building agents, answer briefly and steer "
        "back.\n\n"
        "=== USER'S CURRENT FLOW ===\n" + _flow_block(body.flow)
    )

    out = [SystemMessage(content=system)]
    for m in body.messages[-MAX_HISTORY:]:
        content = (m.content or "").strip()[:MAX_MESSAGE_CHARS]
        if not content:
            continue
        out.append(
            AIMessage(content=content) if m.role == "assistant" else HumanMessage(content=content)
        )
    return out


async def _call_llm(body: CopilotChatRequest, row: ModelRegistry, raw: dict) -> str:
    from agentcore.services.model_service_client import (
        MicroserviceChatModel,
        _get_model_service_settings,
    )

    try:
        url, api_key = _get_model_service_settings()
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=f"Model service not configured: {e}") from e

    # The model service validates `provider` as a required enum, so a bare
    # registry_model_id with an empty provider comes back 422. Send both.
    provider = str(raw.get("provider") or row.provider or "")
    model = str(raw.get("model") or raw.get("model_name") or row.model_name or "")

    # NO `temperature` HERE, AND THAT IS THE POINT.
    #
    # It used to send 0.3, which 500'd against `claude-opus-5`: newer Anthropic
    # models reject the parameter outright ("`temperature` is deprecated for
    # this model"), the provider answers 400, and model-service re-raises it as
    # a 500 the copilot could only report verbatim.
    #
    # Omitting it is not "losing" the setting. model-service fills the field
    # from the model's registered `default_params` when the request leaves it
    # unset (services/model_service.py), so an operator who onboarded a model
    # WITH a temperature still gets it, and a model that refuses the parameter
    # is never sent one. This is what the Large Language Model canvas node
    # already does -- it passes None unless the user typed a value.
    llm = MicroserviceChatModel(
        service_url=url,
        service_api_key=api_key,
        provider=provider,
        model=model,
        registry_model_id=str(row.id),
    )
    result = await llm.ainvoke(_build_messages(body))
    return result.content if hasattr(result, "content") else str(result)


@router.post("/chat", response_model=CopilotChatResponse)
async def chat(
    body: CopilotChatRequest,
    session: DbSession,
    current_user: CurrentActiveUser,
) -> CopilotChatResponse:
    if not body.messages or not any((m.content or "").strip() for m in body.messages):
        raise HTTPException(status_code=400, detail="At least one message is required")

    model_id = (body.model_id or "").strip()
    if not model_id:
        raise HTTPException(status_code=400, detail="Select a model to run the copilot.")

    # Re-resolve against the same allowed set the picker was built from. The
    # request body is not trusted to name a model this user may run.
    allowed = await _allowed_llm_models(session, current_user)
    match = next((pair for pair in allowed if str(pair[0].id) == model_id), None)
    if match is None:
        raise HTTPException(
            status_code=400,
            detail="That model is not an active LLM available to you. Pick another model.",
        )
    row, raw = match

    try:
        reply = await _call_llm(body, row, raw)
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        logger.exception("Copilot chat LLM call failed")
        detail = f"Copilot could not generate a reply: {type(e).__name__}: {e}".strip()
        raise HTTPException(status_code=502, detail=detail[:500]) from e

    reply = (reply or "").strip()
    if not reply:
        reply = "I wasn't able to generate a response just now. Could you rephrase your question?"
    return CopilotChatResponse(
        reply=reply,
        model_id=str(row.id),
        model_display_name=str(row.display_name or row.model_name or ""),
    )
