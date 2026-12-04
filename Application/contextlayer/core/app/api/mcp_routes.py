"""MCP — the surface any agent framework already speaks.

The strategic bet: REST needs an integration, MCP needs a mount. A team wires
the endpoint, their agent auto-discovers the tools, and **the tool description
IS the prompting** — written by us, so the guidance travels with the capability
instead of living in somebody's system prompt where it rots.

Everything here passes the same door as REST v2. Same tokens, same scopes, same
masking, same metering. MCP is a second *protocol*, never a second *policy*:
a surface that governed differently would be the way around the gate rather
than a way through it.

**The tool set is read-only, with exactly one exception.** `rate_answer` writes
a vote — a signal, not an edit. There is no `create_concept`, no `edit`, no
`delete`: a consuming agent proposes nothing and changes nothing, because the
approval engine that would have to review such a change lives on the other side
of this door.

**Tools are filtered by the caller's scopes.** An agent whose grant omits
`search:read` does not see a `search` tool it will be refused for. Advertising a
capability the caller cannot use produces a confusing failure at the worst
moment — mid-task, inside somebody else's agent framework.
"""

from __future__ import annotations

import json
import time
import uuid
from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from ..config import get_settings
from ..db.session import TenantSession
from ..errors import HelixError, invalid_action
from ..gateway import modes, pep
from ..ledger import Actor
from .deps import get_consumer_scoped
from .gateway_routes import _consumer

router = APIRouter(prefix="/v2/mcp", tags=["mcp"])

#: The token request body. A constant rather than a literal in each snippet,
#: so the shell form and the HTTP form cannot describe different requests.
_TOKEN_REQUEST_BODY = json.dumps(
    {"grant_type": "client_credentials",
     "client_id": "<client id>", "client_secret": "<secret>"},
    indent=2,
)

PROTOCOL_VERSION = "2024-11-05"


