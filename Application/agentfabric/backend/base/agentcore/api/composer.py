"""Composer: turn a free-text request into a validated agent-flow SPEC.

THE LLM NEVER EMITS GRAPH JSON, AND THAT IS THE WHOLE DESIGN.

A model asked to write ReactFlow directly will invent node types, mis-shape the
`template` object and fabricate handle ids, and the canvas then loads a graph
that looks plausible and cannot run. So the model is given a much smaller job:
name components from a catalogue it is handed, and say which output feeds which
input. Everything structural -- node ids, the component definition, handle
encoding, positions -- is materialised afterwards from the platform's own
component registry, on the frontend, by the same code the canvas uses when a
person drags a node and joins two ports by hand.

This module is the second of the two gates:

  1. here: every ref, type, output name, input name and config key is checked
     against the catalogue the frontend sent. Anything unrecognised is DROPPED
     and reported in `warnings` -- never passed through, never guessed at.
  2. frontend (`utils/buildFlowFromSpec.ts`): every surviving edge must also
     pass the canvas's own `isValidConnection`, and `cleanEdges` runs last.

The failure mode is therefore a SMALLER flow, never a corrupt one. A request
that survives neither gate returns an error the user can act on rather than an
agent that breaks when opened.

Additive and isolated: nothing here writes to the database or mutates another
module. Creating the agent stays on the existing create path.
"""

from __future__ import annotations

import json
import logging
import re

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from agentcore.api.utils import CurrentActiveUser, DbSession

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/composer", tags=["Composer"])

# Bounds. A composed starter flow is a handful of nodes; these stop a runaway
# model (or a crafted request) from producing a canvas nobody can use and a
# prompt nobody wants to pay for.
MAX_PROMPT_CHARS = 4_000
MAX_CATALOG_ITEMS = 220
MAX_NODES = 25
MAX_EDGES = 40
MAX_CONFIG_KEYS = 12
MAX_CONFIG_VALUE_CHARS = 4_000
# Conversation memory. The catalogue already dominates the prompt, so history is
# kept deliberately short -- six turns is enough to refine a flow ("add a
# guardrail", "use Azure AI Search instead") without the transcript crowding out
# the component list the model actually has to choose from.
MAX_HISTORY_TURNS = 6
MAX_HISTORY_CHARS = 2_000


# ---------------------------------------------------------------------------
# Wire types
# ---------------------------------------------------------------------------


class CatalogComponent(BaseModel):
    """One component the frontend is willing to place on the canvas.

    Sent by the client from its own types store, so the catalogue is always the
    real registry for THAT deployment rather than a list hard-coded here that
    would drift the first time a component is added.
    """

    type: str
    display_name: str = ""
    description: str = ""
    category: str = ""
    outputs: list[str] = []
    inputs: list[str] = []


class ComposerTurn(BaseModel):
    """One earlier turn of this Composer session.

    An assistant turn carries a COMPACT RENDERING OF THE PLAN it produced, not
    prose. That is what makes "now add a guardrail" work: the model is looking
    at the graph it last proposed and can amend that graph, rather than
    redesigning one from the words alone.
    """

    role: str  # "user" | "assistant"
    content: str


class GenerateFlowRequest(BaseModel):
    prompt: str
    model_id: str
    components: list[CatalogComponent] = []
    history: list[ComposerTurn] = []


class SpecNode(BaseModel):
    ref: str
    type: str
    config: dict = Field(default_factory=dict)


class SpecEdge(BaseModel):
    from_ref: str
    from_output: str
    to_ref: str
    to_input: str


class GenerateFlowResponse(BaseModel):
    agent_name: str
    description: str = ""
    nodes: list[SpecNode] = []
    edges: list[SpecEdge] = []
    reasoning: str = ""
    # Everything the validator refused, in words a user can act on. Surfaced in
    # the preview so a dropped connection is visible BEFORE the agent exists.
    warnings: list[str] = []


# ---------------------------------------------------------------------------
# Prompt assembly
# ---------------------------------------------------------------------------


