"""Dispatch — one implementation, mounted by every transport.

The route used to BE the server: `api/mcp_routes.rpc` parsed the envelope,
checked the method, authorised, dispatched and rendered, all in one function
that answered three methods. Adding Streamable HTTP alongside it would have
meant a second copy of that logic, and this codebase has already paid for that
shape twice — two readers of the same foreign keys that disagreed, two feedback
paths where only one checked the grant. So dispatch lives here and the transport
stays transport.

**The policy door is unchanged and unmoved.** Every method that touches a
product calls `pep.authorise` exactly as before, and every tool call is
ledgered through `pep.record_call` exactly as before. MCP gained resources,
prompts and a session; it gained no way around the gate. A resource read is the
same scope check as the tool that returns the same material, because they return
the same material.

**Refusals come back as tool RESULTS, not protocol errors.** A denied scope is
`isError: true` with the denial text in it, so the model reads it, understands
it cannot do this, and tells the human. Returned as a JSON-RPC error instead, a
client framework treats it as a transport fault and retries — three times,
billing three ledger entries, before surfacing something that was never going to
succeed.
"""

from __future__ import annotations

import time
import uuid
from typing import Any

from sqlalchemy import text as sqltext

from ..errors import HelixError, invalid_action
from ..gateway import modes, pep
from ..ledger import Actor
from . import protocol, resources, tools, workflows

SERVER_VERSION = "3.0.0"


# --------------------------------------------------------------------------- #
#  Context helpers
# --------------------------------------------------------------------------- #
def _pin_of(scoped, grant):
    """The grant's frozen coordinate, or None for a live grant.

    F1: every bundle export on this surface read live regardless of what the
    grant was pinned to.
    """
    from ..graph.asof import coordinate_from_request

    vid = getattr(grant, "product_version_id", None)
    if not vid:
        return None
    return coordinate_from_request(scoped, product_version_id=vid)


def product_context(scoped, consumer, product_id: uuid.UUID, decision) -> tuple[str, str]:
    name = scoped.session.execute(
        sqltext("SELECT name FROM helix_context_products "
                " WHERE org_id = :org AND id = :id"),
        {"org": consumer.org_id, "id": product_id},
    ).scalar() or "this product"
    grant = decision.grant or {}
    policy = pep.MaskingPolicy(grant.get("masking_policy") or {}).describe()
    return name, policy


def _granted_products(scoped, consumer) -> list[dict[str, Any]]:
    """Every product this token can reach, with what it is bound to.

    Read from the principal's own grants rather than from the products table:
    the grants ARE the answer to "what can this token reach", and querying the
    catalogue instead would list products the caller is then refused for.
    """
    ids = [g["product_id"] for g in consumer.grants]
    if not ids:
        return []
    rows = scoped.session.execute(
        sqltext(
            "SELECT id, name, description FROM helix_context_products "
            " WHERE org_id = :org AND id = ANY(:ids)"
        ),
        {"org": consumer.org_id, "ids": [uuid.UUID(str(i)) for i in ids]},
    ).all()
    by_id = {str(r.id): r for r in rows}
    out: list[dict[str, Any]] = []
    for grant in consumer.grants:
        row = by_id.get(str(grant["product_id"]))
        if row is None:
            continue
        version = grant.get("product_version_id")
        out.append({
            "product_id": str(row.id),
            "name": row.name,
            "description": row.description or "",
            "stage": grant.get("stage", "prod"),
            "product_version_id": str(version) if version else None,
            "pinned": bool(version),
            "scopes": sorted(grant.get("scopes") or []),
        })
    return out


