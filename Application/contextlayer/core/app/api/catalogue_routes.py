"""The Catalogue — **the organisation's approved supply chain for the AI plane.**

A platform that governs context but not the models reading that context, the
tools computing against it, or the servers exposing it, is only half governed.
This module serves the four shelves the Catalogue hub is made of, beyond the
connections and models that already have their own routes:

* **MCP servers** — the hardened endpoint an outside agent connects to, and the
  client configuration it needs. Registering one is the moment a product stops
  being internal, so it carries an owner, a transport and an auth method rather
  than being a URL somebody pasted into a chat.
* **Governed reference tools** — the effective-dated FX, calendar and tax data
  behind deterministic arithmetic. **This is the no-LLM-math law made
  operational**: a model that computes a working-day count is guessing, so the
  count comes from a dated table a person can point at.
* **Skills** — expertise as a governed asset, surfaced on the shelf because a
  Skill is as much a sanctioned artifact as a model endpoint.
* **The internal exchange** — finished products other teams in this org have
  published, with the trust signals that let a consuming team judge them
  without asking the owner.

Every shelf answers the same question in its own vocabulary: *what has this
organisation actually approved, and who signed for it?*
"""
from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import text as sqltext

from .. import ledger
from ..db.session import Principal, TenantSession
from ..errors import invalid_action, not_found
from .deps import get_principal, get_scoped, requires
from .mcp_routes import _public_base

router = APIRouter(prefix="/helix/api/v1", tags=["catalogue"])


# --------------------------------------------------------------------------- #
#  MCP — the door an outside agent knocks on
# --------------------------------------------------------------------------- #
#: The transports the gateway can actually serve. Listed rather than free-text
#: because "we support MCP" is not a deployment instruction — an agent needs to
#: know whether to open an SSE stream or POST to an HTTP endpoint.
MCP_TRANSPORTS = ("streamable_http", "sse", "stdio")

#: What the server exposes. Mode 1 is one tool that does the thinking for the
#: caller; Mode 2 hands over primitives and lets the caller's model think. They
#: are certified differently — Mode 1 certifies ANSWERS, Mode 2 certifies
#: retrieval quality — so the surface is recorded, never inferred.
MCP_SURFACES = {
    "ask": {
        "label": "Mode 1 · ask",
        "tools": ["ask"],
        "blurb": "One tool. The full pipeline runs server-side and returns an answer with citations, "
                 "the product version and a ledger id.",
        "certifies": "answers",
    },
    "primitives": {
        "label": "Mode 2 · primitives",
        "tools": [
            "index", "search", "get_concept", "traverse", "query_table",
            "ask_with_live_data",
        ],
        "blurb": "Progressive disclosure. The caller's own model does the reasoning against governed "
                 "primitives.",
        "certifies": "retrieval quality, not synthesis",
    },
}