#: The tool catalogue. Descriptions are written for a MODEL to read, because
#: with MCP the description is the only prompting a consuming agent gets — and
#: a vague one produces an agent that calls the wrong tool confidently.
def _tools(product_name: str, policy: str) -> list[dict[str, Any]]:
    return [
        {
            "name": "ask_question",
            "scope": "answer:read",
            "description": (
                f"Ask a natural-language question about {product_name} and get a "
                f"governed, cited answer. Use this for ANY question about this "
                f"domain rather than guessing from memory — the answer is drawn "
                f"from the organisation's approved definitions and carries "
                f"citations you can quote. Applied policy: {policy}. "
                f"If the question is ambiguous the tool asks you to clarify "
                f"rather than guessing."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "question": {"type": "string",
                                 "description": "The question, in plain language."},
                },
                "required": ["question"],
            },
        },
        {
            "name": "ask_with_live_data",
            "scope": "answer:read",
            "requires": ["answer:read", "data:query"],
            "description": (
                f"Ask a question about {product_name} that may need BOTH live "
                "database facts and governing definitions, rules or document "
                "clauses. Helix retrieves cited meaning, lets the bound model "
                "propose SQL, validates that SQL against the product catalogue "
                "and declared foreign keys, injects your row filters, executes "
                "read-only, masks fields, and combines the two inputs. Use this "
                "for questions such as 'how many notice days remain and what "
                "happens if I leave now?'."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "question": {"type": "string", "maxLength": 4000},
                },
                "required": ["question"],
            },
        },
        {
            "name": "search_concepts",
            "scope": "search:read",
            "description": (
                f"Search {product_name} for concepts by meaning, not keyword. "
                f"Returns concept paths and summaries. Use this when you want to "
                f"read the definitions yourself and reason over them, rather "
                f"than having an answer synthesised for you."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "limit": {"type": "integer", "default": 10, "maximum": 50},
                },
                "required": ["query"],
            },
        },
        {
            "name": "get_concept",
            "scope": "concept:read",
            "description": (
                "Fetch one concept in full by its path, including its definition, "
                "what it is NOT and its owner. Read the "
                "'not' section: it is the correction most often needed and the "
                "one similarity search discards."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
        },
        {
            "name": "list_concepts",
            "scope": "index:read",
            "description": (
                f"The table of contents for {product_name}. Call this FIRST if "
                f"you are unsure what this product covers — it is cheaper than "
                f"searching blindly and tells you whether the answer is here at "
                f"all."
            ),
            "inputSchema": {"type": "object", "properties": {}},
        },
        {
            "name": "traverse_graph",
            "scope": "traverse:read",
            "description": (
                "Follow typed relationships from a concept — what governs it, "
                "what it measures, what it is part of. Use this when a question "
                "is about how things RELATE rather than what one thing means."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "from_path": {"type": "string"},
                    "depth": {"type": "integer", "default": 2, "maximum": 3},
                },
                "required": ["from_path"],
            },
        },
        # The two OKF tools stay separate rather than becoming one
        # `okf_report`, because they answer different questions to different
        # audiences. `okf_validate` answers "may I consume this at all?" — three
        # rules, a yes or a no. `okf_health` answers "is the content in good
        # shape?" — nine advisory signals that MUST NOT stop consumption.
        # Merging them would put a broken link in front of an agent deciding
        # whether the bundle is legible, which is exactly the confusion §11
        # exists to prevent.
        {
            "name": "list_metrics",
            "scope": "index:read",
            "description": (
                "The governed metrics registry: every approved number with "
                "its official recipe — formula, MetricFlow type (simple/"
                "ratio/derived), unit, grain and sanctioned dimensions. "
                "Use the recipe verbatim; a dashboard "
                "and an agent computing the same metric differently is the "
                "failure this shelf exists to prevent."
            ),
            "inputSchema": {"type": "object", "properties": {}},
        },
        {
            "name": "query_table",
            "scope": "data:query",
            "description": (
                "Read ROWS from the table behind a Source Table concept, under "
                "this grant's row filters and field masking. Use it when the "
                "question is about the DATA rather than about what a term "
                "means — `search` and `get_concept` return definitions, this "
                "returns records. "
                "There is no SQL parameter, deliberately: name a concept and "
                "optionally its columns, and the platform builds the query. "
                "Row filters are injected before execution, so what comes back "
                "is already scoped to what you are entitled to see — a smaller "
                "result is a policy outcome, not an empty table."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "concept_path": {
                        "type": "string",
                        "description": "A Source Table concept path, from `list_index`.",
                    },
                    "columns": {
                        "type": "array", "items": {"type": "string"},
                        "description": "Optional. Defaults to every column you may read.",
                    },
                    "limit": {"type": "integer", "description": "Rows, capped at 500."},
                },
                "required": ["concept_path"],
            },
        },
        {
            "name": "validate_product_structure",
            "scope": "index:read",
            "description": (
                "Check this product's knowledge against the OKF v0.2 "
                "specification. Only three things can fail: an unparseable "
                "frontmatter block, a concept with no `type`, or a malformed "
                "reserved file. Unknown types, unknown keys and broken links "
                "are NOT failures — the spec forbids rejecting a bundle for "
                "them. Call this before you decide whether you can rely on the "
                "structure; call okf_health to judge the content."
            ),
            "inputSchema": {"type": "object", "properties": {}},
        },
        {
            "name": "check_product_health",
            "scope": "index:read",
            "description": (
                "Documentation-health signals for this product: stale, aging "
                "and undated concepts, unverified and deprecated ones, broken "
                "links, orphans, missing descriptions and untyped entries. "
                "Every one is advisory. None of it makes the knowledge invalid "
                "or means you should withhold an answer — it tells you how "
                "much weight to put on what you read, and what to say about "
                "confidence."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "as_of": {
                        "type": "string",
                        "description": "ISO date to judge staleness against; "
                                       "defaults to today.",
                    },
                    "signal": {
                        "type": "string",
                        "description": "Return the full findings for one "
                                       "signal instead of counts only.",
                        "enum": ["stale", "aging", "undated", "unverified",
                                 "deprecated", "broken_links", "orphans",
                                 "missing_descriptions", "untyped"],
                    },
                },
            },
        },
        {
            "name": "rate_answer",
            "scope": "feedback:write",
            "description": (
                "Record a human's thumbs up or down on an answer, using the "
                "ledger_id that answer returned. Pass a human's judgement "
                "straight through — this is a signal that feeds the learning "
                "loop, and it never edits the underlying meaning."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "ledger_id": {"type": "string"},
                    "vote": {"type": "string", "enum": ["up", "down"]},
                    "reason": {"type": "string"},
                },
                "required": ["ledger_id", "vote"],
            },
        },
    ]


class McpRequest(BaseModel):
    """JSON-RPC 2.0, which is what MCP speaks."""

    jsonrpc: str = Field(default="2.0")
    id: Any = None
    method: str
    params: dict[str, Any] = Field(default_factory=dict)


@router.get("/{product_id}/manifest")
def manifest(
    product_id: uuid.UUID, request: Request,
    scoped: TenantSession = Depends(get_consumer_scoped),
) -> dict[str, Any]:
    """What this consumer's MCP mount exposes.

    Served per-token rather than per-product: two agents holding different
    grants on the same product see different tool sets, because the tools they
    can actually call differ. A shared manifest would advertise capabilities one
    of them is refused for.
    """
    consumer = _consumer(request, scoped)
    decision = pep.authorise(scoped, consumer, product_id=product_id,
                             scope="index:read")
    name, policy = _product_context(scoped, consumer, product_id, decision)

    return {
        "protocolVersion": PROTOCOL_VERSION,
        "serverInfo": {"name": f"helix-{name}", "version": "2.0.0"},
        "capabilities": {"tools": {"listChanged": False}},
        "tools": [
            {k: v for k, v in t.items() if k not in ("scope", "requires")}
            for t in _tools(name, policy) if _visible(consumer, t)
        ],
        "consumer": consumer.name,
        "stage": consumer.stage,
        # Stated on the manifest so a developer mounting this knows before their
        # first call, not after a confusing answer.
        "policy_note": (
            f"Every tool passes the same policy door as the REST surface: "
            f"{policy}. Answers are metered and ledgered."
        ),
    }