def instructions(name: str, policy: str, *, org_level: bool) -> str:
    """What the client puts in front of its model at connect time.

    The single highest-leverage string in the whole surface: it is read once,
    before any tool call, and it decides whether the model reaches for this
    server at all. It says what to prefer over its own knowledge, and — the part
    that is easy to leave out — that the workflows exist, because a model that
    never calls `prompts/list` never discovers the staged playbooks and will
    improvise the build order instead.
    """
    if org_level:
        return (
            "This server exposes the organisation's governed Context Products — "
            "approved definitions, governed metrics, business rules and the "
            "data they describe. Prefer these tools over your own knowledge for "
            "anything in these domains: the answers are the organisation's own, "
            "and they carry citations.\n\n"
            "START with `search_products` to find which products are reachable; "
            "you will need a product id for everything else.\n\n"
            "Before building anything — an agent, a dashboard, a pipeline — call "
            "`prompts/list` and use the matching workflow. Those playbooks carry "
            "the stages and the human gates this platform requires; improvising "
            "an order skips them."
        )
    return (
        f"This server exposes {name}, a governed Context Product. Prefer its "
        f"tools over your own knowledge for anything in this domain: the answers "
        f"are the organisation's approved definitions and carry citations you "
        f"can quote. {policy}\n\n"
        f"Call `list_index` first to see what this product actually covers — a "
        f"name is not coverage. Before building anything on it, call "
        f"`prompts/list` and follow the matching workflow: the stages and human "
        f"gates in it are the governance."
    )