@router.get("/catalogue/mcp")
def list_mcp(scoped: TenantSession = Depends(get_scoped)) -> dict[str, Any]:
    """Every MCP endpoint this organisation exposes, and what reaches it.

    An MCP server is not a separate security model — it is the same policy door
    as every other consumption path, wearing a protocol. So each row carries the
    grants behind it: a server with no grants serves nobody, which is a
    configuration mistake that otherwise only shows up as a silent 403 in
    somebody else's agent logs.
    """
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT p.id AS product_id, p.name AS product_name, p.key AS product_key,
                   l.name AS lake_name,
                   pv.version, pv.stage,
                   (SELECT count(*) FROM helix_consumption_grants g
                     WHERE g.product_id = p.id AND g.revoked_at IS NULL) AS grants,
                   (SELECT count(*) FROM helix_consumption_grants g
                     JOIN helix_consumers c ON c.id = g.consumer_id
                     WHERE g.product_id = p.id AND g.revoked_at IS NULL
                       AND c.kind IN ('agent','copilot','coding_agent')) AS agent_grants
            FROM helix_context_products p
            JOIN helix_lakes l ON l.id = p.lake_id
            LEFT JOIN helix_product_versions pv ON pv.id = p.current_prod_version_id
            WHERE p.deleted_at IS NULL
            ORDER BY p.name
            """
        )
    ).all()

    servers = []
    for r in rows:
        # The endpoint is DERIVED from the product key rather than stored, so it
        # cannot drift from the product it serves. A stored URL that no longer
        # matches its product is a support ticket nobody can reproduce.
        servers.append(
            {
                "product_id": str(r.product_id),
                "product": r.product_name,
                "lake": r.lake_name,
                "endpoint": f"/mcp/v1/{r.product_key}",
                "serving_version": r.version,
                "stage": r.stage,
                # Unpublished products are listed, and say so. Hiding them would
                # make "why can't my agent see it?" unanswerable from this screen.
                "live": bool(r.version),
                "grants": r.grants,
                "agent_grants": r.agent_grants,
                "surfaces": list(MCP_SURFACES),
            }
        )

    return {
        "servers": servers,
        "transports": list(MCP_TRANSPORTS),
        "surfaces": [{"id": k, **v} for k, v in MCP_SURFACES.items()],
        "auth": {
            "method": "bearer",
            "token_shape": "<org>.<token_id>.<secret>",
            "note": (
                "Short-lived tokens issued per consumer, never a forever-key. The org claim is a "
                "hint that sets the tenant context; the session row is the proof."
            ),
        },
        "note": (
            "An MCP server is the same policy door as every other consumption path, wearing a "
            "protocol. Masking, scoping and the ledger apply identically — whether an answer left "
            "through MCP, the SDK or the Copilot is a transport detail, not a governance one."
        ),
    }


@router.get("/catalogue/mcp/{product_id}/client-config")
def mcp_client_config(
    product_id: uuid.UUID, request: Request,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """The block a consuming team pastes into their agent's config.

    Generated rather than documented, because a config in a wiki drifts from the
    server the day the server changes. The credential is deliberately a
    placeholder: this endpoint never returns a token, and the team requests one
    through a grant like any other consumer.
    """
    p = scoped.session.execute(
        sqltext(
            "SELECT p.id, p.key, p.name, l.name AS lake_name "
            "FROM helix_context_products p JOIN helix_lakes l ON l.id = p.lake_id "
            "WHERE p.id = :id"
        ),
        {"id": product_id},
    ).first()
    if p is None:
        raise not_found(message="No such context product.")

    return {
        "product": {"id": str(p.id), "key": p.key, "name": p.name, "lake": p.lake_name},
        "config": {
            "mcpServers": {
                # THE HOST AND THE PATH WERE BOTH WRONG.
                #
                # `<your-helix-host>` asked the reader to substitute something,
                # which is a step they get wrong once and then report the
                # integration as broken. And `/mcp/v1/{key}` is a route that no
                # longer exists -- the endpoint is `/v2/mcp/{product_id}`, keyed
                # by ID rather than by key. A snippet that is generated rather
                # than documented exists precisely so it cannot say this.
                f"helix-{p.key}": {
                    "type": "streamable_http",
                    "url": f"{_public_base(request)}/v2/mcp/{p.id}",
                    "headers": {"Authorization": "Bearer ${HELIX_TOKEN}"},
                }
            }
        },
        "environment": {"HELIX_TOKEN": "<issued per consumer — never checked into a repository>"},
        "next_steps": [
            "Register a service account for the agent, with a named accountable owner.",
            "Request a grant against this product — scopes, masking and a TTL.",
            "Hold a Test-pinned grant for UAT before the Prod grant issues.",
        ],
        "warning": (
            "This endpoint never returns a token. A credential handed out by a catalogue screen is "
            "a credential nobody approved."
        ),
    }


# --------------------------------------------------------------------------- #
#  Governed reference tools — the no-LLM-math law, made operational
# --------------------------------------------------------------------------- #
@router.get("/catalogue/reference-tools")
def reference_tools(scoped: TenantSession = Depends(get_scoped)) -> dict[str, Any]:
    """The deterministic arithmetic a model is never allowed to perform itself.

    Each tool is backed by **effective-dated** data, which is the property that
    matters: a tax slab that changed in April must still compute March correctly,
    and a tool that silently uses today's table for a historical question
    produces a confident wrong number nobody can trace.
    """
    from ..autopilot.tools import REFERENCE_TOOLS

    # Loaded datasets, if the tenant has any. Absence is reported as absence —
    # a tool with no data behind it is listed as unavailable rather than
    # silently degrading to a model call, which is the exact failure the
    # no-LLM-math law exists to prevent.
    loaded: dict[str, Any] = {}
    try:
        # Nested, for the same reason as the hub below: this table is optional in
        # some deployments, and a missing-table error must not abort the
        # surrounding transaction and take every later query down with it.
        with scoped.session.begin_nested():
            rows = scoped.session.execute(
                sqltext(
                    """
                    SELECT tool_key, count(*) AS n,
                           min(effective_from) AS earliest,
                           max(effective_from) AS latest
                    FROM helix_reference_data
                    GROUP BY tool_key
                    """
                )
            ).all()
        loaded = {
            r.tool_key: {
                "rows": r.n,
                "earliest": r.earliest.isoformat() if r.earliest else None,
                "latest": r.latest.isoformat() if r.latest else None,
            }
            for r in rows
        }
    except Exception:  # noqa: BLE001
        # No dataset table in this deployment. Reported below as "no dataset",
        # never as a working tool — a reference tool that quietly falls back to
        # a model is the exact failure the no-LLM-math law exists to prevent.
        loaded = {}

    tools = []
    for key, description in REFERENCE_TOOLS.items():
        data = loaded.get(key)
        tools.append(
            {
                "key": key,
                "description": description,
                "effective_dated": True,
                "has_dataset": bool(data),
                "dataset": data,
                "status": "available" if data else "no dataset loaded",
                "degrades_to": (
                    "Refusal. A reference tool with no dataset returns nothing rather than "
                    "falling back to a model — a generated exchange rate is a fabricated number."
                ),
            }
        )

    return {
        "tools": tools,
        "law": (
            "Deterministic arithmetic belongs in a dated table, never in a model. A model that "
            "computes a working-day count is guessing, and a guess that looks like a calculation "
            "is the most expensive kind of wrong."
        ),
        "loaded_count": sum(1 for t in tools if t["has_dataset"]),
    }


# --------------------------------------------------------------------------- #
#  Skills — expertise as a governed asset
# --------------------------------------------------------------------------- #
@router.get("/catalogue/skills")
def skills(scoped: TenantSession = Depends(get_scoped)) -> dict[str, Any]:
    """Skills across every lake, on the shelf beside models and tools.

    A Skill is as much a sanctioned artifact as a model endpoint: it encodes
    *when and why*, and binds to a deterministic artifact for the *how*. Listing
    them here rather than only inside a lake is deliberate — the question
    *"what expertise has this organisation actually governed?"* is an
    organisation-level question.
    """
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT c.id, c.path, c.title, c.description,
                   c.lifecycle, c.frontmatter, l.name AS lake_name, l.id AS lake_id,
                   (SELECT count(*) FROM helix_edges e
                     JOIN helix_edge_type_registry et ON et.id = e.edge_type_id
                     WHERE e.from_concept_id = c.id AND e.recorded_to IS NULL
                       AND et.key = 'invokes') AS invokes
            FROM helix_concepts c
            JOIN helix_node_type_registry nt ON nt.id = c.node_type_id
            JOIN helix_lakes l ON l.id = c.lake_id
            WHERE nt.key = 'Skill' AND c.recorded_to IS NULL AND c.lifecycle <> 'retired' AND l.deleted_at IS NULL
            ORDER BY c.title
            """
        )
    ).all()

    return {
        "skills": [
            {
                "id": str(r.id),
                "lake_id": str(r.lake_id),
                "lake": r.lake_name,
                "path": r.path,
                "title": r.title,
                "capability_statement": (r.frontmatter or {}).get("capability_statement")
                or r.description,
                "serves": (r.frontmatter or {}).get("serves") or [],
                "lifecycle": r.lifecycle,
                "invokes": r.invokes,
                # The registry constraint, surfaced where it can be acted on.
                # A Skill that invokes nothing is an opinion, and it will be
                # refused at promotion — better to see that here than there.
                "constraint_met": r.invokes > 0,
            }
            for r in rows
        ],
        "note": (
            "A Skill reasons; a Decision Rule evaluates; a Process maps. The markdown carries when "
            "and why, and the bound artifact carries the deterministic how — which is what "
            "preserves the no-LLM-math law."
        ),
    }