def _catalog_block(items: list[CatalogComponent]) -> str:
    lines: list[str] = []
    for it in items:
        desc = (it.description or "").strip().replace("\n", " ")
        if len(desc) > 160:
            desc = desc[:157] + "..."
        parts = [f'  - type="{it.type}"']
        if it.display_name:
            parts.append(f'name="{it.display_name}"')
        if it.outputs:
            parts.append("outputs=[" + ", ".join(it.outputs[:8]) + "]")
        if it.inputs:
            parts.append("inputs=[" + ", ".join(it.inputs[:12]) + "]")
        line = " | ".join(parts)
        if desc:
            line += f"\n      {desc}"
        lines.append(line)
    return "\n".join(lines)


def _build_messages(body: GenerateFlowRequest, catalog: list[CatalogComponent]):
    from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

    system = (
        "You design agent flows for the Agent Fabric visual builder. Given a user's "
        "request, you choose components from the AVAILABLE COMPONENTS catalogue and "
        "wire them together into a working graph.\n\n"
        "HARD RULES\n"
        '1. Every node "type" MUST be copied exactly from a type="..." in the '
        "catalogue. Never invent a type, never guess at capitalisation.\n"
        '2. Every edge "from_output" MUST be one of that component\'s listed outputs, '
        'and every "to_input" MUST be one of the TARGET component\'s listed inputs.\n'
        '3. Give each node a short unique "ref" (e.g. "chat_in", "llm", "agent"). '
        "Edges refer to nodes by ref.\n"
        "4. Data flows from a node's OUTPUT into another node's INPUT. Direction "
        "matters: from_ref/from_output is the source, to_ref/to_input is the target.\n"
        "5. Keep it minimal and runnable — usually 3 to 8 nodes. Prefer the smallest "
        "graph that satisfies the request.\n"
        "6. Most conversational flows start at a Chat Input and end at a Chat Output, "
        "and an agent needs a language model connected to it.\n"
        '7. "config" is optional and holds literal field values (e.g. a system prompt). '
        "Only use input names listed for that component. Omit it if unsure.\n"
        "8. Respond with STRICT JSON only — no markdown fences, no commentary.\n\n"
        "9. If earlier turns are present you are REFINING the flow you last "
        "proposed. Apply the user's change to it and return the COMPLETE updated "
        "flow — every node and edge that should exist, not just the additions. "
        "Reuse the refs you used before for nodes that have not changed.\n\n"
        "SCHEMA\n"
        '{"agent_name": "<= 6 words", "description": "one sentence", '
        '"nodes": [{"ref": "...", "type": "...", "config": {}}], '
        '"edges": [{"from_ref": "...", "from_output": "...", "to_ref": "...", '
        '"to_input": "..."}], "reasoning": "one or two sentences"}'
    )
    # The catalogue rides on the SYSTEM message rather than the final user turn,
    # so a multi-turn session states it once instead of once per turn.
    system += f"\n\n=== AVAILABLE COMPONENTS ({len(catalog)}) ===\n" + _catalog_block(
        catalog
    )

    out = [SystemMessage(content=system)]
    for turn in body.history[-MAX_HISTORY_TURNS:]:
        content = (turn.content or "").strip()[:MAX_HISTORY_CHARS]
        if not content:
            continue
        out.append(
            AIMessage(content=content)
            if turn.role == "assistant"
            else HumanMessage(content=content)
        )
    out.append(HumanMessage(content=body.prompt.strip()[:MAX_PROMPT_CHARS]))
    return out


def _parse_json(text: str) -> dict | None:
    """Recover a JSON object from a model reply.

    Models wrap JSON in fences and prose more often than not, so a plain
    json.loads on the raw reply is not a fair test of whether the model
    complied. Falls back to the outermost {...} block.
    """
    if not text:
        return None
    cleaned = text.strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        pass
    match = re.search(r"\{.*\}", cleaned, re.DOTALL)
    if match:
        try:
            parsed = json.loads(match.group(0))
            return parsed if isinstance(parsed, dict) else None
        except Exception:
            return None
    return None