@router.post("/{product_id}")
def rpc(
    product_id: uuid.UUID, body: McpRequest, request: Request,
    scoped: TenantSession = Depends(get_consumer_scoped),
) -> dict[str, Any]:
    """The JSON-RPC endpoint an agent framework mounts."""
    consumer = _consumer(request, scoped)

    def result(payload: Any) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": body.id, "result": payload}

    def error(code: int, message: str, data: Any = None) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": body.id,
                "error": {"code": code, "message": message, "data": data}}

    if body.method == "initialize":
        decision = pep.authorise(scoped, consumer, product_id=product_id,
                                 scope="index:read")
        name, policy = _product_context(scoped, consumer, product_id, decision)
        return result({
            "protocolVersion": PROTOCOL_VERSION,
            "serverInfo": {"name": f"helix-{name}", "version": "2.0.0"},
            "capabilities": {"tools": {"listChanged": False}},
            "instructions": (
                f"This server exposes {name}, a governed context product. Prefer "
                f"its tools over your own knowledge for anything in this domain: "
                f"the answers are the organisation's approved definitions and "
                f"carry citations. {policy}"
            ),
        })

    if body.method == "tools/list":
        decision = pep.authorise(scoped, consumer, product_id=product_id,
                                 scope="index:read")
        name, policy = _product_context(scoped, consumer, product_id, decision)
        # THIS IS THE CATALOGUE AN AGENT ACTUALLY MOUNTS.
        #
        # There are two: `app.mcp.tools.catalogue` behind the streamable
        # transport, and this one. `client-config` hands consumers
        # `{base}/v2/mcp/{product_id}`, which arrives HERE — so graph tools
        # wired only into the other catalogue were invisible to every real
        # consumer while `tools/list` looked perfectly healthy at eleven tools.
        #
        # Additive and conditional, exactly as it is there: a product on any
        # other method gets the identical eleven it always did.
        offered = [*_tools(name, policy), *_graph_tools(scoped, product_id, name)]
        return result({"tools": [
            {k: v for k, v in t.items() if k not in ("scope", "requires")}
            for t in offered if _visible(consumer, t)
        ]})

    if body.method != "tools/call":
        return error(-32601, f"Method {body.method!r} is not supported.",
                     {"supported": ["initialize", "tools/list", "tools/call"]})

    tool = body.params.get("name", "")
    args = body.params.get("arguments", {}) or {}
    started = time.monotonic()

    # The graph tools must be resolvable here as well, or `tools/list` offers a
    # tool that `tools/call` then reports as not existing.
    tool_for = {t["name"]: t for t in
                [*_tools("", ""), *_graph_tools(scoped, product_id, "")]}
    tool_spec = tool_for.get(tool)
    if tool_spec is None:
        return error(-32602, f"No tool named {tool!r}.",
                     {"available": sorted(tool_for)})

    try:
        required_scopes = tool_spec.get("requires", [tool_spec["scope"]])
        decisions = [
            pep.authorise(scoped, consumer, product_id=product_id, scope=scope)
            for scope in required_scopes
        ]
        decisions_by_scope = dict(zip(required_scopes, decisions))
        denied = next((item for item in decisions if not item.allowed), None)
        if denied is not None:
            pep.record_call(scoped, consumer, surface="mcp", operation=tool,
                            outcome="refused", product_id=product_id)
            # A refusal as a tool RESULT rather than a protocol error: the
            # model reads it, understands it cannot do this, and says so to the
            # human — instead of the framework treating it as a transport fault
            # and retrying.
            return result({
                "content": [{"type": "text", "text":
                             f"{denied.denial_message} {denied.remediation}"}],
                "isError": True,
            })

        decision = decisions[0]
        grant = decision.as_grant()
        payload = _dispatch(
            scoped, consumer, grant, tool, args, product_id,
            row_filters=(decisions_by_scope["data:query"].row_filters
                         if tool == "ask_with_live_data"
                         else decision.row_filters),
        )

        pep.record_call(
            scoped, consumer, surface="mcp", operation=tool, outcome="answer",
            product_id=product_id, grant_id=grant.id,
            latency_ms=int((time.monotonic() - started) * 1000),
            actions=[action for item in decisions for action in item.actions],
            ledger_entry_id=(uuid.UUID(payload["ledger_id"])
                             if isinstance(payload, dict) and payload.get("ledger_id")
                             else None),
        )
        return result({
            "content": [{"type": "text", "text": _render(tool, payload)}],
            "structuredContent": payload,
            "isError": False,
        })

    except HelixError as exc:
        pep.record_call(scoped, consumer, surface="mcp", operation=tool,
                        outcome="error", product_id=product_id)
        return result({
            "content": [{"type": "text",
                         "text": f"{exc.message} {getattr(exc, 'remediation', '')}"}],
            "isError": True,
        })


