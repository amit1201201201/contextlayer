"""The Ontology Hub — starting a lake from a published vocabulary rather than
from an empty page.

A steward opening a new Context Lake faces the hardest screen in the product:
nothing, and a prompt to define meaning. The Hub answers it with twenty packs
mined from sources that already encode a domain — OGIT's enterprise namespaces,
the W3C's provenance and organisation vocabularies, Schema.org's class tree —
so the first act is *reviewing* a domain model rather than inventing one.

**Four steps, and only the last one writes.**

``browse`` → ``preview`` → ``propose`` → ``accept``

The split exists because installing a pack into the catalogue and importing it
into a lake are different decisions with different blast radii. A pack in the
catalogue is a definition nobody has adopted. Previewing it against a specific
lake is where the interesting question lives — *what does this collide with?* —
and that question has no answer until a lake is named. Propose records the
intent and writes nothing; accept is the only door to the graph, and it goes
through the same `write_concept` / `write_edge` path as every hand-authored
concept, so certification, revision history and the ledger all apply.

Two properties worth stating because they are easy to get wrong:

* **Preview and accept read the same stored items.** Re-deriving a pack from its
  source at accept time would mean approving one thing and importing another.
* **A collision is never resolved silently.** A path the lake already holds is
  reported with both readings; the import skips it unless a steward says
  otherwise. Overwriting a certified concept with a stock definition is the
  single worst thing this feature could do.
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import text as sqltext

from ..db.session import Principal, TenantSession
from ..errors import not_found
from ..graph import pack_import
from ..ledger import Actor
from .deps import get_principal, get_scoped, requires

router = APIRouter(prefix="/helix/api/v1", tags=["ontology"])


#: Licence by source host. Resolved from the pack's own ``source_urls`` rather
#: than stored per pack, so a new import cannot arrive licence-less by omission —
#: an unknown host reports as unknown, which is a prompt to check rather than a
#: blank that reads as "no restrictions".
#:
#: ``share_alike`` is the field that matters. CC BY-SA obliges a customer
#: deliverable built on those packs to be licensed under compatible terms, and
#: that is a decision somebody makes before shipping, not after — so it renders
#: on the pack screen where the adopt button is, not in a NOTICE file nobody
#: opens.
_LICENCES: dict[str, dict[str, Any]] = {
    "github.com/arago": {"name": "MIT", "holder": "arago / Almato AI GmbH",
                         "share_alike": False},
    "spec.edmcouncil.org": {"name": "MIT", "holder": "EDM Council / OMG",
                            "share_alike": False},
    "schema.org": {"name": "CC BY-SA 3.0", "holder": "Schema.org",
                   "share_alike": True,
                   "warning": "Share-alike. Distributing an adaptation of these "
                              "terms obliges you to license it under CC BY-SA 3.0 "
                              "or a compatible licence."},
    "www.w3.org": {"name": "W3C Software and Document Licence", "holder": "W3C",
                   "share_alike": False},
    "xmlns.com/foaf": {"name": "CC BY 1.0", "holder": "FOAF project",
                       "share_alike": False},
    "hl7.org": {"name": "CC0 1.0 (public domain)", "holder": "HL7 International",
                "share_alike": False},
}


def _licence(source_urls: list[str] | None, provenance: str) -> dict[str, Any]:
    """Every licence that applies, not the first one matched.

    A pack derived from more than one source carries more than one obligation,
    and returning whichever URL happened to be listed first reports a licence
    that depends on list order. `share_alike` is true if ANY applicable licence
    is share-alike, because the strictest obligation is the one that governs.
    """
    matched: list[dict[str, Any]] = []
    for url in source_urls or []:
        for host, lic in _LICENCES.items():
            if host in url and lic not in matched:
                matched.append({**lic, "source": url})

    if not matched:
        if provenance == "builtin":
            return {"name": "Authored in this platform", "holder": "This organisation",
                    "share_alike": False, "applies": []}
        return {"name": "Unknown", "holder": None, "share_alike": None, "applies": [],
                "warning": "No licence could be resolved from this pack's sources. "
                           "Check before publishing anything derived from it."}

    share_alike = any(m.get("share_alike") for m in matched)
    warnings = [m["warning"] for m in matched if m.get("warning")]
    return {
        "name": " + ".join(dict.fromkeys(m["name"] for m in matched)),
        "holder": " / ".join(dict.fromkeys(m["holder"] for m in matched if m["holder"])),
        "share_alike": share_alike,
        "applies": matched,
        **({"warning": " ".join(warnings)} if warnings else {}),
    }


# --------------------------------------------------------------------------- #
#  Browse
# --------------------------------------------------------------------------- #
@router.get("/ontology/packs")
def list_packs(scoped: TenantSession = Depends(get_scoped)) -> dict[str, Any]:
    """The catalogue, grouped by domain.

    Grouped rather than flat because a steward arrives knowing their vertical
    and not our pack keys, and a flat list of twenty sorted by concept count
    buries the healthcare pack under Schema.org's organisations.
    """
    packs = [
        {**p, "licence": _licence(p.get("source_urls"), p["provenance"])}
        for p in pack_import.list_packs(scoped)
    ]

    by_domain: dict[str, list[dict[str, Any]]] = {}
    for p in packs:
        by_domain.setdefault(p["domain"], []).append(p)

    return {
        "packs": packs,
        "domains": [
            {
                "domain": d,
                "packs": sorted(items, key=lambda x: -x["concept_count"]),
                "concept_count": sum(i["concept_count"] for i in items),
            }
            for d, items in sorted(by_domain.items())
        ],
        "totals": {
            "packs": len(packs),
            "concepts": sum(p["concept_count"] for p in packs),
            "edges": sum(p["edge_count"] for p in packs),
        },
        # Counted rather than listed: a steward scanning a catalogue needs to
        # know at a glance whether anything here carries share-alike terms.
        "share_alike_packs": sorted(
            p["key"] for p in packs if p["licence"].get("share_alike")
        ),
    }


@router.get("/ontology/packs/{pack_key}")
def get_pack(pack_key: str, scoped: TenantSession = Depends(get_scoped)) -> dict[str, Any]:
    """One pack's full contents, for reading before adopting."""
    row = scoped.session.execute(
        sqltext(
            """
            SELECT key, title, domain, description, version, provenance,
                   source_urls, concept_count, edge_count
              FROM helix_ontology_packs WHERE org_id = :org AND key = :k
            """
        ),
        {"org": scoped.org_id, "k": pack_key},
    ).first()
    if row is None:
        raise not_found(message=f"No ontology pack {pack_key!r} is installed.")

    items = pack_import.catalogue_items(scoped, pack_key)
    concepts = [i for i in items if i["item_kind"] == "concept"]
    edges = [i for i in items if i["item_kind"] == "edge"]

    types: dict[str, int] = {}
    for c in concepts:
        types[c["node_type"]] = types.get(c["node_type"], 0) + 1
    families: dict[str, int] = {}
    for e in edges:
        families[e["edge_type"]] = families.get(e["edge_type"], 0) + 1

    return {
        "key": row.key, "title": row.title, "domain": row.domain,
        "description": row.description, "version": row.version,
        "provenance": row.provenance, "source_urls": row.source_urls or [],
        "licence": _licence(row.source_urls, row.provenance),
        "concepts": [
            {"path": c["path"], "title": c["title"], "node_type": c["node_type"],
             "description": c["description"]}
            for c in concepts
        ],
        "edges": [
            {"edge_type": e["edge_type"], "from": e["from_path"], "to": e["to_path"]}
            for e in edges
        ],
        "node_types": dict(sorted(types.items(), key=lambda kv: -kv[1])),
        "edge_types": dict(sorted(families.items(), key=lambda kv: -kv[1])),
    }


