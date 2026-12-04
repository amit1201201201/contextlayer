"""The read surface the platform UI is built on.

Every screen in the eight navigation areas reads from here. Nothing in this
module invents a number: where the platform has no data yet, the endpoint
returns an empty collection and the screen says so, rather than returning a
plausible figure that would quietly falsify the product's central claim —
that every number is traceable to a governed source.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import text as sqltext

from ..compile import registry
from ..db.session import Principal, TenantSession, scope_clause
from ..graph import api as graph_api
from ..graph.asof import TemporalCoordinate, coordinate_from_request
from ..okf import trust
from .deps import (
    CapabilitiesClient,
    UnboundIdentity,
    get_capabilities,
    get_principal,
    get_principal_or_identity,
    get_scoped,
    requires,
)

router = APIRouter(prefix="/helix/api/v1")


# Org-scoped by RLS, matching how `catalogue_routes` counts it for Context
# Connect. Narrowing further by the caller's visible lakes zeroed the count for
# any estate with a connection but no lake yet.
CONNECTION_ACTIVE = "SELECT count(*) FROM helix_connections WHERE status = 'active'"

# Same rule Context Connect uses for its "Failing" shelf. `draft` is unfinished
# setup, not a fault, so it counts as neither active nor failing.
CONNECTION_FAILING = (
    "SELECT count(*) FROM helix_connections WHERE status NOT IN ('active','draft')"
)


# --------------------------------------------------------------------------- #
#  Identity — what the shell renders its navigation from
# --------------------------------------------------------------------------- #
@router.get("/me", tags=["identity"])
def me(
    principal=Depends(get_principal_or_identity),
    caps: CapabilitiesClient = Depends(get_capabilities),
) -> dict[str, Any]:
    """The acting binding, and what it may reach.

    **The UI never enforces — it reflects.** It renders from this response and
    shows a disabled control with its reason rather than hiding it, because a
    missing button reads as a broken product while a disabled one teaches the
    rule. Enforcement lives in the API, which is why every route re-checks
    rather than trusting that the screen did.
    """
    # SIGNED IN, NOT YET IN AN ORGANISATION.
    #
    # A person who has just signed up holds no Helix binding, so there is no
    # Principal to resolve and no tenant to query. Refusing here made the
    # product unreachable: `/me` is the first call the shell makes, and a
    # refusal sent them back to sign-in.
    #
    # They get an honest empty answer instead -- who they are, no actions, no
    # areas -- and the shell renders with an empty navigation that says why.
    # Every other route still requires a real Principal, so nothing
    # tenant-scoped is reachable. There is nothing to reach.
    if isinstance(principal, UnboundIdentity):
        # THE CONSUMER FLOOR, so the product OPENS rather than refusing.
        #
        # This returned empty actions and empty areas, which rendered a bare
        # takeover page: signed in, nothing to look at, nowhere to go. What a
        # person expects on first sign-in is the product, with whatever a
        # consumer can see.
        #
        # `_areas_for` is given the SAME actions that are returned, so areas
        # stay DERIVED from actions -- the D3 invariant. Reporting one set and
        # deriving from another would be the defect this codebase removed.
        #
        # The floor is honest: `consumer` is what a person without a binding
        # holds, and it is exactly what AgentCore hands the same person. Every
        # tenant-scoped call still refuses -- not because the role is a
        # pretence, but because there is no organisation to scope it to, which
        # is a different axis and the shell says so in the content area.
        floor = ["helix.product.consume", "helix.ledger.read"]
        return {
            "user_id": None,
            "org_id": None,
            "role": "consumer",
            "display_name": principal.display_name,
            "email": principal.email,
            "org_name": None,
            "workspace_name": None,
            "actions": floor,
            "scope_paths": [],
            "areas": _areas_for(floor, ()),
            "area_actions": _area_actions_for(floor),
            # The shell branches on this rather than inferring from an empty
            # `areas`, which is also what a misconfigured binding looks like.
            # It is what tells the content area to explain instead of firing
            # requests that have no tenant to run against.
            "unbound": True,
        }

    resolved = caps.capabilities_for(principal)
    role = resolved.get("role", "consumer")
    return {
        "user_id": str(principal.user_id) if principal.user_id else None,
        "org_id": str(principal.org_id),
        "role": role,
        # WHO, not just what. The shell renders
        # `display_name ?? email ?? 'Signing in…'`, so omitting both left a
        # signed-in person looking permanently mid-sign-in. Resolved on the
        # principal, never read from a body parameter -- a caller must not be
        # able to assert whose name is shown.
        "display_name": getattr(principal, "_display_name", None),
        "email": getattr(principal, "_email", None),
        "org_name": getattr(principal, "_org_name", None),
        # Absent for a Super Admin by construction, not by omission -- see the
        # note on `PersonOrg.workspace_name` in the control plane.
        "workspace_name": getattr(principal, "_workspace_name", None),
        "actions": resolved.get("actions", []),
        "scope_paths": list(principal.scope_paths),
        "areas": _areas_for(resolved.get("actions", []), principal.scope_paths),
        # WHY, not just WHETHER -- Phase 2 item 6. The docstring above promises
        # "a disabled control with its reason"; this is the reason.
        "area_actions": _area_actions_for(resolved.get("actions", [])),
        "note": (
            "Breadth comes from the scope a binding sits at, never from stacking "
            "roles — a person holds exactly one live binding."
        ),
    }


#: The eight navigation areas, and how each narrows per persona.
#: `full` · `scoped` · `none` — a `none` area is genuinely absent from that
#: persona's sidebar rather than greyed, because existence never leaks.
#: AREA -> THE ACTIONS THAT MAKE IT VISIBLE. HELIX-RBAC-PLAN.md Part 3.1, D3.
#:
#: `_AREA_MATRIX` USED TO BE HERE AND IS DELETED. It was a hand-maintained dict
#: mapping role -> area -> access, and nothing checked it against
#: `platform_role_actions`, so the two drifted silently in BOTH directions:
#:
#:   * seen but unusable -- `reviewer` was given `catalogue: scoped` while
#:     holding none of `source.manage`, `connection.create` or `model.manage`.
#:     A Reviewer opening Catalogue found a screen whose every control refused
#:     them.
#:   * usable but unseen -- `consumer` holds `ledger.read`, and every area that
#:     could render a ledger was `none` for that role.
#:
#: Every action added to a role needed a second, manual edit there, and nothing
#: failed if it was forgotten. Areas are DERIVED now, so "can see" and "can do"
#: cannot disagree: they are the same fact asked twice.
_AREA_ACTIONS: dict[str, tuple[str, ...]] = {
    "dashboard":      ("lake.read",),
    "work":           ("queue.work", "proposal.open", "proposal.approve"),
    "lakes":          ("lake.read",),
    "catalogue":      ("source.manage", "connection.create", "model.manage",
                       "profile.manage"),
    "operations":     ("pulse.operate", "lake.compile"),
    # TWO SCREENS LIVE HERE, AND THEY ASK FOR DIFFERENT THINGS.
    #
    # This said `ledger.read` alone, from when the decision ledger was the only
    # thing in the area. FinOps -- Spend and Model rates -- was added to the
    # same area later and brought a much lower requirement with it: every route
    # behind it is gated on `lake.read`, and setting a rate is `model.manage`.
    # So the gate went on asking for the ledger's permission to open a page
    # about cost, and a Creator holding both was shown neither.
    #
    # ANY-OF, which is what this map has always meant: holding `lake.read`
    # opens the area and reaches FinOps.
    #
    # THIS MAP DECIDES VISIBILITY AND NOTHING ELSE, and `ledger.read` is the
    # sharpest case: no route anywhere asks for it. `GET /ledger/entries` a
    # thousand lines below carries `get_scoped` alone -- tenant isolation, not
    # authorisation -- so this entry has never withheld the ledger from
    # anybody, only the link to it. Widening the tuple therefore grants no
    # reading that was refused before. If the ledger is ever to be gated on a
    # capability, the guard belongs on that route; adding names here would look
    # like it had been done without doing it.
    "observability":  ("ledger.read", "lake.read"),
    "governance":     ("grant.manage", "access.recertify", "role.grant"),
    "administration": ("role.grant", "access.recertify"),
    "copilot":        ("product.consume",),
}


def _areas_for(actions, scope_paths=()) -> dict[str, str]:
    """Which areas this binding reaches, and how much of each.

    VISIBILITY COMES FROM THE ACTIONS. An area is reachable when the binding
    holds ANY of the actions that area is built on -- so a screen is never
    offered to somebody every control on it would refuse, and never withheld
    from somebody who holds the action it renders.

    BREADTH COMES FROM THE SCOPE, which is what this endpoint's own note has
    always said: "breadth comes from the scope a binding sits at, never from
    stacking roles." An org-scoped binding (`org.acme`, two labels) sees the
    whole organisation and reports `full`; a workspace-scoped one
    (`org.acme.hr`) sees its own corner and reports `scoped`. That is a fact
    about the binding rather than a label somebody assigned to a role.

    The wildcard is the development capability map, which returns `*` and no
    control plane. Treated as org-scoped, so a laptop behaves like a
    deployment rather than like the most restricted persona.
    """
    # A BARE STRING IS A CALLER BUG, NOT AN EMPTY GRANT.
    #
    # This function used to take a ROLE. A caller left on the old signature
    # passes `"super_admin"`, which is iterable, so the set comprehension below
    # reads its CHARACTERS as actions, matches nothing, and returns `none` for
    # every area -- an empty navigation rail for the most privileged persona,
    # with nothing raised anywhere. That is exactly what happened to
    # `auth_routes.py` when the signature changed.
    #
    # Failing loudly here is the difference between a five-minute fix and a
    # product that looks broken to whoever signed in.
    if isinstance(actions, str):
        raise TypeError(
            "_areas_for takes a collection of actions, not a role. A string "
            "here reads as its own characters and silently denies everything.")

    held = {a.removeprefix("helix.") for a in (actions or ())}
    wildcard = "*" in held

    # An org-level binding names two labels: `org.<slug>`. Anything deeper is a
    # workspace. No binding at all is the narrowest answer, not the widest.
    breadth = "scoped"
    if wildcard or any(len([x for x in (p or "").split(".") if x]) <= 2
                       for p in (scope_paths or ())):
        breadth = "full"

    def reachable(area: str, needed: tuple[str, ...]) -> bool:
        """THE PAGE PERMISSION DECIDES, WHERE ONE EXISTS.

        `helix.view_<area>_page` (platform migration 0032) is the thing an
        operator ticks on Access Control, and it is the same shape Agent
        Fabric has had all along. Where a role carries page grants, they are
        the answer — which is what makes "this role may not open Operations"
        expressible without also revoking `pulse.operate`, something the
        any-of rule below cannot say.

        THE OLD RULE IS THE FALLBACK, and it has to be. A role seeded before
        0032, or one created by the New Role button and never given a page
        grant, would otherwise resolve to an EMPTY RAIL — signed in, holding
        real capabilities, and shown nothing. Falling back to "holds any
        action this area is built on" keeps that person working.
        """
        if wildcard:
            return True
        if f"view_{area}_page" in held:
            return True
        # Only fall back for a binding that names no page at all. A role WITH
        # page grants that omits this one is a deliberate refusal, and reading
        # it as an oversight would make the checkbox decorative.
        if any_page_grant:
            return False
        return bool(held.intersection(needed))

    any_page_grant = any(a.startswith("view_") and a.endswith("_page") for a in held)

    return {
        area: (breadth if reachable(area, needed) else "none")
        for area, needed in _AREA_ACTIONS.items()
    }


def _area_actions_for(actions) -> dict[str, dict[str, list[str]]]:
    """Per area: which of its actions this binding HOLDS, and which it LACKS.

    PHASE 2 ITEM 6, and the point is the shared `_AREA_ACTIONS` above rather
    than the shape returned. `/me` already told the shell which areas to draw;
    it did not say WHY a control inside one refuses, so a UI wanting to grey a
    button with a reason had two options and both were wrong: hide it (a
    missing button reads as a broken product) or keep its own copy of which
    action each control needs (which is `_AREA_MATRIX` again, one layer in).

    Derived from the same dict `_areas_for` reads, so the greyed reason and the
    server's refusal cannot disagree -- they are the same fact asked twice.

    `missing` is the useful half: it is exactly what a person would have to be
    granted for that control to work, which is what an admin needs to hear when
    the answer to "why can't I click this" comes back.
    """
    if isinstance(actions, str):
        raise TypeError(
            "_area_actions_for takes a collection of actions, not a role. A "
            "string here reads as its own characters and reports every action "
            "missing, which greys the entire product for its most senior user.")

    held = {a.removeprefix("helix.") for a in (actions or ())}
    wildcard = "*" in held

    return {
        area: {
            "held": sorted(needed if wildcard else held.intersection(needed)),
            # The wildcard is the dev map. It holds everything, so nothing is
            # missing -- reporting the full list as missing would grey a laptop
            # while a real deployment rendered fine, which is the failure that
            # only shows up after it ships.
            "missing": [] if wildcard else sorted(set(needed) - held),
        }
        for area, needed in _AREA_ACTIONS.items()
    }


def _portfolio_filter(scoped, acting, column: str) -> tuple[str, dict[str, Any]]:
    """Whose work may this caller see. **Both portfolios, one function.**

    Scope was already applied and was already doing its job — every lake here
    sits under `org.pwc.finance` and so does the Creator's binding, so all of
    them are correctly inside their scope. What scope cannot express is that
    sharing a workspace with somebody is not a reason to browse their work.

    TWO RULES ON THE SAME COLUMN, and they are different axes:

    OVERSIGHT — whoever approves other people's work has to be able to see it,
    or they cannot review what they are being asked to approve.
    `proposal.approve` is exactly that set: workspace_admin, reviewer, and
    super_admin through the `*` wildcard. Everyone else sees only their own.

    SENIORITY — an approver sees DOWN the ladder and never up. Oversight alone
    let a Workspace Admin browse the Super Admin's lakes and their released
    products, because holding `proposal.approve` switched the filter off
    entirely rather than narrowing it. Being senior enough to review a Creator
    is not the same as being entitled to a Super Admin's portfolio, and
    `ROLE_RANK` is the only place that ordering exists.

    ASKED AS A SUBQUERY, not as a precomputed list of user ids. One statement,
    no second round trip, and no window in which a binding changes between
    resolving the ids and running the read they are meant to filter.

    AN OWNERLESS ROW STAYS VISIBLE, the same compatibility branch the edit rule
    takes. `owner_user_id` is written only on rows created since it was added,
    and hiding every older lake from everyone at once is how a control gets
    reverted rather than kept.

    WRITTEN ONCE. This was two copies, one per endpoint, and `/lakes` gained
    the ownership rule while `/operations/products` did not — so a Creator who
    owned nothing saw zero lakes and still saw every product in the workspace.
    """
    from ..autopilot import governance  # noqa: PLC0415

    params: dict[str, Any] = {"_me": scoped.principal.user_id}
    mine = f"{column} IS NULL OR {column} = :_me"

    if not governance.holds_capability(acting, "proposal.approve"):
        return f"({mine})", params

    above = governance.roles_above(acting.role)
    if not above:                       # super_admin — the top of the ladder
        return "TRUE", {}
    params["_above"] = list(above)
    return (
        f"({mine} OR NOT EXISTS ("
        "   SELECT 1 FROM platform_role_bindings _b"
        "     JOIN platform_roles _r ON _r.id = _b.role_id AND _r.app = 'helix'"
        f"   WHERE _b.subject_id = {column}"
        "     AND _b.revoked_at IS NULL"
        "     AND (_b.valid_to IS NULL OR _b.valid_to > now())"
        "     AND _r.key = ANY(CAST(:_above AS text[]))))",
        params,
    )


# --------------------------------------------------------------------------- #
#  Lakes — the portfolio and the cockpit
# --------------------------------------------------------------------------- #
@router.get("/lakes", tags=["lakes"])
def list_lakes(
    scoped: TenantSession = Depends(get_scoped),
    principal: Principal = Depends(get_principal),
    caps: CapabilitiesClient = Depends(get_capabilities),
) -> dict[str, Any]:
    """The Lake Portfolio — what a Creator lands on.

    LAYER 3 IS APPLIED HERE, and it was not before. RLS narrows to the org and
    has no opinion below it, so this query returned every lake in the
    organisation to a workspace-scoped binding -- the exact case
    `db/session.py` warns about at the top of the file and the exact case
    HELIX-RBAC-PLAN Phase 3 item 10 asks about.

    The predicate is a fixed fragment with a BOUND parameter. Interpolating the
    scope paths themselves would put an ltree literal from a binding into SQL
    text, and `tests/conformance/test_bound_parameters.py` exists because that
    was already done once elsewhere.
    """
    where, params = scope_clause(scoped.principal, "l.scope_path")

    # LAYER 4: WHOSE LAKE, not just which workspace. See `_portfolio_filter`.
    from ..autopilot import governance  # noqa: PLC0415

    clause, extra = _portfolio_filter(
        scoped, governance.resolve(principal, capabilities_client=caps),
        "l.owner_user_id",
    )
    where, params = f"({where}) AND {clause}", {**params, **extra}

    rows = scoped.session.execute(
        sqltext(
            f"""
            SELECT l.id, l.key, l.name, l.description, l.status,
                   l.scope_path::text AS scope_path, l.created_at,
                   -- WHOSE LAKE. The portfolio lists other people's lakes now
                   -- that the ladder narrows rather than hiding them outright,
                   -- and "is this mine?" is the first question of every card.
                   -- LEFT JOINs throughout: a lake created before ownership
                   -- was recorded carries NULL and is still a lake.
                   l.owner_user_id,
                   own.email AS owner_email,
                   ownp.display_name AS owner_name,
                   -- The owner's Helix role, from the binding rather than from
                   -- anything stored on the lake. A role is granted and revoked
                   -- at a scope; copying it onto the asset would be a second
                   -- copy that goes stale the moment somebody is re-bound.
                   (SELECT r.key FROM platform_role_bindings b
                      JOIN platform_roles r ON r.id = b.role_id AND r.app = 'helix'
                     WHERE b.subject_id = l.owner_user_id
                       AND b.revoked_at IS NULL
                       AND (b.valid_to IS NULL OR b.valid_to > now())
                     -- `valid_from`, not `granted_at`: this table dates a
                     -- binding by when it takes effect, and there is no
                     -- granted_at column to fall back on.
                     ORDER BY b.valid_from DESC NULLS LAST
                     LIMIT 1) AS owner_role,
                   (SELECT count(*) FROM helix_concepts c
                     WHERE c.lake_id = l.id AND c.recorded_to IS NULL
                       AND c.lifecycle <> 'retired') AS concepts,
                   (SELECT count(*) FROM helix_edges e
                     WHERE e.lake_id = l.id AND e.recorded_to IS NULL
                       AND e.proposal_state = 'accepted') AS edges,
                   (SELECT count(*) FROM helix_context_products p
                     WHERE p.lake_id = l.id AND p.deleted_at IS NULL) AS products,
                   (SELECT count(*) FROM helix_review_queue_items q
                     WHERE q.lake_id = l.id AND q.state IN ('open','claimed')) AS open_items,
                   -- THE SOURCES THIS LAKE ACTUALLY READS, named, not counted.
                   --
                   -- `data_sources_active` above answers "how many sources are
                   -- in reach", scoped by workspace, and deliberately does not
                   -- answer this: a workspace with twenty connections lends all
                   -- twenty to every lake in it, and a lake that reads two of
                   -- them is not "20 connections". The binding is what makes a
                   -- source this lake's, so the binding is what is joined.
                   --
                   -- `unbound_at IS NULL` is the whole liveness test.
                   -- `helix_source_bindings` never deletes: unbinding stamps a
                   -- time, so without this every source a lake has EVER read
                   -- comes back and the column grows for ever.
                   --
                   -- Aggregated to JSON here rather than fetched per lake in a
                   -- second round trip -- 41 lakes would be 41 requests, and the
                   -- portfolio already pays for one query.
                   (SELECT coalesce(
                             json_agg(json_build_object(
                               'name', c.name,
                               'kind', c.connector_kind,
                               'status', c.status
                             ) ORDER BY c.name),
                             '[]'::json)
                      FROM helix_source_bindings sb
                      JOIN helix_connections c ON c.id = sb.connection_id
                     WHERE sb.lake_id = l.id
                       AND sb.unbound_at IS NULL) AS connections
            FROM helix_lakes l
            LEFT JOIN platform_principals own ON own.id = l.owner_user_id
            LEFT JOIN platform_persons ownp ON ownp.id = own.person_id
            WHERE ({where}) AND l.deleted_at IS NULL   -- a deleted lake is gone (deletion plan D4)
            -- Newest first. The page offers its own sort control, but the
            -- order it ARRIVES in should put the lake somebody just created
            -- where they will see it.
            ORDER BY l.created_at DESC NULLS LAST, l.id DESC
            """
        ),
        params,
    ).all()

    # Active connections in reach, counted once rather than per lake. Counting
    # bound connections would answer "sources in use" under a label saying active.
    data_sources_active = scoped.session.execute(sqltext(CONNECTION_ACTIVE)).scalar() or 0

    return {
        "data_sources_active": data_sources_active,
        "lakes": [
            {
                "id": str(r.id),
                "key": r.key,
                "name": r.name,
                "description": r.description,
                "status": r.status,
                "scope_path": r.scope_path,
                "concepts": r.concepts,
                "edges": r.edges,
                "products": r.products,
                "open_items": r.open_items,
                # Already JSON from the aggregate above; passed through as-is.
                "connections": r.connections or [],
                "created_at": r.created_at.isoformat() if r.created_at else None,
                # WHOSE IT IS. `mine` is decided HERE, against the principal
                # this request was made by, rather than by the browser comparing
                # an id it holds — the session is the authority on who is
                # asking, and a screen that decides it locally is one refresh
                # away from labelling somebody else's lake "You".
                "owner_user_id": str(r.owner_user_id) if r.owner_user_id else None,
                "owner_email": r.owner_email,
                "owner_name": r.owner_name,
                "owner_role": r.owner_role,
                "mine": (
                    r.owner_user_id is not None
                    and str(r.owner_user_id) == str(scoped.principal.user_id)
                ),
            }
            for r in rows
        ]
    }


@router.get("/lakes/{lake_id}/overview", tags=["lakes"])
def lake_overview(lake_id: uuid.UUID, scoped: TenantSession = Depends(get_scoped)) -> dict[str, Any]:
    """One lake's health, sources and products in a single glance."""
    # 404 FOR OUT OF SCOPE, NOT 403 -- the same rule the persona matrix follows
    # for the conversation verbs. Narrowing the read rather than checking after
    # it means an unreachable lake is indistinguishable from an absent one, and
    # existence does not leak.
    where, params = scope_clause(scoped.principal)
    lake = scoped.session.execute(
        sqltext(
            "SELECT id, key, name, description, status, workspace_id, owner_user_id, "
            f"scope_path::text AS scope_path FROM helix_lakes WHERE id = :l AND {where}"
        ),
        {"l": lake_id, **params},
    ).first()
    if lake is None:
        from ..errors import not_found

        raise not_found(message="No such lake.")

    by_type = scoped.session.execute(
        sqltext(
            """
            SELECT nt.key AS node_type, count(*) AS n
            FROM helix_concepts c
            JOIN helix_node_type_registry nt ON nt.id = c.node_type_id
            WHERE c.lake_id = :l AND c.recorded_to IS NULL AND c.lifecycle <> 'retired'
              AND c.product_id IS NULL
            GROUP BY nt.key ORDER BY n DESC
            """
        ),
        {"l": lake_id},
    ).all()

    by_family = scoped.session.execute(
        sqltext(
            """
            SELECT family, count(*) AS n FROM helix_edges
            WHERE lake_id = :l AND recorded_to IS NULL AND proposal_state = 'accepted'
            GROUP BY family ORDER BY n DESC
            """
        ),
        {"l": lake_id},
    ).all()

    # Scoped through the resolver, not selected raw. This query used to be
    # `FROM helix_connections ORDER BY name` with no filter of any kind, so a
    # brand-new lake reported "BOUND SOURCES 3" for three sources nobody had
    # bound to it — and the number looked deliberate because the panel was
    # titled "Bound sources".
    from .product_routes import resolve_sources  # noqa: PLC0415

    connections, source_selection = resolve_sources(scoped, lake_id=lake_id)

    proposals = scoped.session.execute(
        sqltext(
            "SELECT count(*) FROM helix_graph_proposals "
            "WHERE lake_id = :l AND state = 'proposed'"
        ),
        {"l": lake_id},
    ).scalar_one()

    inferred = scoped.session.execute(
        sqltext(
            "SELECT count(*) FROM helix_edges "
            "WHERE lake_id = :l AND proposal_state = 'proposed'"
        ),
        {"l": lake_id},
    ).scalar_one()

    return {
        "lake": {
            "id": str(lake.id), "key": lake.key, "name": lake.name,
            "description": lake.description, "status": lake.status,
            # The workspace belongs to the lake. Every caller that needs it
            # reads it here rather than being asked to supply it.
            "workspace_id": str(lake.workspace_id),
            "scope_path": lake.scope_path,
            # The header's Delete button is offered to the owner (deletion plan D4).
            "owner_user_id": str(lake.owner_user_id) if lake.owner_user_id else None,
        },
        "concepts_by_type": [{"type": r.node_type, "count": r.n} for r in by_type],
        "edges_by_family": [{"family": r.family, "count": r.n} for r in by_family],
        "connections": [
            {
                "id": str(r.id), "name": r.name, "kind": r.connector_kind,
                "status": r.status, "capture_tier": r.capture_tier,
                "read_only_verified": r.read_only_verified,
                "capabilities": r.capabilities or {},
                "objects": r.objects,
                "bound": r.id in source_selection["bound_ids"],
            }
            for r in connections
        ],
        "source_selection": {
            **source_selection,
            "bound_ids": [str(c) for c in source_selection["bound_ids"]],
        },
        "open_reconciliation_proposals": proposals,
        "proposed_edges": inferred,
    }