# ---------------------------------------------------------------------------
# Validation — the first of the two gates
# ---------------------------------------------------------------------------


def _sanitize_config(
    raw: object, comp: CatalogComponent, ref: str, warnings: list[str]
) -> dict:
    """Keep only config keys the component actually declares."""
    if not isinstance(raw, dict):
        return {}
    allowed = set(comp.inputs)
    out: dict = {}
    for key, value in list(raw.items())[:MAX_CONFIG_KEYS]:
        if key not in allowed:
            warnings.append(f'Ignored unknown setting "{key}" on {comp.display_name or comp.type}.')
            continue
        if isinstance(value, str):
            value = value[:MAX_CONFIG_VALUE_CHARS]
        elif not isinstance(value, (int, float, bool, list, dict)) and value is not None:
            warnings.append(f'Ignored setting "{key}" — unsupported value type.')
            continue
        out[key] = value
    return out


def _validate_spec(
    parsed: dict, catalog: list[CatalogComponent]
) -> tuple[list[SpecNode], list[SpecEdge], list[str]]:
    """Drop everything that does not resolve against the catalogue.

    Returns (nodes, edges, warnings). Never raises on bad model output -- a
    malformed entry is a dropped entry, because a partial flow the user can see
    and fix beats a 500 that tells them nothing.
    """
    by_type = {c.type: c for c in catalog}
    warnings: list[str] = []

    raw_nodes = parsed.get("nodes")
    if not isinstance(raw_nodes, list):
        raw_nodes = []

    nodes: list[SpecNode] = []
    seen_refs: set[str] = set()
    for item in raw_nodes[:MAX_NODES]:
        if not isinstance(item, dict):
            continue
        ref = str(item.get("ref") or "").strip()
        ctype = str(item.get("type") or "").strip()
        if not ref or not ctype:
            continue
        comp = by_type.get(ctype)
        if comp is None:
            warnings.append(f'Skipped unknown component "{ctype}".')
            continue
        if ref in seen_refs:
            warnings.append(f'Skipped duplicate node "{ref}".')
            continue
        seen_refs.add(ref)
        nodes.append(
            SpecNode(
                ref=ref,
                type=ctype,
                config=_sanitize_config(item.get("config"), comp, ref, warnings),
            )
        )

    if len(raw_nodes) > MAX_NODES:
        warnings.append(
            f"Flow truncated to {MAX_NODES} nodes (model proposed {len(raw_nodes)})."
        )

    node_type_by_ref = {n.ref: n.type for n in nodes}

    raw_edges = parsed.get("edges")
    if not isinstance(raw_edges, list):
        raw_edges = []

    edges: list[SpecEdge] = []
    seen_edges: set[tuple[str, str, str, str]] = set()
    for item in raw_edges[:MAX_EDGES]:
        if not isinstance(item, dict):
            continue
        # Accept the schema's names, and the shorter "from"/"to" a model often
        # reaches for anyway. Being lenient HERE costs nothing; the identifiers
        # are still checked against the catalogue below.
        src = str(item.get("from_ref") or item.get("from") or "").strip()
        dst = str(item.get("to_ref") or item.get("to") or "").strip()
        out_name = str(item.get("from_output") or item.get("output") or "").strip()
        in_name = str(item.get("to_input") or item.get("input") or "").strip()
        if not (src and dst and out_name and in_name):
            continue
        if src == dst:
            warnings.append(f'Dropped a connection from "{src}" to itself.')
            continue
        if src not in node_type_by_ref or dst not in node_type_by_ref:
            warnings.append(f'Dropped a connection referencing a missing node ("{src}" -> "{dst}").')
            continue

        src_comp = by_type[node_type_by_ref[src]]
        dst_comp = by_type[node_type_by_ref[dst]]
        if out_name not in src_comp.outputs:
            warnings.append(
                f'Dropped a connection: "{src_comp.display_name or src_comp.type}" has no output "{out_name}".'
            )
            continue
        if in_name not in dst_comp.inputs:
            warnings.append(
                f'Dropped a connection: "{dst_comp.display_name or dst_comp.type}" has no input "{in_name}".'
            )
            continue

        key = (src, out_name, dst, in_name)
        if key in seen_edges:
            continue
        seen_edges.add(key)
        edges.append(
            SpecEdge(from_ref=src, from_output=out_name, to_ref=dst, to_input=in_name)
        )

    return nodes, edges, warnings