def _on_behalf_of(scoped, args: dict[str, Any], grant) -> dict[str, Any]:
    """Resolve the human an agent is acting for, from their address alone.

    Returns `{}` when the agent named nobody. A bare service account then holds
    exactly what its grant allows and no more, which is the correct floor for a
    caller that has not said who it is asking on behalf of.
    """
    email = str(args.get("on_behalf_of") or args.get("on_behalf_of_email") or "").strip()
    if not email:
        return {}
    from ..context import identity  # noqa: PLC0415

    return identity.resolve(
        scoped, product_id=grant.product_id, lake_id=grant.lake_id,
        principal_role="", email=email, user_id=None,
    )


def _graph_tools(scoped: TenantSession, product_id, product_name: str) -> list[dict[str, Any]]:
    """The tools that only a context-graph product can answer with.

    Empty for every other method, so this cannot change what an OKF product
    offers. Resolved from the product's own `compilation_method` rather than
    passed in, because both call sites here would otherwise have to remember.

    Failure returns nothing rather than raising: tool DISCOVERY must not break
    because a lookup did, and the worst case is a consumer not being offered a
    tool — which is where they were before it existed.
    """
    if product_id is None:
        return []
    try:
        from sqlalchemy import text as _sqltext  # noqa: PLC0415

        method = scoped.session.execute(
            _sqltext(
                "SELECT compilation_method FROM helix_context_products "
                " WHERE id = :p AND org_id = helix_current_org()"
            ),
            {"p": product_id},
        ).scalar()
        if method != "neo4j_graphrag":
            return []
        from ..mcp import tools as _tools_mod  # noqa: PLC0415

        return list(_tools_mod._graph_catalogue(product_name or "this product"))
    except Exception:  # noqa: BLE001 - see the docstring
        return []


def _dispatch(
    scoped: TenantSession, consumer, grant, tool: str,
    args: dict[str, Any], product_id: uuid.UUID,
    row_filters: list[dict[str, Any]] | None = None,
) -> Any:
    if tool in ("traverse_context_graph", "locate_data"):
        from ..graph import graph_mcp  # noqa: PLC0415

        return graph_mcp.dispatch(
            scoped, tool=tool, args=args, product_id=product_id, grant=grant
        )
    if tool == "ask_question":
        return modes.ask(
            scoped, question=str(args.get("question", "")), grant=grant,
            actor=Actor("service_account", str(consumer.service_account_id)))
    if tool == "ask_with_live_data":
        from ..gateway import hybrid  # noqa: PLC0415

        question = str(args.get("question", "")).strip()
        if not question or len(question) > 4000:
            raise invalid_action(
                reason_code="CONSUMPTION_INVALID_QUESTION",
                message="question must contain between 1 and 4,000 characters.",
            )
        return hybrid.ask(
            scoped, question=question, grant=grant,
            row_filters=row_filters or [],
            actor=Actor("service_account", str(consumer.service_account_id)),
            # THE AGENT'S CALLER, WHEN IT DECLARES ONE. An agent in Agent
            # Fabric acts for a person, and `on_behalf_of` is how it says so.
            # Absent, this is a bare service account and any role-conditioned
            # policy simply does not fire -- the agent gets what the grant
            # allows and nothing more, which is the correct floor.
            actor_context={
                "actor_kind": "agent",
                "consumer_id": str(consumer.service_account_id),
                "client_id": consumer.client_id,
                "stage": grant.stage,
                # THE AGENT NAMES ITS USER, NOT THEIR GRADE.
                #
                # It used to accept `on_behalf_of_role` — the agent stating the
                # grade of the person it acts for — which is an agent choosing
                # its own authorisation. An agent that can say "chairperson"
                # is an agent that can read anything a chairperson can.
                #
                # It now names the ADDRESS, and Helix resolves the grade from
                # the product's own governed people data. That source is the
                # only one that cannot be talked into a different answer, and
                # it is the same one every other answer in this product reads.
                # An address that is not in it resolves to no role, so
                # role-conditioned policies do not fire — which grants nothing.
                **_on_behalf_of(scoped, args, grant),
            },
        )
    if tool == "search_concepts":
        return modes.search(scoped, query=str(args.get("query", "")), grant=grant,
                            limit=min(int(args.get("limit", 10)), 50))
    if tool == "get_concept":
        return modes.get_concept(scoped, path=str(args.get("path", "")), grant=grant)
    if tool == "list_concepts":
        return modes.index(scoped, grant=grant)
    if tool == "traverse_graph":
        return modes.traverse(scoped, grant=grant,
                              from_path=str(args.get("from_path", "")),
                              depth=min(int(args.get("depth", 2)), 3))
    if tool == "query_table":
        # The same implementation the REST route calls. Two copies of a
        # governed read is how one transport comes to apply a row filter the
        # other does not — the divergence this codebase has already found in
        # feedback and in metrics.
        from ..gateway import dataquery  # noqa: PLC0415

        return dataquery.run(
            scoped, grant=grant,
            # From the DECISION. A consumer that could supply its own filters
            # would be setting the policy it is subject to.
            row_filters=row_filters or [],
            actor=Actor("service_account", str(consumer.service_account_id)),
            concept_path=str(args.get("concept_path", "")),
            columns=args.get("columns") or None,
            limit=args.get("limit"),
        )
    if tool == "list_metrics":
        return modes.metrics(scoped, grant=grant)
    if tool in ("validate_product_structure", "check_product_health"):
        from datetime import date  # noqa: PLC0415

        from ..okf import conformance, exporter  # noqa: PLC0415

        # F1. The grant's version was resolved a few lines below for the TRACE
        # and never for the bundle, so the trace said "0.1.0" while the bytes
        # were Dev. Same coordinate the answering path uses.
        from ..graph.asof import coordinate_from_request  # noqa: PLC0415

        _pin = (
            coordinate_from_request(scoped, product_version_id=grant.product_version_id)
            if getattr(grant, "product_version_id", None) else None
        )
        bundle = exporter.bundle_for_lake(
            scoped, lake_id=grant.lake_id, product_id=grant.product_id, coord=_pin
        )
        if tool == "validate_product_structure":
            return conformance.check_conformance(bundle).as_dict()

        as_of = args.get("as_of")
        report = conformance.health(
            bundle, as_of=date.fromisoformat(as_of) if as_of else None)
        payload = report.as_dict()
        signal = args.get("signal")
        # Counts by default, findings only on request. A health report that
        # always returned every finding would put thousands of lines into an
        # agent's context to answer a question that is usually "is anything
        # wrong?" — and the agent would then have no room left for the answer.
        if signal in payload:
            return {"signal": signal, "counts": payload["counts"],
                    "findings": payload[signal]}
        return {"counts": payload["counts"], "concepts": payload.get("concepts"),
                "note": "Advisory only — none of this invalidates the "
                        "knowledge. Pass `signal` to see the concepts behind a "
                        "count."}

    if tool == "rate_answer":
        # The shared implementation, so an agent voting on someone else's
        # ledger id is refused with the same message a REST consumer gets
        # rather than a bare `recorded: false` it cannot interpret.
        return modes.record_feedback(
            scoped,
            ledger_entry_id=uuid.UUID(str(args.get("ledger_id"))),
            vote=args.get("vote"), reason=args.get("reason"),
            org_id=consumer.org_id,
            service_account_id=consumer.service_account_id,
            # Transport parity on AUTHORISATION as well as on refusal text:
            # without the principal this door checked only the token's scopes,
            # so a revoked grant still permitted a vote over MCP.
            principal=consumer,
        )
    return {}