@router.get("/lakes/{lake_id}/concepts", tags=["lakes"])
def list_concepts(
    lake_id: uuid.UUID,
    q: str | None = None,
    node_type: str | None = None,
    limit: int = Query(default=200, le=500),
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """The Atlas Workbench list — every concept, filterable."""
    # The LAKE's Atlas is the SHARED layer only. Product-owned overrides live
    # in that product's own Atlas — showing them here made one path appear
    # twice with no way to tell which was which, and made the shared layer
    # look forked when it is not.
    #
    # `lifecycle <> 'retired'` matters as much as the rest: retiring a concept
    # is the only way to withdraw one (there is no DELETE — the ledger and the
    # record-time history depend on the row surviving), so an Atlas that keeps
    # listing retired concepts makes retirement do nothing a person can see.
    # The overview counts already excluded them, which meant the header and the
    # list disagreed about how much meaning the lake held.
    clauses = [
        "c.lake_id = :l",
        "c.recorded_to IS NULL",
        "c.product_id IS NULL",
        "c.lifecycle <> 'retired'",
    ]
    params: dict[str, Any] = {"l": lake_id, "lim": limit}

    if q:
        clauses.append("(c.title ILIKE :q OR c.path ILIKE :q OR c.description ILIKE :q)")
        params["q"] = f"%{q}%"
    if node_type:
        clauses.append("nt.key = :nt")
        params["nt"] = node_type

    rows = scoped.session.execute(
        sqltext(
            f"""
            SELECT c.id, c.path, c.title, c.description, c.namespace, c.lifecycle,
                   c.sensitivity, c.frontmatter, c.via_autopilot,
                   c.not_definitions, c.updated_at, nt.key AS node_type,
                   -- Which products have forked this path. A steward editing
                   -- a shared concept needs to know it no longer reaches all.
                   (SELECT count(*) FROM helix_concepts o
                     WHERE o.lake_id = c.lake_id AND o.path = c.path
                       AND o.product_id IS NOT NULL AND o.recorded_to IS NULL) AS forked_by,
                   (SELECT count(*) FROM helix_edges e
                     WHERE (e.from_concept_id = c.id OR e.to_concept_id = c.id)
                       AND e.recorded_to IS NULL AND e.proposal_state = 'accepted') AS degree
            FROM helix_concepts c
            JOIN helix_node_type_registry nt ON nt.id = c.node_type_id
            WHERE {' AND '.join(clauses)}
            ORDER BY nt.key, c.path
            LIMIT :lim
            """
        ),
        params,
    ).all()

    return {
        "concepts": [
            {
                "id": str(r.id), "path": r.path, "title": r.title,
                "description": r.description, "namespace": r.namespace,
                "type": r.node_type, "lifecycle": r.lifecycle,
                "sensitivity": r.sensitivity,
                "via_autopilot": r.via_autopilot,
                "has_anti_definition": bool(r.not_definitions),
                "degree": r.degree,
                "layer": "lake",
                # >0 means this shared definition no longer reaches every
                # product — the ones that forked it have their own.
                "forked_by_products": r.forked_by,
                # The derived trust tier — computed at read time, stored in no
                # column, so it can never drift from the evidence behind it.
                "trust_tier": trust.trust_tier(r.frontmatter or {}),
                "okf_status": trust.okf_status(r.frontmatter or {}),
                "is_stale": trust.is_stale(r.frontmatter or {}),
                "updated_at": r.updated_at.isoformat() if r.updated_at else None,
            }
            for r in rows
        ]
    }


@router.get("/lakes/{lake_id}/concepts/detail", tags=["lakes"])
def concept_detail(
    lake_id: uuid.UUID, path: str, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    """One concept, with its full trust surface, edges and revisions."""
    from ..errors import not_found

    row = scoped.session.execute(
        sqltext(
            """
            SELECT c.id, c.path, c.title, c.description, c.body_md, c.ai_summary,
                   c.frontmatter, c.namespace, c.lifecycle, c.sensitivity,
                   c.not_definitions, c.via_autopilot,
                   c.effective_from, c.effective_to, c.recorded_from,
                   c.content_hash, nt.key AS node_type
            FROM helix_concepts c
            JOIN helix_node_type_registry nt ON nt.id = c.node_type_id
            WHERE c.lake_id = :l AND c.path = :p AND c.recorded_to IS NULL
            """
        ),
        {"l": lake_id, "p": path},
    ).first()
    if row is None:
        raise not_found(message="No such concept in this lake.")

    edges = scoped.session.execute(
        sqltext(
            """
            SELECT et.key AS edge_type, e.family, e.provenance, e.proposal_state,
                   e.confidence, e.inferred_by_rule, e.properties,
                   'out' AS direction, t.path AS other_path, t.title AS other_title
            FROM helix_edges e
            JOIN helix_edge_type_registry et ON et.id = e.edge_type_id
            JOIN helix_concepts t ON t.id = e.to_concept_id AND t.recorded_to IS NULL
            WHERE e.from_concept_id = :cid AND e.recorded_to IS NULL
            UNION ALL
            SELECT et.key, e.family, e.provenance, e.proposal_state,
                   e.confidence, e.inferred_by_rule, e.properties,
                   'in', f.path, f.title
            FROM helix_edges e
            JOIN helix_edge_type_registry et ON et.id = e.edge_type_id
            JOIN helix_concepts f ON f.id = e.from_concept_id AND f.recorded_to IS NULL
            WHERE e.to_concept_id = :cid AND e.recorded_to IS NULL
            """
        ),
        {"cid": row.id},
    ).all()

    revisions = scoped.session.execute(
        sqltext(
            """
            SELECT revision_no, content_hash, via_autopilot, created_at
            FROM helix_concept_revisions WHERE concept_path = :p
            ORDER BY revision_no DESC LIMIT 20
            """
        ),
        {"p": path},
    ).all()

    return {
        "id": str(row.id), "path": row.path, "title": row.title,
        "type": row.node_type, "description": row.description,
        "summary": row.ai_summary, "body": row.body_md,
        "namespace": row.namespace, "lifecycle": row.lifecycle,
        "sensitivity": row.sensitivity,
        "via_autopilot": row.via_autopilot,
        # Anti-definitions travel with the concept, always. "Attrition is not
        # turnover" is exactly the correction similarity search discards.
        "not": row.not_definitions or [],
        "trust": trust.summarise(row.frontmatter or {}, row.body_md or ""),
        "valid_from": row.effective_from.isoformat() if row.effective_from else None,
        "valid_to": row.effective_to.isoformat() if row.effective_to else None,
        "recorded_from": row.recorded_from.isoformat() if row.recorded_from else None,
        "edges": [
            {
                "edge_type": e.edge_type, "family": e.family,
                "direction": e.direction, "other_path": e.other_path,
                "other_title": e.other_title, "provenance": e.provenance,
                "state": e.proposal_state,
                "confidence": float(e.confidence) if e.confidence is not None else None,
                "inferred_by_rule": e.inferred_by_rule,
                "explanation": (e.properties or {}).get("explanation"),
            }
            for e in edges
        ],
        "revisions": [
            {
                "revision_no": r.revision_no, "content_hash": r.content_hash[:12],
                "via_autopilot": r.via_autopilot,
                "at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in revisions
        ],
    }


class LakeStewardshipIn(BaseModel):
    owner_user_id: uuid.UUID | None = None
    steward_user_id: uuid.UUID | None = None


@router.patch("/lakes/{lake_id}", tags=["lakes"], dependencies=[Depends(requires("compile.run"))])
def update_lake(
    lake_id: uuid.UUID,
    body: LakeStewardshipIn,
    scoped: TenantSession = Depends(get_scoped),
    principal=Depends(get_principal),
) -> dict[str, Any]:
    """Put a face on the lake. `model_fields_set` distinguishes 'left alone'
    from 'explicitly cleared'; every change of hands lands in the ledger."""
    from .. import ledger  # noqa: PLC0415

    sets, params = [], {"id": lake_id}
    if "owner_user_id" in body.model_fields_set:
        sets.append("owner_user_id = :own")
        params["own"] = body.owner_user_id
    if "steward_user_id" in body.model_fields_set:
        sets.append("steward_user_id = :stw")
        params["stw"] = body.steward_user_id
    if not sets:
        return {"lake_id": str(lake_id), "changed": []}

    # NARROWED, AND THIS ONE IS A WRITE.
    #
    # Found by doing Phase 3 item 10 properly -- auditing which scoped routes
    # actually apply the predicate rather than assuming the read paths were the
    # whole story. This said `WHERE id = :id` and nothing else, so RLS was the
    # only thing standing between a workspace-scoped binding and a lake in a
    # DIFFERENT workspace. RLS compares `org_id`, and both lakes carry the same
    # one: a Finance workspace admin could reassign the owner and steward of an
    # HR lake, and the ledger would faithfully record them doing it.
    #
    # Reads leak; a write like this REASSIGNS ACCOUNTABILITY, which is worse.
    where, scope_params = scope_clause(scoped.principal)
    params.update(scope_params)
    updated = scoped.session.execute(
        sqltext(f"UPDATE helix_lakes SET {', '.join(sets)}, updated_at = now() "
                f"WHERE id = :id AND {where}"),
        params,
    ).rowcount

    # NOT FOUND, not forbidden. A 403 confirms the lake is real and in this
    # org, which is the fact the narrowing exists to withhold -- the same rule
    # the product picker follows for an unentitled product.
    if not updated:
        from ..errors import not_found  # noqa: PLC0415

        raise not_found(message="No such lake.")

    ledger.write(
        scoped, event_type="lake.stewardship.updated",
        actor=ledger.Actor.user(principal.user_id),
        subject_kind="lake", subject_id=lake_id, lake_id=lake_id,
        payload={k: str(getattr(body, k)) if getattr(body, k) else "cleared"
                 for k in body.model_fields_set},
    )
    return {"lake_id": str(lake_id),
            "changed": [s.split(" =")[0] for s in sets]}


@router.get("/lakes/{lake_id}/concepts/profile", tags=["lakes"])
def concept_profile(
    lake_id: uuid.UUID,
    path: str,
    product_id: uuid.UUID | None = None,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """The concept's full home page, in one read.

    `concepts/detail` serves the drawer; this serves the *page* — the place a
    clinician reads what 'Restricted Drug' means and sees everything attached:
    the metrics that measure it, the rules that make it executable (and their
    open breaches), the sources it derives from with their credibility
    signals, who owns it, and whether anyone actually uses it.

    Resolved through the product overlay when `product_id` is given — a
    forked concept shows the product's own version, exactly as retrieval
    would serve it.
    """
    from ..errors import not_found

    row = scoped.session.execute(
        sqltext(
            """
            SELECT c.id, c.path, c.title, c.description, c.body_md, c.ai_summary,
                   c.frontmatter, c.namespace, c.lifecycle, c.sensitivity,
                   c.stale_after,
                   c.okf_status, c.not_definitions, c.via_autopilot,
                   c.owner_user_id, c.steward_user_id, c.product_id,
                   c.effective_from, c.effective_to, c.recorded_from,
                   c.content_hash, nt.key AS node_type
            FROM helix_concepts c
            JOIN helix_node_type_registry nt ON nt.id = c.node_type_id
            WHERE c.lake_id = :l AND c.path = :p AND c.recorded_to IS NULL
              AND (c.product_id IS NULL OR c.product_id = :pid)
            ORDER BY c.product_id NULLS LAST
            LIMIT 1
            """
        ),
        {"l": lake_id, "p": path, "pid": product_id},
    ).first()
    if row is None:
        raise not_found(message="No such concept in this lake.")

    edges = scoped.session.execute(
        sqltext(
            """
            SELECT et.key AS edge_type, e.family, e.provenance, e.proposal_state,
                   e.confidence, 'out' AS direction,
                   t.path AS other_path, t.title AS other_title,
                   ot.key AS other_type,
                   t.description AS other_description
            FROM helix_edges e
            JOIN helix_edge_type_registry et ON et.id = e.edge_type_id
            JOIN helix_concepts t ON t.id = e.to_concept_id AND t.recorded_to IS NULL
            JOIN helix_node_type_registry ot ON ot.id = t.node_type_id
            WHERE e.from_concept_id = :cid AND e.recorded_to IS NULL
            UNION ALL
            SELECT et.key, e.family, e.provenance, e.proposal_state,
                   e.confidence, 'in', f.path, f.title, ot.key,
                   f.description
            FROM helix_edges e
            JOIN helix_edge_type_registry et ON et.id = e.edge_type_id
            JOIN helix_concepts f ON f.id = e.from_concept_id AND f.recorded_to IS NULL
            JOIN helix_node_type_registry ot ON ot.id = f.node_type_id
            WHERE e.to_concept_id = :cid AND e.recorded_to IS NULL
            """
        ),
        {"cid": row.id},
    ).all()

    # Key Metrics: Metric concepts whose `measures` edge points here — plus,
    # when this concept IS a metric, its own recipe fields from frontmatter.
    metrics = scoped.session.execute(
        sqltext(
            """
            SELECT m.path, m.title, m.description,
                   m.frontmatter->>'formula' AS formula,
                   m.frontmatter->>'unit' AS unit,
                   m.frontmatter->>'grain' AS grain
            FROM helix_edges e
            JOIN helix_edge_type_registry et ON et.id = e.edge_type_id
            JOIN helix_concepts m ON m.id = e.from_concept_id AND m.recorded_to IS NULL
            WHERE e.to_concept_id = :cid AND e.recorded_to IS NULL
              AND et.key = 'measures'
            ORDER BY m.title
            """
        ),
        {"cid": row.id},
    ).all()

    # Executable rules bound to this concept, with their patrol state. This is
    # where "the rule exists" meets "the rule found something yesterday".
    rules = scoped.session.execute(
        sqltext(
            """
            SELECT r.id, r.key, r.title, r.state,
                   (r.sweep IS NOT NULL) AS has_sweep,
                   (SELECT count(*) FROM helix_rule_violations v
                     WHERE v.org_id = r.org_id AND v.rule_id = r.id
                       AND v.cleared_at IS NULL
                       AND v.status IN ('open','real_issue')) AS open_violations
            FROM helix_decision_rules r
            WHERE r.concept_id = :cid
            ORDER BY r.title
            """
        ),
        {"cid": row.id},
    ).all()

    # OKF §5.1 provenance, verbatim: the sources with their credibility
    # signals, not a score computed from them.
    sources = scoped.session.execute(
        sqltext(
            """
            SELECT source_key, resource, title, author, usage_count,
                   last_modified, usage_window
            FROM helix_concept_sources
            WHERE concept_id = :cid
            ORDER BY source_key
            """
        ),
        {"cid": row.id},
    ).all()

    utilization = scoped.session.execute(
        sqltext(
            """
            SELECT retrieved_count, cited_count, cited_ratio, window_start,
                   window_end
            FROM helix_concept_utilization
            WHERE concept_id = :cid
            ORDER BY window_end DESC LIMIT 1
            """
        ),
        {"cid": row.id},
    ).first()

    revisions = scoped.session.execute(
        sqltext(
            """
            SELECT revision_no, content_hash, via_autopilot, created_at
            FROM helix_concept_revisions WHERE concept_path = :p
            ORDER BY revision_no DESC LIMIT 20
            """
        ),
        {"p": path},
    ).all()

    return {
        "id": str(row.id), "path": row.path, "title": row.title,
        "type": row.node_type, "description": row.description,
        "summary": row.ai_summary, "body": row.body_md,
        "namespace": row.namespace, "lifecycle": row.lifecycle,
        "sensitivity": row.sensitivity,
        "stale_after": row.stale_after.isoformat() if row.stale_after else None,
        "okf_status": row.okf_status,
        "via_autopilot": row.via_autopilot,
        "owner_user_id": str(row.owner_user_id) if row.owner_user_id else None,
        "steward_user_id": str(row.steward_user_id) if row.steward_user_id else None,
        # Which layer answered: the product's own fork, or the lake's shared
        # concept. A steward reading the page should know which one they read.
        "layer": "product" if row.product_id else "lake",
        "not": row.not_definitions or [],
        "trust": trust.summarise(row.frontmatter or {}, row.body_md or ""),
        "frontmatter": {
            k: v for k, v in (row.frontmatter or {}).items()
            if k not in ("type", "title", "description")
        },
        "valid_from": row.effective_from.isoformat() if row.effective_from else None,
        "valid_to": row.effective_to.isoformat() if row.effective_to else None,
        "edges": [
            {
                "edge_type": e.edge_type, "family": e.family,
                "direction": e.direction, "other_path": e.other_path,
                "other_title": e.other_title, "other_type": e.other_type,
                "other_description": e.other_description,
                "provenance": e.provenance, "state": e.proposal_state,
                "confidence": float(e.confidence) if e.confidence is not None else None,
            }
            for e in edges
        ],
        "metrics": [
            {
                "path": m.path, "title": m.title,
                "description": m.description,
                "formula": m.formula, "unit": m.unit, "grain": m.grain,
            }
            for m in metrics
        ],
        "rules": [
            {
                "id": str(r.id), "key": r.key, "title": r.title,
                "state": r.state, "has_sweep": bool(r.has_sweep),
                "open_violations": r.open_violations,
            }
            for r in rules
        ],
        "sources": [
            {
                "source_key": s.source_key, "resource": s.resource,
                "title": s.title, "author": s.author,
                "usage_count": s.usage_count,
                "last_modified": s.last_modified.isoformat() if s.last_modified else None,
            }
            for s in sources
        ],
        "utilization": (
            {
                "retrieved_count": utilization.retrieved_count,
                "cited_count": utilization.cited_count,
                "cited_ratio": (
                    float(utilization.cited_ratio)
                    if utilization.cited_ratio is not None else None
                ),
                "window_end": (
                    utilization.window_end.isoformat()
                    if utilization.window_end else None
                ),
            }
            if utilization else None
        ),
        "revisions": [
            {
                "revision_no": r.revision_no, "content_hash": r.content_hash[:12],
                "via_autopilot": r.via_autopilot,
                "at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in revisions
        ],
    }


@router.get("/lakes/{lake_id}/graph", tags=["lakes"])
def graph_snapshot(
    lake_id: uuid.UUID,
    valid_at: date | None = None,
    recorded_at: datetime | None = None,
    limit: int = Query(default=400, le=1200),
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """The Graph Explorer's data.

    Neighbourhood-first by design: this returns a bounded slice, never fifty
    thousand nodes. Rendering everything is how a graph view becomes an
    unreadable hairball that people stop opening.
    """
    coord = coordinate_from_request(scoped, valid_at=valid_at, recorded_at=recorded_at)
    from ..graph.asof import temporal_sql

    temporal, tparams = temporal_sql("c", coord)

    nodes = scoped.session.execute(
        sqltext(
            f"""
            SELECT c.id, c.path, c.title, c.namespace,
                   c.sensitivity, c.lifecycle, nt.key AS node_type
            FROM helix_concepts c
            JOIN helix_node_type_registry nt ON nt.id = c.node_type_id
            WHERE c.lake_id = :l AND c.lifecycle <> 'retired' AND {temporal}
            ORDER BY nt.key, c.path LIMIT :lim
            """
        ),
        {"l": lake_id, "lim": limit, **tparams},
    ).all()

    ids = [n.id for n in nodes]
    etemporal, etparams = temporal_sql("e", coord)
    edges = (
        scoped.session.execute(
            sqltext(
                f"""
                SELECT e.from_concept_id, e.to_concept_id, et.key AS edge_type,
                       e.family, e.proposal_state, e.provenance
                FROM helix_edges e
                JOIN helix_edge_type_registry et ON et.id = e.edge_type_id
                WHERE e.lake_id = :l AND e.from_concept_id = ANY(:ids)
                  AND e.to_concept_id = ANY(:ids) AND {etemporal}
                """
            ),
            {"l": lake_id, "ids": ids, **etparams},
        ).all()
        if ids
        else []
    )

    return {
        "nodes": [
            {
                "id": str(n.id), "path": n.path, "title": n.title,
                "type": n.node_type, "namespace": n.namespace,
                "sensitivity": n.sensitivity,
            }
            for n in nodes
        ],
        "edges": [
            {
                "from": str(e.from_concept_id), "to": str(e.to_concept_id),
                "edge_type": e.edge_type, "family": e.family,
                "state": e.proposal_state, "provenance": e.provenance,
            }
            for e in edges
        ],
        "resolved_at": coord.echo(),
        "truncated": len(nodes) >= limit,
    }


# --------------------------------------------------------------------------- #
#  My Work — the unified inbox
# --------------------------------------------------------------------------- #
@router.get("/work/inbox", tags=["work"])
def inbox(
    lake_id: uuid.UUID | None = None,
    state: str = "open",
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """One inbox, ten origins, sorted by what breaches first."""
    from ..atlas import queue as atlas_queue

    result = atlas_queue.inbox(scoped, lake_id=lake_id, state=state)

    proposals = scoped.session.execute(
        sqltext(
            """
            SELECT p.id, p.title, p.state, p.requires_four_eyes, p.author_id,
                   p.load_bearing_versions, p.created_at,
                   (SELECT count(*) FROM helix_proposal_changes ch
                     WHERE ch.proposal_id = p.id) AS change_count
            FROM helix_proposals p
            WHERE p.state IN ('open','changes_requested')
            ORDER BY p.created_at DESC LIMIT 50
            """
        )
    ).all()

    reconciliation = scoped.session.execute(
        sqltext(
            """
            SELECT id, conflict_type, left_ref, right_ref, measured_pct,
                   confidence, proposed_action, evidence, exceptions
            FROM helix_graph_proposals
            WHERE state = 'proposed' ORDER BY confidence DESC NULLS LAST LIMIT 50
            """
        )
    ).all()

    drift = scoped.session.execute(
        sqltext(
            """
            SELECT id, kind, attribute, authoritative_value, other_value,
                   disagreement_pct, sample_count, state
            FROM helix_drift_items WHERE state = 'open' LIMIT 50
            """
        )
    ).all()

    return {
        **result,
        "proposals": [
            {
                "id": str(p.id), "title": p.title, "state": p.state,
                "requires_four_eyes": p.requires_four_eyes,
                "author_id": str(p.author_id),
                "load_bearing": p.load_bearing_versions or [],
                "changes": p.change_count,
                "created_at": p.created_at.isoformat() if p.created_at else None,
            }
            for p in proposals
        ],
        "reconciliation": [
            {
                "id": str(r.id), "conflict_type": r.conflict_type,
                "left": r.left_ref, "right": r.right_ref,
                "measured_pct": float(r.measured_pct) if r.measured_pct is not None else None,
                "confidence": float(r.confidence) if r.confidence is not None else None,
                "proposed_action": r.proposed_action,
                "evidence": r.evidence or {},
                "exceptions": (r.exceptions or {}).get("items", []),
            }
            for r in reconciliation
        ],
        "drift": [
            {
                "id": str(d.id), "kind": d.kind, "attribute": d.attribute,
                "authoritative_value": d.authoritative_value,
                "other_value": d.other_value,
                "disagreement_pct": float(d.disagreement_pct) if d.disagreement_pct is not None else None,
                "sample_count": d.sample_count, "state": d.state,
            }
            for d in drift
        ],
    }


# --------------------------------------------------------------------------- #
#  Operations · Catalogue · Observability
# --------------------------------------------------------------------------- #
@router.get("/operations/products", tags=["operations"])
def products(
    scoped: TenantSession = Depends(get_scoped),
    principal: Principal = Depends(get_principal),
    caps: CapabilitiesClient = Depends(get_capabilities),
) -> dict[str, Any]:
    """Products and their versions. **The Lake has no stages — versions do.**"""
    # NARROWED THROUGH THE LAKE. A product hangs off a lake and a lake belongs
    # to a workspace, so the product inherits the lake's scope -- there is no
    # scope_path on the product itself to filter on.
    #
    # Without this, a workspace-scoped binding listed every context product in
    # the organisation, including their names, lakes and publication state.
    where, params = scope_clause(scoped.principal, "l.scope_path")

    # OWNERSHIP, THROUGH THE SAME FUNCTION THE LAKE PORTFOLIO USES.
    #
    # `/lakes` gained the rule and THIS DID NOT, so a Creator who owned nothing
    # saw zero lakes and still saw every product in the workspace on Operations
    # — two screens disagreeing about what one person may look at, and the
    # looser one was the one listing release state. Written out twice, they
    # drifted; there is now one `_portfolio_filter` and both call it.
    from ..autopilot import governance  # noqa: PLC0415

    clause, extra = _portfolio_filter(
        scoped, governance.resolve(principal, capabilities_client=caps),
        "p.owner_user_id",
    )
    where, params = f"({where}) AND {clause}", {**params, **extra}
    where += " AND p.deleted_at IS NULL"   # a deleted product is gone for everybody (deletion plan D2)
    rows = scoped.session.execute(
        sqltext(
            f"""
            SELECT p.id, p.key, p.name, p.description,
                   p.listing_state, p.lake_id, p.owns_meaning_layer,
                   l.name AS lake_name, p.current_prod_version_id,
                   p.current_uat_version_id, p.dev_published_at,
                   p.compilation_method, p.created_at, p.owner_user_id,
                   -- WHOSE WORKSPACE. The console lists products from every
                   -- lake an operator can see, and a lake name alone does not
                   -- say which part of the firm owns it. LEFT JOIN because a
                   -- product predating workspace placement carries NULL and is
                   -- still a product; an inner join would drop it from the
                   -- release console entirely.
                   w.name AS workspace_name,
                   -- WHO OWNS IT. `owner_user_id` is a PRINCIPAL id, not a
                   -- person id: `platform_principals` is the logging-in
                   -- identity and carries the display name and email, while
                   -- `platform_persons` is the directory record behind it.
                   -- Joining the wrong one returns NULL for everybody, which
                   -- renders as an empty Owner column rather than an error.
                   -- THE NAME, from wherever it actually is. A principal may
                   -- carry no `display_name` — several here do not — while the
                   -- PERSON behind it does. Reading only the principal showed a
                   -- bare email address in the Owner column for exactly those
                   -- people.
                   COALESCE(own.display_name, ownp.display_name) AS owner_name,
                   own.email AS owner_email,
                   src.sources
            FROM helix_context_products p
            JOIN helix_lakes l ON l.id = p.lake_id
            LEFT JOIN platform_org_units w ON w.id = p.workspace_id
            LEFT JOIN platform_principals own ON own.id = p.owner_user_id
            LEFT JOIN platform_persons ownp ON ownp.id = own.person_id
            -- WHAT THIS PRODUCT ACTUALLY READS, resolved the way
            -- `product_routes.resolve_sources` resolves it: a product's own
            -- choice wins, otherwise it inherits the lake's, otherwise it
            -- reads nothing. Repeating that precedence here rather than
            -- returning every binding is what stops this endpoint disagreeing
            -- with the product's own Sources tab.
            LEFT JOIN LATERAL (
                SELECT json_agg(json_build_object(
                           'id', c.id, 'name', c.name, 'kind', c.connector_kind)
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
            WHERE {where}
            -- Newest first, for the same reason the connection list is.
            ORDER BY p.created_at DESC NULLS LAST, p.id DESC
            """
        ),
        params,
    ).all()

    # AND THE VERSIONS WITH THEM. Listing every version in the org while the
    # products above are narrowed would leak the same facts by another route --
    # version numbers, stages and promotion dates for products the caller
    # cannot see. Joined back through the lake rather than filtered in Python,
    # because filtering after the fact means the database already returned them.
    versions = scoped.session.execute(
        sqltext(
            f"""
            SELECT v.id, v.product_id, v.version, v.stage, v.frozen_at,
                   v.promoted_at, v.approved_at, v.self_approved,
                   v.serving_suspended, v.suspended_reason,
                   -- WAITING ON SOMEBODY. A Creator who has asked for Prod must
                   -- see that the ask landed; without this the console offers
                   -- the same control again and they raise a second request
                   -- against a version that only allows one.
                   ar.id AS pending_request_id
            FROM helix_product_versions v
            JOIN helix_context_products p ON p.id = v.product_id
            JOIN helix_lakes l ON l.id = p.lake_id
            LEFT JOIN helix_approval_request ar
                   ON ar.subject_id = v.id
                  AND ar.subject_type = 'product_version'
                  AND ar.decision = 'pending'
            WHERE {where} AND v.retired_at IS NULL
            ORDER BY v.created_at DESC
            """
        ),
        params,
    ).all()

    by_product: dict[str, list[dict[str, Any]]] = {}
    for v in versions:
        by_product.setdefault(str(v.product_id), []).append(
            {
                "id": str(v.id), "version": v.version, "stage": v.stage,
                "serving_suspended": bool(v.serving_suspended),
                "suspended_reason": v.suspended_reason,
                "pending_request_id": (
                    str(v.pending_request_id) if v.pending_request_id else None
                ),
                # `test` is what the schema calls it; UAT is what everyone else
                # calls it, including `connect/mcp_registry.py`, which has
                # hard-coded "deployment_env": "UAT" all along. Labelled rather
                # than renamed: adding a domain value would reach the stage
                # CHECK, the grant-stage regex, the PEP's stage matching, the
                # promotion guard and `_next_version`, to say a different word.
                # Cased for display. Without an entry here the chip fell
                # through to the raw column and read a lowercase "uat"
                # beside properly-cased siblings.
                "stage_label": {"uat": "UAT", "prod": "Prod"}.get(
                    v.stage, v.stage
                ),
                "self_approved": bool(v.self_approved),
                "frozen_at": v.frozen_at.isoformat() if v.frozen_at else None,
                # WHETHER IT CLEARED THE GATE. The stage says which
                # environment; a frozen candidate and one approved into UAT
                # both read `uat`, and only this tells them apart.
                "approved_at": v.approved_at.isoformat() if v.approved_at else None,
                "promoted_at": v.promoted_at.isoformat() if v.promoted_at else None,
            }
        )

    def _stage(row) -> tuple[str, str, dict[str, Any] | None]:
        """Where this product has actually got to, and what can act on it next.

        **`lifecycle` is not this.** That field is `listing_state`
        (draft/published/deprecated/archived) — a catalogue-visibility flag —
        and Operations rendered it under the heading "Lifecycle", which is the
        only place in the product that word means that column. It says nothing
        about Dev, UAT or Prod, so the release console had no stage axis at all
        and a product appeared the instant its row existed.

        Derived rather than stored, because every input already exists and a
        fifth column recording a state implied by four others is a column that
        drifts from them.
        """
        mine = by_product.get(str(row.id), [])
        # THE UAT OCCUPANT IS EITHER STAGE. This matched `test` alone, written
        # when `test` was the only pre-prod stage there was. Approval now moves
        # the row to `uat`, so an APPROVED version matched nothing here, fell
        # past `dev_published_at` (NULL unless the Atlas settle ran) and landed
        # on "Draft" — a product live at UAT reported as never released, with
        # the UAT filter counting zero while the row beside it read `0.1.0 uat`.
        #
        # `release_routes` refuses to freeze a second candidate, so there is at
        # most one and "the candidate" stays well defined.
        candidate = next(
            (v for v in mine
             if v["stage"] == "uat" and not v["promoted_at"]), None
        )
        if row.current_prod_version_id:
            return "prod", "Prod", candidate
        # The pointer FIRST: `current_uat_version_id` is what the release gate
        # actually sets when it approves, so it answers even if the version
        # rows are filtered or paged away.
        if row.current_uat_version_id or candidate:
            return "uat", "UAT", candidate
        if row.dev_published_at:
            return "dev", "Dev", None
        return "draft", "Draft", None

    products: list[dict[str, Any]] = []
    for r in rows:
        stage, label, candidate = _stage(r)
        products.append(
            {
                "id": str(r.id), "key": r.key, "name": r.name,
                # WHAT SOMEBODY TYPED WHEN THEY CREATED IT, or None. The column
                # has always existed and was never returned, so the Lake
                # Portfolio could name a product but not say what it is for.
                # Additive, like the stage fields below it.
                "description": r.description,
                # The systems this product reads. `[]` means it has chosen
                # none — a real and actionable state — not that the lookup
                # failed, which is why the LATERAL coalesces to NULL and this
                # turns it into an empty list rather than omitting the key.
                "sources": list(r.sources or []),
                "created_at": r.created_at.isoformat() if r.created_at else None,
                # HOW THIS PRODUCT IS COMPILED, RESOLVED — never the raw column.
                #
                # A NULL here does NOT mean "unset" or "some other method": it
                # resolves to `DEFAULT_METHOD`, which is `okf_files`. On this
                # database 37 of 38 products store NULL and one stores
                # `okf_files`, so counting the raw column would report one
                # OKF-built product where the truth is all of them. The same
                # fallback catches a key removed between releases.
                "compilation_method": registry.resolve_method(r.compilation_method).key,
                "compilation_method_stored": r.compilation_method,
                "lifecycle": r.listing_state, "lake": r.lake_name,
                "workspace": r.workspace_name,
                # THE STOP SWITCH. `pep.authorise` refuses every read while
                # this is set; the console needs it to draw the toggle in the
                # right position and to say why it is off.
                # Display name first, email when nobody set one — a raw uuid
                # in an Owner column tells the reader nothing they can act on.
                # BOTH, separately. The console shows the name with the email
                # beneath it — one identifies the person, the other is how you
                # reach them, and a single field would have to drop one.
                "owner": r.owner_name or r.owner_email,
                "owner_user_id": str(r.owner_user_id) if r.owner_user_id else None,   # the delete button's gate (D2)
                "owner_name": r.owner_name,
                "owner_email": r.owner_email,
                "lake_id": str(r.lake_id),
                "owns_meaning_layer": r.owns_meaning_layer,
                "current_prod_version_id": str(r.current_prod_version_id) if r.current_prod_version_id else None,
                # ADDITIVE. Five other screens read this endpoint
                # (Consumers, LakePortfolio, TabOverview, TabProducts,
                # TabRelease); none of their keys move.
                "stage": stage,
                "stage_label": label,
                "dev_published_at": r.dev_published_at.isoformat() if r.dev_published_at else None,
                # NO `candidate_version_id`. It was a SINGLE value — the first
                # version at `test` or `uat` — added so the console would not
                # re-derive the promotable version and disagree with the
                # server. A product can now hold both at once (v1 approved into
                # UAT awaiting Prod, v2 frozen awaiting the UAT gate), so the
                # one value could only name one of them, and the console's Move
                # column compared its row against it and blanked the row that
                # was actually promotable.
                #
                # `versions[]` below carries `stage`, `promoted_at` and
                # `pending_request_id` per version, which is the same answer at
                # the grain the question is asked. `_stage` still uses
                # `candidate` internally to decide where the PRODUCT has got
                # to; that is a product-level question and stays one.
                "versions": by_product.get(str(r.id), []),
            }
        )

    return {"products": products}


@router.get("/catalogue", tags=["catalogue"])
def catalogue(scoped: TenantSession = Depends(get_scoped)) -> dict[str, Any]:
    """The approved shelf — connections, type registry, task slots."""
    connections = scoped.session.execute(
        sqltext(
            """
            SELECT c.id, c.name, c.connector_kind, c.connector_version, c.status,
                   c.capture_tier, c.read_only_verified, c.capabilities,
                   c.auth_method, c.last_tested_at, c.created_at
            FROM helix_connections c
            -- NEWEST FIRST: the source somebody has just connected is the one
            -- they are looking for. `id` breaks ties so the order is stable.
            ORDER BY c.created_at DESC NULLS LAST, c.id DESC
            """
        )
    ).all()

    node_types = scoped.session.execute(
        sqltext(
            """
            SELECT nt.key, nt.label, nt.description, nt.builtin, nt.version,
                   (SELECT count(*) FROM helix_concepts c
                     WHERE c.node_type_id = nt.id AND c.recorded_to IS NULL) AS in_use,
                   (SELECT count(*) FROM helix_type_constraints tc
                     WHERE tc.node_type_id = nt.id) AS constraints
            FROM helix_node_type_registry nt
             WHERE nt.org_id = helix_current_org() ORDER BY nt.key
            """
        )
    ).all()

    edge_types = scoped.session.execute(
        sqltext(
            """
            SELECT et.key, et.family, et.label, et.inverse_label, et.description,
                   et.propose_only, et.inferable, et.builtin,
                   et.allowed_source_types, et.allowed_target_types,
                   (SELECT count(*) FROM helix_edges e
                     WHERE e.edge_type_id = et.id AND e.recorded_to IS NULL) AS in_use
            FROM helix_edge_type_registry et
             WHERE et.org_id = helix_current_org() ORDER BY et.family, et.key
            """
        )
    ).all()

    slots = scoped.session.execute(
        sqltext(
            """
            SELECT slot_key, model_family, workload_class, fallback_order
            FROM helix_task_slot_mappings ORDER BY slot_key, fallback_order
            """
        )
    ).all()

    return {
        "connections": [
            {
                "id": str(c.id), "name": c.name, "kind": c.connector_kind,
                "version": c.connector_version, "status": c.status,
                "capture_tier": c.capture_tier,
                "read_only_verified": c.read_only_verified,
                "capabilities": c.capabilities or {},
                "auth_method": c.auth_method,
                "last_tested_at": c.last_tested_at.isoformat() if c.last_tested_at else None,
                "created_at": c.created_at.isoformat() if c.created_at else None,
            }
            for c in connections
        ],
        "node_types": [
            {
                "key": t.key, "label": t.label, "description": t.description,
                "builtin": t.builtin, "version": t.version,
                "in_use": t.in_use, "constraints": t.constraints,
            }
            for t in node_types
        ],
        "edge_types": [
            {
                "key": t.key, "family": t.family, "label": t.label,
                "inverse_label": t.inverse_label,
                "description": t.description, "propose_only": t.propose_only,
                "inferable": t.inferable, "in_use": t.in_use,
                # False for a domain predicate a steward ratified. Worth showing:
                # a verb this organisation invented and a verb the platform
                # shipped carry different weight when somebody is deciding
                # whether it is safe to change.
                "builtin": t.builtin,
                "allowed_source_types": t.allowed_source_types,
                "allowed_target_types": t.allowed_target_types,
            }
            for t in edge_types
        ],
        "task_slots": [
            {
                "slot_key": s.slot_key, "model_family": s.model_family,
                "workload_class": s.workload_class, "fallback_order": s.fallback_order,
            }
            for s in slots
        ],
    }


@router.get("/ledger/entries", tags=["observability"])
def ledger_entries(
    limit: int = Query(default=100, le=500),
    event_type: str | None = None,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """The Decision Ledger — every governed act, in order."""
    clauses = ["1=1"]
    params: dict[str, Any] = {"lim": limit}
    if event_type:
        clauses.append("event_type LIKE :et")
        params["et"] = f"{event_type}%"

    rows = scoped.session.execute(
        sqltext(
            f"""
            SELECT id, seq, event_type, actor_type, actor_id, on_behalf_of_user_id,
                   subject_kind, subject_id, payload, created_at,
                   encode(entry_hash, 'hex') AS entry_hash
            FROM helix_ledger_entries
            WHERE {' AND '.join(clauses)}
            ORDER BY seq DESC LIMIT :lim
            """
        ),
        params,
    ).all()

    return {
        "entries": [
            {
                "id": str(r.id), "seq": r.seq, "event_type": r.event_type,
                "actor_type": r.actor_type, "actor_id": r.actor_id,
                # Dual attribution: "Maya (via Autopilot)" — one human, one
                # delegate, never anonymous.
                "on_behalf_of": str(r.on_behalf_of_user_id) if r.on_behalf_of_user_id else None,
                "subject_kind": r.subject_kind,
                "subject_id": str(r.subject_id) if r.subject_id else None,
                "payload": r.payload or {},
                "hash": r.entry_hash[:16],
                "at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ]
    }


@router.get("/observability/summary", tags=["observability"])
def observability_summary(
    lake_id: uuid.UUID | None = None, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    """Readiness, retrieval traces and the constraint report in one payload."""
    from ..graph import constraints as constraint_service
    from ..learn import engine as learn_engine

    traces = scoped.session.execute(
        sqltext(
            """
            SELECT seeder, node_count, truncated, pinned_count, hop_ms, created_at
            FROM helix_retrieval_traces
            WHERE (CAST(:l AS uuid) IS NULL OR lake_id = CAST(:l AS uuid))
            ORDER BY created_at DESC LIMIT 40
            """
        ),
        {"l": str(lake_id) if lake_id else None},
    ).all()

    verdicts = scoped.session.execute(
        sqltext(
            """
            SELECT ok, count(*) AS n FROM helix_attestation_verdicts GROUP BY ok
            """
        )
    ).all()

    constraints = (
        constraint_service.evaluate_lake(scoped, lake_id=lake_id, persist=False)
        if lake_id
        else None
    )

    return {
        "traces": [
            {
                "seeder": t.seeder, "nodes": t.node_count,
                "truncated": t.truncated, "pinned": t.pinned_count,
                "hop_ms": t.hop_ms or {},
                "at": t.created_at.isoformat() if t.created_at else None,
            }
            for t in traces
        ],
        "attestation": {("passed" if v.ok else "refused"): v.n for v in verdicts},
        "constraints": constraints,
        "learn": learn_engine.health(scoped, lake_id=lake_id),
    }


@router.get("/dashboard/estate", tags=["dashboard"])
def dashboard_estate(scoped: TenantSession = Depends(get_scoped)) -> dict[str, Any]:
    """The estate as an administrator holds it: who, what, and what is waiting.

    `/dashboard` answers "what needs a person right now". This answers the other
    question an administrator opens the product with — **how big is this, and
    where is the work concentrated** — and it answers it per PRODUCT, because a
    product is the unit everything else here belongs to.

    ONE ROUND TRIP. Rendered from the per-product endpoints instead, this screen
    is one call per product for the layer split, another for the graph size and
    another for the sources — seventy requests to draw six charts, every one of
    them a page the client then has to keep consistent.

    **`platform_principals` is not read here**, and the count of people is
    distinct actors in this estate's own ledger, labelled as that. Helix does
    not own the identity list — `deps.CapabilitiesClient` goes over HTTP to the
    control plane precisely so this product never holds a second, staler answer
    about who exists — and a dashboard tile is not the place to start.
    """
    where, params = scope_clause(scoped.principal, "scope_path")

    # ---- the totals -------------------------------------------------------
    totals = scoped.session.execute(
        sqltext(
            f"""
            WITH visible AS (
                SELECT id, workspace_id FROM helix_lakes WHERE ({where}) AND deleted_at IS NULL
            )
            SELECT
              (SELECT count(DISTINCT workspace_id) FROM visible) AS workspaces,
              (SELECT count(*) FROM visible) AS lakes,
              (SELECT count(*) FROM helix_context_products
                WHERE lake_id IN (SELECT id FROM visible) AND deleted_at IS NULL) AS products,
              -- The "Connections" tile; same counts as Context Connect.
              ({CONNECTION_ACTIVE}) AS sources,
              ({CONNECTION_FAILING}) AS sources_failing,
              -- `helix_service_accounts` IS the consumer list: `/consumers`
              -- reads it and `helix_consumption_grants` joins it by
              -- `service_account_id`. `helix_consumers` also exists and is not
              -- what the product shows — counting one while listing the other
              -- is how a total stops matching the rows beneath it.
              (SELECT count(*) FROM helix_service_accounts
                WHERE org_id = helix_current_org()) AS consumers,
              -- People who have ACTED, from this estate's ledger. Not the
              -- identity list, which belongs to the control plane.
              (SELECT count(DISTINCT actor_id) FROM helix_ledger_entries
                WHERE actor_type = 'user' AND actor_id IS NOT NULL
                  AND lake_id IN (SELECT id FROM visible)) AS people,
              -- EVERYTHING WAITING ON A PERSON, in one number, because that is
              -- how an administrator experiences it. Split out below.
              (SELECT count(*) FROM helix_review_queue_items
                WHERE state IN ('open','claimed')
                  AND lake_id IN (SELECT id FROM visible)) AS review_items,
              (SELECT count(*) FROM helix_graph_proposals
                WHERE state = 'proposed'
                  AND lake_id IN (SELECT id FROM visible)) AS proposals,
              (SELECT count(*) FROM helix_consumption_grants
                WHERE state = 'requested' AND revoked_at IS NULL
                  AND lake_id IN (SELECT id FROM visible)) AS grant_requests
            """
        ),
        params,
    ).mappings().first() or {}

    pending = (int(totals.get("review_items") or 0)
               + int(totals.get("proposals") or 0)
               + int(totals.get("grant_requests") or 0))

    # ---- one row per product ----------------------------------------------
    #
    # THE LAYER SPLIT IS THE PLATFORM'S OWN, not a list of type names invented
    # here. `graph.layers` files `Source Table` and `Document` as technical, and
    # treats a `context/` path as the Context Studio's output — the two signals
    # this classification reads. Everything else is meaning, which is the
    # remainder by definition rather than a list that goes stale when somebody
    # registers a node type on Tuesday.
    products = scoped.session.execute(
        sqltext(
            f"""
            WITH visible AS (
                SELECT id, workspace_id FROM helix_lakes WHERE ({where}) AND deleted_at IS NULL
            ),
            layered AS (
                SELECT k.product_id,
                       -- CONTEXT FIRST, and the other two exclude it. A
                       -- `Document` at `context/documents/…` is the Context
                       -- Studio's own material, and counting it as technical
                       -- too made the three layers sum to more than the total
                       -- they were splitting.
                       count(*) FILTER (
                         WHERE k.path LIKE 'context/%%')                 AS context,
                       count(*) FILTER (
                         WHERE k.path NOT LIKE 'context/%%'
                           AND t.label IN ('Source Table', 'Document'))  AS technical,
                       count(*) FILTER (
                         WHERE k.path NOT LIKE 'context/%%'
                           AND t.label IS DISTINCT FROM 'Source Table'
                           AND t.label IS DISTINCT FROM 'Document')      AS business,
                       count(*)                                          AS concepts
                  FROM helix_concepts k
                  LEFT JOIN helix_node_type_registry t ON t.id = k.node_type_id
                 WHERE k.recorded_to IS NULL
                   AND k.lifecycle <> 'retired'
                   AND k.product_id IS NOT NULL
                   AND k.lake_id IN (SELECT id FROM visible)
                 GROUP BY k.product_id
            ),
            edged AS (
                SELECT product_id, count(*) AS edges
                  FROM helix_edges
                 WHERE recorded_to IS NULL AND proposal_state = 'accepted'
                   AND product_id IS NOT NULL
                   AND lake_id IN (SELECT id FROM visible)
                 GROUP BY product_id
            ),
            bound AS (
                -- The NAMES as well as the count, so a chart of "how many
                -- sources" can answer "which ones" without a second request
                -- per bar. LEFT JOIN and a FILTER: a binding whose connection
                -- has been removed still counts, and contributes no name.
                SELECT b.product_id,
                       count(*) AS sources,
                       COALESCE(
                         array_agg(DISTINCT c.name ORDER BY c.name)
                           FILTER (WHERE c.name IS NOT NULL),
                         '{{}}') AS source_names
                  FROM helix_source_bindings b
                  LEFT JOIN helix_connections c ON c.id = b.connection_id
                 WHERE b.unbound_at IS NULL AND b.product_id IS NOT NULL
                 GROUP BY b.product_id
            )
            SELECT p.id, p.name, l.name AS lake, l.id AS lake_id, p.created_at,
                   COALESCE(y.technical, 0) AS technical,
                   COALESCE(y.business, 0)  AS business,
                   COALESCE(y.context, 0)   AS context,
                   COALESCE(y.concepts, 0)  AS concepts,
                   COALESCE(e.edges, 0)     AS edges,
                   COALESCE(b.sources, 0)   AS sources,
                   COALESCE(b.source_names, '{{}}') AS source_names,
                   p.current_prod_version_id, p.dev_published_at,
                   EXISTS (SELECT 1 FROM helix_product_versions v
                            WHERE v.product_id = p.id AND v.stage = 'uat'
                              AND v.approved_at IS NULL) AS has_candidate,
                   -- THE RELEASE TRACK AS DATES, so it can be drawn as a
                   -- timeline rather than only counted. Each is the FIRST time
                   -- the product reached that stage; a later re-release does
                   -- not move the moment it first got there.
                   -- EVERY VERSION IS BORN IN UAT, so the first one created is
                   -- the moment the product first reached it. This used to read
                   -- `stage = 'test'`, which meant it went NULL the moment the
                   -- candidate was approved — a product live in Prod reported a
                   -- blank UAT date, because nothing was left sitting at `test`.
                   (SELECT min(v.created_at) FROM helix_product_versions v
                     WHERE v.product_id = p.id) AS uat_at,
                   (SELECT min(v.promoted_at) FROM helix_product_versions v
                     WHERE v.product_id = p.id) AS prod_at
              FROM helix_context_products p
              JOIN helix_lakes l ON l.id = p.lake_id
              LEFT JOIN layered y ON y.product_id = p.id
              LEFT JOIN edged   e ON e.product_id = p.id
              LEFT JOIN bound   b ON b.product_id = p.id
             WHERE p.lake_id IN (SELECT id FROM visible) AND p.deleted_at IS NULL
             ORDER BY COALESCE(y.concepts, 0) DESC, p.name
            """
        ),
        params,
    ).mappings().all()

    def stage_of(row: Any) -> str:
        """Three stages, not four.

        The release track spells `draft` and `dev` separately, and on this
        screen that is a distinction without a difference: neither is released,
        and both are somebody still building. A product is `dev` until it has a
        UAT candidate, `uat` until that candidate is promoted, then `prod`.
        """
        if row["current_prod_version_id"]:
            return "prod"
        if row["has_candidate"]:
            return "uat"
        return "dev"

    # ---- the repository, by the directory it is actually laid out in ------
    #
    # `context/` alone answered "which products are governed" and nothing else,
    # and on a real estate that is two products out of twenty-four — a chart
    # with two bars and no way to see the other twenty-two.
    #
    # A product's repository is a TREE: `rules/`, `glossary/`, `entities/`,
    # `metrics/`, `context/`, and one directory per bound source. That shape is
    # the thing a steward recognises, so it is what gets returned — the top
    # level of each product's tree with its own count, and the client decides
    # how much of it to draw.
    dirs = scoped.session.execute(
        sqltext(
            f"""
            WITH visible AS (
                SELECT id, workspace_id FROM helix_lakes WHERE ({where}) AND deleted_at IS NULL
            )
            SELECT k.product_id, split_part(k.path, '/', 1) AS directory,
                   count(*) AS concepts
              FROM helix_concepts k
             WHERE k.recorded_to IS NULL
               AND k.lifecycle <> 'retired'
               AND k.product_id IS NOT NULL
               AND k.lake_id IN (SELECT id FROM visible)
             GROUP BY k.product_id, split_part(k.path, '/', 1)
             ORDER BY count(*) DESC
            """
        ),
        params,
    ).mappings().all()

    by_product: dict[str, list[dict[str, Any]]] = {}
    for r in dirs:
        by_product.setdefault(str(r["product_id"]), []).append(
            {"directory": r["directory"], "concepts": r["concepts"]}
        )

    # ---- which products each consumer may actually reach -------------------
    #
    # The binding, not the kind. "Six consumers, three of them agents" says
    # nothing an administrator can act on; "this agent reaches these two
    # products" is the sentence a review is about.
    grants = scoped.session.execute(
        sqltext(
            """
            SELECT a.id AS consumer_id, a.name AS consumer, a.status, a.kind,
                   (SELECT count(*) FROM helix_consumption_calls k
                     WHERE k.org_id = a.org_id AND k.service_account_id = a.id
                       AND k.created_at >= now() - interval '7 days') AS calls_7d,
                   p.id AS product_id, p.name AS product, g.stage, g.state
              FROM helix_service_accounts a
              LEFT JOIN helix_consumption_grants g
                     ON g.service_account_id = a.id AND g.revoked_at IS NULL
              LEFT JOIN helix_context_products p ON p.id = g.product_id
             WHERE a.org_id = :org
             ORDER BY a.name
            """
        ),
        {"org": scoped.org_id},
    ).mappings().all()

    consumers: dict[str, dict[str, Any]] = {}
    for r in grants:
        cid = str(r["consumer_id"])
        entry = consumers.setdefault(cid, {
            "id": cid, "name": r["consumer"], "status": r["status"],
            "kind": r["kind"], "calls_7d": r["calls_7d"] or 0, "products": [],
        })
        if r["product_id"]:
            entry["products"].append({
                "id": str(r["product_id"]), "name": r["product"],
                "stage": r["stage"], "state": r["state"],
            })

    return {
        "totals": {
            "workspaces": totals.get("workspaces") or 0,
            "lakes": totals.get("lakes") or 0,
            "products": totals.get("products") or 0,
            "sources": totals.get("sources") or 0,
            "sources_failing": totals.get("sources_failing") or 0,
            "consumers": totals.get("consumers") or 0,
            "people": totals.get("people") or 0,
            "pending": pending,
        },
        # What the one `pending` number is made of, so a tile that says 53 can
        # be opened rather than only believed.
        "pending_breakdown": {
            "review_items": totals.get("review_items") or 0,
            "proposals": totals.get("proposals") or 0,
            "grant_requests": totals.get("grant_requests") or 0,
        },
        "products": [
            {
                "id": str(r["id"]), "name": r["name"], "lake": r["lake"],
                "lake_id": str(r["lake_id"]),
                "created_at": r["created_at"].isoformat() if r["created_at"] else None,
                "stage": stage_of(r),
                "technical": r["technical"], "business": r["business"],
                "context": r["context"], "concepts": r["concepts"],
                "edges": r["edges"], "sources": r["sources"],
                "source_names": list(r["source_names"] or []),
                "directories": by_product.get(str(r["id"]), []),
                "milestones": {
                    "created": r["created_at"].isoformat() if r["created_at"] else None,
                    "dev": r["dev_published_at"].isoformat() if r["dev_published_at"] else None,
                    "uat": r["uat_at"].isoformat() if r["uat_at"] else None,
                    "prod": r["prod_at"].isoformat() if r["prod_at"] else None,
                },
            }
            for r in products
        ],
        "consumers": list(consumers.values()),
    }


@router.get("/dashboard", tags=["dashboard"])
def dashboard(scoped: TenantSession = Depends(get_scoped)) -> dict[str, Any]:
    """The Command Center.

    The attention band is ordered by **blast radius then age, never recency** —
    and its empty state is one quiet line. This is a safety surface, not a
    place for celebration.
    """
    # NARROWED, THOUGH THESE ARE ONLY COUNTS.
    #
    # A count is a smaller disclosure than a list and still a real one: "your
    # organisation holds 47 lakes" tells a Finance workspace admin the size of
    # everything they cannot see. It was also INCONSISTENT with the lists on
    # the same screen once those were narrowed -- a dashboard reporting twelve
    # lakes above a list showing two reads as a broken page.
    #
    # ONE CTE, JOINED BY `lake_id`. Every table counted here carries either
    # `lake_id` or `workspace_id`, and the seven with `lake_id` resolve through
    # the lake's own `scope_path`. `helix_connections` and `helix_consumers`
    # carry only `workspace_id` and are narrowed through the lakes in that
    # workspace, which is the same tree read one level up.
    where, params = scope_clause(scoped.principal, "scope_path")
    counts = scoped.session.execute(
        sqltext(
            f"""
            WITH visible AS (
                SELECT id, workspace_id FROM helix_lakes WHERE ({where}) AND deleted_at IS NULL
            )
            SELECT
              (SELECT count(*) FROM visible) AS lakes,
              (SELECT count(*) FROM helix_context_products
                WHERE lake_id IN (SELECT id FROM visible) AND deleted_at IS NULL) AS products,
              (SELECT count(*) FROM helix_concepts
                WHERE recorded_to IS NULL AND lifecycle <> 'retired'
                  AND lake_id IN (SELECT id FROM visible)) AS concepts,
              (SELECT count(*) FROM helix_edges
                WHERE recorded_to IS NULL AND proposal_state = 'accepted'
                  AND lake_id IN (SELECT id FROM visible)) AS edges,
              (SELECT count(*) FROM helix_connections
                WHERE status = 'active'
                  AND workspace_id IN (SELECT workspace_id FROM visible)) AS connections,
              (SELECT count(*) FROM helix_consumers
                WHERE workspace_id IN (SELECT workspace_id FROM visible)) AS consumers,
              (SELECT count(*) FROM helix_review_queue_items
                WHERE state IN ('open','claimed')
                  AND lake_id IN (SELECT id FROM visible)) AS open_items,
              (SELECT count(*) FROM helix_review_queue_items
                WHERE breached_at IS NOT NULL AND state IN ('open','claimed')
                  AND lake_id IN (SELECT id FROM visible)) AS breached,
              (SELECT count(*) FROM helix_graph_proposals
                WHERE state = 'proposed'
                  AND lake_id IN (SELECT id FROM visible)) AS reconciliation,
              (SELECT count(*) FROM helix_edges
                WHERE proposal_state = 'proposed'
                  AND lake_id IN (SELECT id FROM visible)) AS proposed_edges,
              (SELECT count(*) FROM helix_ledger_entries
                WHERE lake_id IN (SELECT id FROM visible)) AS ledger_entries
            """
        ),
        params,
    ).first()

    attention = scoped.session.execute(
        sqltext(
            f"""
            SELECT id, kind, title, summary, sla_due_at, breached_at, created_at,
                   confidence, lake_id
            FROM helix_review_queue_items
            WHERE state IN ('open','claimed')
              AND lake_id IN (SELECT id FROM helix_lakes WHERE ({where}) AND deleted_at IS NULL)
            ORDER BY (breached_at IS NOT NULL) DESC, sla_due_at NULLS LAST, created_at
            LIMIT 8
            """
        ),
        params,
    ).all()

    recent = scoped.session.execute(
        sqltext(
            f"""
            SELECT event_type, actor_type, created_at, payload
            FROM helix_ledger_entries
            WHERE lake_id IN (SELECT id FROM helix_lakes WHERE ({where}) AND deleted_at IS NULL)
            ORDER BY seq DESC LIMIT 8
            """
        ),
        params,
    ).all()

    return {
        "counts": dict(counts._mapping) if counts else {},
        "attention": [
            {
                "id": str(a.id), "kind": a.kind, "title": a.title,
                "summary": a.summary,
                "lake_id": str(a.lake_id) if a.lake_id else None,
                "sla_due_at": a.sla_due_at.isoformat() if a.sla_due_at else None,
                "breached": a.breached_at is not None,
                "confidence": float(a.confidence) if a.confidence is not None else None,
                "created_at": a.created_at.isoformat() if a.created_at else None,
            }
            for a in attention
        ],
        "recent": [
            {
                "event_type": r.event_type, "actor_type": r.actor_type,
                "at": r.created_at.isoformat() if r.created_at else None,
                "payload": r.payload or {},
            }
            for r in recent
        ],
    }