# --------------------------------------------------------------------------- #
#  Tool execution
# --------------------------------------------------------------------------- #
def dispatch_tool(
    scoped, consumer, grant, tool: str, args: dict[str, Any],
    product_id: uuid.UUID | None,
    row_filters: list[dict[str, Any]] | None = None,
) -> Any:
    """Run one tool. The same implementations REST calls, never a second copy."""
    actor = Actor("service_account", str(consumer.service_account_id))

    if tool == "search_products":
        products = _granted_products(scoped, consumer)
        query = str(args.get("query") or "").strip().lower()
        if query:
            terms = [t for t in query.split() if t]
            products = [
                p for p in products
                if any(t in f"{p['name']} {p['description']}".lower() for t in terms)
            ] or products
        return {
            "products": products,
            "note": (
                "These are the products THIS token can reach. A product absent "
                "from this list may still exist — use `request_product_access` "
                "to ask for it rather than assuming it does not."
                if products else
                "This token holds no product grants. Ask the product owner for "
                "access; nothing here can grant it."
            ),
        }

    if tool == "request_product_access":
        return _request_access(scoped, consumer, args)

    if tool == "describe_product":
        name, policy = "", ""
        row = scoped.session.execute(
            sqltext("SELECT name, description FROM helix_context_products "
                    " WHERE org_id = :org AND id = :id"),
            {"org": consumer.org_id, "id": product_id},
        ).first()
        version = grant.product_version_id if grant else None
        return {
            "product_id": str(product_id),
            "name": row.name if row else "",
            "description": (row.description if row else "") or "",
            "stage": consumer.stage,
            "product_version_id": str(version) if version else None,
            "pinned": bool(version),
            "applied_policy": policy or pep.MaskingPolicy(
                (grant.masking_policy if grant else None) or {}).describe(),
            "note": (
                f"Answers come from product version {version}. Record this in "
                f"anything you generate."
                if version else
                "This grant is NOT pinned to a product version: it follows "
                "whatever is released to this stage, so answers will change "
                "when a new version is published. Record that in anything you "
                "generate, and say so to the human."
            ),
        }

    if tool == "ask_question":
        return modes.ask(scoped, question=str(args.get("question", "")),
                         grant=grant, actor=actor)
    if tool == "ask_with_live_data":
        from ..gateway import hybrid  # noqa: PLC0415

        question = str(args.get("question", "")).strip()
        if not question or len(question) > 4000:
            raise invalid_action(
                reason_code="CONSUMPTION_INVALID_QUESTION",
                message="question must contain between 1 and 4,000 characters.",
            )
        return hybrid.ask(scoped, question=question, grant=grant,
                          row_filters=row_filters or [], actor=actor)
    if tool == "search_concepts":
        return modes.search(scoped, query=str(args.get("query", "")), grant=grant,
                            limit=min(int(args.get("limit", 10)), 50))
    if tool == "get_concept":
        return modes.get_concept(scoped, path=str(args.get("path", "")), grant=grant)
    if tool == "list_concepts":
        return modes.index(scoped, grant=grant)
    if tool == "list_metrics":
        return modes.metrics(scoped, grant=grant)
    if tool == "resolve_terms":
        # Built on `modes.search`, the same ranked read `search_concepts` uses.
        # A second matcher would be a second answer to "what does this
        # organisation call that", and the two would drift.
        terms = [str(t).strip() for t in (args.get("terms") or []) if str(t).strip()]
        resolved: list[dict[str, Any]] = []
        unresolved: list[str] = []
        for term in terms[:12]:
            hits = (modes.search(scoped, query=term, grant=grant, limit=3)
                    or {}).get("results") or []
            if hits:
                top = hits[0]
                resolved.append({
                    "term": term,
                    "path": top.get("path"),
                    "title": top.get("title"),
                    "type": top.get("node_type") or top.get("type"),
                    # NOT `why`. That field carries the ranker's own workings --
                    # `{'fts_rank': 2.0, 'trigram': 1.0, ...}` -- which is
                    # diagnostic output, and putting it where a model expects a
                    # meaning teaches it that the definition is unreadable
                    # noise. The definition lives on the concept; this tool
                    # resolves the WORD and `get_concept` reads the meaning.
                    "also_matched": [h.get("path") for h in hits[1:]],
                })
            else:
                unresolved.append(term)
        return {
            "resolved": resolved,
            "unresolved": unresolved,
            # Said here rather than left to the caller's judgement. An
            # undefined term is the moment an agent quietly picks a reading --
            # calendar year, say -- and every number after it inherits that
            # choice without anybody being told.
            "note": (
                "Terms under `unresolved` are not defined by this organisation. "
                "State the assumption you make for each one in your answer."
                if unresolved else
                "Every term resolved to a governed definition."
            ),
        }
    if tool == "get_metric":
        # Resolved through `modes.metrics` rather than a SELECT of its own.
        # A metric read a second way is how a second definition of a metric
        # gets born, which is the whole thing this layer prevents.
        wanted = str(args.get("metric", "")).strip().lower()
        catalogue = modes.metrics(scoped, grant=grant).get("metrics") or []
        for metric in catalogue:
            path = str(metric.get("path") or "").lower()
            title = str(metric.get("title") or "").lower()
            slug = path.rsplit("/", 1)[-1].replace("-", " ")
            if wanted in (path, title, slug):
                return metric
        # Not a refusal: a caller who named a metric that does not exist needs
        # the list far more than an error, and the list is what they would ask
        # for next anyway.
        return {
            "error": f"No metric named {args.get('metric')!r} in this product.",
            "available": [
                {"path": m.get("path"), "title": m.get("title")}
                for m in catalogue
            ],
        }
    # THE GRAPH TOOLS. Reachable only from a product whose method is
    # `neo4j_graphrag` — `_visible_tools` does not offer them otherwise, and a
    # consumer that called one anyway gets a typed refusal rather than an empty
    # result that reads as "this product has no data".
    if tool in ("traverse_context_graph", "locate_data"):
        from ..graph import graph_mcp  # noqa: PLC0415

        return graph_mcp.dispatch(
            scoped, tool=tool, args=args, product_id=product_id, grant=grant
        )

    if tool == "traverse_graph":
        return modes.traverse(scoped, grant=grant,
                              from_path=str(args.get("from_path", "")),
                              depth=min(int(args.get("depth", 2)), 3))
    if tool == "resolve_entity":
        from ..gateway import entity_resolution  # noqa: PLC0415

        return entity_resolution.resolve(
            scoped, grant=grant, row_filters=row_filters or [], actor=actor,
            term=str(args.get("term", "")),
            concept_path=(str(args["concept_path"])
                          if args.get("concept_path") else None),
        )
    if tool == "query_table":
        from ..gateway import dataquery  # noqa: PLC0415

        return dataquery.run(
            scoped, grant=grant, row_filters=row_filters or [], actor=actor,
            concept_path=str(args.get("concept_path", "")),
            columns=args.get("columns") or None, limit=args.get("limit"),
        )
    if tool in ("validate_product_structure", "check_product_health"):
        from datetime import date  # noqa: PLC0415

        from ..okf import conformance, exporter  # noqa: PLC0415

        bundle = exporter.bundle_for_lake(
            scoped, lake_id=grant.lake_id, product_id=grant.product_id,
            # F1: the grant's pin, so a frozen version exports what it froze.
            coord=_pin_of(scoped, grant))
        if tool == "validate_product_structure":
            return conformance.check_conformance(bundle).as_dict()
        as_of = args.get("as_of")
        report = conformance.health(
            bundle, as_of=date.fromisoformat(as_of) if as_of else None)
        payload = report.as_dict()
        signal = args.get("signal")
        if signal in payload:
            return {"signal": signal, "counts": payload["counts"],
                    "findings": payload[signal]}
        return {"counts": payload["counts"], "concepts": payload.get("concepts"),
                "note": "Advisory only — none of this invalidates the knowledge. "
                        "Pass `signal` to see the concepts behind a count."}
    if tool == "rate_answer":
        return modes.record_feedback(
            scoped, ledger_entry_id=uuid.UUID(str(args.get("ledger_id"))),
            vote=args.get("vote"), reason=args.get("reason"),
            org_id=consumer.org_id,
            service_account_id=consumer.service_account_id, principal=consumer)
    return {}