def _render(tool: str, payload: Any) -> str:
    """A text rendering beside the structured one.

    Both, deliberately: `structuredContent` is what a capable client parses, and
    the text block is what a client that ignores it shows the model. Returning
    only structured content means an older framework surfaces nothing at all.
    """
    if not isinstance(payload, dict):
        return str(payload)
    if tool in ("ask_question", "ask_with_live_data"):
        lines = [payload.get("answer") or "(no grounded answer)"]
        cites = payload.get("citations") or []
        if cites:
            lines.append("\nSources:")
            lines += [f"  · {c.get('path', c)} {c.get('version', '')}".rstrip()
                      for c in cites[:8]]
        # THE QUERY THAT PRODUCED THE NUMBER. `structuredContent` has carried
        # it at `data.sql` all along, and Helix's own Playground renders it --
        # but a client reading only the text block was given the ledger id and
        # the policy and not the one artefact that shows the working. An agent
        # that can quote its ledger entry but not its query cannot be asked
        # "how do you know", which is the question this product exists to
        # answer.
        data = payload.get("data") or {}
        if isinstance(data, dict) and data.get("sql"):
            lines.append("\nSQL:\n" + str(data["sql"]))
            if data.get("row_count") is not None:
                lines.append(f"({data['row_count']} row(s) read)")
        if payload.get("policy_actions"):
            lines.append(f"\nPolicy applied: {'; '.join(payload['policy_actions'])}")
        if payload.get("ledger_id"):
            lines.append(f"\nledger_id: {payload['ledger_id']} "
                         f"(use it with rate_answer)")
        return "\n".join(lines)
    if tool == "list_concepts":
        # `index()` returns `concepts_by_type` -- a dict of lists keyed by node
        # type -- and this shared the search branch, which looks for
        # `results`/`concepts`/`items`. None of those exist, so the TEXT
        # rendering answered "Nothing found." for every product however full.
        #
        # It went unnoticed because `structuredContent` was right the whole
        # time: a client that parses it saw the index, and a model reading the
        # text block was told the product was empty. That is the worse half to
        # get wrong -- the model does not report a rendering fault, it reports
        # that there is nothing there.
        by_type = payload.get("concepts_by_type") or {}
        if not any(by_type.values()):
            return "Nothing on this product's shelf yet."
        lines = [f"{payload.get('total', 0)} concept(s):"]
        for node_type, group in by_type.items():
            lines.append(f"{chr(10)}{node_type}:")
            lines += [
                f"  · {i.get('path', '')} — {i.get('title', '')}"
                f"{': ' + i['description'] if i.get('description') else ''}"
                # Masked concepts are LISTED and not readable, and the text has
                # to say which, or the model treats a withheld description as
                # an absent one.
                f"{'' if i.get('readable', True) else '  [masked]'}"
                for i in group[:25]
            ]
        return chr(10).join(lines)
    if tool == "search_concepts":
        items = payload.get("results") or payload.get("concepts") or payload.get("items") or []
        if not items:
            return "Nothing found."
        return "\n".join(
            f"· {i.get('path', '')} — {i.get('title', '')}"
            f"{': ' + i['summary'] if i.get('summary') else ''}"
            for i in items[:25] if isinstance(i, dict))
    if tool == "resolve_terms":
        lines = []
        for r in payload.get("resolved") or []:
            kind = f" [{r['type']}]" if r.get("type") else ""
            lines.append(
                f"· {r['term']} -> {r.get('title')}{kind} ({r.get('path')})")
        for term in payload.get("unresolved") or []:
            lines.append(f"· {term} -> NOT DEFINED by this organisation")
        if payload.get("note"):
            lines.append("")
            lines.append(payload["note"])
        return chr(10).join(lines) or "No terms given."
    if tool == "get_metric":
        if payload.get("error"):
            names = ", ".join(
                str(m.get("title") or m.get("path"))
                for m in (payload.get("available") or [])[:12])
            return f"{payload['error']} Available: {names or 'none'}."
        # One metric renders like one row of the list, so a reader who has seen
        # `list_metrics` recognises it immediately.
        return _render("list_metrics", {"metrics": [payload]})
    if tool == "list_metrics":
        ms = payload.get("metrics") or []
        if not ms:
            return "No metrics on this product's shelf yet."
        # THE DEFINITION, so a caller can act on it.
        #
        # This rendered `formula or 'no formula'`. A metric defined in PROSE --
        # a numerator and a denominator somebody wrote, grounded in named
        # columns -- therefore reached a model as three words that read like an
        # empty shelf, and the model refused. The definition was on the concept
        # the whole time, and `ask_hybrid` plans validated SQL from exactly that
        # kind of prose: asked directly, it read this metric's definition, ran a
        # query, and reported which HALF it could not source.
        #
        # So say what the metric IS, then say whether it can be executed and
        # what to do instead. "No formula" is a dead end. "Defined as X over Y,
        # not directly computable -- ask_hybrid can attempt it" is a next step.
        lines: list[str] = []
        for m in ms:
            head = (f"· {m['title']} "
                    f"({m.get('metric_type') or 'simple'}, {m.get('unit') or '—'}, "
                    f"grain {m.get('grain') or '—'})")
            if m.get("dimensions"):
                head += f" · by {', '.join(m['dimensions'])}"
            lines.append(head)

            if m.get("formula"):
                lines.append(f"    formula: {m['formula']}")
            elif m.get("numerator") or m.get("denominator"):
                lines.append(f"    defined as: {m.get('numerator') or '?'}"
                             f" ÷ {m.get('denominator') or '?'}")
            else:
                lines.append("    no definition recorded")

            if m.get("grounded_in"):
                shown = ", ".join(m["grounded_in"][:6])
                lines.append(f"    grounded in: {shown}"
                             + (" …" if len(m["grounded_in"]) > 6 else ""))

            # `is False`, not falsy. A metric that never stated the answer is
            # computable by the writer's own convention, and treating absence
            # as "no" labelled 52 healthy metrics on this deployment as broken.
            if m.get("computable") is False:
                missing = m.get("missing_attributes") or []
                lines.append(
                    "    not computable as defined"
                    + (f" — missing {', '.join(missing)}" if missing else "")
                )
                lines.append(
                    "    ask_hybrid can still attempt it from the governing "
                    "definition and will name the part it could not source")
        return chr(10).join(lines)
    if tool == "validate_product_structure":
        if payload.get("conformant"):
            return (f"Conformant with OKF v{payload.get('checked_version')} "
                    f"across {payload.get('concepts')} concepts. Every file "
                    f"parses, every one carries a type, reserved files are "
                    f"well-formed. You can rely on the structure.")
        return "\n".join(
            [f"NOT conformant — {len(payload.get('errors') or [])} error(s):"]
            + [f"  · {e.get('concept')}: {e.get('message')}"
               for e in (payload.get("errors") or [])[:15]])
    if tool == "check_product_health":
        counts = payload.get("counts") or {}
        live = {k: v for k, v in counts.items() if v}
        if not live:
            return ("Nothing to report — every concept is typed, described, "
                    "linked and current.")
        head = "Advisory health signals (none of these invalidate anything):\n"
        head += "\n".join(f"  · {k.replace('_', ' ')}: {v}"
                          for k, v in sorted(live.items()))
        findings = payload.get("findings")
        if findings:
            head += f"\n\n{payload.get('signal')}:\n" + "\n".join(
                f"  · {f.get('concept')} — {f.get('message')}"
                for f in findings[:30])
        return head
    return str(payload)