# --------------------------------------------------------------------------- #
#  Preview — the only screen where the lake matters
# --------------------------------------------------------------------------- #
@router.get("/lakes/{lake_id}/ontology/packs/{pack_key}/preview")
def preview_pack(
    lake_id: uuid.UUID,
    pack_key: str,
    product_id: uuid.UUID | None = None,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """What accepting this pack into THIS lake would do.

    Computed live rather than cached: a preview is only worth showing if it
    reflects the lake as it is now, and a lake moves.
    """
    view = pack_import.preview(
        scoped, pack_key=pack_key, lake_id=lake_id, product_id=product_id)
    return view.as_dict()


# --------------------------------------------------------------------------- #
#  Propose — records intent, writes nothing
# --------------------------------------------------------------------------- #
class ProposeBody(BaseModel):
    pack_key: str = Field(min_length=1, max_length=120)
    product_id: uuid.UUID | None = None


@router.post("/lakes/{lake_id}/ontology/imports", dependencies=[Depends(requires("profile.manage"))])
def propose_import(
    lake_id: uuid.UUID,
    body: ProposeBody,
    scoped: TenantSession = Depends(get_scoped),
    principal: Principal = Depends(get_principal),
) -> dict[str, Any]:
    """Raise a pack import for review. **Creates no concepts.**

    The response carries ``concepts_written: 0`` explicitly rather than leaving
    it to be inferred. An import that quietly wrote on propose would be
    indistinguishable from one that did not, until somebody looked at the graph.
    """
    return pack_import.propose(
        scoped, lake_id=lake_id, pack_key=body.pack_key,
        product_id=body.product_id, requested_by=principal.user_id,
    )


# --------------------------------------------------------------------------- #
#  Accept — the only door to the graph
# --------------------------------------------------------------------------- #
class AcceptBody(BaseModel):
    #: Paths the steward chose NOT to import, typically because the preview
    #: showed a collision they want to keep. Named rather than positional so a
    #: reordered preview cannot skip the wrong concept.
    skip_paths: list[str] = Field(default_factory=list)


@router.post("/ontology/imports/{import_id}:accept", dependencies=[Depends(requires("profile.manage"))])
def accept_import(
    import_id: uuid.UUID,
    body: AcceptBody,
    scoped: TenantSession = Depends(get_scoped),
    principal: Principal = Depends(get_principal),
) -> dict[str, Any]:
    """Write the approved pack into the lake.

    Everything goes through the normal concept and edge write path, so an
    imported concept is indistinguishable from a hand-authored one afterwards —
    same revision history, same certification ladder, same ledger entries. That
    is deliberate: a pack is a starting point, not a separate class of object
    that behaves differently forever.
    """
    return pack_import.accept(
        scoped,
        import_id=import_id,
        actor=Actor.user(principal.user_id),
        decided_by=principal.user_id,
        skip_paths=set(body.skip_paths) or None,
    )


@router.get("/lakes/{lake_id}/ontology/imports")
def list_imports(
    lake_id: uuid.UUID, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    """Which packs have been proposed or adopted into this lake, and by whom."""
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT i.id, p.key, p.title, p.domain, i.state, i.requested_by,
                   i.decided_by, i.created_at, i.preview
              FROM helix_pack_imports i
              JOIN helix_ontology_packs p
                ON p.id = i.pack_id AND p.org_id = i.org_id
             WHERE i.org_id = :org AND i.lake_id = :lake
             ORDER BY i.created_at DESC
            """
        ),
        {"org": scoped.org_id, "lake": lake_id},
    ).all()
    return {
        "imports": [
            {
                "import_id": str(r.id), "pack_key": r.key, "pack_title": r.title,
                "domain": r.domain, "state": r.state,
                "requested_by": str(r.requested_by) if r.requested_by else None,
                "decided_by": str(r.decided_by) if r.decided_by else None,
                "created_at": r.created_at.isoformat() if r.created_at else None,
                "summary": (r.preview or {}).get("summary"),
            }
            for r in rows
        ]
    }


# ---------------------------------------------------------------------------
#  The Ontology & Metrics engine
#
#  Separate from pack import on purpose. A pack is a vocabulary the world agrees
#  on, copied in; this SYNTHESISES a model of the customer's own business from
#  their own schema, and the two have different truth conditions. Keeping them
#  in one endpoint would make "where did this entity come from" unanswerable.
# ---------------------------------------------------------------------------
class SynthesizeIn(BaseModel):
    product_id: uuid.UUID | None = None


@router.post("/lakes/{lake_id}/ontology:synthesize", dependencies=[Depends(requires("compile.run"))])
def synthesize_ontology(
    lake_id: uuid.UUID,
    body: SynthesizeIn,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Propose entities, relationships and metrics from the estate's own schema.

    **Writes nothing.** Every entity and metric cites columns that exist; every
    relationship uses a verb the edge registry sanctions and names its evidence.
    Whatever could not be bound is dropped and counted — the count is part of
    the response because a pass that loses half its output is a prompt problem
    somebody needs to see, not a quality figure to smooth over.
    """
    from ..graph import ontology_engine  # noqa: PLC0415

    return ontology_engine.synthesize(scoped, lake_id=lake_id, product_id=body.product_id)


class AcceptSynthesisIn(BaseModel):
    product_id: uuid.UUID | None = None
    entities: list[dict[str, Any]] = Field(default_factory=list, max_length=400)
    relationships: list[dict[str, Any]] = Field(default_factory=list, max_length=800)
    metrics: list[dict[str, Any]] = Field(default_factory=list, max_length=200)
    glossary: list[dict[str, Any]] = Field(default_factory=list, max_length=400)
    rules: list[dict[str, Any]] = Field(default_factory=list, max_length=400)
    #: Properties and the values they take. Added with the `Attribute` node
    #: type: without a field here the extractor proposed them, the pack carried
    #: them, and `accept` dropped them on the floor — the same way document
    #: metrics have been dropped since they were added, because nothing on this
    #: model could carry them either.
    attributes: list[dict[str, Any]] = Field(default_factory=list, max_length=400)
    #: New relationship types the reviewer agreed to register. Capped far lower
    #: than the rest on purpose: accepting these widens the lake's TYPE SYSTEM,
    #: not just its contents, and a request proposing sixty new verbs is not a
    #: modelling decision anybody made deliberately.
    predicates: list[dict[str, Any]] = Field(default_factory=list, max_length=40)


@router.post("/lakes/{lake_id}/ontology:accept-synthesis", dependencies=[Depends(requires("concept.write"))])
def accept_synthesis(
    lake_id: uuid.UUID,
    body: AcceptSynthesisIn,
    principal: Principal = Depends(get_principal),
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Write the kept proposals as `draft · uncertified`, citations attached."""
    from ..build import pack as pack_store  # noqa: PLC0415
    from ..errors import invalid_action  # noqa: PLC0415
    from ..graph import ontology_engine  # noqa: PLC0415

    # A FAILED READING MUST NOT BE ACCEPTABLE, from here either.
    #
    # Pulse's auto-accept holds the same predicate; this is the other door.
    # `engine_ok` alone let generations 2-7 of `New HR bot` through with
    # `degraded_batches = 7` and nothing in them, and three were accepted --
    # recording "these documents mean nothing" as a steward's decision when the
    # truth was that a provider account had run out of credit.
    #
    # Read off the STORED pack, never off `body`. The body carries what the
    # reviewer kept, so a steward legitimately rejecting everything would look
    # identical to a build that read nothing; only the row knows which happened.
    if body.product_id:
        stored = scoped.session.execute(
            sqltext(
                """
                SELECT engine_ok, degraded_batches, pack
                  FROM helix_synthesis_packs
                 WHERE product_id = :p AND org_id = helix_current_org()
                   AND state = 'proposed'
                 ORDER BY generation DESC LIMIT 1
                """
            ),
            {"p": body.product_id},
        ).mappings().first()
        if stored is not None:
            refusal = pack_store.unusable_reason(
                engine_ok=stored["engine_ok"],
                degraded_batches=stored["degraded_batches"],
                total=pack_store.proposed_total(stored["pack"] or {}),
            )
            if refusal:
                raise invalid_action(
                    message=refusal,
                    remediation="Build this product again once the batches can "
                                "complete. The pack stays where it is until "
                                "then, so nothing is lost.",
                )

    result = ontology_engine.accept(
        scoped,
        lake_id=lake_id,
        product_id=body.product_id,
        entities=body.entities,
        relationships=body.relationships,
        metrics=body.metrics,
        glossary=body.glossary,
        rules=body.rules,
        attributes=body.attributes,
        predicates=body.predicates,
        principal_user_id=principal.user_id,
    )

    # THE PACK IS NOW REVIEWED, and saying so is not bookkeeping.
    #
    # This route wrote the concepts and never touched `helix_synthesis_packs`,
    # so a steward who accepted 91 proposals -- 86 concepts landed, the graph
    # and the bundle both filled -- came back to the Semantic Model tab and was
    # offered "Accept 91 as drafts" again. The work was done; the pack simply
    # never said so, and the only way to tell was to accept a second time.
    #
    # `state`/`reviewed_by`/`reviewed_at` exist for exactly this. `pack.py`
    # calls them "what stop a half-reviewed set from being a queue nobody
    # owns", and this path left all three untouched.
    #
    # The NEWEST proposed pack for the product, because that is the one the
    # studio rendered: it reads the live pack and the reviewer answered from
    # what they were shown.
    if body.product_id:
        scoped.session.execute(
            sqltext(
                """
                UPDATE helix_synthesis_packs
                   SET state = 'accepted', reviewed_by = :by, reviewed_at = now()
                 WHERE id = (
                     SELECT id FROM helix_synthesis_packs
                      WHERE product_id = :p AND org_id = helix_current_org()
                        AND state = 'proposed'
                      ORDER BY generation DESC LIMIT 1
                 )
                """
            ),
            {"p": body.product_id, "by": principal.user_id},
        )
    return result