def _request_access(scoped, consumer, args: dict[str, Any]) -> dict[str, Any]:
    """File an access request as a review item. A PROPOSAL, never a grant.

    Deliberately the only write this surface has beyond a vote, and it writes
    into the queue a human already works — the approval engine is the HITL, and
    it exists. A tool that minted a grant would be the way around the door
    rather than the way through it.
    """
    try:
        product_id = uuid.UUID(str(args.get("product_id")))
    except (TypeError, ValueError):
        raise invalid_action(
            reason_code="CONSUMPTION_INVALID_PRODUCT",
            message="product_id must be a product uuid, from `search_products`.",
        ) from None

    reason = str(args.get("reason") or "").strip()
    if not reason:
        raise invalid_action(
            reason_code="CONSUMPTION_REASON_REQUIRED",
            message="A reason is required — the approver reads it to decide.",
        )

    row = scoped.session.execute(
        sqltext("SELECT id, name, lake_id FROM helix_context_products "
                " WHERE org_id = :org AND id = :id"),
        {"org": consumer.org_id, "id": product_id},
    ).first()
    if row is None:
        return {"filed": False,
                "why": "No such product in this organisation.",
                "note": "Check the id against `search_products`."}
    if consumer.grant_for(product_id) is not None:
        return {"filed": False, "already_granted": True,
                "note": "This token already reaches that product — use it."}

    scopes = [str(s) for s in (args.get("scopes") or ["index:read", "answer:read"])]
    dedupe = f"access-request:{consumer.service_account_id}:{product_id}"
    existing = scoped.session.execute(
        sqltext("SELECT id FROM helix_review_queue_items "
                " WHERE org_id = :org AND dedupe_key = :dk "
                "   AND state IN ('open','claimed','parked') LIMIT 1"),
        {"org": consumer.org_id, "dk": dedupe},
    ).scalar()
    if existing:
        return {"filed": True, "request_id": str(existing), "duplicate": True,
                "note": "A request from this consumer for this product is "
                        "already open. Do not proceed as though it were "
                        "approved — continue with what you can already reach."}

    request_id = uuid.uuid4()
    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_review_queue_items
              (id, org_id, lake_id, product_id, kind, dedupe_key, subject_kind,
               title, summary, origin_signal, channel, evidence_refs,
               state, data_class)
            VALUES (:id, :org, :lake, :pid, 'access_request', :dk, 'consumer',
                    :title, :summary, 'mcp', 'consumption',
                    CAST(:ev AS jsonb), 'open', 'operational_metadata')
            """
        ),
        {
            "id": request_id, "org": consumer.org_id, "lake": row.lake_id,
            "pid": product_id, "dk": dedupe,
            "title": f"{consumer.name} requests access to {row.name}",
            "summary": reason,
            "ev": _json({"consumer": consumer.name,
                         "service_account_id": str(consumer.service_account_id),
                         "scopes": scopes, "requested_via": "mcp"}),
        },
    )
    return {
        "filed": True, "request_id": str(request_id), "state": "open",
        "note": (
            "Filed for the owning workspace to approve in Helix. NOTHING is "
            "granted yet — do not build as though this product were reachable. "
            "Report this request id to the human and continue with what you can "
            "already reach."
        ),
    }


def _json(value: Any) -> str:
    import json  # noqa: PLC0415

    return json.dumps(value, default=str)


def render_text(tool: str, payload: Any) -> str:
    """Prose beside the structure, for clients that show only text."""
    from ..api.mcp_routes import _render  # noqa: PLC0415

    return _render(tool, payload)


# --------------------------------------------------------------------------- #
#  Resource reads
# --------------------------------------------------------------------------- #
def read_resource(scoped, consumer, uri: str) -> list[dict[str, Any]]:
    """One `helix://` URI, through the same door as the equivalent tool."""
    kind, product_id, leaf, argument = resources.parse(uri)

    if kind == "products":
        return [resources.contents(uri, {"products": _granted_products(scoped, consumer)})]
    if kind != "product" or product_id is None:
        raise KeyError(uri)

    scope = resources.SCOPE_FOR_LEAF.get(leaf)
    if scope is None:
        raise KeyError(uri)

    decision = pep.authorise(scoped, consumer, product_id=product_id, scope=scope)
    if not decision.allowed:
        raise PermissionError(f"{decision.denial_message} {decision.remediation}")
    grant = decision.as_grant()

    if leaf in ("", "index"):
        payload = modes.index(scoped, grant=grant)
    elif leaf == "metrics":
        payload = modes.metrics(scoped, grant=grant)
    elif leaf == "governance":
        payload = modes.search(scoped, query="rule policy definition obligation",
                               grant=grant, limit=50)
    elif leaf == "health":
        from datetime import date  # noqa: PLC0415

        from ..okf import conformance, exporter  # noqa: PLC0415

        bundle = exporter.bundle_for_lake(
            scoped, lake_id=grant.lake_id, product_id=grant.product_id,
            # F1: the grant's pin, so a frozen version exports what it froze.
            coord=_pin_of(scoped, grant))
        payload = conformance.health(bundle, as_of=date.today()).as_dict()
    elif leaf == "bundle":
        from ..okf import exporter  # noqa: PLC0415

        bundle = exporter.bundle_for_lake(
            scoped, lake_id=grant.lake_id, product_id=grant.product_id,
            # F1: the grant's pin, so a frozen version exports what it froze.
            coord=_pin_of(scoped, grant))
        payload = bundle.as_dict() if hasattr(bundle, "as_dict") else bundle
    elif leaf == "concept":
        payload = modes.get_concept(scoped, path=argument, grant=grant)
    elif leaf == "neighbourhood":
        payload = modes.traverse(scoped, grant=grant, from_path=argument, depth=2)
    else:
        raise KeyError(uri)

    return [resources.contents(uri, payload)]


# --------------------------------------------------------------------------- #
#  The dispatcher
# --------------------------------------------------------------------------- #
def handle(
    scoped, consumer, body: dict[str, Any], *,
    product_id: uuid.UUID | None,
    session: protocol.Session | None = None,
) -> dict[str, Any] | None:
    """One JSON-RPC message in, one response out — or `None` for a notification."""
    method = str(body.get("method") or "")
    params = body.get("params") or {}
    req_id = body.get("id")

    if protocol.is_notification(body):
        # Accepted and answered with nothing. `notifications/initialized` is the
        # common one; a response to it puts an unmatched message on the client's
        # wire and several frameworks close the connection over it.
        return None

    org_level = product_id is None

    if method == "initialize":
        version = protocol.negotiate(str(params.get("protocolVersion") or ""))
        name, policy = "the organisation's context", ""
        if not org_level:
            decision = pep.authorise(scoped, consumer, product_id=product_id,
                                     scope="index:read")
            name, policy = product_context(scoped, consumer, product_id, decision)
        return protocol.ok(req_id, {
            "protocolVersion": version,
            "capabilities": protocol.capabilities(),
            "serverInfo": {
                "name": "helix" if org_level else f"helix-{name}",
                "title": "Context Helix",
                "version": SERVER_VERSION,
            },
            "instructions": instructions(name, policy, org_level=org_level),
        })

    if method == "ping":
        return protocol.ok(req_id, {})

    if method == "logging/setLevel":
        if session is not None:
            session.log_level = str(params.get("level") or "info")
        return protocol.ok(req_id, {})

    if method == "tools/list":
        return protocol.ok(req_id, {"tools": tools.wire(_visible_tools(
            scoped, consumer, product_id, org_level=org_level))})

    if method == "prompts/list":
        return protocol.ok(req_id, {"prompts": workflows.listing()})

    if method == "prompts/get":
        name = str(params.get("name") or "")
        try:
            note = ""
            if not org_level:
                note = (f"You are connected to one product (`{product_id}`). "
                        f"Where a stage says to discover products, use this one.")
            return protocol.ok(req_id, workflows.render(
                name, params.get("arguments") or {}, product_note=note))
        except KeyError:
            return protocol.err(req_id, protocol.INVALID_PARAMS,
                                f"No workflow named {name!r}.",
                                {"available": sorted(workflows.WORKFLOWS)})

    if method == "resources/list":
        if org_level:
            return protocol.ok(req_id, {"resources": [{
                "uri": "helix://products",
                "name": "Context Products",
                "title": "Context Products",
                "description": "Every Context Product this token can reach.",
                "mimeType": "application/json",
            }]})
        decision = pep.authorise(scoped, consumer, product_id=product_id,
                                 scope="index:read")
        name, _ = product_context(scoped, consumer, product_id, decision)
        return protocol.ok(req_id, {
            "resources": resources.listing(product_id, name, may=consumer.may)})

    if method == "resources/templates/list":
        return protocol.ok(req_id, {"resourceTemplates": (
            [] if org_level else resources.templates(product_id, may=consumer.may))})

    if method == "resources/read":
        uri = str(params.get("uri") or "")
        try:
            return protocol.ok(req_id, {"contents": read_resource(scoped, consumer, uri)})
        except KeyError:
            return protocol.err(req_id, protocol.RESOURCE_NOT_FOUND,
                                f"No resource at {uri!r}.")
        except PermissionError as exc:
            return protocol.err(req_id, protocol.INVALID_PARAMS, str(exc))
        except HelixError as exc:
            return protocol.err(req_id, protocol.INTERNAL_ERROR, exc.message)

    if method == "completion/complete":
        return protocol.ok(req_id, _complete(scoped, consumer, product_id, params))

    if method == "tools/call":
        return _call(scoped, consumer, params, req_id, product_id, org_level=org_level)

    return protocol.err(req_id, protocol.METHOD_NOT_FOUND,
                        f"Method {method!r} is not supported.",
                        {"supported": [
                            "initialize", "ping", "tools/list", "tools/call",
                            "resources/list", "resources/templates/list",
                            "resources/read", "prompts/list", "prompts/get",
                            "completion/complete", "logging/setLevel"]})



def _method_of(scoped, product_id) -> str | None:
    """This product's compilation method, for tool visibility.

    Returns None on any failure rather than raising: tool DISCOVERY must not
    break because a lookup did, and the worst case of a None here is a consumer
    not being offered a tool — which is the same position they were in before
    the tool existed.
    """
    if product_id is None:
        return None
    try:
        from sqlalchemy import text as _sqltext  # noqa: PLC0415

        return scoped.session.execute(
            _sqltext(
                "SELECT compilation_method FROM helix_context_products "
                " WHERE id = :p AND org_id = helix_current_org()"
            ),
            {"p": product_id},
        ).scalar()
    except Exception:  # noqa: BLE001
        return None


def _visible_tools(scoped, consumer, product_id, *, org_level: bool) -> list[dict[str, Any]]:
    if org_level:
        return [t for t in tools.org_catalogue() if tools.visible(t, may=consumer.may)]
    decision = pep.authorise(scoped, consumer, product_id=product_id, scope="index:read")
    name, policy = product_context(scoped, consumer, product_id, decision)
    # The org tools travel with the product mount too: a client connected to one
    # product still needs to discover a second one when the question spans them,
    # and telling it to reconnect somewhere else mid-task is not an answer.
    return [
        t for t in (*tools.catalogue(name, policy, method=_method_of(scoped, product_id)),
                    *tools.org_catalogue())
        if tools.visible(t, may=consumer.may)
    ]


def _complete(scoped, consumer, product_id, params: dict[str, Any]) -> dict[str, Any]:
    """Argument autocomplete. Concept paths and workflow arguments.

    Small, and it removes the commonest failure in the whole surface: a model
    inventing a plausible concept path, getting `not found`, and concluding the
    product does not cover the topic.
    """
    ref = params.get("ref") or {}
    argument = params.get("argument") or {}
    value = str(argument.get("value") or "").lower()

    if ref.get("type") == "ref/prompt":
        spec = workflows.WORKFLOWS.get(str(ref.get("name") or ""))
        if spec and argument.get("name") == "agent_kind":
            options = ["conversational", "autonomous", "voice", "workflow"]
            hits = [o for o in options if o.startswith(value)] or options
            return {"completion": {"values": hits, "total": len(hits), "hasMore": False}}
        return {"completion": {"values": [], "total": 0, "hasMore": False}}

    if product_id is not None and argument.get("name") in ("path", "from_path", "concept_path"):
        decision = pep.authorise(scoped, consumer, product_id=product_id,
                                 scope="index:read")
        if decision.allowed:
            index = modes.index(scoped, grant=decision.as_grant())
            paths = [
                str(item.get("path"))
                for item in (index.get("concepts") or index.get("items") or [])
                if str(item.get("path", "")).lower().find(value) >= 0
            ][:100]
            return {"completion": {"values": paths, "total": len(paths),
                                   "hasMore": len(paths) >= 100}}
    return {"completion": {"values": [], "total": 0, "hasMore": False}}


def _call(scoped, consumer, params, req_id, product_id, *, org_level: bool):
    tool = str(params.get("name") or "")
    args = params.get("arguments") or {}
    started = time.monotonic()

    known = {t["name"]: t for t in (*tools.catalogue("", ""), *tools.org_catalogue())}
    spec = known.get(tool)
    if spec is None:
        return protocol.err(req_id, protocol.INVALID_PARAMS,
                            f"No tool named {tool!r}.", {"available": sorted(known)})

    #: Tools that need no product. On the org mount there is no product to
    #: authorise against, and demanding one would make discovery impossible.
    org_only = {"search_products", "request_product_access"}
    if org_level and tool not in org_only:
        return protocol.ok(req_id, {
            "content": [{"type": "text", "text":
                         f"`{tool}` needs a product. Call `search_products` "
                         f"first, then connect to that product's endpoint."}],
            "isError": True,
        })

    def refused(text: str):
        pep.record_call(scoped, consumer, surface="mcp", operation=tool,
                        outcome="refused", product_id=product_id)
        return protocol.ok(req_id, {
            "content": [{"type": "text", "text": text}], "isError": True})

    try:
        if tool in org_only:
            consumer.require(spec["scope"])
            payload = dispatch_tool(scoped, consumer, None, tool, args, product_id)
            pep.record_call(scoped, consumer, surface="mcp", operation=tool,
                            outcome="answer", product_id=product_id,
                            latency_ms=int((time.monotonic() - started) * 1000))
            return protocol.ok(req_id, {
                "content": [{"type": "text", "text": _json(payload)}],
                "structuredContent": payload, "isError": False})

        required = spec.get("requires", [spec["scope"]])
        decisions = [pep.authorise(scoped, consumer, product_id=product_id, scope=s)
                     for s in required]
        by_scope = dict(zip(required, decisions))
        denied = next((d for d in decisions if not d.allowed), None)
        if denied is not None:
            return refused(f"{denied.denial_message} {denied.remediation}")

        decision = decisions[0]
        grant = decision.as_grant()
        payload = dispatch_tool(
            scoped, consumer, grant, tool, args, product_id,
            row_filters=(by_scope["data:query"].row_filters
                         if tool == "ask_with_live_data" else decision.row_filters),
        )
        pep.record_call(
            scoped, consumer, surface="mcp", operation=tool, outcome="answer",
            product_id=product_id, grant_id=grant.id,
            latency_ms=int((time.monotonic() - started) * 1000),
            actions=[a for d in decisions for a in d.actions],
            ledger_entry_id=(uuid.UUID(payload["ledger_id"])
                             if isinstance(payload, dict) and payload.get("ledger_id")
                             else None),
        )

        content: list[dict[str, Any]] = [
            {"type": "text", "text": render_text(tool, payload)}]
        # Citations become resource LINKS. Nine cited concepts cost nine URIs
        # instead of nine bodies, and the client fetches only what is opened.
        for citation in (payload.get("citations") or [])[:20] if isinstance(payload, dict) else []:
            path = str(citation.get("path") or "")
            if path:
                content.append(resources.link(
                    resources.concept_uri(product_id, path),
                    citation.get("title") or path,
                    f"{citation.get('type', 'Concept')}"))
        return protocol.ok(req_id, {
            "content": content, "structuredContent": payload, "isError": False})

    except HelixError as exc:
        pep.record_call(scoped, consumer, surface="mcp", operation=tool,
                        outcome="error", product_id=product_id)
        return protocol.ok(req_id, {
            "content": [{"type": "text",
                         "text": f"{exc.message} {getattr(exc, 'remediation', '')}"}],
            "isError": True})