# ---------------------------------------------------------------------------
# LLM call
# ---------------------------------------------------------------------------


async def _call_llm(body: GenerateFlowRequest, catalog: list[CatalogComponent], row, raw: dict) -> str:
    from agentcore.services.model_service_client import (
        MicroserviceChatModel,
        _get_model_service_settings,
    )

    try:
        url, api_key = _get_model_service_settings()
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=f"Model service not configured: {e}") from e

    provider = str(raw.get("provider") or row.provider or "")
    model = str(raw.get("model") or raw.get("model_name") or row.model_name or "")

    # No `temperature`. Newer models reject the parameter outright and answer
    # 400, which model-service re-raises as a 500; omitting it lets the model's
    # registered `default_params` decide. Same reasoning as api/copilot.py.
    llm = MicroserviceChatModel(
        service_url=url,
        service_api_key=api_key,
        provider=provider,
        model=model,
        registry_model_id=str(row.id),
    )
    result = await llm.ainvoke(_build_messages(body, catalog))
    return result.content if hasattr(result, "content") else str(result)


@router.post("/generate", response_model=GenerateFlowResponse)
async def generate_flow(
    body: GenerateFlowRequest,
    session: DbSession,
    current_user: CurrentActiveUser,
) -> GenerateFlowResponse:
    prompt = (body.prompt or "").strip()
    if not prompt:
        raise HTTPException(status_code=400, detail="Describe what you want to build.")
    if not (body.model_id or "").strip():
        raise HTTPException(status_code=400, detail="Select a model to generate with.")
    if not body.components:
        raise HTTPException(
            status_code=400,
            detail="No components available to build from. Reload the builder and try again.",
        )

    catalog = body.components[:MAX_CATALOG_ITEMS]

    # Same allowed-set resolver the copilot uses, so the picker and the runner
    # can never disagree about which models this user may spend money on.
    from agentcore.api.copilot import _allowed_llm_models

    allowed = await _allowed_llm_models(session, current_user)
    match = next((pair for pair in allowed if str(pair[0].id) == body.model_id.strip()), None)
    if match is None:
        raise HTTPException(
            status_code=400,
            detail="That model is not an active LLM available to you. Pick another model.",
        )
    row, raw_model = match

    try:
        raw_reply = await _call_llm(body, catalog, row, raw_model)
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        logger.exception("Composer generation LLM call failed")
        detail = f"Could not generate a flow: {type(e).__name__}: {e}".strip()
        raise HTTPException(status_code=502, detail=detail[:500]) from e

    parsed = _parse_json(raw_reply)
    if not isinstance(parsed, dict):
        logger.warning("Composer: model reply was not JSON (%d chars)", len(raw_reply or ""))
        raise HTTPException(
            status_code=422,
            detail="The model did not return a usable flow. Try rephrasing your request, "
            "or pick a different model.",
        )

    nodes, edges, warnings = _validate_spec(parsed, catalog)

    # Refuse to hand back an empty canvas dressed up as a success.
    if not nodes:
        raise HTTPException(
            status_code=422,
            detail="The model did not name any component that exists in this builder. "
            "Try describing the agent in more detail, or pick a different model.",
        )

    agent_name = str(parsed.get("agent_name") or "").strip() or "Generated Agent"
    description = str(parsed.get("description") or "").strip()
    reasoning = str(parsed.get("reasoning") or "").strip()

    return GenerateFlowResponse(
        agent_name=agent_name[:120],
        description=description[:500],
        nodes=nodes,
        edges=edges,
        reasoning=reasoning[:600],
        warnings=warnings[:20],
    )
