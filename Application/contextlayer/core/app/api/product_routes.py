"""The Context Product cockpit — the level where work actually happens.

The hierarchy is **Lake → Product**, and the division of labour is:

* A **Lake** is the project container and the *shared* meaning layer. Sources
  bind here, and concepts written at lake scope (`product_id IS NULL`) are
  inherited by every product inside it. Statutory rules, the glossary and
  canonical entities live here once.

* A **Product** is what gets built, versioned and served. It selects its slice
  of the shared layer and may compile **its own** meaning on top —
  `product_id = <this product>` — which **wins over the shared layer on the
  same path**. That overlay is the whole point: two products can disagree about
  what "active customer" means without either duplicating the lake.

The resolution rule, in one line and enforced in one place:

    product layer over shared layer, keyed on (namespace, path)

`helix_concepts_current_uk` is `(org_id, lake_id, product_id, namespace, path)
NULLS NOT DISTINCT` — the `NULLS NOT DISTINCT` is load-bearing, because without
it two lake-level concepts at the same path stop colliding and the shared layer
silently forks.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import text as sqltext

from ..db.session import Principal, TenantSession
from ..errors import not_found
from ..okf import trust
from .deps import get_principal, get_scoped, may_edit_asset, requires
from ..connect.object_counts import OBJECT_COUNT_SQL

# The objects-count subquery with `c` as the helix_connections alias.
# One rule for every surface -- see app/connect/object_counts.py.
OBJ_COUNT = OBJECT_COUNT_SQL.format(conn="c")

router = APIRouter(prefix="/helix/api/v1", tags=["product"])


def _one(scoped: TenantSession, sql: str, **params: Any):
    return scoped.session.execute(sqltext(sql), params).first()


def _product(scoped: TenantSession, product_id: uuid.UUID):
    row = _one(
        scoped,
        """
        SELECT p.id, p.key, p.name, p.description, p.lake_id, p.workspace_id,
               p.listing_state, p.owns_meaning_layer, p.concept_selector,
               p.dev_manifest_digest, p.dev_compiled_at, p.dev_published_at,
               p.current_prod_version_id, p.compilation_method,
               p.owner_user_id, p.steward_user_id,
               l.name AS lake_name, l.key AS lake_key
        FROM helix_context_products p
        JOIN helix_lakes l ON l.id = p.lake_id
        WHERE p.id = :p AND p.deleted_at IS NULL
        """,
        p=product_id,
    )
    if row is None:
        raise not_found(message="No such context product.")
    return row


#: The overlay, as one SQL fragment used everywhere a product reads concepts.
#:
#: `DISTINCT ON (namespace, path)` with product rows sorted first means a
#: product-owned concept shadows the shared one at the same path, and the shared
#: one shows through wherever the product has not overridden it. Written once
#: here rather than repeated per endpoint, because a second copy of this
#: predicate is a second chance to get the precedence backwards.
#: WHAT A PRODUCT CONTAINS, in one place.
#:
#: Its own concepts, plus the lake-level ones it inherits — and crucially NOT
#: a sibling product's. Named and exported because `compile_dev_pack` had its
#: own answer to this question and the answer was "everything in the lake": it
#: filtered on `lake_id` alone, so with two products in one lake each one's
#: pack contained the other's meaning, and the frozen version built from that
#: pack did too. The overlay here was right and the compile was wrong, which is
#: what two definitions of one rule buys you.
PRODUCT_OVERLAY_PREDICATE = "(c.product_id = :prod OR c.product_id IS NULL)"

#: `{temporal}` is the record-time predicate. Live Dev spells it
#: `c.recorded_to IS NULL`; a frozen version spells it as a membership join, so
#: the reader sees the concepts that version was CUT with rather than whatever
#: Dev holds now.
#:
#: It is a placeholder rather than two queries because the overlay logic — a
#: product's own meaning shadowing the lake's — is the subtle part, and two
#: copies of it would drift the first time one was edited.
_OVERLAY = """
    SELECT DISTINCT ON (c.namespace, c.path)
           c.id, c.path, c.title, c.description, c.namespace, c.lifecycle,
           c.sensitivity, c.frontmatter, c.via_autopilot,
           c.not_definitions, c.updated_at, c.product_id, nt.key AS node_type
    FROM helix_concepts c
    JOIN helix_node_type_registry nt ON nt.id = c.node_type_id
    WHERE c.lake_id = :lake
      AND {temporal}
      AND c.lifecycle <> 'retired'
      AND """ + PRODUCT_OVERLAY_PREDICATE + """
    ORDER BY c.namespace, c.path, (c.product_id IS NULL)
"""

#: Dev: the live revision of every concept.
_LIVE = _OVERLAY.format(temporal="c.recorded_to IS NULL")


def _overlay_at(scoped, version_id) -> tuple[str, dict]:
    """The overlay query and params for one version, or for live Dev.

    A REVIEWER MUST SEE WHAT THEY ARE APPROVING. This screen read live Dev
    unconditionally, so a candidate frozen on Tuesday was reviewed against
    Wednesday's draft — the approval-of-a-moving-target problem that versioning
    exists to remove, reintroduced on the one screen where somebody signs.
    """
    if version_id is None:
        return _LIVE, {}

    from ..graph.asof import resolve_pin, temporal_sql  # noqa: PLC0415

    coord = resolve_pin(scoped, version_id)
    pred, params = temporal_sql("c", coord, kind="concept")
    return _OVERLAY.format(temporal=pred), params


# ---------------------------------------------------------------------------
#  Editing this product's meaning — the four kinds a person authors
# ---------------------------------------------------------------------------
#: What may be written here. NOT `Source Table` or `Document`: those are
#: DISCOVERED — a table exists because a source has it, and a document because
#: a file was read. Letting someone hand-author one would put a row in the
#: graph that claims a physical origin it does not have, and the next
#: discovery would either duplicate or silently disagree with it.
EDITABLE_KINDS = ("Entity", "Metric", "Glossary Term", "Business Rule", "Attribute")


class ConceptEdit(BaseModel):
    """One concept to create or replace. Keyed by `path` — the identity."""

    path: str = Field(min_length=1)
    node_type: str
    title: str | None = None
    description: str | None = None
    body_md: str | None = None
    #: Omitted means "leave as it is" on an update and `draft` on a create;
    #: nothing authored by hand goes straight to verified.
    lifecycle: str | None = None
    sensitivity: str | None = None


@router.put(
    "/products/{product_id}/concepts",
    dependencies=[Depends(requires("concept.write"))],
)
def upsert_product_concept(
    product_id: uuid.UUID,
    body: ConceptEdit,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Create or replace one concept in THIS PRODUCT's layer.

    Create and update are one verb because `write_concept` is create-or-
    supersede: identity is the `path`, and a write whose content hash is
    unchanged is a no-op rather than a new revision. Two endpoints would have
    meant the caller deciding which one applies, and being wrong on a race.

    Written to the PRODUCT overlay, never the lake. Editing here must not
    change what a sibling product inherits — that is the whole point of the
    overlay, and the reason this route exists rather than reusing the lake's.
    """
    from .. import ledger  # noqa: PLC0415
    from ..graph import repository  # noqa: PLC0415

    if body.node_type not in EDITABLE_KINDS:
        from ..errors import invalid_action  # noqa: PLC0415

        raise invalid_action(
            message=f"{body.node_type!r} is not editable here.",
            details={"editable": list(EDITABLE_KINDS)},
            remediation=(
                "Source Tables and Documents are discovered from what this "
                "product reads; author an Entity, Metric, Glossary Term or "
                "Business Rule instead."
            ),
        )

    p = _product(scoped, product_id)
    spec = repository.ConceptWrite(
        path=body.path,
        node_type=body.node_type,
        title=body.title,
        description=body.description,
        body_md=body.body_md,
        lifecycle=body.lifecycle or "draft",
        sensitivity=body.sensitivity or "internal",
    )
    concept_id = repository.write_concept(
        scoped,
        lake_id=p.lake_id,
        spec=spec,
        actor=ledger.Actor(actor_type="user", actor_id=str(scoped.principal.user_id)),
        product_id=product_id,
        reason="edited in the Semantic Model",
    )
    scoped.session.commit()
    # The caller is told to re-sync rather than re-synced for them: embedding
    # is slow enough that doing it inside a form submit would make every edit
    # feel broken, and a person editing five things wants one re-sync.
    return {"id": str(concept_id), "path": body.path, "resync_required": True}