def _visible(consumer, tool: dict[str, Any]) -> bool:
    """Advertise a multi-authority tool only when every scope is present."""
    return all(consumer.may(scope)
               for scope in tool.get("requires", [tool["scope"]]))


def _product_context(
    scoped: TenantSession, consumer, product_id: uuid.UUID, decision
) -> tuple[str, str]:
    from sqlalchemy import text as sqltext

    name = scoped.session.execute(
        sqltext("SELECT name FROM helix_context_products "
                " WHERE org_id = :org AND id = :id"),
        {"org": consumer.org_id, "id": product_id},
    ).scalar() or "this product"

    grant = decision.grant or {}
    policy = pep.MaskingPolicy(grant.get("masking_policy") or {}).describe()
    return name, policy


def _public_base(request: Request) -> str:
    """The address a CONSUMER should use to reach this deployment.

    This was `https://helix.pwc.com`, hard-coded, and it is not only pasted
    into a README. `client-config` is what Agent Fabric's registration reads to
    learn the MCP endpoint -- deliberately, so that two services do not each
    assemble the same URL -- so the constant meant a laptop instructed Agent
    Fabric to connect to production. The registration authenticated locally,
    then failed listing tools against a host that was never going to answer,
    and the error named a URL nobody had typed.

    `public_base_url` wins when set, because a deployment behind a proxy sees
    the internal host on the request and publishing that is just as wrong in
    the other direction. Otherwise the request answers for itself.
    """
    configured = str(getattr(get_settings(), "public_base_url", "") or "").strip()
    if configured:
        return configured.rstrip("/")
    return str(request.base_url).rstrip("/")