# --------------------------------------------------------------------------- #
#  The internal exchange
# --------------------------------------------------------------------------- #
@router.get("/catalogue/exchange")
def exchange(scoped: TenantSession = Depends(get_scoped)) -> dict[str, Any]:
    """Finished products other teams in this organisation have published.

    **Nobody joins anybody's workspace.** A consuming team discovers a product
    here, registers a service account, and requests a grant — the owner of the
    context decides. That is the whole point of an exchange over a shared
    workspace: access is a decision the owner makes about a named consumer, not
    a membership somebody inherits.

    Trust signals are shown so another team can judge a product without
    asking its owner: governance coverage, ownership, version, and freshness.
    """
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT p.id, p.key, p.name, p.description,
                   l.name AS lake_name,
                   pv.version AS live_version, pv.promoted_at,
                   (SELECT count(*) FROM helix_concepts c
                     WHERE c.lake_id = p.lake_id AND c.recorded_to IS NULL
                       AND c.lifecycle <> 'retired') AS concepts,
                   -- WHO TO ASK. Access here is a decision the OWNER makes
                   -- about a named consumer, so the one fact a browsing team
                   -- needs is who that is. Read the way the release console
                   -- reads it: a principal may carry no `display_name` while
                   -- the PERSON behind it does, and taking only the principal
                   -- showed a bare email for exactly those people.
                   COALESCE(own.display_name, ownp.display_name) AS owner_name,
                   own.email AS owner_email,
                   src.sources
            FROM helix_context_products p
            JOIN helix_lakes l ON l.id = p.lake_id
            JOIN helix_product_versions pv ON pv.id = p.current_prod_version_id
            LEFT JOIN platform_principals own ON own.id = p.owner_user_id
            LEFT JOIN platform_persons ownp ON ownp.id = own.person_id
            -- WHAT THIS PRODUCT ACTUALLY READS, with the precedence
            -- `product_routes.resolve_sources` uses: the product's own choice
            -- wins, otherwise it inherits the lake's. The same LATERAL the
            -- release console runs -- copied deliberately rather than
            -- simplified to "every binding on the lake", which would show a
            -- browsing team sources this product does not read.
            LEFT JOIN LATERAL (
                SELECT json_agg(json_build_object(
                           'name', c.name, 'kind', c.connector_kind)
                       ORDER BY c.name) AS sources
                  FROM helix_connections c
                  JOIN helix_source_bindings b
                    ON b.connection_id = c.id AND b.unbound_at IS NULL
                 WHERE b.product_id = p.id
                    OR (b.product_id IS NULL
                        AND b.lake_id = p.lake_id
                        AND NOT EXISTS (SELECT 1 FROM helix_source_bindings x
                                         WHERE x.product_id = p.id
                                           AND x.unbound_at IS NULL))
            ) src ON TRUE
            WHERE p.listing_state = 'published'
            ORDER BY pv.promoted_at DESC NULLS LAST, p.name
            """
        )
    ).all()

    return {
        "products": [
            {
                "id": str(r.id),
                "key": r.key,
                "name": r.name,
                "description": r.description,
                "lake": r.lake_name,
                "live_version": r.live_version,
                "promoted_at": r.promoted_at.isoformat() if r.promoted_at else None,
                "owner": {"name": r.owner_name, "email": r.owner_email},
                "sources": list(r.sources or []),
                "trust": {
                    # `certified_concepts` IS GONE FROM THE PAYLOAD, not merely
                    # unread. It rendered as "0 of 114 concepts certified" on
                    # every card, because certification is a workflow almost
                    # nothing has been through -- a governance score that is
                    # zero for everybody ranks nothing and reads as a fault in
                    # the product being browsed.
                    "total_concepts": r.concepts,
                },
            }
            for r in rows
        ],
    }


# --------------------------------------------------------------------------- #
#  The hub itself
# --------------------------------------------------------------------------- #
@router.get("/catalogue/hub")
def hub(scoped: TenantSession = Depends(get_scoped)) -> dict[str, Any]:
    """Counts for every shelf, so the hub can be a real index.

    **One statement, one round trip.** The first version ran fourteen separate
    counts, each wrapped in its own SAVEPOINT to stop a failure cascading — and
    against a pooled remote database that is fourteen × (SAVEPOINT + SELECT +
    RELEASE) ≈ forty round trips, which took fourteen seconds and timed the
    client out. The isolation was real; the cost of buying it that way was not.

    Scalar subqueries give the same protection for free: the statement either
    returns every count or fails as one, so there is no path where a wrong table
    name silently zeroes eight shelves while the ninth reports correctly. A
    total failure is reported as `degraded` rather than as a page of zeros,
    because a shelf reading zero must never be indistinguishable from a shelf
    that could not be read.
    """
    from ..api.model_routes import TASK_SLOTS
    from ..autopilot.tools import REFERENCE_TOOLS

    degraded: list[str] = None  # type: ignore[assignment]
    try:
        r = scoped.session.execute(
            sqltext(
                """
                SELECT
                  (SELECT count(*) FROM helix_connections)                              AS conn_total,
                  (SELECT count(*) FROM helix_connections WHERE status = 'active')       AS conn_active,
                  (SELECT count(*) FROM helix_connections
                    WHERE status NOT IN ('active','draft'))                              AS conn_bad,
                  (SELECT count(*) FROM helix_models)                       AS model_total,
                  (SELECT count(*) FROM helix_models
                    WHERE status = 'active')                                             AS model_active,
                  -- DISTINCT slot_key. Both readers compare this against the
                  -- eight slots that exist, and a mapping is per workspace,
                  -- lake, stage and fallback rank -- so `count(*)` reports
                  -- more bindings than there are slots to bind.
                  (SELECT count(DISTINCT slot_key) FROM helix_task_slot_mappings) AS slots_bound,
                  (SELECT count(*) FROM helix_context_products WHERE deleted_at IS NULL) AS products,
                  (SELECT count(*) FROM helix_context_products
                    WHERE current_prod_version_id IS NOT NULL)                           AS products_live,
                  (SELECT count(*) FROM helix_concepts c
                     JOIN helix_node_type_registry nt ON nt.id = c.node_type_id
                    WHERE nt.key = 'Skill' AND c.recorded_to IS NULL
                      AND c.lifecycle <> 'retired')                                      AS skills,
                  (SELECT count(*) FROM helix_node_type_registry
                    WHERE org_id = helix_current_org())                                  AS node_types,
                  (SELECT count(*) FROM helix_edge_type_registry
                    WHERE org_id = helix_current_org())                                  AS edge_types
                """
            )
        ).one()
        counts = dict(r._mapping)
    except Exception as exc:  # noqa: BLE001
        # One failure, reported once. Not fourteen silent zeros.
        degraded = [f"{type(exc).__name__}: {str(exc).splitlines()[0][:160]}"]
        counts = {k: 0 for k in (
            "conn_total", "conn_active", "conn_bad", "model_total", "model_active",
            "slots_bound", "products", "products_live", "skills", "node_types", "edge_types",
        )}

    return {
        "shelves": {
            "connections": {
                "total": counts["conn_total"],
                "active": counts["conn_active"],
                "unhealthy": counts["conn_bad"],
            },
            "models": {
                "total": counts["model_total"],
                "active": counts["model_active"],
                "slots": len(TASK_SLOTS),
                "bound_slots": counts["slots_bound"],
            },
            "mcp": {"servers": counts["products"], "live": counts["products_live"]},
            "reference_tools": {"total": len(REFERENCE_TOOLS)},
            "skills": counts["skills"],
            "types": {
                "node_types": counts["node_types"],
                "edge_types": counts["edge_types"],
            },
            "exchange": {
                "published": counts["products_live"],
                "total": counts["products"],
            },
        },
        "degraded": degraded,
        "note": (
            "One governance model across the whole AI supply chain: a model endpoint, a data "
            "source, an MCP server and a reference table are all registered, owned and revocable "
            "in the same way."
        ),
    }


# --------------------------------------------------------------------------- #
#  The INBOUND MCP registry — servers this organisation CONSUMES
# --------------------------------------------------------------------------- #
#
# Distinct from `/catalogue/mcp` above, which lists the endpoints Helix EXPOSES.
# Two directions, two routes, and the names say which: a single page called "MCP
# Servers" that mixed them is how a steward comes to believe a context product is
# an external dependency.
#
# The shelf itself lives in the platform mcp-service and is shared with Agent
# Fabric. Helix reads it scoped to its own product; registration, approval and
# credentials stay with the service that owns them.
@router.get("/catalogue/mcp-servers")
def list_consumed_mcp_servers() -> dict[str, Any]:
    """External MCP servers this product may consume.

    Degrades rather than fails. The MCP catalogue is a supporting surface, and a
    page that returns 500 because a sibling service is restarting is worse than
    one that says so and renders everything else — especially on a Catalogue
    screen where this is one card among several.
    """
    from ..connect import mcp_registry  # noqa: PLC0415

    try:
        servers = mcp_registry.list_servers()
    except mcp_registry.RegistryUnavailable as exc:
        return {
            "servers": [],
            "available": False,
            "note": str(exc),
        }

    return {
        "servers": [
            {
                "id": str(s.get("id") or ""),
                "name": s.get("server_name"),
                "description": s.get("description"),
                "transport": s.get("mode"),
                "url": s.get("url"),
                "status": s.get("status"),
                "is_active": s.get("is_active"),
                "environment": s.get("deployment_env"),
                "approval_status": s.get("approval_status"),
                "products": s.get("products"),
            }
            for s in servers
        ],
        "available": True,
        "note": (
            "Registered in the shared MCP catalogue. Agent Fabric and Context "
            "Helix read one shelf; a server appears here only if it names this "
            "product."
        ),
    }


@router.get("/catalogue/mcp-servers/{server_id}/tools")
def list_consumed_mcp_tools(server_id: str) -> dict[str, Any]:
    """What one registered server advertises, fetched live.

    Live rather than from the registration snapshot: a tool list that has changed
    since it was approved is precisely what a steward needs to see, and a cached
    list would hide the thing this view exists for.
    """
    from ..connect import mcp_registry  # noqa: PLC0415

    try:
        return {"tools": mcp_registry.list_tools(server_id), "available": True}
    except mcp_registry.RegistryUnavailable as exc:
        return {"tools": [], "available": False, "note": str(exc)}


class RegisterMcpServer(BaseModel):
    """One external MCP server, registered from Helix onto the shared shelf."""

    server_name: str = Field(min_length=2, max_length=120)
    url: str = Field(min_length=8)
    #: `streamable_http` is the transport MCP standardised on in 2025 and what
    #: current servers speak; `sse` is the older two-endpoint form, kept because
    #: servers in the field still speak only that. They are not interchangeable
    #: and cannot be told apart from the URL, which is why this is asked rather
    #: than inferred.
    transport: str = "streamable_http"
    description: str | None = None
    #: Static headers. For a governed server prefer `auth` below, which mints a
    #: fresh token per connection -- a bearer pasted here expires within the hour
    #: and survives revocation.
    headers: dict[str, str] | None = None
    #: `{"type": "oauth_client_credentials", "token_url": ..., "client_id": ...,
    #:   "client_secret": ...}`. Written to the platform vault, never returned.
    auth: dict[str, str] | None = None
    #: Offer this server to Agent Fabric as well. Off by default: a server
    #: reachable from one product's network is not automatically reachable from
    #: the other's, and a row claiming otherwise fails at somebody else's first
    #: tool call.
    also_agentfabric: bool = False


@router.post(
    "/catalogue/mcp-servers",
    status_code=201,
    dependencies=[Depends(requires("model.manage"))],
)
def register_consumed_mcp_server(body: RegisterMcpServer) -> dict[str, Any]:
    """Register an external MCP server this product may consume.

    Gated on `model.manage` -- the same permission that governs registering a
    model, and for the same reason: both decide which third party this
    organisation's context may be sent to. Reusing the existing permission rather
    than inventing `mcp.manage` keeps one answer to that question; a second
    permission nobody has assigned would make this endpoint unreachable and look
    like a bug.

    The row is written by the platform mcp-service, which owns the shelf and the
    vault. Helix starts the registration; it does not become a second writer.
    """
    from ..connect import mcp_registry  # noqa: PLC0415

    try:
        created = mcp_registry.register(
            server_name=body.server_name,
            url=body.url,
            transport=body.transport,
            description=body.description,
            headers=body.headers,
            auth=body.auth,
            also_agentfabric=body.also_agentfabric,
        )
    except mcp_registry.RegistryUnavailable as exc:
        raise invalid_action(
            reason_code="CATALOGUE_MCP_REGISTRATION_FAILED",
            message=str(exc),
        ) from exc

    return {
        "id": str(created.get("id") or ""),
        "name": created.get("server_name"),
        "transport": created.get("mode"),
        "products": created.get("products"),
        "note": (
            "Registered on the shared MCP catalogue. It is visible to Agent "
            "Fabric only if you offered it there."
        ),
    }