@router.post(
    "/products/{product_id}/concepts/{concept_id}:retire",
    dependencies=[Depends(requires("concept.write"))],
)
def retire_product_concept(
    product_id: uuid.UUID,
    concept_id: uuid.UUID,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Withdraw a concept. **Retire, not delete.**

    There is no DELETE anywhere in this schema and this is not the place to
    invent one: record time and the ledger both depend on the row surviving,
    so removing it would break the answer to "what did this product mean last
    month". `deprecate_concept` also detaches any sanctioned computation —
    a retired metric that stays attestable keeps producing governed-looking
    numbers, which is worse than one that visibly stops.
    """
    from .. import ledger  # noqa: PLC0415
    from ..graph import repository  # noqa: PLC0415

    p = _product(scoped, product_id)
    repository.deprecate_concept(
        scoped,
        lake_id=p.lake_id,
        concept_id=concept_id,
        actor=ledger.Actor(actor_type="user", actor_id=str(scoped.principal.user_id)),
        reason="retired in the Semantic Model",
    )
    scoped.session.commit()
    return {"retired": str(concept_id), "resync_required": True}


# ---------------------------------------------------------------------------
#  Re-sync — after somebody edits this product's meaning
# ---------------------------------------------------------------------------
@router.get("/products/{product_id}/ontology/sync-status")
def ontology_sync_status(
    product_id: uuid.UUID, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    """Has anything moved since this product was last built?

    Read on every visit to the Semantic Model, so it is two aggregates and no
    more. See `app/graph/resync.py` for why this is derived from `updated_at`
    rather than from a change log: a log can disagree with the rows, and the
    disagreement is silent.
    """
    from ..graph import resync as _resync  # noqa: PLC0415

    return _resync.status(scoped, product_id)


@router.post(
    "/products/{product_id}/ontology:resync",
    dependencies=[Depends(requires("concept.write"))],
)
def ontology_resync(
    product_id: uuid.UUID, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    """Bring the CHANGED rows back into agreement — not a rebuild.

    Gated on `concept.write` rather than on a build capability: this is the
    other half of editing, and somebody who may change a definition may make
    that change take effect. It reads no source and re-runs no extraction.
    """
    # `ledger` is imported PER FUNCTION throughout this module, never at module
    # scope — so referencing it without this line is a NameError that only
    # fires when the route is actually called, which is how it reached a 500
    # instead of an import error.
    from .. import ledger  # noqa: PLC0415
    from ..graph import resync as _resync  # noqa: PLC0415

    return _resync.resync(
        scoped,
        product_id,
        actor=ledger.Actor(actor_type="user", actor_id=str(scoped.principal.user_id)),
    )


@router.get("/products/{product_id}/overview")
def product_overview(
    product_id: uuid.UUID, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    """One product's health — its own meaning, and what it inherits."""
    p = _product(scoped, product_id)

    rows = scoped.session.execute(
        sqltext(_LIVE), {"lake": p.lake_id, "prod": product_id}
    ).all()

    owned = sum(1 for r in rows if r.product_id is not None)
    inherited = len(rows) - owned

    # How many owned concepts sit on a path the lake ALSO defines. This is the
    # number that costs money later: every one of them is a place where this
    # product deliberately disagrees with its lake and must be maintained
    # separately when the lake's definition moves. A product owning 40 concepts
    # of which 0 override is additive; one where 40 of 40 override has forked
    # the lake in all but name, and the steward should be able to see which.
    overriding = scoped.session.execute(
        sqltext(
            """
            SELECT count(*) FROM helix_concepts own
            WHERE own.lake_id = :lake AND own.product_id = :prod
              AND own.recorded_to IS NULL AND own.lifecycle <> 'retired'
              AND EXISTS (
                SELECT 1 FROM helix_concepts shared
                 WHERE shared.lake_id = own.lake_id
                   AND shared.product_id IS NULL
                   AND shared.namespace = own.namespace
                   AND shared.path = own.path
                   AND shared.recorded_to IS NULL
                   AND shared.lifecycle <> 'retired')
            """
        ),
        {"lake": p.lake_id, "prod": product_id},
    ).scalar_one()

    by_type: dict[str, int] = {}
    for r in rows:
        by_type[r.node_type] = by_type.get(r.node_type, 0) + 1

    versions = scoped.session.execute(
        sqltext(
            "SELECT id, version, stage, frozen_at, promoted_at, approved_at "
            "  FROM helix_product_versions "
            "WHERE product_id = :p AND retired_at IS NULL ORDER BY created_at DESC"
        ),
        {"p": product_id},
    ).all()

    sources, selection = _resolve_sources(scoped, product_id)

    # ---- HOW FAR THIS PRODUCT HAS ACTUALLY GOT ----------------------------
    #
    # Computed here, not inferred in the browser, because the layer definitions
    # already live on this side and a second copy of them in a tab strip is a
    # second thing to keep in step. `graph/layers.py` is the authority:
    # `Source Table` and `Document` are the technical layer, anything under
    # `context/` is the context layer, and everything else is business meaning.
    #
    # CONTEXT WINS OVER TECHNICAL, in that order. `context/documents/...`
    # carry the `Document` node type, so a test that asks "is it technical"
    # first counts them twice and the layers stop partitioning — the same
    # defect the estate query on the Dashboard had.
    layers = scoped.session.execute(
        sqltext(
            """
            SELECT
              count(*) FILTER (WHERE k.path LIKE 'context/%%')            AS ctx,
              count(*) FILTER (WHERE k.path NOT LIKE 'context/%%'
                                 AND t.label IN ('Source Table','Document')) AS technical,
              count(*) FILTER (WHERE k.path NOT LIKE 'context/%%'
                                 AND t.label IS DISTINCT FROM 'Source Table'
                                 AND t.label IS DISTINCT FROM 'Document')  AS business
              FROM helix_concepts k
              LEFT JOIN helix_node_type_registry t ON t.id = k.node_type_id
             WHERE k.lake_id = :lake
               AND (k.product_id = :prod OR k.product_id IS NULL)
               AND k.recorded_to IS NULL
               AND k.lifecycle <> 'retired'
            """
        ),
        {"lake": p.lake_id, "prod": product_id},
    ).mappings().one()

    return {
        "product": {
            "id": str(p.id),
            "key": p.key,
            "name": p.name,
            "description": p.description,
            "listing_state": p.listing_state,
            "owns_meaning_layer": p.owns_meaning_layer,
            # NULL means "has not chosen" — resolved to the platform default at
            # read time rather than backfilled, so a later change of default
            # still reaches products that never expressed a preference.
            "compilation_method": p.compilation_method,
            "owner_user_id": str(p.owner_user_id) if p.owner_user_id else None,
            # MAY THE PERSON READING THIS CHANGE IT? Answered by the server,
            # using the same predicate the guard enforces with — so the cockpit
            # cannot render a Generate button that then 403s, which is what it
            # did: the rule was enforced and completely invisible, and a button
            # you can press reads as permission whatever the server says after.
            "can_edit": may_edit_asset(scoped.principal.user_id, p.owner_user_id),
            "steward_user_id": str(p.steward_user_id) if p.steward_user_id else None,
            "lake": {"id": str(p.lake_id), "name": p.lake_name, "key": p.lake_key},
        },
        "meaning": {
            "total": len(rows),
            # The number that explains the model at a glance: most of a
            # product's meaning is usually inherited, and only the parts it
            # genuinely disagrees about are its own.
            "owned_by_product": owned,
            "inherited_from_lake": inherited,
            "overriding_lake": overriding,
            "by_type": [{"type": k, "count": v} for k, v in sorted(by_type.items(), key=lambda x: -x[1])],
        },
        "dev": {
            "manifest_digest": (p.dev_manifest_digest or "")[:16] or None,
            "compiled_at": p.dev_compiled_at.isoformat() if p.dev_compiled_at else None,
            "published_at": p.dev_published_at.isoformat() if p.dev_published_at else None,
            "note": "Dev is the Lake plus this product's selector. There is no version row for it.",
        },
        "versions": [
            {
                "id": str(v.id),
                "version": v.version,
                "stage": v.stage,
                # SHIPPED WITH THE STAGE, ALWAYS. `stage` says which
                # environment; a candidate and an approved build are both
                # `uat`, so a screen given one without the other has to guess
                # — and guesses that an unapproved candidate is released.
                "approved_at": v.approved_at.isoformat() if v.approved_at else None,
                "frozen_at": v.frozen_at.isoformat() if v.frozen_at else None,
                "promoted_at": v.promoted_at.isoformat() if v.promoted_at else None,
                "serving": p.current_prod_version_id == v.id,
            }
            for v in versions
        ],
        "sources": [
            {
                "id": str(s.id),
                "name": s.name,
                "kind": s.connector_kind,
                "capture_tier": s.capture_tier,
                "objects": s.objects,
                # Status and capability flags travel with the source at BOTH
                # scopes. The query already selected them and this projection
                # dropped them, so a screen rendering a product's sources read
                # every flag as absent — and drew "no pushdown, no schema
                # drift" over a Postgres connector that supports both. An
                # unfetched capability and a missing capability must never
                # render alike; that is the exact claim these flags exist to
                # make honestly.
                "status": s.status,
                "read_only_verified": s.read_only_verified,
                "capabilities": s.capabilities,
                # Whether THIS product compiles from it, as opposed to it merely
                # being reachable. Both are shown: a source the product has
                # excluded is still part of the estate, and hiding it would make
                # the exclusion invisible on the screen that owns the decision.
                "bound": s.id in selection["bound_ids"],
            }
            for s in sources
        ],
        "source_selection": selection,
        # What the tab strip gates on. Facts, not a verdict: the server says
        # what exists and the console decides what that means for navigation,
        # so a change to the guidance does not need a deploy of this file.
        "progress": {
            "sources_bound": int(selection.get("bound") or 0),
            "technical_concepts": int(layers["technical"] or 0),
            "business_concepts": int(layers["business"] or 0),
            "context_artifacts": int(layers["ctx"] or 0),
            "compiled_at": p.dev_compiled_at.isoformat() if p.dev_compiled_at else None,
            "versions_cut": len(versions),
        },
    }


# --------------------------------------------------------------------------- #
#  Which sources this product compiles from
# --------------------------------------------------------------------------- #
def resolve_sources(
    scoped: TenantSession,
    *,
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None = None,
):
    """Every source a compile scope can reach, and which ones it reads.

    **Reachable is a workspace question, not a lake one.** `helix_connections`
    carries `workspace_id` and no `lake_id`, so the honest ceiling is the
    workspace. Both the lake overview and the product overview used to select
    every active connection in the organisation with no filter at all, and then
    a caption told the reader they were bound to the lake — two wrong statements
    that happened to agree, which is why neither looked wrong.

    **The Catalogue is supply; a lake states demand.** The rows this returns as
    `available` are what the Workspace Admin has approved for the workspace —
    the shelf. What the scope *reads* is what somebody picked off that shelf.
    Approving a connector for a department is not the same act as deciding a
    particular lake reads it, and collapsing the two means an admin cannot widen
    the catalogue without silently widening every lake in it.

    **Resolution walks product → lake → nothing.** A product that has chosen
    nothing inherits its lake's selection; a lake that has chosen nothing reads
    **nothing at all**. An unchosen lake is not broken, it is *unconfigured*,
    and the screens say so with a picker rather than a number — which is also
    what makes `autopilot.brief.no_sources` reachable instead of theoretical.
    """
    rows = scoped.session.execute(
        sqltext(
            f"""
            SELECT c.id, c.name, c.connector_kind, c.capture_tier, c.status,
                   c.read_only_verified, c.capabilities,
                   -- app/connect/object_counts: a bucket is ONE row
                   -- holding its files, so count(*) reports folders.
                   {OBJ_COUNT} AS objects
              FROM helix_connections c
              JOIN helix_lakes l
                ON l.id = :lake AND l.org_id = c.org_id
               AND l.workspace_id = c.workspace_id
             WHERE c.status = 'active'
             ORDER BY c.name
            """
        ),
        {"lake": lake_id},
    ).all()

    def _chosen(pid: uuid.UUID | None) -> set[uuid.UUID]:
        return {
            r[0]
            for r in scoped.session.execute(
                sqltext(
                    "SELECT connection_id FROM helix_source_bindings "
                    " WHERE lake_id = :l AND product_id IS NOT DISTINCT FROM :p "
                    "   AND unbound_at IS NULL"
                ),
                {"l": lake_id, "p": pid},
            ).all()
        }

    at_product = _chosen(product_id) if product_id is not None else set()
    at_lake = _chosen(None)

    if at_product:
        bound_ids, level = at_product, "product"
    elif at_lake:
        bound_ids, level = at_lake, "lake"
    else:
        # Nothing, deliberately. The previous fallback was "every source in the
        # workspace", which meant a Creator making a brand-new lake found six
        # databases already attached to it — auto-attachment wearing a
        # catalogue's clothes.
        bound_ids, level = set(), None

    scope = "product" if product_id is not None else "lake"
    if level is None:
        note = (
            f"No sources chosen yet. Pick from the {len(rows)} approved in your "
            f"Catalogue — a {scope} reads what it is given, never everything by default."
        )
    elif level == scope:
        note = f"This {scope} compiles from the sources it has chosen."
    else:
        note = "Inherited from the lake's selection."

    return rows, {
        # Has THIS scope chosen for itself?
        "explicit": level == scope,
        "inherited_from": None if level in (None, scope) else level,
        # Has anybody chosen at all? The empty state turns on this, not on
        # `explicit` — a product inheriting its lake's choice is configured.
        "chosen": level is not None,
        "bound_ids": bound_ids,
        "bound": len(bound_ids),
        #: What the Catalogue offers this workspace. The shelf, not the basket.
        "available": len(rows),
        # Retained: several callers read `reachable`, and it means the same
        # thing the shelf does.
        "reachable": len(rows),
        "note": note,
    }


def _resolve_sources(scoped: TenantSession, product_id: uuid.UUID):
    """Product-scoped resolution, for callers that only hold a product id."""
    lake_id = scoped.session.execute(
        sqltext("SELECT lake_id FROM helix_context_products WHERE id = :p"),
        {"p": product_id},
    ).scalar()
    return resolve_sources(scoped, lake_id=lake_id, product_id=product_id)


class SourceSelectionIn(BaseModel):
    #: The complete set this product should compile from. An empty list is a
    #: deliberate reset to "all", not a request to compile from nothing —
    #: compiling from nothing succeeds and produces an empty product, which is
    #: the worst available outcome because it looks like a pass.
    connection_ids: list[uuid.UUID]
    reason: str | None = None


@router.put("/products/{product_id}/sources", tags=["product"], dependencies=[Depends(requires("source.manage"))])
def set_product_sources(
    product_id: uuid.UUID,
    body: SourceSelectionIn,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Choose which sources this product's own meaning layer is authored from.

    **Unbinding supersedes rather than deletes.** Concepts already authored from
    a source are grounded in it, and *"which system said this?"* is asked
    precisely when somebody is disputing a number. A DELETE here would leave
    those concepts pointing at a decision nobody can see the history of.

    Sending a set is idempotent: rebinding something already bound is a no-op
    rather than a duplicate, which the partial unique index enforces anyway.
    """
    from .. import ledger  # noqa: PLC0415
    from ..errors import invalid_action  # noqa: PLC0415

    p = _product(scoped, product_id)
    return _set_sources(
        scoped,
        lake_id=p.lake_id,
        product_id=product_id,
        subject=p.name,
        body=body,
    )


@router.put("/lakes/{lake_id}/sources", tags=["build"], dependencies=[Depends(requires("source.manage"))])
def set_lake_sources(
    lake_id: uuid.UUID,
    body: SourceSelectionIn,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Choose which sources this **lake** compiles its shared layer from.

    The symmetric half of the product route, and the reason a brand-new lake
    stopped claiming three bound sources it was never given: a lake is a compile
    scope too, and a compile scope chooses its sources.

    Products inside the lake inherit this unless they have chosen for
    themselves.
    """
    lake = _one(scoped, "SELECT id, name FROM helix_lakes WHERE id = :l", l=lake_id)
    if lake is None:
        raise not_found(message="No such lake.")
    return _set_sources(
        scoped, lake_id=lake_id, product_id=None, subject=lake.name, body=body
    )


def _set_sources(
    scoped: TenantSession,
    *,
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None,
    subject: str,
    body: SourceSelectionIn,
) -> dict[str, Any]:
    """One implementation for both scopes.

    Two copies of this would be two writers of one rule — the mistake that has
    already cost this codebase a duplicated mediation path.
    """
    from .. import ledger  # noqa: PLC0415
    from ..errors import invalid_action  # noqa: PLC0415

    reachable = {
        r.id for r in resolve_sources(scoped, lake_id=lake_id, product_id=product_id)[0]
    }
    unknown = [str(c) for c in body.connection_ids if c not in reachable]
    if unknown:
        # Naming them beats a generic refusal: the usual cause is a source in a
        # different workspace, which is invisible from this screen.
        raise invalid_action(
            message=(
                f"{len(unknown)} of those sources are not reachable from this product's "
                f"workspace, so it cannot compile from them."
            ),
            details={"unreachable": unknown},
        )

    want = set(body.connection_ids)
    scope_params = {"l": lake_id, "p": product_id}
    live = {
        r[0]
        for r in scoped.session.execute(
            sqltext(
                "SELECT connection_id FROM helix_source_bindings "
                " WHERE lake_id = :l AND product_id IS NOT DISTINCT FROM :p "
                "   AND unbound_at IS NULL"
            ),
            scope_params,
        ).all()
    }

    to_add, to_drop = want - live, live - want

    for cid in to_add:
        scoped.session.execute(
            sqltext(
                """
                INSERT INTO helix_source_bindings
                    (org_id, lake_id, product_id, connection_id, bound_by)
                VALUES (helix_current_org(), :l, :p, :c, :u)
                """
            ),
            {**scope_params, "c": cid, "u": scoped.principal.user_id},
        )

    for cid in to_drop:
        scoped.session.execute(
            sqltext(
                """
                UPDATE helix_source_bindings
                   SET unbound_at = now(), unbound_by = :u, unbound_reason = :r
                 WHERE lake_id = :l AND product_id IS NOT DISTINCT FROM :p
                   AND connection_id = :c AND unbound_at IS NULL
                """
            ),
            {
                **scope_params,
                "c": cid,
                "u": scoped.principal.user_id,
                "r": body.reason or "owner changed the source selection",
            },
        )

    ledger.write(
        scoped,
        event_type="product.sources.set" if product_id else "lake.sources.set",
        subject_kind="context_product" if product_id else "lake",
        subject_id=product_id or lake_id,
        lake_id=lake_id,
        actor=ledger.Actor.user(scoped.principal.user_id),
        payload={
            "subject": subject,
            "scope": "product" if product_id else "lake",
            "bound": [str(c) for c in sorted(want, key=str)],
            "added": [str(c) for c in sorted(to_add, key=str)],
            "dropped": [str(c) for c in sorted(to_drop, key=str)],
            "reason": body.reason,
        },
    )
    scoped.session.commit()
    # `app.org_id` is transaction-local by design, so committing drops it. Any
    # read after this point is a NEW transaction and needs the context set
    # again — without this the write lands, the commit succeeds, and the
    # response 500s, which is the worst available shape: it did the thing and
    # reported failure, so the caller retries an action that already happened.
    scoped.renew_context()

    _, selection = resolve_sources(scoped, lake_id=lake_id, product_id=product_id)
    return {
        "scope": "product" if product_id else "lake",
        "subject_id": str(product_id or lake_id),
        "added": len(to_add),
        "dropped": len(to_drop),
        "selection": {**selection, "bound_ids": [str(c) for c in selection["bound_ids"]]},
    }


def scope_connection_ids(
    scoped: TenantSession,
    *,
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None = None,
) -> list[uuid.UUID]:
    """The source set a compile must read, at either scope.

    Exported so the compile path and the plan drafter resolve this one way. The
    plan drafter already accepted a `connection_ids` argument and threaded it all
    the way to `compose.draft_plan_items()` — nothing ever passed one, so every
    compile read every source in the organisation.
    """
    rows, selection = resolve_sources(scoped, lake_id=lake_id, product_id=product_id)
    chosen = [r.id for r in rows if r.id in selection["bound_ids"]]
    if not chosen:
        # Refuse rather than compile nothing. A run over zero sources succeeds
        # and produces an empty graph, which is the worst available outcome
        # because it looks like a pass.
        from ..errors import sources_unchosen  # noqa: PLC0415

        raise sources_unchosen(
            details={
                "scope": "product" if product_id else "lake",
                "available_in_catalogue": len(rows),
            }
        )
    return chosen


def product_connection_ids(scoped: TenantSession, product_id: uuid.UUID) -> list[uuid.UUID]:
    """Product-scoped source set, for callers that only hold a product id."""
    rows, selection = _resolve_sources(scoped, product_id)
    return [r.id for r in rows if r.id in selection["bound_ids"]]


# --------------------------------------------------------------------------- #
#  The build — one action, one job, one stream
# --------------------------------------------------------------------------- #
@router.post("/products/{product_id}/build", tags=["build"], dependencies=[Depends(requires("compile.run"))])
def build_product(
    product_id: uuid.UUID,
    background: BackgroundTasks,
    scoped: TenantSession = Depends(get_scoped),
    principal: Principal = Depends(get_principal),
) -> dict[str, Any]:
    """Build this Context Product. **One call, one job, one narration.**

    This replaces a seven-call sequence the browser used to orchestrate, with a
    client poll loop whose 240 × 2.5 s ceiling was a hard ten-minute wall on the
    whole build. Three consequences of moving it here, and the third is the one
    that mattered most:

    * a refresh loses nothing — the work is on a job row, not in a tab;
    * indexing can take the time it needs, instead of dying against a
      300-second client timeout;
    * **a failed stage now fails the build.** The browser wrapped render,
      synthesis and indexing in a swallowing catch and reported success
      regardless, so a build whose last three steps all failed showed "done"
      over an empty result.

    Two refusals happen HERE rather than three minutes into the run, because a
    precondition failure should be a typed 4xx before a job row exists:
    unchosen sources, and a build already in flight.
    """
    from .. import ledger  # noqa: PLC0415
    from ..build import run_build  # noqa: PLC0415

    product = _product(scoped, product_id)

    # `scope_connection_ids`, NOT `product_connection_ids`: the former raises a
    # typed `sources_unchosen` naming what the catalogue offers, while the
    # latter returns an empty list and would let us queue a job that compiles
    # nothing and reports success.
    connection_ids = scope_connection_ids(
        scoped, lake_id=product.lake_id, product_id=product_id
    )

    # Single flight. `uq_helix_jobs_build_single_flight` is the real guard —
    # this read is the courtesy that turns a constraint violation into a
    # sentence. `blocked` counts as in-flight: a build waiting on a human at
    # MEDIATE must not be lapped by a second one writing the same layer.
    live = _one(
        scoped,
        """
        SELECT id, state, phase FROM helix_jobs
         WHERE kind = 'build' AND lake_id = :l
           AND product_id IS NOT DISTINCT FROM :p
           AND state IN ('queued', 'leased', 'running', 'blocked')
         LIMIT 1
        """,
        l=product.lake_id,
        p=product_id,
    )
    if live is not None:
        from ..errors import invalid_action  # noqa: PLC0415

        raise invalid_action(
            message=(
                f"A build for this product is already {live.state}"
                + (f" at {live.phase}." if live.phase else ".")
            ),
            remediation=(
                "Watch the run that is already going, or settle its identity "
                "questions in Atlas if it is paused. Starting a second build "
                "would write the same layer twice."
            ),
            details={"job_id": str(live.id), "state": live.state},
        )

    job_id = _one(
        scoped,
        """
        INSERT INTO helix_jobs
            (org_id, kind, state, lake_id, product_id, phase, last_event_seq,
             acting_user_id, payload, data_class)
        VALUES (helix_current_org(), 'build', 'queued', :l, :p, 'PROFILE', 0,
                :u, CAST(:payload AS jsonb), 'operational_metadata')
        RETURNING id
        """,
        l=product.lake_id,
        p=product_id,
        u=principal.user_id,
        payload=_json({"connection_ids": [str(c) for c in connection_ids]}),
    ).id

    # Claimable, in the SAME transaction that created the job.
    #
    # Not a follow-up call: a dispatch row for a job that rolled back is a
    # worker picking up work that does not exist, and a job with no dispatch row
    # is work nothing will ever run. Both fail silently. Writing them together
    # makes both impossible.
    from ..jobs import dispatch  # noqa: PLC0415

    dispatch.enqueue(
        scoped.session, job_id=job_id, org_id=scoped.org_id, kind="build",
    )

    ledger.write(
        scoped,
        event_type="product.build.started",
        actor=ledger.Actor.user(principal.user_id),
        subject_kind="context_product",
        subject_id=product_id,
        lake_id=product.lake_id,
        payload={"job_id": str(job_id), "sources": len(connection_ids)},
    )
    scoped.session.commit()

    # In-process execution STAYS, and is now the fast path rather than the only
    # path. A build that starts immediately is what makes the stream feel live;
    # the dispatch row is what makes it survive this process dying.
    #
    # It goes through `_run_claimed`, NOT straight to `run_build`, because
    # otherwise this task and a worker could both run the same job — the
    # single-flight index prevents two *jobs*, not two *runs of one job*, and
    # two runs would execute every stage twice into one job row.
    background.add_task(
        _run_claimed,
        org_id=scoped.org_id,
        user_id=principal.user_id,
        job_id=job_id,
    )

    return {
        "job_id": str(job_id),
        "state": "queued",
        "sources": len(connection_ids),
        "durable": True,
        "stream": f"/helix/api/v1/jobs/{job_id}/stream",
    }


def _run_claimed(*, org_id: uuid.UUID, user_id: uuid.UUID, job_id: uuid.UUID) -> None:
    """Run a build in this process, but only if this process wins the claim.

    The claim is the mutual exclusion between the API's fast path and the worker
    pool. Losing it is a normal outcome — a worker got there first — and is
    logged rather than raised: the job is running, just not here.

    On failure the dispatch row is released so the pool can retry it, which is
    the durability the in-process path never had. Before this, an exception here
    left the job `running` forever with nothing to reclaim it.
    """
    import logging  # noqa: PLC0415

    from ..build import run_build  # noqa: PLC0415
    from ..db.session import get_engine  # noqa: PLC0415
    from ..jobs import dispatch  # noqa: PLC0415
    from ..jobs.worker import worker_id  # noqa: PLC0415

    me = f"api:{worker_id()}"
    engine = get_engine()
    with engine.begin() as conn:
        if not dispatch.claim_specific(conn, job_id=job_id, worker_id=me):
            logging.getLogger("helix.build").info(
                "build %s already claimed elsewhere; not running in-process", job_id
            )
            return

    try:
        run_build(org_id=org_id, user_id=user_id, job_id=job_id)
    except Exception as exc:  # noqa: BLE001
        with engine.begin() as conn:
            dispatch.fail(conn, job_id=job_id, error_class=type(exc).__name__)
        raise
    else:
        with engine.begin() as conn:
            dispatch.complete(conn, job_id=job_id)


@router.get("/products/{product_id}/synthesis", tags=["build"])
def product_synthesis(
    product_id: uuid.UUID,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """The proposal set awaiting review on this product's layer, or none.

    Replaces a module-level `Map` in the browser with a 30-minute TTL. The
    engine writes nothing and returned its proposals in the response body, so
    the Ontology tab either received a hand-off that a refresh destroyed, or
    re-ran the whole engine and got a *different* set than the one it had just
    been promised.
    """
    from ..build import read_live_pack  # noqa: PLC0415

    product = _product(scoped, product_id)
    pack = read_live_pack(scoped, lake_id=product.lake_id, product_id=product_id)
    if pack is not None:
        return {"pack": pack}

    # NO OPEN PACK. Say whether that is because none was ever built, or
    # because one was accepted -- they are different states and the tab
    # rendered them identically, as an invitation to build.
    #
    # `read_live_pack` filters `state = 'proposed'`, so an accepted pack
    # simply vanishes from this response. A steward who had just accepted 91
    # proposals came back to a screen offering to build the model, with
    # nothing acknowledging the 86 concepts they had already landed.
    settled = _one(
        scoped,
        """
        SELECT generation, reviewed_at, entities, relationships, metrics,
               glossary, rules
          FROM helix_synthesis_packs
         WHERE product_id = :p AND state = 'accepted'
         ORDER BY generation DESC LIMIT 1
        """,
        p=product_id,
    )
    if settled is None:
        return {"pack": None}

    return {
        "pack": None,
        "accepted": {
            "generation": settled.generation,
            "reviewed_at": settled.reviewed_at.isoformat() if settled.reviewed_at else None,
            "entities": settled.entities,
            "relationships": settled.relationships,
            "metrics": settled.metrics,
            "glossary": settled.glossary,
            "rules": settled.rules,
        },
    }


@router.get("/products/{product_id}/synthesis/diff", tags=["build"])
def product_synthesis_diff(
    product_id: uuid.UUID,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """What the last build changed about what the engine proposes.

    Unanswerable until packs were persisted: `:synthesize` returned its
    proposals in the response body, so a second build produced an unrelated new
    set rather than a diff, and *"is this different from last time?"* had no
    prior answer to compare against.

    Returns `available: false` with a stated reason on a first build, rather
    than an empty diff — an empty diff and "there was nothing to compare" look
    identical on screen and mean opposite things.
    """
    from ..build.pack import diff_generations  # noqa: PLC0415

    product = _product(scoped, product_id)
    return diff_generations(scoped, lake_id=product.lake_id, product_id=product_id)


#: ONE definition of what a relationship is, shared by the count and the list.
#:
#: `helix_edges` holds 421 live rows for the reference product but only 405
#: DISTINCT (subject, predicate, object) triples — the build asserts the same
#: statement more than once when two sources support it. As *rows* that is
#: correct and worth keeping; as *definitions* it is one statement, and showing
#: "Employee → assigned_to → Department" twice reads as a bug in the page.
#:
#: The count and the list therefore run the same DISTINCT, from this one string.
#: They disagreed once already — the board read a field no endpoint set and
#: rendered "0 typed edges" over 421 of them — and two queries that are supposed
#: to agree are how that happens again.
_RELATIONSHIP_SELECT = """
    SELECT DISTINCT
           et.key                AS predicate,
           et.family             AS predicate_family,
           COALESCE(et.label, et.key) AS predicate_label,
           et.inverse_label      AS predicate_inverse,
           cf.path               AS subject_path,
           cf.title              AS subject_title,
           ntf.key               AS subject_type,
           ct.path               AS object_path,
           ct.title              AS object_title,
           ntt.key               AS object_type
      FROM helix_edges e
      JOIN helix_edge_type_registry et ON et.id = e.edge_type_id
      JOIN helix_concepts cf  ON cf.id = e.from_concept_id AND cf.recorded_to IS NULL
      JOIN helix_concepts ct  ON ct.id = e.to_concept_id   AND ct.recorded_to IS NULL
      JOIN helix_node_type_registry ntf ON ntf.id = cf.node_type_id
      JOIN helix_node_type_registry ntt ON ntt.id = ct.node_type_id
     WHERE e.org_id = :org AND e.product_id = :p AND e.recorded_to IS NULL
"""


def _classify_layer(row: Any) -> str:
    """`layers.edge_layer`, called on a relationship row. One implementation.

    Kept here rather than inlined at each call site because the board's count
    and the board's list have already disagreed once — that is what produced
    "0 typed edges" over 421 of them — and a layer split is a second chance to
    make the same mistake.
    """
    from ..graph import layers as _layers  # noqa: PLC0415

    return _layers.edge_layer(
        row.predicate, row.predicate_family, source_type=row.subject_type
    )


def _is_meaning(row: Any) -> bool:
    """Everything the classifier does not file as `technical`.

    `business` and `semantic` both answer "what does this product mean"; only
    `technical` answers "where did it come from". Two buckets on screen, three
    in the classifier.
    """
    return _classify_layer(row) != "technical"


@router.get("/products/{product_id}/relationships")
def product_relationships(
    product_id: uuid.UUID,
    q: str | None = None,
    layer: str = Query(
        default="business",
        description="business (default) | lineage | all",
    ),
    limit: int = Query(default=500, le=2000),
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """The typed edges of this product, as **subject - predicate - object**.

    Read from `helix_edges` rather than from the compiled projection, and the
    difference matters. The projection is a RENDER: it is as old as the last
    build, and it reported 413 where the rows said 421. A page that claims to
    show what this product means now must read what it means now — the same
    tables the ontology board reads for every other tab — or an edit made two
    minutes ago is missing from one tab and present in the next.

    Endpoints that no longer resolve to a live concept are dropped by the joins
    rather than rendered as a dangling half-statement.
    """
    p = _product(scoped, product_id)

    where = ""
    params: dict[str, Any] = {"org": scoped.org_id, "p": p.id, "lim": limit}

    # LINEAGE IS NOT MEANING, and the default here says so. Of 447 edges on the
    # reference product, 318 were `grounded_in` — 297 of them "this rule was
    # read out of that PDF" — and rendering them beside 25 business statements
    # is what made "Payslip grounded_in payslips" look like a broken ontology
    # rather than a correct mapping link shown in the wrong place.
    #
    # CLASSIFIED BY `layers.edge_layer`, NOT BY A SQL COPY OF IT. The first cut
    # of this reproduced the rules as a WHERE clause and got it wrong twice
    # over: the layers did not partition (`measures` matched both), and a second
    # copy of a classifier is how the two quietly stop agreeing. Calling the one
    # that already exists costs a full fetch of a bounded set and cannot drift.
    if q and q.strip():
        # Matched against everything the row SHOWS. Searching only the subject
        # makes "assigned_to" return nothing while the predicate is on screen.
        where = (
            " AND (cf.title ILIKE :q OR ct.title ILIKE :q "
            "      OR et.key ILIKE :q OR COALESCE(et.label, et.key) ILIKE :q)"
        )
        params["q"] = f"%{q.strip()}%"

    every = scoped.session.execute(
        sqltext(_RELATIONSHIP_SELECT + where + " ORDER BY cf.title, et.key, ct.title"),
        params,
    ).all()

    def _keep(r: Any) -> bool:
        if layer == "all":
            return True
        if layer == "lineage":
            return not _is_meaning(r)
        return _is_meaning(r)

    rows = [r for r in every if _keep(r)][:limit]
    total = sum(1 for r in every if _keep(r))

    return {
        "product": {"id": str(p.id), "name": p.name},
        "relationships": [
            {
                "subject": {"title": r.subject_title, "path": r.subject_path,
                            "type": r.subject_type},
                "predicate": {"key": r.predicate, "label": r.predicate_label,
                              "inverse": r.predicate_inverse},
                "object": {"title": r.object_title, "path": r.object_path,
                           "type": r.object_type},
            }
            for r in rows
        ],
        # `total` is the whole set; `shown` is what a filter or the cap left.
        # Reporting only one of them is how "48 relationships" ends up above a
        # list of 12 with no explanation.
        "total": int(total),
        "shown": len(rows),
        "layer": layer,
    }


@router.get("/products/{product_id}/concepts")
def product_concepts(
    product_id: uuid.UUID,
    q: str | None = None,
    node_type: str | None = None,
    layer: str | None = Query(default=None, description="own | inherited | all"),
    as_version_id: uuid.UUID | None = Query(
        default=None,
        description="Read this frozen version's membership instead of live Dev.",
    ),
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """This product's Atlas — **its own meaning over the lake's shared layer**.

    Every concept says which layer it came from, so a steward can see at a
    glance what this product has actually decided for itself versus what it is
    taking from the lake. Hiding that would make an overridden definition look
    like an ordinary one.

    `as_version_id` answers a different question: *what did this candidate
    contain when it was frozen?* A reviewer deciding whether 0.1.0 may serve
    UAT needs that, not Dev — Dev has moved on since the freeze, and approving
    against it would approve something nobody is asking to publish.
    """
    p = _product(scoped, product_id)
    overlay, at = _overlay_at(scoped, as_version_id)
    rows = scoped.session.execute(
        sqltext(overlay), {"lake": p.lake_id, "prod": product_id, **at}
    ).all()

    # Which shared paths this product has shadowed — computed from the same
    # result set rather than a second query, so the two can never disagree.
    owned_paths = {r.path for r in rows if r.product_id is not None}
    shadowed = set()
    if owned_paths:
        others = scoped.session.execute(
            sqltext(
                "SELECT path FROM helix_concepts WHERE lake_id = :l AND product_id IS NULL "
                "AND recorded_to IS NULL AND path = ANY(:paths)"
            ),
            {"l": p.lake_id, "paths": list(owned_paths)},
        ).all()
        shadowed = {o.path for o in others}

    out = []
    for r in rows:
        if q and q.lower() not in f"{r.title or ''} {r.path} {r.description or ''}".lower():
            continue
        if node_type and r.node_type != node_type:
            continue
        is_own = r.product_id is not None
        if layer == "own" and not is_own:
            continue
        if layer == "inherited" and is_own:
            continue
        out.append(
            {
                "id": str(r.id),
                "path": r.path,
                "title": r.title,
                "description": r.description,
                "type": r.node_type,
                "namespace": r.namespace,
                "lifecycle": r.lifecycle,
                "sensitivity": r.sensitivity,
                "via_autopilot": r.via_autopilot,
                "not_definitions": r.not_definitions or [],
                "has_anti_definition": bool(r.not_definitions),
                "layer": "product" if is_own else "lake",
                # The interesting case: this product redefined something the
                # lake already says. Marked, because a silent override is how
                # two products drift apart without anyone noticing.
                "overrides_lake": is_own and r.path in shadowed,
                "trust_tier": trust.trust_tier(r.frontmatter or {}),
                "updated_at": r.updated_at.isoformat() if r.updated_at else None,
            }
        )

    # RELATIONSHIPS ARE EDGES, and they are counted here because there is
    # nowhere else in this payload they could come from. The Semantic Model's
    # overview read `overview.progress.edges`, which no endpoint sets, so the
    # board reported "0 typed edges" over a product holding 421 of them —
    # a zero that looked like a fact about the ontology rather than a missing
    # field. Scoped to this product's own layer, matching every other count here.
    # THE SAME DISTINCT the relationships list runs, from the same string, and
    # now through the same layer rule. A raw `count(*)` here returned 421 while
    # the list showed 405 deduplicated triples; splitting lineage out of the
    # list would have re-opened the same gap at 405 against 121. A header that
    # disagrees with the rows under it is read as a bug in whichever of the two
    # the person happens to trust less.
    edge_count = sum(
        1
        for r in scoped.session.execute(
            sqltext(_RELATIONSHIP_SELECT), {"org": scoped.org_id, "p": p.id}
        ).all()
        if _is_meaning(r)
    )

    return {
        "product": {"id": str(p.id), "name": p.name},
        # WHAT WAS READ. A list that quietly answers about Dev when the caller
        # asked for a version is the same lie the pin exists to remove — and a
        # reviewer has no way to tell the two apart by looking.
        "reading": {"version_id": str(as_version_id) if as_version_id else None},
        "concepts": out,
        # Counts describe the OVERLAY, not the current view — they are computed
        # over every resolved row regardless of the caller's filters. A header
        # reading "0 inherited" merely because the user clicked the "Own" filter
        # would be a lie about the product's composition, and the composition is
        # exactly what this number exists to communicate. `shown` carries the
        # filtered count, which is the only thing the filters legitimately move.
        "counts": {
            "total": len(rows),
            "own": len(owned_paths),
            "inherited": len(rows) - len(owned_paths),
            "overriding": sum(1 for r in rows if r.product_id is not None and r.path in shadowed),
            "shown": len(out),
            "edges": int(edge_count),
        },
        "note": (
            "Product layer resolves over lake layer on the same path. An inherited concept is "
            "edited in the lake's Atlas and changes for every product; overriding it here forks "
            "it for this product alone."
        ),
    }


def _apply_layers(scoped: TenantSession, payload: dict[str, Any]) -> dict[str, Any]:
    """Annotate a graph payload with its three semantic layers, in one place.

    Every compilation method projects into the same node/edge shape, and every
    one of them needs this — so it is applied to the *payload* rather than
    inside each method. The alternative was four copies of the classification
    drifting apart, which is the failure the shared `GraphView` exists to
    prevent in the first place.

    The registry is read once for the edge family and business label. A bundle
    projection carries neither (its edges are parsed from markdown headings), so
    without this lookup every OKF-rendered domain verb would be filed under
    "meaning" and the business layer would be empty on exactly the method that
    is now the default.
    """
    from ..graph import layers  # noqa: PLC0415

    reg = {
        str(k): {"family": f, "label": lbl, "inverse_label": inv}
        for k, f, lbl, inv in scoped.session.execute(
            sqltext(
                "SELECT key, family, label, inverse_label FROM helix_edge_type_registry"
                " WHERE org_id = helix_current_org()"
            )
        ).all()
    }

    for n in payload.get("nodes") or []:
        # The PATH as well as the type — `context/` is written by the context
        # sync and by nothing else, and three of the five node types it
        # publishes onto are shared with the semantic build.
        n["semantic_layer"] = layers.node_layer(n.get("type"), n.get("id"))

    # WHICH LAYER AN EDGE IS DRAWN IN DEPENDS ON WHERE IT STARTS. `governs` from
    # a Business Rule is the semantic layer; the same verb from an approved
    # Policy is the context layer reaching down into it. Without the source's
    # type the two are indistinguishable, and turning the context layer off
    # would leave its arrows behind, pointing at nothing.
    node_type_by_id = {
        str(n.get("id")): n.get("type") for n in (payload.get("nodes") or [])
    }
    for e in payload.get("edges") or []:
        key = str(e.get("edge_type") or "")
        meta = reg.get(key, {})
        e.setdefault("label", meta.get("label") or key.replace("_", " "))
        e.setdefault("inverse_label", meta.get("inverse_label"))
        # **The registry wins on family, and the payload is only a fallback.**
        #
        # The bundle projection stamps every edge `family: "okf-link"` — a
        # placeholder describing how the link was PARSED, not what it means. It
        # is a real string, so `payload_family or registry_family` preferred it,
        # and every domain verb in a bundle-backed product fell through to the
        # default: the business layer read zero edges on the very method that is
        # now the default, while the same graph read from Postgres read twenty-two.
        family = meta.get("family") or e.get("family")
        e["semantic_layer"] = layers.edge_layer(
            key, family,
            source_type=node_type_by_id.get(str(e.get("from") or e.get("source")
                                                or e.get("from_id"))),
        )
        e["is_bridge"] = layers.is_bridge(key)

    payload["layer_counts"] = {
        layer: {
            "nodes": sum(
                1 for n in (payload.get("nodes") or []) if n.get("semantic_layer") == layer
            ),
            "edges": sum(
                1 for e in (payload.get("edges") or []) if e.get("semantic_layer") == layer
            ),
        }
        # LISTED, NOT DERIVED FROM THE PAYLOAD. A layer with nothing in it has
        # to report zero rather than be absent: the switcher shows these counts,
        # and a missing key reads as "this layer does not exist" when the honest
        # answer is "nobody has authored one yet".
        for layer in ("business", "context", "semantic", "technical")
    }
    return payload





#: The change windows the graph offers, as deltas from now.
#:
#: A fixed vocabulary rather than a free-form duration: the value reaches a SQL
#: predicate, and "whatever string the client sent" is not a thing to put there.
#: The route's `pattern=` refuses anything else before this is ever called.
_CHANGE_WINDOWS: dict[str, timedelta] = {
    "24h": timedelta(hours=24),
    "7d": timedelta(days=7),
    "30d": timedelta(days=30),
    "90d": timedelta(days=90),
}


def _window_start(key: str | None) -> datetime | None:
    """The instant a change window opens, or None for "whenever it last changed"."""
    delta = _CHANGE_WINDOWS.get(key or "")
    return datetime.now(timezone.utc) - delta if delta else None

def _apply_changes(
    scoped: TenantSession,
    payload: dict[str, Any],
    *,
    lake_id: uuid.UUID,
    product_id: uuid.UUID,
    since: datetime | None = None,
) -> dict[str, Any]:
    """Annotate a graph payload with what Pulse has seen change, in one place.

    **Two different clocks, and they answer different questions.**

    ``observed_at`` is when the change happened *in the source* — valid time.
    ``captured_at`` is when Pulse *saw* it — record time. They are usually
    minutes apart and occasionally days: a row edited on Friday and captured on
    Monday is a four-hour incident report if you read only one of them and a
    weekend of stale answers if you read both. Both travel, and the screen says
    which is which.

    **Keyed on the source entity, not on a concept id.** Pulse writes
    ``helix_change_events`` with ``entity`` set to the table or file that moved
    (``orders``, ``payslips``, ``refund_policy.md``); it never writes
    ``helix_concepts`` or ``helix_edges`` at all. So "what changed" is a fact
    about a SOURCE, and it reaches the graph through the Source Table nodes,
    whose ``title`` is that same table name. Everything downstream of one is
    affected by inference, not by record — which is exactly what the graph is
    for showing.

    Applied to the *payload*, beside `_apply_layers`, and for the same stated
    reason: every compilation method projects into the same node shape, and four
    copies of this would drift apart. It also means the annotation works for the
    frozen OKF and RDF projections, which have no database rows to carry a
    timestamp of their own.

    A node with no matching event simply has no ``source_change`` key. Absence
    is the common case and must not be confused with "changed, long ago".
    """
    nodes = payload.get("nodes") or []
    if not nodes:
        return payload

    clauses = ["lake_id = :lake"]
    params: dict[str, Any] = {"lake": lake_id}
    if since is not None:
        # Filter on CAPTURE time, not observation: "what have we learned since
        # I last looked" is the question a reader is asking, and an event
        # observed last week but captured this morning is news to them.
        clauses.append("captured_at >= :since")
        params["since"] = since

    rows = scoped.session.execute(
        sqltext(
            f"""
            SELECT DISTINCT ON (entity)
                   entity, kind, op, observed_at, captured_at
              FROM helix_change_events
             WHERE {' AND '.join(clauses)}
               AND entity IS NOT NULL
             ORDER BY entity, captured_at DESC NULLS LAST
            """  # noqa: S608 — clauses are literals, values are bound
        ),
        params,
    ).all()

    latest = {r.entity: r for r in rows}

    touched = 0
    for node in nodes:
        ev = latest.get(node.get("title"))
        if ev is None:
            continue
        touched += 1
        node["source_change"] = {
            "kind": ev.kind,
            "op": ev.op,
            # Valid time: when the source actually moved. NULL for a schema
            # change, which is observed only by comparing two captures — saying
            # it happened at capture time would invent a precision Pulse does
            # not have.
            "observed_at": ev.observed_at.isoformat() if ev.observed_at else None,
            # Record time: when Pulse saw it. Always present.
            "captured_at": ev.captured_at.isoformat() if ev.captured_at else None,
        }

    # ------------------------------------------------------------------ #
    #  The SECOND hop: which concepts Pulse decided were affected.
    #
    #  The pass above lights the SOURCE that moved. That is where the change
    #  entered, and it is not where the reader's question ends — "orders moved"
    #  matters because of what depends on it. Pulse already answers that: a
    #  derivation job records `affected_concept_ids`, the concepts its
    #  invalidation pass marked when the event landed. Stopping at the source
    #  table would leave the graph showing the door the change came through and
    #  none of the rooms it reached.
    #
    #  Scoped to THIS product, and to completed jobs. A gated job has decided
    #  nothing yet, and painting its intentions as consequences would report
    #  work that has not happened.
    # ------------------------------------------------------------------ #
    # **The overlay, not the product alone.** A product graph is two layers:
    # `_OVERLAY` selects `c.product_id = :prod OR c.product_id IS NULL`, so
    # lake-shared concepts appear in every product's graph. Derivation jobs are
    # scoped the same way — the planner writes lake-scoped jobs with a NULL
    # product_id — so filtering on the product alone would light the concepts
    # this product owns and silently miss the shared ones a lake-scoped job
    # touched. Under-reporting impact is the one failure this view must not
    # have: a node that changed and did not light reads as "safe".
    #
    # Latent on this database (its lake-scoped jobs affect nothing, and that
    # lake has no shared concepts) and wrong the moment either changes.
    job_clauses = [
        "lake_id = :lake",
        "state = 'completed'",
        "(product_id = :pid OR product_id IS NULL)",
    ]
    job_params: dict[str, Any] = {"lake": lake_id, "pid": product_id}
    if since is not None:
        job_clauses.append("finished_at >= :since")
        job_params["since"] = since

    jobs = scoped.session.execute(
        sqltext(
            f"""
            SELECT affected_concept_ids, finished_at, trigger_kind
              FROM helix_derivation_jobs
             WHERE {' AND '.join(job_clauses)}
               AND affected_concept_ids IS NOT NULL
             ORDER BY finished_at DESC
             LIMIT 50
            """  # noqa: S608 -- clauses are literals, values are bound
        ),
        job_params,
    ).all()

    #: concept id -> when a derivation job last marked it affected. Newest wins:
    #: the list is ordered by `finished_at DESC`, so the first mention of an id
    #: is the most recent one and later jobs must not overwrite it with an older
    #: time.
    by_concept_id: dict[str, dict[str, Any]] = {}
    for j in jobs:
        for cid in j.affected_concept_ids or []:
            by_concept_id.setdefault(
                str(cid),
                {
                    "trigger": j.trigger_kind,
                    "derived_at": j.finished_at.isoformat() if j.finished_at else None,
                },
            )

    # **Matched on PATH, not on id.** A job records concept UUIDs; a node's `id`
    # is only a UUID on the `pg_edges` projection. The OKF and RDF projections
    # key their nodes by the BUNDLE PATH
    # (`zomato_orders_db/tables/orders.md`), so an id comparison silently
    # matched nothing on exactly the method the default product uses — the
    # feature would have looked like "Pulse affected no concepts" rather than
    # like a bug. Path is the one address every projection carries.
    derived: dict[str, dict[str, Any]] = {}
    if by_concept_id:
        for row in scoped.session.execute(
            sqltext("SELECT id, path FROM helix_concepts WHERE id = ANY(:ids)"),
            {"ids": list(by_concept_id)},
        ).all():
            derived[str(row.path)] = by_concept_id[str(row.id)]

    downstream = 0
    for node in nodes:
        # `path` is the concept address on every projection. OKF strips the
        # `.md` for display, which is the same address these rows hold.
        hit = derived.get(str(node.get("path")))
        if hit is None:
            continue
        downstream += 1
        # A node can be both: a source table that moved AND a concept a job
        # re-derived. The two keys stay separate because they are different
        # facts with different clocks -- one is when the world changed, the
        # other is when this product responded to it.
        node["derived_change"] = hit

    payload["changes"] = {
        "events": len(latest),
        "nodes_touched": touched,
        "concepts_rederived": downstream,
        "jobs": len(jobs),
        "since": since.isoformat() if since else None,
    }
    return payload



def _apply_temporal(
    payload: dict[str, Any],
    *,
    scoped: TenantSession,
    lake_id: uuid.UUID,
    product_id: uuid.UUID,
) -> dict[str, Any]:
    """Annotate a graph payload with RECORD TIME — when the meaning itself moved.

    A different question from `_apply_changes`, and the two must not be
    conflated. That one reports what **Pulse** saw change in a SOURCE. This one
    reports when the **concept or the link** was last written: somebody edited a
    definition, a build accepted a relationship. A source can move without the
    meaning changing, and meaning changes constantly with no source moving at
    all.

    **`recorded_from`, never `updated_at`.** `TimestampMixin.updated_at` carries
    `onupdate=func.now()`, but the concept write path is supersede-and-insert —
    it closes `recorded_to` on the old row and INSERTS a new one, which fires no
    ORM update. So a row that has just superseded another has `updated_at IS
    NULL` at the exact moment a real change happened. Measured: 3009 of 3010
    rows are NULL there while `recorded_from` is populated on all 1809 live
    ones. Reading `updated_at` would report "nothing has changed since the
    beginning" about a graph that changes daily.

    **Edges need a second stamp.** `repository.accept_edge` promotes a proposal
    with an in-place `UPDATE ... SET proposal_state='accepted', accepted_at=now()`
    — not a supersede-and-insert — and its INSERT is `ON CONFLICT DO NOTHING`,
    so `recorded_from` never moves. `recorded_from` therefore means *when the
    link was first asserted* and `accepted_at` is the only record that it was
    ever agreed to. Reporting one without the other makes the proposed ->
    accepted transition invisible.

    **Matched on PATH, in the route, for the same reason `_apply_changes` is.**
    The OKF bundle reader cannot query Postgres — that is its representation's
    whole claim — and every product on this deployment resolves to `okf_files`,
    since `DEFAULT_METHOD` is that and 26 of 27 store NULL. Annotating here,
    after whichever method returned, is what makes this work at all.

    **On a STALE projection these dates describe the LIVE row, not the frozen
    one.** The payload says so rather than pretending otherwise: `temporal.basis`
    is `live`, and the route's own note already tells the reader the projection
    is behind.
    """
    nodes = payload.get("nodes") or []
    if not nodes:
        return payload

    # `path` is the concept address on every projection. OKF strips `.md` for
    # display; the stored concept path is the stripped form.
    paths = {str(n.get("path")) for n in nodes if n.get("path")}
    if not paths:
        return payload

    rows = scoped.session.execute(
        sqltext(
            """
            SELECT id, path, recorded_from, effective_from
              FROM helix_concepts
             WHERE lake_id = :lake
               AND (product_id = :pid OR product_id IS NULL)
               AND recorded_to IS NULL
               AND path = ANY(:paths)
            """
        ),
        {"lake": lake_id, "pid": product_id, "paths": list(paths)},
    ).all()

    by_path = {str(r.path): r for r in rows}
    id_of = {str(r.path): str(r.id) for r in rows}

    dated = 0
    for node in nodes:
        r = by_path.get(str(node.get("path")))
        if r is None:
            continue
        dated += 1
        node["meaning_changed"] = {
            # Record time: when the Lake came to believe this revision.
            "recorded_from": r.recorded_from.isoformat() if r.recorded_from else None,
            # Valid time: when it became true in the business. A DATE, not an
            # instant -- policies take effect on the 1st of April, not at
            # 09:14:22 -- and null on most concepts, which is honest.
            "effective_from": r.effective_from.isoformat() if r.effective_from else None,
        }

    # ---------------------------------------------------------------- edges
    #
    # An OKF edge names its ends by BUNDLE path (`.../orders.md`); a Postgres
    # edge names them by concept id. Resolving through the map built above is
    # what lets one annotation serve both projections.
    edges = payload.get("edges") or []
    edges_dated = 0
    if edges and id_of:

        def _end(v: Any) -> str | None:
            p = str(v or "")
            return id_of.get(p[:-3] if p.endswith(".md") else p)

        wanted = {
            (a, b)
            for a, b in ((_end(e.get("from")), _end(e.get("to"))) for e in edges)
            if a and b
        }
        if wanted:
            erows = scoped.session.execute(
                sqltext(
                    """
                    SELECT from_concept_id, to_concept_id, recorded_from, accepted_at
                      FROM helix_edges
                     WHERE lake_id = :lake
                       AND recorded_to IS NULL
                       AND from_concept_id = ANY(:froms)
                       AND to_concept_id = ANY(:tos)
                    """
                ),
                {
                    "lake": lake_id,
                    "froms": [a for a, _ in wanted],
                    "tos": [b for _, b in wanted],
                },
            ).all()

            # Keyed on the PAIR. The SQL filters each side independently, which
            # over-selects; only the pair is the edge.
            by_pair = {
                (str(e.from_concept_id), str(e.to_concept_id)): e for e in erows
            }
            for e in edges:
                hit = by_pair.get((_end(e.get("from")) or "", _end(e.get("to")) or ""))
                if hit is None:
                    continue
                edges_dated += 1
                e["link_changed"] = {
                    # When the link was first asserted.
                    "asserted_at": hit.recorded_from.isoformat() if hit.recorded_from else None,
                    # When it was agreed to. Null on a proposal -- and null is
                    # the finding, not a gap: 130 live edges are still proposed.
                    "accepted_at": hit.accepted_at.isoformat() if hit.accepted_at else None,
                }

    payload["temporal"] = {
        # Say what the dates describe. On a stale projection the frozen bundle
        # and the live rows are different things, and a reader comparing them
        # deserves to know which they are looking at.
        "basis": "live",
        "concepts_dated": dated,
        "concepts_total": len(nodes),
        "edges_dated": edges_dated,
        "edges_total": len(edges),
    }
    return payload

@router.get("/products/{product_id}/graph")
def product_graph(
    product_id: uuid.UUID,
    limit: int = Query(default=400, le=1200),
    #: The change window: `24h`, `7d`, `30d`, or absent for "whenever it last
    #: changed". A window, not a boolean, because "has anything moved lately"
    #: and "what has moved since the last release" are different questions and
    #: the second one needs to say how far back it is looking.
    changed_within: str | None = Query(default=None, pattern=r"^(24h|7d|30d|90d)$"),
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """This product's graph — **read through the method it compiles with**.

    Dispatching matters here for the same reason it matters on compile: a
    product set to `okf_files` must be drawn from its BUNDLE, following the
    markdown links, because that is the representation's whole claim. Reading
    Postgres regardless would show a correct-looking graph assembled from a
    store the bundle does not contain — and a rendering bug in the bundle would
    be invisible, which is precisely what the OKF method exists to make
    impossible.
    """
    p = _product(scoped, product_id)

    #: How far back "changed" means. Absent, the graph is annotated with the
    #: LATEST change per source whenever it happened, which is what somebody
    #: opening the tab cold wants to see.
    since = _window_start(changed_within)

    from ..compile import resolve_method  # noqa: PLC0415

    method = resolve_method(p.compilation_method)
    if method.key != "pg_edges":
        view = method.graph(
            scoped, lake_id=p.lake_id, product_id=product_id, limit=limit
        )
        # Three distinct states, and they must never collapse into one another:
        # never rendered / rendered-but-stale / current. Reporting "read from
        # the projection" when there IS no projection asserted a read that
        # never happened, and left a product whose compile paused at MEDIATE
        # looking like a product with no meaning in it.
        if not view.rendered:
            note = (
                f"No {method.label} projection has ever been rendered for this "
                f"product, so there is nothing to draw — this is NOT the same as "
                f"having no meaning. Its concepts are compiled and stored; only "
                f"the projection is missing, which happens when a compile paused "
                f"at MEDIATE. Render it (no sources are re-read) and the graph "
                f"appears."
            )
        elif view.stale:
            note = (
                f"Read from the {method.label} projection. It is STALE — the "
                f"concepts have moved since it was rendered; render again to "
                f"refresh."
            )
        else:
            note = f"Read from the {method.label} projection."

        # Three annotations over one payload, each answering a different
        # question about the same nodes: which LAYER they belong to, what PULSE
        # saw change at their source, and when their MEANING was last recorded.
        # All applied here rather than inside the four compilation methods --
        # the bundle and RDF projections cannot query Postgres at all, and four
        # copies of any of this would drift.
        return _apply_temporal(
            _apply_changes(
                scoped,
                _apply_layers(
                    scoped,
                    {
                        **view.as_dict(),
                        "method": method.key,
                        "note": note,
                    },
                ),
                lake_id=p.lake_id,
                product_id=product_id,
                since=since,
            ),
            scoped=scoped,
            lake_id=p.lake_id,
            product_id=product_id,
        )

    rows = scoped.session.execute(
        sqltext(_LIVE + " LIMIT :lim"),
        {"lake": p.lake_id, "prod": product_id, "lim": limit},
    ).all()

    ids = [r.id for r in rows]
    edges = (
        scoped.session.execute(
            sqltext(
                """
                SELECT e.from_concept_id, e.to_concept_id, et.key AS edge_type,
                       et.label AS edge_label, et.inverse_label,
                       e.family, e.proposal_state, e.product_id, e.properties
                FROM helix_edges e
                JOIN helix_edge_type_registry et ON et.id = e.edge_type_id
                WHERE e.lake_id = :l AND e.recorded_to IS NULL
                  AND (e.product_id = :p OR e.product_id IS NULL)
                  AND e.from_concept_id = ANY(:ids) AND e.to_concept_id = ANY(:ids)
                """
            ),
            {"l": p.lake_id, "p": product_id, "ids": ids},
        ).all()
        if ids
        else []
    )

    return _apply_temporal(
        _apply_changes(
            scoped,
            _apply_layers(
                scoped,
                {
                    "product": {"id": str(p.id), "name": p.name},
                    "nodes": [
                        {
                            "id": str(r.id),
                            "path": r.path,
                            "title": r.title,
                            "type": r.node_type,
                            "namespace": r.namespace,
                            "sensitivity": r.sensitivity,
                            # The product/lake OVERLAY. Distinct from `semantic_layer`,
                            # which `_apply_layers` adds — two different questions that
                            # both wanted the word "layer".
                            "layer": "product" if r.product_id else "lake",
                        }
                        for r in rows
                    ],
                    "edges": [
                        {
                            "from": str(e.from_concept_id),
                            "to": str(e.to_concept_id),
                            "edge_type": e.edge_type,
                            # The registry's business reading, so the canvas draws
                            # "reports to" rather than `reports_to`.
                            "label": e.edge_label or e.edge_type,
                            "inverse_label": e.inverse_label,
                            "family": e.family,
                            "state": e.proposal_state,
                            "layer": "product" if e.product_id else "lake",
                            # How the relationship was justified — foreign key, shared
                            # column or domain judgement. An arrow the schema proves and
                            # an arrow somebody asserted must not look identical.
                            "evidence": (e.properties or {}).get("evidence"),
                        }
                        for e in edges
                    ],
                        "truncated": len(rows) >= limit,
                },
            ),
            lake_id=p.lake_id,
            product_id=product_id,
            since=since,
        ),
        scoped=scoped,
        lake_id=p.lake_id,
        product_id=product_id,
    )


@router.post("/products/{product_id}/concepts/{concept_id}:fork", dependencies=[Depends(requires("concept.write"))])
def fork_to_product(
    product_id: uuid.UUID, concept_id: uuid.UUID, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    """Take a lake concept and give this product its own version of it.

    **This is a deliberate divergence, not a fix.** Afterwards the two say
    different things about the same path, and both are correct for their own
    product. The lake's version keeps serving every other product, and the
    Atlas marks this one as overriding — because a silent fork is how two
    teams end up quoting different numbers from the same platform.
    """
    from .. import ledger

    p = _product(scoped, product_id)
    src = _one(
        scoped,
        """
        SELECT path, title, description, body_md, namespace, node_type_id,
               sensitivity, frontmatter, not_definitions
        FROM helix_concepts
        WHERE id = :c AND lake_id = :l AND product_id IS NULL AND recorded_to IS NULL
        """,
        c=concept_id,
        l=p.lake_id,
    )
    if src is None:
        raise not_found(
            message="No such lake-level concept. Only inherited concepts can be forked — "
            "this product's own concepts are edited directly."
        )

    existing = _one(
        scoped,
        "SELECT id FROM helix_concepts WHERE lake_id = :l AND product_id = :p "
        "AND path = :path AND recorded_to IS NULL",
        l=p.lake_id,
        p=product_id,
        path=src.path,
    )
    if existing:
        from ..errors import key_taken

        raise key_taken(
            message="This product already has its own version of that concept.",
            details={"path": src.path},
        )

    row = _one(
        scoped,
        """
        INSERT INTO helix_concepts
            (org_id, lake_id, product_id, namespace, path, title, description,
             body_md, node_type_id, sensitivity, frontmatter, not_definitions,
             certification, lifecycle, authored_by_user_id)
        VALUES (helix_current_org(), :l, :p, :ns, :path, :title, :desc, :body,
                :nt, :sens, CAST(:fm AS jsonb), CAST(:nd AS jsonb),
                -- A fork starts UNCERTIFIED however well-certified its parent
                -- was: the certificate attested to the lake's wording, and this
                -- is about to say something different.
                'uncertified', 'active', :by)
        RETURNING id, path
        """,
        l=p.lake_id,
        p=product_id,
        ns=src.namespace,
        path=src.path,
        title=src.title,
        desc=src.description,
        body=src.body_md,
        nt=src.node_type_id,
        sens=src.sensitivity,
        fm=_json(src.frontmatter or {}),
        nd=_json(src.not_definitions or []),
        by=scoped.principal.user_id,
    )

    ledger.write(
        scoped,
        event_type="concept.forked_to_product",
        actor=ledger.Actor(actor_type="user", actor_id=str(scoped.principal.user_id)),
        subject_kind="concept",
        subject_id=row.id,
        lake_id=p.lake_id,
        payload={"path": src.path, "product": p.key, "from_layer": "lake"},
    )
    scoped.session.commit()

    return {
        "id": str(row.id),
        "path": row.path,
        "layer": "product",
        "note": (
            "This product now has its own definition of this path, which resolves over the "
            "lake's. It starts uncertified — the previous certificate attested to the lake's "
            "wording, not to what you are about to write here."
        ),
    }


def _json(value: Any) -> str:
    import json

    return json.dumps(value)


# --------------------------------------------------------------------------- #
#  Compilation method — which representation this product's meaning lives in
# --------------------------------------------------------------------------- #
@router.get("/compile/methods", tags=["product"])
def compilation_methods(scoped: TenantSession = Depends(get_scoped)) -> dict[str, Any]:
    """Every registered method, with whether this deployment can run it.

    **Unavailable methods are listed, not hidden.** A picker that omits Neo4j
    because it is not implemented teaches the operator it is not planned; one
    that greys it out saying what it needs teaches them what to do next.
    """
    from ..compile import default_method, list_methods  # noqa: PLC0415

    return {"methods": list_methods(scoped), "default": default_method()}


class ProductPatch(BaseModel):
    name: str | None = None
    description: str | None = None
    #: `None` here means "not being changed". Clearing a choice back to the
    #: platform default is a separate, explicit act — see `reset_method`.
    compilation_method: str | None = None
    #: Ownership. `None` means "not being changed"; explicit clearing goes
    #: through `model_fields_set`, so un-assigning is a deliberate act too.
    owner_user_id: uuid.UUID | None = None
    steward_user_id: uuid.UUID | None = None


@router.patch("/products/{product_id}", tags=["product"], dependencies=[Depends(requires("compile.run"))])
def update_product(
    product_id: uuid.UUID,
    body: ProductPatch,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Edit a product's identity and its compilation method.

    This route did not exist. `api.updateProduct` had been in the client for
    some time calling `PATCH /products/{id}`, and nothing served it — so every
    save from a product settings screen would have 405'd.

    **Changing the method does not recompile.** The existing meaning stays
    exactly as it is until somebody runs a compile, because silently rebuilding
    a product's graph as a side effect of a settings change is the kind of
    surprise that costs a steward a day.
    """
    from .. import ledger  # noqa: PLC0415
    from ..compile import METHODS  # noqa: PLC0415
    from ..errors import invalid_action  # noqa: PLC0415

    p = _product(scoped, product_id)

    sets, params = [], {"p": product_id}
    if body.name is not None:
        sets.append("name = :name")
        params["name"] = body.name
    if body.description is not None:
        sets.append("description = :desc")
        params["desc"] = body.description
    if body.compilation_method is not None:
        if body.compilation_method not in METHODS:
            raise invalid_action(
                message=f"{body.compilation_method!r} is not a compilation method.",
                details={"known": sorted(METHODS)},
            )
        sets.append("compilation_method = :cm")
        params["cm"] = body.compilation_method
    # `model_fields_set` distinguishes "left alone" from "explicitly cleared":
    # PATCH {"owner_user_id": null} un-assigns, an absent key changes nothing.
    if "owner_user_id" in body.model_fields_set:
        sets.append("owner_user_id = :own")
        params["own"] = body.owner_user_id
    if "steward_user_id" in body.model_fields_set:
        sets.append("steward_user_id = :stw")
        params["stw"] = body.steward_user_id

    if not sets:
        return {"product_id": str(product_id), "changed": []}

    scoped.session.execute(
        sqltext(
            f"UPDATE helix_context_products SET {', '.join(sets)}, updated_at = now() "
            f"WHERE id = :p"
        ),
        params,
    )
    ledger.write(
        scoped,
        event_type="product.updated",
        subject_kind="context_product",
        subject_id=product_id,
        lake_id=p.lake_id,
        actor=ledger.Actor.user(scoped.principal.user_id),
        payload={
            "name": body.name,
            "compilation_method": body.compilation_method,
            "owner_user_id": str(body.owner_user_id) if body.owner_user_id else (
                "cleared" if "owner_user_id" in body.model_fields_set else None
            ),
            "steward_user_id": str(body.steward_user_id) if body.steward_user_id else (
                "cleared" if "steward_user_id" in body.model_fields_set else None
            ),
            "note": "changing the method does not recompile; existing meaning is untouched",
        },
    )
    scoped.session.commit()
    scoped.renew_context()

    row = _one(
        scoped,
        "SELECT name, description, compilation_method, owner_user_id, "
        "steward_user_id FROM helix_context_products WHERE id = :p",
        p=product_id,
    )
    return {
        "product_id": str(product_id),
        "name": row.name,
        "description": row.description,
        "compilation_method": row.compilation_method,
        "owner_user_id": str(row.owner_user_id) if row.owner_user_id else None,
        "steward_user_id": str(row.steward_user_id) if row.steward_user_id else None,
        "changed": [s.split(" =")[0] for s in sets],
    }


# --------------------------------------------------------------------------- #
#  Consumer lineage, usage, recommendations — the operating-model surfaces
# --------------------------------------------------------------------------- #
@router.get("/products/{product_id}/consumer-lineage", tags=["product"])
def consumer_lineage(
    product_id: uuid.UUID,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """The lineage canvas's rightmost column: product → version → consumers.

    Blast radius finally reaches the people who feel the blast. Each consumer
    carries its pinned version (the deprecation conversation, made visible),
    its call volume, and its owner — so a meaning change ends in named humans,
    not in a table.
    """
    p = _product(scoped, product_id)
    versions = scoped.session.execute(
        sqltext(
            "SELECT id, version, stage, frozen_at, promoted_at, approved_at "
            "  FROM helix_product_versions WHERE product_id = :p "
            " ORDER BY frozen_at DESC NULLS LAST"
        ),
        {"p": product_id},
    ).all()
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT c.id AS consumer_id, c.name, c.kind, c.owner_user_id,
                   g.id AS grant_id, g.stage, g.state, g.expires_at,
                   g.revoked_at, v.version AS pinned_version,
                   (SELECT count(*) FROM helix_consumption_calls cc
                     WHERE cc.org_id = g.org_id AND cc.consumer_id = c.id
                       AND cc.product_id = :p) AS calls,
                   (SELECT count(*) FROM helix_playground_runs pr
                     WHERE pr.org_id = g.org_id AND pr.grant_id = g.id) AS runs,
                   (SELECT max(cc.created_at) FROM helix_consumption_calls cc
                     WHERE cc.org_id = g.org_id AND cc.consumer_id = c.id
                       AND cc.product_id = :p) AS last_call_at
              FROM helix_consumption_grants g
              JOIN helix_consumers c ON c.org_id = g.org_id AND c.id = g.consumer_id
              LEFT JOIN helix_product_versions v ON v.id = g.product_version_id
             WHERE g.org_id = :org AND g.product_id = :p
             ORDER BY c.name
            """
        ),
        {"org": scoped.org_id, "p": product_id},
    ).all()
    return {
        "product": {"id": str(p.id), "name": p.name},
        "versions": [
            {"id": str(v.id), "version": v.version, "stage": v.stage,
             # The Playground labels a pinned version "not yet approved" from
             # this field; without it every approved version read as a
             # candidate.
             "approved_at": v.approved_at.isoformat() if v.approved_at else None,
             "frozen_at": v.frozen_at.isoformat() if v.frozen_at else None}
            for v in versions
        ],
        "consumers": [
            {
                "consumer_id": str(r.consumer_id), "grant_id": str(r.grant_id),
                "name": r.name, "kind": r.kind,
                "owner_user_id": str(r.owner_user_id) if r.owner_user_id else None,
                "stage": r.stage, "state": r.state,
                "pinned_version": r.pinned_version,
                "calls": (r.calls or 0) + (r.runs or 0),
                "last_call_at": r.last_call_at.isoformat() if r.last_call_at else None,
                "revoked": r.revoked_at is not None,
            }
            for r in rows
        ],
    }


class RelationshipEdit(BaseModel):
    """One statement, by the paths of its ends.

    PATHS, not titles. A title is what a concept is called today and two
    concepts may share one; the path is its identity, and it is what the board
    already shows on every row.
    """

    subject_path: str = Field(min_length=1, max_length=400)
    verb: str = Field(min_length=1, max_length=64)
    object_path: str = Field(min_length=1, max_length=400)
    why: str | None = Field(default=None, max_length=600)


def _invalid(message: str, remediation: str | None = None):
    """`invalid_action`, imported at call time like every other use in this
    module — the errors module pulls in the ledger, and a module-level import
    here closes a cycle."""
    from ..errors import invalid_action  # noqa: PLC0415

    return invalid_action(message=message, remediation=remediation)


def _concept_by_path(scoped: TenantSession, product_id: uuid.UUID, path: str) -> Any:
    return _one(
        scoped,
        "SELECT id FROM helix_concepts "
        " WHERE org_id = :org AND product_id = :p AND path = :path "
        "   AND recorded_to IS NULL",
        org=scoped.org_id, p=product_id, path=path.strip(),
    )


@router.put(
    "/products/{product_id}/relationships",
    dependencies=[Depends(requires("concept.write"))],
)
def upsert_product_relationship(
    product_id: uuid.UUID,
    body: RelationshipEdit,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """State a relationship by hand, in this product's own layer.

    The board could add and retire CONCEPTS and not the arrows between them,
    which left the half of the model a person is most likely to want to correct
    — the build's verbs are its least reliable output — readable and untouchable.

    The verb must already be registered. Minting one from this door would let a
    single edit widen the organisation's type system with nothing reviewing it,
    which is the loop `predicates.py` exists to close.
    """
    p = _product(scoped, product_id)
    frm = _concept_by_path(scoped, p.id, body.subject_path)
    to = _concept_by_path(scoped, p.id, body.object_path)
    if frm is None or to is None:
        missing = body.subject_path if frm is None else body.object_path
        raise _invalid(
            f"No concept in this product has the path “{missing}”.",
            "Open the concept and copy its path from the row.",
        )
    if frm.id == to.id:
        raise _invalid(
            "A concept cannot stand in a relationship to itself here.",
            "A self-relation needs the key that evidences it, from a build.",
        )

    verb = body.verb.strip().lower()
    known = _one(
        scoped,
        "SELECT key FROM helix_edge_type_registry "
        " WHERE org_id = helix_current_org() AND key = :k AND approval_state = 'approved'",
        k=verb,
    )
    if known is None:
        raise _invalid(
            f"“{verb}” is not a sanctioned relationship verb.",
            "Use a verb the registry already carries. A new verb is proposed "
            "by a build and approved once, not minted from an edit.",
        )

    from .. import ledger  # noqa: PLC0415
    from ..graph import repository  # noqa: PLC0415

    ok = repository.write_edge(
        scoped, lake_id=p.lake_id, product_id=p.id,
        from_id=frm.id, to_id=to.id, edge_type=verb,
        actor=ledger.Actor.user(scoped.principal.user_id),
        properties={"evidence": "domain", "why": body.why or "Stated by a steward.",
                    "proposed_by": "steward"},
    )
    scoped.session.commit()
    return {"written": bool(ok), "verb": verb, "resync_required": True}


@router.post(
    "/products/{product_id}/relationships:retire",
    dependencies=[Depends(requires("concept.write"))],
)
def retire_product_relationship(
    product_id: uuid.UUID,
    body: RelationshipEdit,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Close a relationship. The row survives; its validity ends.

    `recorded_to`, never DELETE — the same rule the rest of this schema follows.
    An arrow that was true last month and is not true now is a fact about the
    business, and a retrieval from last month cited it.
    """
    p = _product(scoped, product_id)
    frm = _concept_by_path(scoped, p.id, body.subject_path)
    to = _concept_by_path(scoped, p.id, body.object_path)
    if frm is None or to is None:
        raise _invalid("That relationship's ends are not in this product.")

    closed = scoped.session.execute(
        sqltext(
            """
            UPDATE helix_edges e
               SET recorded_to = now()
              FROM helix_edge_type_registry et
             WHERE et.id = e.edge_type_id
               AND e.org_id = :org AND e.product_id = :p
               AND e.from_concept_id = :f AND e.to_concept_id = :t
               AND et.key = :k AND e.recorded_to IS NULL
            """
        ),
        {"org": scoped.org_id, "p": p.id, "f": frm.id, "t": to.id,
         "k": body.verb.strip().lower()},
    ).rowcount
    scoped.session.commit()
    return {"retired": closed, "resync_required": True}


@router.get("/products/{product_id}/documents/{document_id}/reaches")
def document_reaches(
    product_id: uuid.UUID,
    document_id: uuid.UUID,
    depth: int = Query(default=6, ge=1, le=12),
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Every document reachable from this one by citation, with its shortest path.

    THE MULTI-HOP QUESTION, answered as a closure rather than as a neighbour
    list. A leave policy cites the handbook; the handbook cites the compensation
    policy and the performance framework — so a question about a rating's effect
    on pay needs three documents and one hop reaches one of them.

    `depth` is capped because the closure is unbounded in principle and a corpus
    is not: past a handful of hops the answer stops being "related" in any sense
    a person would accept.
    """
    from ..graph import document_links  # noqa: PLC0415

    p = _product(scoped, product_id)
    reached = document_links.reachable(
        scoped, start=document_id, max_depth=depth, product_id=p.id,
    )
    return {
        "product": {"id": str(p.id), "name": p.name},
        "from": str(document_id),
        "max_depth": depth,
        "reaches": reached,
        "count": len(reached),
    }


@router.get("/products/{product_id}/ontology/build-status", tags=["build"])
def ontology_build_status(
    product_id: uuid.UUID,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Is a model build running for this product right now?

    READ-ONLY, and that is the whole point. `ontology:build` already refuses to
    start a second run and hands back the one in flight — but it is a POST, so a
    page cannot ask it on mount without starting a build on every product a
    person merely visits.

    Without this the studio had no way to find out. `phase` lived in React
    state, initialised to `idle`, and the poll loop lived inside the click
    handler; navigating away unmounted both. Coming back showed the initial card
    as though nothing had happened, while the job ran to completion unwatched.
    The work was never lost — only every sign of it, which is worse than it
    sounds, because the obvious response is to click Build again.

    `last_event_seq` comes back so a resuming client replays the events it
    missed rather than restarting the narration from zero.
    """
    # THE SAME LOOKUP `build_ontology` uses. `helix_context_products` is not a
    # bitemporal table — it has no `recorded_to` — and copying the concept
    # pattern here produced an UndefinedColumn on every call. RLS scopes the
    # row; the id is the rest of it.
    product = _one(
        scoped,
        "SELECT id FROM helix_context_products WHERE id = :p",
        p=product_id,
    )
    if product is None:
        raise not_found(message="No such context product.")

    # The SAME state set the build route guards on, deliberately. Two lists of
    # "still going" is how a page decides a job is finished while the route that
    # owns it disagrees.
    running = _one(
        scoped,
        "SELECT id, state, phase, last_event_seq, created_at FROM helix_jobs "
        " WHERE product_id = :p AND kind = 'synthesis' "
        "   AND state IN ('queued','leased','running') "
        " ORDER BY created_at DESC LIMIT 1",
        p=product_id,
    )
    if running is None:
        return {"running": False}
    return {
        "running": True,
        "job_id": str(running.id),
        "state": running.state,
        "phase": running.phase,
        "last_event_seq": running.last_event_seq or 0,
        "started_at": running.created_at.isoformat() if running.created_at else None,
    }


@router.post(
    "/products/{product_id}/ontology:build",
    tags=["build"],
    dependencies=[Depends(requires("compile.run"))],
)
def build_ontology(
    product_id: uuid.UUID,
    background: BackgroundTasks,
    scoped: TenantSession = Depends(get_scoped),
    principal: Principal = Depends(get_principal),
) -> dict[str, Any]:
    """Model the business from this product's estate, as a DURABLE job.

    The same work `POST /lakes/{id}/ontology:synthesize` does, run as a job
    instead of a blocking request. That is the whole difference and it is the
    point: the engine emits an event at every pass boundary, and a blocking POST
    has nowhere to put them — the caller waits minutes on an open socket and
    sees a spinner that cannot tell "reading 400 passages" from "wedged".

    As a job the events land in `helix_job_events`, `GET /jobs/{id}/stream`
    serves them, and the run survives the browser being closed.

    The synchronous route stays: scripts and the acceptance walk call it and
    want the result in the response rather than a job to follow.
    """
    product = _one(
        scoped,
        "SELECT id, lake_id FROM helix_context_products WHERE id = :p",
        p=product_id,
    )
    if product is None:
        raise not_found(message="No such context product.")

    # ONE RUN AT A TIME, for the same reason a build is exclusive: two engines
    # proposing over one estate produce two packs, and the second silently wins
    # a race nobody knew was running.
    running = _one(
        scoped,
        "SELECT id FROM helix_jobs WHERE product_id = :p AND kind = 'synthesis' "
        "  AND state IN ('queued','leased','running') LIMIT 1",
        p=product_id,
    )
    if running is not None:
        return {
            "job_id": str(running.id),
            "state": "running",
            "already_running": True,
            "stream": f"/helix/api/v1/jobs/{running.id}/stream",
        }

    job_id = _one(
        scoped,
        """
        INSERT INTO helix_jobs
            (org_id, kind, state, lake_id, product_id, phase, last_event_seq,
             acting_user_id, payload, data_class)
        VALUES (helix_current_org(), 'synthesis', 'queued', :l, :p, 'SYNTHESIZE',
                0, :u, CAST(:payload AS jsonb), 'operational_metadata')
        RETURNING id
        """,
        l=product.lake_id,
        p=product_id,
        u=principal.user_id,
        payload=_json({"reason": "ontology:build"}),
    ).id

    # Claimable in the SAME transaction that created the job — a dispatch row
    # for a job that rolled back is a worker picking up work that does not
    # exist, and a job with no dispatch row is one nobody ever runs.
    from ..jobs import dispatch  # noqa: PLC0415

    dispatch.enqueue(
        scoped.session, job_id=job_id, org_id=scoped.org_id, kind="synthesis",
    )
    scoped.session.commit()

    background.add_task(
        _run_claimed_synthesis,
        org_id=scoped.org_id,
        user_id=principal.user_id,
        job_id=job_id,
    )

    return {
        "job_id": str(job_id),
        "state": "queued",
        "durable": True,
        "stream": f"/helix/api/v1/jobs/{job_id}/stream",
    }


@router.post(
    "/products/{product_id}/ontology:accept",
    tags=["build"],
    dependencies=[Depends(requires("concept.write"))],
)
def accept_ontology(
    product_id: uuid.UUID,
    pack_id: uuid.UUID | None = None,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Land the proposed pack into this product's graph.

    Until this route existed, synthesis was a dead end. The engine spent a
    minute of model calls, `write_pack` stored nine entities and forty rules
    with `state='proposed'`, and nothing in the product could move them — so
    Atlas showed an empty business layer over a database that was holding the
    whole model. Every pack in the estate sat unaccepted because there was
    nowhere to accept it from, not because anyone had declined.

    Acceptance is a person's decision and therefore a legitimate write: the
    engine proposes and writes nothing, and this is the door the proposals go
    through. `pack_id` defaults to the newest proposed generation, because
    accepting the one you were just shown is the whole of the common case.
    """
    product = _one(
        scoped,
        "SELECT id, lake_id FROM helix_context_products WHERE id = :p",
        p=product_id,
    )
    if product is None:
        raise not_found(message="No such context product.")

    if pack_id is None:
        latest = _one(
            scoped,
            """
            SELECT id FROM helix_synthesis_packs
             WHERE product_id = :p AND state = 'proposed'
             ORDER BY generation DESC LIMIT 1
            """,
            p=product_id,
        )
        if latest is None:
            raise not_found(
                message="Nothing to accept — build the model first.",
            )
        pack_id = latest.id

    from .. import ledger  # noqa: PLC0415
    from ..build.accept import accept_pack  # noqa: PLC0415

    # `ledger` IS IMPORTED PER FUNCTION IN THIS MODULE, and this function was
    # the one that forgot. Accepting a pack raised
    # `NameError: name 'ledger' is not defined` on the last line before the
    # call -- every time, for every product, since the route was written: the
    # name is read only when the request reaches it, so nothing at import time
    # or in a type check could see it.
    #
    # This is the route that lands a synthesis into the Semantic Model and the
    # Atlas. While it raised, a build could propose a pack and nobody could
    # take delivery of one.
    report = accept_pack(
        scoped,
        lake_id=product.lake_id,
        product_id=product_id,
        pack_id=pack_id,
        actor=ledger.Actor.user(scoped.principal.user_id),
    )
    scoped.session.commit()
    return report


@router.post(
    "/products/{product_id}/reconcile:discover",
    tags=["build"],
    dependencies=[Depends(requires("compile.run"))],
)
def discover_cross_source_keys(
    product_id: uuid.UUID,
    background: BackgroundTasks,
    scoped: TenantSession = Depends(get_scoped),
    principal: Principal = Depends(get_principal),
) -> dict[str, Any]:
    """Read the values in every source and propose the columns that match.

    The compile's own reconciliation gates candidates on name and shape
    similarity, so it asks about `performance_reviews` and
    `performance_review_guidelines.docx` -- two strings that resemble each
    other -- and says nothing about `employees.employee_no` and
    `payslips.staff_ref`, which are the same identifier across two databases
    and share no letters. Names find what names can find.

    This reads the data instead. It is a JOB rather than a compile stage
    because reading a column is a network round trip: inline it took 518
    seconds behind a progress bar that named a different activity entirely,
    and a steward reasonably read that as a hang. Here it narrates each table
    as it goes, so a minute of work looks like a minute of work.

    Proposals only. Every one carries the count that raised it -- *"all 7
    absence records match an employee, 7 of 16 employees appear"* -- so the
    question a person answers arrives with its evidence rather than asking
    them to trust a percentage.
    """
    product = _one(
        scoped,
        "SELECT id, lake_id FROM helix_context_products WHERE id = :p",
        p=product_id,
    )
    if product is None:
        raise not_found(message="No such context product.")

    # One sweep at a time. Two would read every source twice and race to write
    # the same dedupe keys.
    running = _one(
        scoped,
        "SELECT id FROM helix_jobs WHERE product_id = :p AND kind = 'discovery' "
        "  AND state IN ('queued','leased','running') LIMIT 1",
        p=product_id,
    )
    if running is not None:
        return {
            "job_id": str(running.id),
            "state": "running",
            "already_running": True,
            "stream": f"/helix/api/v1/jobs/{running.id}/stream",
        }

    job_id = _one(
        scoped,
        """
        INSERT INTO helix_jobs
            (org_id, kind, state, lake_id, product_id, phase, last_event_seq,
             acting_user_id, payload, data_class)
        VALUES (helix_current_org(), 'discovery', 'queued', :l, :p, 'DISCOVER',
                0, :u, CAST(:payload AS jsonb), 'operational_metadata')
        RETURNING id
        """,
        l=product.lake_id,
        p=product_id,
        u=principal.user_id,
        payload=_json({"reason": "reconcile:discover"}),
    ).id

    from ..jobs import dispatch  # noqa: PLC0415

    dispatch.enqueue(
        scoped.session, job_id=job_id, org_id=scoped.org_id, kind="discovery",
    )
    scoped.session.commit()

    background.add_task(
        _run_claimed_discovery,
        org_id=scoped.org_id,
        user_id=principal.user_id,
        job_id=job_id,
    )

    return {
        "job_id": str(job_id),
        "state": "queued",
        "durable": True,
        "stream": f"/helix/api/v1/jobs/{job_id}/stream",
    }


def _run_claimed_discovery(
    *, org_id: uuid.UUID, user_id: uuid.UUID | None, job_id: uuid.UUID
) -> None:
    """Run the sweep here, but only if this process wins the claim."""
    import logging  # noqa: PLC0415

    from ..build.discovery_job import run_discovery  # noqa: PLC0415
    from ..db.session import Principal as _P, unit_of_work  # noqa: PLC0415
    from ..jobs import dispatch  # noqa: PLC0415

    log = logging.getLogger("helix.api.product")
    worker = f"api/{job_id}"
    try:
        with unit_of_work(_P(user_id=None, org_id=org_id)) as s:
            claimed = dispatch.claim_specific(
                s.session, job_id=job_id, worker_id=worker
            )
        if not claimed:
            log.info("discovery %s claimed elsewhere; not running here", job_id)
            return
        run_discovery(org_id=org_id, user_id=user_id, job_id=job_id)
    except Exception:  # noqa: BLE001
        log.exception("discovery %s failed in the API path", job_id)


def _run_claimed_synthesis(
    *, org_id: uuid.UUID, user_id: uuid.UUID | None, job_id: uuid.UUID
) -> None:
    """Run the synthesis here, but only if this process wins the claim.

    Mirrors `_run_claimed` exactly — losing is a normal outcome (a worker got
    there first) and is logged rather than raised.
    """
    import logging  # noqa: PLC0415

    from ..build.synthesis_job import run_synthesis  # noqa: PLC0415
    from ..db.session import Principal as _P, unit_of_work  # noqa: PLC0415
    from ..jobs import dispatch  # noqa: PLC0415

    log = logging.getLogger("helix.api.product")
    worker = f"api/{job_id}"
    try:
        with unit_of_work(_P(user_id=None, org_id=org_id)) as s:
            claimed = dispatch.claim_specific(
                s.session, job_id=job_id, worker_id=worker
            )
        if not claimed:
            log.info("synthesis %s claimed elsewhere; not running here", job_id)
            return
        run_synthesis(org_id=org_id, user_id=user_id, job_id=job_id)
    except Exception:  # noqa: BLE001
        log.exception("synthesis %s failed in the API path", job_id)


@router.get("/products/{product_id}/cost", tags=["product"])
def product_cost(
    product_id: uuid.UUID,
    days: int = 30,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """What this product has spent on model calls, broken down by slot.

    **Why this route did not exist.** `Completion` has always reported token
    counts and every consumer discarded them, so the platform had token BUDGETS
    and no token ACCOUNTING — it could refuse a call for being too large and
    could not say what a build had cost. The review named it exactly: controls
    and raw ingredients, not FinOps.

    **By slot, because that is the actionable axis.** "Synthesis is 80% of a
    build" is a decision somebody can act on. "This org used four million
    tokens" is not, and a provider's own dashboard already says it.

    Costs are ESTIMATES computed at read time from a default rate card, never
    stored — a rate changes without a code change, and a price frozen into a row
    at write time could never be corrected. A model with no rate is counted in
    tokens and excluded from the total, and says so, because a zero that means
    "unknown" reads as "free".
    """
    from ..model import usage  # noqa: PLC0415

    return {
        "product_id": str(product_id),
        **usage.summarise(scoped, product_id=product_id,
                          since_days=min(max(days, 1), 90)),
    }


@router.get("/products/{product_id}/usage", tags=["product"])
def product_usage(
    product_id: uuid.UUID,
    days: int = 30,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """What is actually used — and what was asked that could not be answered.

    The refused questions are the roadmap: every 'outside my certified scope'
    is a steward's next authoring task, clustered here instead of vanishing
    into a log.
    """
    days = min(max(days, 1), 90)
    daily = scoped.session.execute(
        sqltext(
            """
            SELECT date_trunc('day', created_at) AS day, outcome, count(*) AS n
              FROM (
                SELECT created_at, outcome FROM helix_consumption_calls
                 WHERE org_id = :org AND product_id = :p
                   AND created_at > now() - make_interval(days => :d)
                UNION ALL
                SELECT created_at, outcome FROM helix_playground_runs
                 WHERE org_id = :org AND product_id = :p
                   AND created_at > now() - make_interval(days => :d)
              ) u
             GROUP BY 1, 2 ORDER BY 1
            """
        ),
        {"org": scoped.org_id, "p": product_id, "d": days},
    ).all()
    refused = scoped.session.execute(
        sqltext(
            """
            SELECT question, refusal_reason, count(*) AS n,
                   max(created_at) AS last_asked
              FROM helix_playground_runs
             WHERE org_id = :org AND product_id = :p
               AND outcome IN ('refused', 'refusal')
             GROUP BY question, refusal_reason
             ORDER BY n DESC, last_asked DESC
             LIMIT 25
            """
        ),
        {"org": scoped.org_id, "p": product_id},
    ).all()
    top = scoped.session.execute(
        sqltext(
            """
            SELECT c.path, c.title, u.retrieved_count, u.cited_count
              FROM helix_concept_utilization u
              JOIN helix_concepts c ON c.id = u.concept_id
             WHERE u.org_id = :org
             ORDER BY u.retrieved_count DESC LIMIT 10
            """
        ),
        {"org": scoped.org_id},
    ).all()
    total = sum(r.n for r in daily)
    refusals = sum(r.n for r in daily if r.outcome in ("refused", "refusal"))
    return {
        "window_days": days,
        "total_calls": total,
        "refused_share": round(refusals / total, 3) if total else None,
        "daily": [
            {"day": r.day.date().isoformat(), "outcome": r.outcome, "n": r.n}
            for r in daily
        ],
        # The goldmine, not a log: what people asked that the product could
        # not certifiably answer.
        "unanswered": [
            {"question": r.question, "reason": r.refusal_reason, "times": r.n,
             "last_asked": r.last_asked.isoformat() if r.last_asked else None}
            for r in refused
        ],
        "top_concepts": [
            {"path": r.path, "title": r.title, "retrieved": r.retrieved_count,
             "cited": r.cited_count}
            for r in top
        ],
    }


@router.get("/products/{product_id}/recommendations", tags=["product"])
def product_recommendations(
    product_id: uuid.UUID,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Active metadata's feed: recommendations, never actions.

    Each entry is convertible into review-queue work by a person. Nothing here
    is applied automatically — the nothing-auto-applied covenant holds even
    for the platform's own suggestions.
    """
    p = _product(scoped, product_id)
    recs: list[dict[str, Any]] = []

    open_v = scoped.session.execute(
        sqltext(
            "SELECT count(*) FROM helix_rule_violations v "
            " WHERE v.org_id = :org AND v.lake_id = :lake "
            "   AND (v.product_id IS NULL OR v.product_id = :pid) "
            "   AND v.cleared_at IS NULL AND v.status = 'open'"
        ),
        {"org": scoped.org_id, "lake": p.lake_id, "pid": product_id},
    ).scalar()
    if open_v:
        recs.append({
            "kind": "violations_await",
            "title": f"{open_v} breach(es) await a human disposition",
            "detail": "A breach list nobody dispositions is an alarm nobody "
                      "can silence. Real issue, data error, or accepted "
                      "exception — with the rationale on record.",
            "route": "rules",
        })

    inferred = scoped.session.execute(
        sqltext(
            "SELECT count(*) FROM helix_edges e "
            " WHERE e.lake_id = :lake AND e.recorded_to IS NULL "
            "   AND e.proposal_state = 'proposed'"
        ),
        {"lake": p.lake_id},
    ).scalar()
    if inferred:
        recs.append({
            "kind": "join_candidates",
            "title": f"{inferred} proposed edge(s) nobody has settled",
            "detail": "Inferred relationships stay dashed until a person "
                      "confirms them. Settling them upgrades the lineage "
                      "everyone plans from.",
            "route": "graph",
        })

    unwired = scoped.session.execute(
        sqltext(
            """
            SELECT count(*) FROM (
              SELECT DISTINCT ON (c.path) c.id FROM helix_concepts c
                JOIN helix_node_type_registry nt ON nt.id = c.node_type_id
               WHERE c.lake_id = :lake AND c.recorded_to IS NULL
                 AND nt.key = 'Metric'
                 AND (c.product_id IS NULL OR c.product_id = :pid)
               ORDER BY c.path, c.product_id NULLS LAST) m
            WHERE NOT EXISTS (
              SELECT 1 FROM helix_edges e
               WHERE e.from_concept_id = m.id AND e.recorded_to IS NULL)
            """
        ),
        {"lake": p.lake_id, "pid": product_id},
    ).scalar()
    if unwired:
        recs.append({
            "kind": "metric_wiring",
            "title": f"{unwired} metric(s) measure nothing yet",
            "detail": "A metric without a `measures` edge cannot appear on an "
                      "entity page's Key Metrics table. Link each to the "
                      "entity it measures and the table it reads.",
            "route": "metrics",
        })

    unanswered = scoped.session.execute(
        sqltext(
            "SELECT count(DISTINCT question) FROM helix_playground_runs "
            " WHERE org_id = :org AND product_id = :p "
            "   AND outcome IN ('refused','refusal')"
        ),
        {"org": scoped.org_id, "p": product_id},
    ).scalar()
    if unanswered:
        recs.append({
            "kind": "unanswered_inbox",
            "title": f"{unanswered} question(s) the product refused",
            "detail": "Each refusal is either correct scope discipline or the "
                      "next concept a steward should author. The usage panel "
                      "clusters them.",
            "route": "overview",
        })

    return {"recommendations": recs, "note": (
        "Recommendations, never actions. Converting one into work is a "
        "person's click; nothing here is auto-applied."
    )}


# --------------------------------------------------------------------------- #
#  Metrics registry — the single shelf every approved number lives on
# --------------------------------------------------------------------------- #
@router.get("/products/{product_id}/metrics", tags=["product"])
def product_metrics(
    product_id: uuid.UUID,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Every Metric this product resolves, with recipe, grounding and state.

    The registry answers the question a dashboard and an agent must agree on:
    *which numbers are official, and what exactly is their recipe?* Each row
    carries the formula from the concept's own frontmatter (the same one the
    editor previews against the source), its certification, its owner, and
    whether it is actually wired to an entity and a table — a metric measuring
    nothing is listed with that said, not hidden until someone fixes it.
    """
    p = _product(scoped, product_id)

    rows = scoped.session.execute(
        sqltext(
            """
            SELECT DISTINCT ON (c.path)
                   c.id, c.path, c.title, c.description,
                   c.lifecycle, c.owner_user_id, c.product_id,
                   c.frontmatter->>'formula' AS formula,
                   c.frontmatter->>'unit' AS unit,
                   c.frontmatter->>'grain' AS grain,
                   c.frontmatter->>'metric_type' AS metric_type,
                   c.frontmatter->>'numerator' AS numerator,
                   c.frontmatter->>'denominator' AS denominator,
                   c.frontmatter->'dimensions' AS dimensions,
                   (SELECT count(*) FROM helix_edges e
                     JOIN helix_edge_type_registry et ON et.id = e.edge_type_id
                    WHERE e.from_concept_id = c.id AND e.recorded_to IS NULL
                      AND et.key = 'measures') AS measures_edges,
                   (SELECT count(*) FROM helix_edges e
                     JOIN helix_edge_type_registry et ON et.id = e.edge_type_id
                    WHERE e.from_concept_id = c.id AND e.recorded_to IS NULL
                      AND et.key = 'grounded_in') AS grounding_edges
              FROM helix_concepts c
              JOIN helix_node_type_registry nt ON nt.id = c.node_type_id
             WHERE c.lake_id = :lake AND c.recorded_to IS NULL
               AND nt.key = 'Metric'
               AND (c.product_id IS NULL OR c.product_id = :pid)
             ORDER BY c.path, c.product_id NULLS LAST
            """
        ),
        {"lake": p.lake_id, "pid": product_id},
    ).all()

    return {
        "metrics": [
            {
                "id": str(r.id), "path": r.path, "title": r.title,
                "description": r.description,
                "lifecycle": r.lifecycle,
                "owner_user_id": str(r.owner_user_id) if r.owner_user_id else None,
                "layer": "product" if r.product_id else "lake",
                "formula": r.formula, "unit": r.unit, "grain": r.grain,
                "metric_type": r.metric_type,
                "numerator": r.numerator, "denominator": r.denominator,
                "dimensions": r.dimensions or [],
                "measures_edges": r.measures_edges,
                "grounding_edges": r.grounding_edges,
                # Stated, not hidden: the two constraints the registry exists
                # to make visible.
                "gaps": (
                    (["measures nothing yet"] if not r.measures_edges else [])
                    + (["not grounded in a source"] if not r.grounding_edges else [])
                    + (["no formula"] if not r.formula else [])
                ),
            }
            for r in rows
        ],
        "summary": {
            "total": len(rows),
            "with_formula": sum(1 for r in rows if r.formula),
            "fully_wired": sum(
                1 for r in rows
                if r.formula and r.measures_edges and r.grounding_edges
            ),
        },
    }


# --------------------------------------------------------------------------- #
#  Trust — one composed score, every part measurable and clickable
# --------------------------------------------------------------------------- #
@router.get("/products/{product_id}/trust", tags=["product"])
def product_trust(
    product_id: uuid.UUID,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """The five-second trust decision, decomposed so it can be defended.

    A stranger looks at a product card and decides whether to trust it. This
    endpoint gives that decision measurable parts: rules passing, ownership,
    freshness — each 0–100 with the count it came from,
    plus the raw signals (consumers, calls, open breaches). Parts that have
    never been measured return `null` and are EXCLUDED from the composite:
    an unmeasured freshness scored as zero would punish honesty, and scored
    as a hundred would reward it.
    """
    p = _product(scoped, product_id)

    # Concepts, resolved through the overlay exactly as retrieval serves them.
    c = scoped.session.execute(
        sqltext(
            """
            SELECT count(*) AS total,
                   count(*) FILTER (WHERE owner_user_id IS NOT NULL) AS owned
              FROM (
                SELECT DISTINCT ON (path) owner_user_id
                  FROM helix_concepts
                 WHERE lake_id = :lake AND recorded_to IS NULL
                   AND (product_id IS NULL OR product_id = :pid)
                 ORDER BY path, product_id NULLS LAST
              ) resolved
            """
        ),
        {"lake": p.lake_id, "pid": product_id},
    ).first()

    r = scoped.session.execute(
        sqltext(
            """
            SELECT count(*) FILTER (WHERE state = 'active') AS active,
                   count(*) FILTER (WHERE state = 'active' AND sweep IS NOT NULL)
                       AS patrolling,
                   count(*) FILTER (
                       WHERE state = 'active' AND NOT EXISTS (
                           SELECT 1 FROM helix_rule_violations v
                            WHERE v.org_id = r.org_id AND v.rule_id = r.id
                              AND v.cleared_at IS NULL
                              AND v.status IN ('open','real_issue'))
                   ) AS passing,
                   (SELECT count(*) FROM helix_rule_violations v
                     WHERE v.org_id = :org AND v.lake_id = :lake
                       AND (v.product_id IS NULL OR v.product_id = :pid)
                       AND v.cleared_at IS NULL
                       AND v.status IN ('open','real_issue')) AS open_violations
              FROM helix_decision_rules r
             WHERE r.org_id = :org AND r.lake_id = :lake
               AND (r.product_id IS NULL OR r.product_id = :pid)
            """
        ),
        {"org": scoped.org_id, "lake": p.lake_id, "pid": product_id},
    ).first()

    g = scoped.session.execute(
        sqltext(
            """
            SELECT count(*) FILTER (WHERE g.revoked_at IS NULL
                                      AND g.approved_by IS NOT NULL) AS grants,
                   (SELECT count(*) FROM helix_consumption_calls cc
                     WHERE cc.org_id = :org
                       AND cc.created_at > now() - interval '7 days') AS calls_7d
              FROM helix_consumption_grants g
             WHERE g.org_id = :org AND g.product_id = :pid
            """
        ),
        {"org": scoped.org_id, "pid": product_id},
    ).first()

    version = scoped.session.execute(
        sqltext(
            "SELECT version, stage FROM helix_product_versions "
            " WHERE product_id = :pid ORDER BY frozen_at DESC NULLS LAST LIMIT 1"
        ),
        {"pid": product_id},
    ).first()

    def part(key: str, label: str, value: float | None, weight: int, detail: str) -> dict:
        return {
            "key": key, "label": label,
            "value": round(value) if value is not None else None,
            "weight": weight, "detail": detail,
            "measured": value is not None,
        }

    total = c.total or 0
    parts = [
        part(
            "rules", "Rules passing",
            (r.passing / r.active * 100) if r.active else None, 3,
            f"{r.passing} of {r.active} active rules have no open breach; "
            f"{r.open_violations} breach(es) await a human"
            if r.active else "no executable rules yet",
        ),
        part(
            "stewardship", "Named stewardship",
            50 * ((1 if p.owner_user_id else 0) + (1 if p.steward_user_id else 0)), 2,
            "owner and steward both named" if p.owner_user_id and p.steward_user_id
            else "one of owner/steward named" if p.owner_user_id or p.steward_user_id
            else "nobody is answerable for this product yet",
        ),
        part(
            "concept_ownership", "Concept ownership",
            (c.owned / total * 100) if total else None, 1,
            f"{c.owned} of {total} concepts have a named owner"
            if total else "no concepts resolved yet",
        ),
        # Freshness has telemetry tables but no achieved-vs-declared
        # measurements on this deployment yet. Saying so beats inventing one.
        part("freshness", "Freshness vs tier", None, 2,
             "not yet measured — Pulse has no achieved-latency samples"),
    ]

    measured = [x for x in parts if x["measured"]]
    score = (
        round(sum(x["value"] * x["weight"] for x in measured)
              / sum(x["weight"] for x in measured))
        if measured else None
    )

    return {
        "product_id": str(product_id),
        "score": score,
        "parts": parts,
        "signals": {
            "owner_user_id": str(p.owner_user_id) if p.owner_user_id else None,
            "steward_user_id": str(p.steward_user_id) if p.steward_user_id else None,
            "consumers": g.grants, "calls_7d": g.calls_7d,
            "open_violations": r.open_violations,
            "patrolling_rules": r.patrolling,
            "live_version": version.version if version else None,
            "live_stage": version.stage if version else None,
            "concepts": total,
        },
    }


# --------------------------------------------------------------------------- #
#  Method comparison — the evidence the default is meant to move on
# --------------------------------------------------------------------------- #
class EvalQuestionIn(BaseModel):
    question: str
    #: Concept paths a good answer must surface. Empty is allowed and means
    #: "measure latency and coverage for this one, exclude it from accuracy" —
    #: never "the right answer is nothing".
    expected: list[str] = []
    note: str | None = None


@router.post("/products/{product_id}/evaluation/questions", tags=["product"], dependencies=[Depends(requires("concept.write"))])
def add_evaluation_question(
    product_id: uuid.UUID,
    body: EvalQuestionIn,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Add a question the comparison runs through every method."""
    p = _product(scoped, product_id)
    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_evaluation_questions
                (org_id, lake_id, product_id, question, expected, note, added_by)
            VALUES (helix_current_org(), :l, :p, :q, CAST(:e AS jsonb), :n, :by)
            ON CONFLICT (org_id, lake_id, product_id, question) DO UPDATE
               SET expected = EXCLUDED.expected, note = EXCLUDED.note, updated_at = now()
            """
        ),
        {
            "l": p.lake_id, "p": product_id, "q": body.question,
            "e": _json(body.expected), "n": body.note,
            "by": scoped.principal.user_id,
        },
    )
    scoped.session.commit()
    return {"question": body.question, "labelled": bool(body.expected)}


@router.get("/products/{product_id}/evaluation/questions", tags=["product"])
def list_evaluation_questions(
    product_id: uuid.UUID, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    p = _product(scoped, product_id)
    rows = scoped.session.execute(
        sqltext(
            "SELECT question, expected, note FROM helix_evaluation_questions "
            " WHERE lake_id = :l AND product_id = :p ORDER BY created_at"
        ),
        {"l": p.lake_id, "p": product_id},
    ).mappings().all()
    return {
        "questions": [
            {"question": r["question"], "expected": r["expected"] or [], "note": r["note"]}
            for r in rows
        ],
        "labelled": sum(1 for r in rows if r["expected"]),
    }


@router.post("/products/{product_id}/evaluation:run", tags=["product"], dependencies=[Depends(requires("lake.read"))])
def run_evaluation(
    product_id: uuid.UUID, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    """Run every available method over this product's question set.

    **Compares retrieval, not compilation.** Each method answers from whatever
    it last projected, so a method that has never compiled scores zero coverage
    — a true statement about it, and visibly different from scoring poorly on
    questions it did answer.
    """
    from ..compile import evaluate  # noqa: PLC0415

    p = _product(scoped, product_id)
    result = evaluate.run(scoped, lake_id=p.lake_id, product_id=product_id)
    scoped.session.commit()
    return result


@router.get("/products/{product_id}/evaluation", tags=["product"])
def evaluation_history(
    product_id: uuid.UUID, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    """Past comparisons, newest first, plus what the default should be."""
    from ..compile.registry import recommended_default  # noqa: PLC0415

    p = _product(scoped, product_id)
    rows = scoped.session.execute(
        sqltext(
            "SELECT metric, winner, questions, labelled, inconclusive_reason, "
            "       results, measured_at "
            "  FROM helix_method_evaluations "
            " WHERE lake_id = :l AND product_id = :p "
            " ORDER BY measured_at DESC LIMIT 10"
        ),
        {"l": p.lake_id, "p": product_id},
    ).mappings().all()
    return {
        "runs": [
            {
                "metric": r["metric"], "winner": r["winner"],
                "questions": r["questions"], "labelled": r["labelled"],
                "inconclusive_reason": r["inconclusive_reason"],
                "results": r["results"],
                "measured_at": r["measured_at"].isoformat() if r["measured_at"] else None,
            }
            for r in rows
        ],
        "recommended_default": recommended_default(scoped),
    }