@router.get("/{product_id}/client-config")
def client_config(
    product_id: uuid.UUID, request: Request,
    scoped: TenantSession = Depends(get_consumer_scoped),
) -> dict[str, Any]:
    """Copy-paste configuration for the common agent frameworks.

    The last mile of developer experience. A team that has to work out the
    header format from an OpenAPI document will get it wrong once and blame the
    platform, so the snippet is generated with their own product id in it.

    The token is deliberately NOT embedded: a config blob containing a live
    credential ends up in a git repository within the week.

    **The pinned release is stated, not implied.** A consumer that cannot say
    which version answered it cannot be audited when the version changes — which
    is exactly the moment somebody asks. `binding` below reports the grant's
    stage and product version, and says so explicitly when the grant floats
    rather than letting "latest" resolve silently.
    """
    consumer = _consumer(request, scoped)
    base = _public_base(request)

    decision = pep.authorise(scoped, consumer, product_id=product_id,
                             scope="index:read")
    grant = decision.as_grant() if decision.allowed else None
    version = str(grant.product_version_id) if grant and grant.product_version_id else None
    # THE VERSION'S NUMBER, not only its id. `connection_config` has always
    # taken a `product_version` for the sentence a person reads, and no caller
    # ever passed one -- so every consumer was told "product version
    # 75aceef1-fcfc-432d-…" where "v1" was meant, and anything rendering that
    # binding showed a UUID.
    version_label = None
    if version:
        from sqlalchemy import text as sqltext  # noqa: PLC0415

        row = scoped.session.execute(
            sqltext("SELECT version FROM helix_product_versions WHERE id = :id"),
            {"id": version},
        ).first()
        version_label = row.version if row else None

    # THE PRODUCT'S NAME, because something has to name the server.
    #
    # `register_context_product` builds its server name as
    # `helix-{product_name or product_id}`, and this endpoint never returned a
    # name -- so every registration fell through to the UUID and the catalogue
    # filled up with `helix-f4d98d28-1a6d-4a31-9549-49214722551b`. That is the
    # same complaint as asking somebody to type the id, arriving one step later.
    product_name, _ = _product_context(scoped, consumer, product_id, decision)
    # ONE GENERATOR, called with facts. See `connection_config` below.
    return connection_config(
        base=base,
        product_id=product_id,
        product_name=product_name,
        stage=consumer.stage,
        product_version_id=version,
        product_version=version_label,
        # The consumer route resolves the scope set from its own token.
        scopes={t['scope'] for t in _tools('', '') if consumer.may(t['scope'])},
    )


def connection_config(
    *,
    base: str,
    product_id: uuid.UUID,
    product_name: str | None,
    stage: str,
    product_version_id: str | None,
    scopes: set[str],
    #: The version's own number — "v3" — for the sentence a person reads. The
    #: id stays in the structured field beside it, because that is what an
    #: auditor correlates against; a UUID in prose is a value nobody can hold
    #: in their head long enough to compare.
    product_version: str | None = None,
) -> dict[str, Any]:
    """The copy-paste block for every transport, from facts alone.

    THIS WAS THE BODY OF `client_config`, which authenticates as the
    CONSUMER -- so an owner's browser could not call it, and the Share
    dialog would have needed its own copy of the same snippets.

    Two copies of a config format drift, and the drift does not announce
    itself: it surfaces as a customer integration that talks to the wrong
    endpoint, or quotes a stage the grant does not carry. So there is one
    generator, and both routes call it.

    It takes facts rather than a principal for exactly that reason -- the
    consumer route resolves them from its token, the share route from the
    grant it just wrote, and neither can teach this function a new way to
    be wrong.
    """
    return {
        "product_name": product_name,
        # Stated first, because it qualifies everything below it.
        "binding": {
            "product_id": str(product_id),
            "stage": stage,
            "product_version_id": product_version_id,
            "pinned": bool(product_version_id),
            "product_version": product_version,
            "note": (
                (f"Answers come from {product_version}, frozen — a later "
                 f"release does not change what this credential reads."
                 if product_version else
                 f"Answers come from product version {product_version_id}.")
                if product_version_id else
                # KEPT, because a grant made before pinning was enforced still
                # carries NULL, and this is what it does.
                "This grant is not pinned to a product version: it follows "
                "whatever is currently released to this stage. Answers will "
                "change when a new version is published. Pin the grant to a "
                "version if the consumer needs reproducible answers."
            ),
        },
        "claude_code": {
            # TWO WAYS IN, AND THE FIRST ONE IS THE ONE TO USE. Helix answers a
            # 401 with `WWW-Authenticate: … resource_metadata=…`, so a
            # standards-aware client discovers the token endpoint, runs
            # client_credentials itself and keeps the result in the OS keychain.
            # Nobody pastes a token, and nothing expires in a config file.
            #
            # The manual form is kept because it is what somebody reaches for
            # when a client does not do OAuth, and leaving it undocumented just
            # means they invent it — usually by putting the token in the file.
            "note": "Add to .mcp.json in your project root, or run "
                    "`claude mcp add`. Give it the client id and secret and it "
                    "obtains tokens itself, refreshing them as they expire.",
            "config": {
                "mcpServers": {
                    "helix": {
                        "type": "http",
                        "url": f"{base}/v2/mcp/{product_id}",
                    }
                }
            },
            "manual_note": "If your client does not do OAuth, mint a token "
                           "yourself and send it as a header. It lasts an hour "
                           "by default — never paste it into a file you might "
                           "commit.",
            "manual_token": (
                f"POST {base}/v2/oauth/token\n"
                "Content-Type: application/json\n\n"
                + _TOKEN_REQUEST_BODY
            ),
        },
        "langgraph": {
            "note": "MultiServerMCPClient auto-discovers the tools; you do not "
                    "name them.",
            "snippet": (
                "from langchain_mcp_adapters.client import MultiServerMCPClient\n\n"
                "client = MultiServerMCPClient({\n"
                '    "helix": {\n'
                f'        "url": "{base}/v2/mcp/{product_id}",\n'
                '        "transport": "streamable_http",\n'
                '        "headers": {"Authorization": f"Bearer {os.environ[\'HELIX_TOKEN\']}"},\n'
                "    }\n"
                "})\n"
                "tools = await client.get_tools()"
            ),
        },
        "curl": {
            "note": "Obtain a token, then call any tool.",
            "snippet": (
                f'TOKEN=$(curl -s {base}/v2/oauth/token \\\n'
                '  -H "Content-Type: application/json" \\\n'
                '  -d \'{"grant_type":"client_credentials",'
                '"client_id":"...","client_secret":"..."}\' | jq -r .access_token)\n\n'
                f'curl {base}/v2/mcp/{product_id} \\\n'
                '  -H "Authorization: Bearer $TOKEN" \\\n'
                '  -d \'{"jsonrpc":"2.0","id":1,"method":"tools/call",'
                '"params":{"name":"ask_question","arguments":'
                '{"question":"..."}}}\''
            ),
        },
        "agent_builder": {
            "note": (
                "Register the Context Product as an MCP server in Agent "
                "Builder. It reaches the same governed contract as every other "
                "transport — same scopes, same masking, same citations — "
                "because it IS the same endpoint, not a second implementation "
                "of it. The secret is referenced by name from the platform "
                "vault; a registration payload carrying a live token would be "
                "a credential in a database row."
            ),
            "registration": {
                "kind": "mcp_server",
                "name": f"helix-context-{product_id}",
                "transport": "streamable_http",
                "url": f"{base}/v2/mcp/{product_id}",
                "auth": {
                    "type": "oauth_client_credentials",
                    "token_url": f"{base}/v2/oauth/token",
                    "secret_ref": "HELIX_CLIENT_SECRET",
                },
                # Declared so a node can surface them without calling first, and
                # so a consumer sees the governance rather than discovering it.
                "returns": {
                    "citations": True,
                    "trace_metadata": ["ledger_id", "grant_id", "product_version_id"],
                    "proposal_only_writes": True,
                },
                "binding": {
                    "stage": stage,
                    "product_version_id": product_version_id,
                    "resolve_latest": False,
                },
            },
        },
        # WHAT THIS CREDENTIAL MAY ACTUALLY CALL, not every tool the
        # server exposes. Listing all of them would have an integrator
        # wire up a tool their scopes refuse, and discover it in
        # production as an authorisation error.
        "tools_available": [
            t["name"] for t in _tools("", "") if t["scope"] in scopes
        ],
        "stage": stage,
    }
