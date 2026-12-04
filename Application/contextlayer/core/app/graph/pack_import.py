"""
Importing an ontology pack — preview, propose, and only then write.

Three operations, deliberately separate, because the whole value of a pack is
that a steward decides what lands:

* :func:`install_pack` puts a pack's *definition* in the catalogue. It creates
  no concepts and touches no lake.
* :func:`preview` says what accepting would do to a specific lake — how many
  concepts are new, which collide with something already there, and what those
  collisions are. Computed before the decision, and stored with it.
* :func:`propose` raises **one** review-queue item for the whole pack.

**Nothing here writes a concept.** Acceptance goes through the existing concept
write path, which is where certification reset, revision history and the ledger
already live — a second writer would be a second set of rules that drift.

Two decisions worth naming:

*One proposal, not one per concept.* A fourteen-concept pack arriving as fourteen
queue items is how a review queue loses its audience. The steward accepts a
coherent thing, and the record says which coherent thing.

*Collisions are reported, never merged.* If a lake already has
``clinical/entities/patient``, the pack does not overwrite it and does not
silently skip it — it shows both definitions side by side and lets a human say
which one is right. Overwriting somebody's authored meaning with a shipped
default is the fastest way to make a team distrust the platform.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from sqlalchemy import text as sqltext


if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession


@dataclass
class Collision:
    """A pack concept whose path already exists in the target lake."""

    path: str
    pack_title: str
    existing_title: str
    existing_description: str | None


@dataclass
class Preview:
    """What accepting this pack into this lake would actually do."""

    pack_key: str
    pack_title: str
    lake_id: uuid.UUID
    new_concepts: list[dict[str, Any]] = field(default_factory=list)
    collisions: list[Collision] = field(default_factory=list)
    edges: list[dict[str, Any]] = field(default_factory=list)
    #: Edges whose endpoints will not exist after the import. Reported rather
    #: than dropped: an edge silently discarded is a relationship the steward
    #: believed they were accepting.
    unresolvable_edges: list[dict[str, Any]] = field(default_factory=list)
    #: How much of this pack the estate's own schema actually evidences. A pack
    #: is a vocabulary the world agrees on, not a description of this business,
    #: so "72 concepts" is a fact about Schema.org and tells the steward nothing
    #: about whether their EHR has any of them.
    fit: dict[str, Any] | None = None

    @property
    def summary(self) -> str:
        parts = [f"{len(self.new_concepts)} new concept(s)", f"{len(self.edges)} relationship(s)"]
        if self.collisions:
            parts.append(f"{len(self.collisions)} collision(s)")
        if self.unresolvable_edges:
            parts.append(f"{len(self.unresolvable_edges)} unresolvable edge(s)")
        return ", ".join(parts)

    def as_dict(self) -> dict[str, Any]:
        return {
            "pack_key": self.pack_key,
            "pack_title": self.pack_title,
            "lake_id": str(self.lake_id),
            "summary": self.summary,
            "new_concepts": self.new_concepts,
            "collisions": [c.__dict__ for c in self.collisions],
            "edges": self.edges,
            "unresolvable_edges": self.unresolvable_edges,
            "fit": self.fit,
        }


# ---------------------------------------------------------------------------
def load_definition(source: "str | pathlib.Path | dict[str, Any]") -> dict[str, Any]:
    """A pack definition, from a file a customer supplies or from a dict.

    **A pack is DATA.** It used to be a Python module in this package, which
    made one industry's ontology part of the product: shipping it meant every
    customer carried it, and the next customer in a different industry got
    nothing from it. A definition is now `{"meta": {...}, "items": [...]}` —
    JSON a customer authors, exports from a modelling tool, or receives from the
    engine — and the platform ships the importer, not the content.

    The three ways a pack reaches the catalogue are now uniform in that respect:
    `install_from_rdf` fetches a published standard by URL, `install_from_items`
    takes rows an agent or an import produced, and this takes a file. None of
    them requires the platform to know a domain.
    """
    import json  # noqa: PLC0415
    import pathlib as _pathlib  # noqa: PLC0415

    if isinstance(source, dict):
        definition = source
    else:
        path = _pathlib.Path(source)
        if not path.exists():
            raise ValueError(
                f"No pack definition at {path}. A pack is a JSON file "
                f'{{"meta": {{...}}, "items": [...]}} that you supply — the '
                f"platform ships no packs of its own."
            )
        definition = json.loads(path.read_text(encoding="utf-8"))

    meta, items = definition.get("meta"), definition.get("items")
    if not isinstance(meta, dict) or not isinstance(items, list):
        raise ValueError(
            'A pack definition needs "meta" (an object) and "items" (a list).'
        )
    if not meta.get("key"):
        raise ValueError('A pack definition needs meta["key"].')
    return definition


def install_pack(
    scoped: "TenantSession", source: "str | pathlib.Path | dict[str, Any]"
) -> uuid.UUID:
    """Put a pack definition in the catalogue. Creates no concepts.

    Takes a definition — a path to JSON, or the parsed object — rather than a
    key into a registry of modules this repository ships. See
    `load_definition` for why.

    Idempotent by ``(org_id, key)``: re-installing replaces the items, which is
    how a pack gets a new version without accumulating duplicates.
    """
    definition = load_definition(source)
    meta = definition["meta"]
    items = definition["items"]
    pack_key = meta["key"]
    concepts = sum(1 for i in items if i["item_kind"] == "concept")
    edges = sum(1 for i in items if i["item_kind"] == "edge")

    # The same gate the generic importer runs. It was missing here, which is
    # exactly backwards: a hand-written pack is the one most likely to carry a
    # modelling error, because a human decided each node type by hand and
    # nothing checked the decision. The Healthcare pack reached the catalogue
    # with nine edges the write path refuses, and the failure surfaced only at
    # accept — after concepts had been written and before any relationship was.
    #
    # NOT reconciled: a hand-authored node type is a decision, so a violation is
    # reported to its author as a blocking finding rather than silently repaired.
    from . import pack_validation

    report = pack_validation.validate(
        [{"path": i["path"], "title": i["title"], "description": i.get("description") or "",
          "node_type": i["node_type"]} for i in items if i["item_kind"] == "concept"],
        [{"edge_type": i["edge_type"], "from_path": i["from_path"], "to_path": i["to_path"]}
         for i in items if i["item_kind"] == "edge"],
        pack_validation.load_constraints(scoped),
    )
    if not report.ok:
        detail = "; ".join(f"[{f.code}] {f.message}" for f in report.blocking)
        raise ValueError(
            f"Pack {pack_key!r} has {len(report.blocking)} blocking finding(s) and was "
            f"not installed. {detail}"
        )

    existing = scoped.session.execute(
        sqltext("SELECT id FROM helix_ontology_packs WHERE org_id = :org AND key = :k"),
        {"org": scoped.org_id, "k": pack_key},
    ).scalar()

    if existing:
        pack_id = existing
        scoped.session.execute(
            sqltext(
                """
                UPDATE helix_ontology_packs
                   SET title = :t, domain = :d, description = :desc, version = :v,
                       provenance = :prov, source_urls = CAST(:urls AS jsonb),
                       concept_count = :cc, edge_count = :ec, updated_at = now()
                 WHERE org_id = :org AND id = :id
                """
            ),
            {"t": meta["title"], "d": meta["domain"], "desc": meta["description"],
             "v": meta["version"], "prov": meta["provenance"],
             "urls": json.dumps(meta.get("source_urls", [])),
             "cc": concepts, "ec": edges, "org": scoped.org_id, "id": pack_id},
        )
        scoped.session.execute(
            sqltext("DELETE FROM helix_pack_items WHERE org_id = :org AND pack_id = :p"),
            {"org": scoped.org_id, "p": pack_id},
        )
    else:
        pack_id = uuid.uuid4()
        scoped.session.execute(
            sqltext(
                """
                INSERT INTO helix_ontology_packs
                  (id, org_id, key, title, domain, description, version, provenance,
                   source_urls, concept_count, edge_count)
                VALUES (:id, :org, :k, :t, :d, :desc, :v, :prov,
                        CAST(:urls AS jsonb), :cc, :ec)
                """
            ),
            {"id": pack_id, "org": scoped.org_id, "k": pack_key, "t": meta["title"],
             "d": meta["domain"], "desc": meta["description"], "v": meta["version"],
             "prov": meta["provenance"], "urls": json.dumps(meta.get("source_urls", [])),
             "cc": concepts, "ec": edges},
        )

    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_pack_items
              (id, org_id, pack_id, item_kind, ordinal, node_type, path, title,
               description, body_md, frontmatter, edge_type, from_path, to_path, notes)
            VALUES (:id, :org, :p, :kind, :ord, :nt, :path, :title,
                    :descr, :body, CAST(:fm AS jsonb), :et, :fp, :tp, :notes)
            """
        ),
        [
            {
                "id": uuid.uuid4(), "org": scoped.org_id, "p": pack_id,
                "kind": i["item_kind"], "ord": i["ordinal"],
                "nt": i.get("node_type"), "path": i.get("path"), "title": i.get("title"),
                "descr": i.get("description"), "body": i.get("body_md"),
                # json.dumps and an explicit cast — handing psycopg a dict or a
                # list makes it emit a Postgres literal a jsonb column rejects,
                # and an EMPTY one emits `{}`, which IS valid JSON and hides the
                # bug until a row carries real content.
                "fm": json.dumps(i.get("frontmatter") or {}),
                "et": i.get("edge_type"), "fp": i.get("from_path"), "tp": i.get("to_path"),
                "notes": i.get("notes"),
            }
            for i in items
        ],
    )
    return pack_id


# ---------------------------------------------------------------------------
#  Generic sources — a pack is content, and content has more than one origin
# ---------------------------------------------------------------------------
def install_from_items(
    scoped: "TenantSession",
    *,
    key: str,
    title: str,
    domain: str,
    description: str,
    concepts: list[dict[str, Any]],
    edges: list[dict[str, Any]],
    provenance: str = "imported_rdf",
    version: str = "1.0.0",
    source_urls: list[str] | None = None,
    reconcile: bool = True,
) -> tuple[uuid.UUID, dict[str, int]]:
    """Create a pack from concepts and edges produced by ANY source.

    This is what :func:`install_pack` should have been from the start. A pack
    hand-written in Python is one source; an OWL file, an OGIT namespace, a
    customer's Protégé export and an OKF bundle are others, and all of them
    arrive here. Writing packs by hand does not scale to verticals no matter how
    many are written.

    **Edges whose endpoints are not in the concept set are refused, not
    dropped.** A pack that silently discards half its relationships installs
    successfully and is an ontology missing its structure — the failure is
    invisible until somebody asks why the graph has no paths.
    """
    # Validate BEFORE anything is written. A pack with a blocking finding does
    # not enter the catalogue at all — not disabled, not flagged, absent.
    #
    # Fifteen packs were installed and reported as a success before this gate
    # existed; four of them contained cycles in a transitive relation and there
    # was no way to know from the counts. The gate is what makes "651 concepts
    # installed" a statement about quality rather than about volume.
    from . import pack_types, pack_validation

    constraints = pack_validation.load_constraints(scoped)

    # An imported vocabulary had no node-type information to give us, so both
    # importers defaulted every class to `Entity` and produced edges the write
    # path refuses. Reading the edge as evidence about its source recovers the
    # type — see :mod:`pack_types`.
    #
    # `reconcile=False` is for HAND-AUTHORED packs, where a node type is an
    # author's decision: silently dropping their edges would hide a modelling
    # error that should be reported to them as a blocking finding instead.
    if reconcile:
        concepts, edges, type_stats = pack_types.reconcile_types(
            concepts, edges, constraints)
        note = pack_types.describe(type_stats)
        if note:
            description = f"{description} {note}"

    report = pack_validation.validate(concepts, edges, constraints)
    if not report.ok:
        detail = "; ".join(f"[{f.code}] {f.message}" for f in report.blocking)
        raise ValueError(
            f"Pack {key!r} has {len(report.blocking)} blocking finding(s) and was not "
            f"installed. {detail}"
        )

    existing = scoped.session.execute(
        sqltext("SELECT id FROM helix_ontology_packs WHERE org_id = :org AND key = :k"),
        {"org": scoped.org_id, "k": key},
    ).scalar()
    pack_id = existing or uuid.uuid4()

    if existing:
        scoped.session.execute(
            sqltext("""UPDATE helix_ontology_packs
                          SET title=:t, domain=:d, description=:desc, version=:v,
                              provenance=:prov, source_urls=CAST(:urls AS jsonb),
                              concept_count=:cc, edge_count=:ec, updated_at=now()
                        WHERE org_id=:org AND id=:id"""),
            {"t": title, "d": domain, "desc": description, "v": version,
             "prov": provenance, "urls": json.dumps(source_urls or []),
             "cc": len(concepts), "ec": len(edges), "org": scoped.org_id, "id": pack_id},
        )
        scoped.session.execute(
            sqltext("DELETE FROM helix_pack_items WHERE org_id=:org AND pack_id=:p"),
            {"org": scoped.org_id, "p": pack_id},
        )
    else:
        scoped.session.execute(
            sqltext("""INSERT INTO helix_ontology_packs
                         (id, org_id, key, title, domain, description, version,
                          provenance, source_urls, concept_count, edge_count)
                       VALUES (:id,:org,:k,:t,:d,:desc,:v,:prov,
                               CAST(:urls AS jsonb),:cc,:ec)"""),
            {"id": pack_id, "org": scoped.org_id, "k": key, "t": title, "d": domain,
             "desc": description, "v": version, "prov": provenance,
             "urls": json.dumps(source_urls or []),
             "cc": len(concepts), "ec": len(edges)},
        )

    rows = []
    for i, c in enumerate(concepts):
        rows.append({
            "id": uuid.uuid4(), "org": scoped.org_id, "p": pack_id,
            "kind": "concept", "ord": i,
            "nt": c.get("node_type", "Entity"), "path": c["path"], "title": c["title"],
            "descr": c.get("description"), "body": c.get("body_md"),
            "fm": json.dumps(c.get("frontmatter") or
                             {k: v for k, v in c.items() if k in ("iri", "source")}),
            "et": None, "fp": None, "tp": None, "notes": c.get("notes"),
        })
    for j, e in enumerate(edges):
        rows.append({
            "id": uuid.uuid4(), "org": scoped.org_id, "p": pack_id,
            "kind": "edge", "ord": len(concepts) + j,
            "nt": None, "path": None, "title": None, "descr": None, "body": None,
            "fm": json.dumps({}),
            "et": e["edge_type"], "fp": e["from_path"], "tp": e["to_path"],
            "notes": e.get("notes"),
        })
    if rows:
        scoped.session.execute(
            sqltext("""INSERT INTO helix_pack_items
                         (id, org_id, pack_id, item_kind, ordinal, node_type, path,
                          title, description, body_md, frontmatter, edge_type,
                          from_path, to_path, notes)
                       VALUES (:id,:org,:p,:kind,:ord,:nt,:path,:title,:descr,:body,
                               CAST(:fm AS jsonb),:et,:fp,:tp,:notes)"""),
            rows,
        )
    return pack_id, {"concepts": len(concepts), "edges": len(edges)}


def install_from_rdf(
    scoped: "TenantSession",
    *,
    key: str,
    title: str,
    domain: str,
    description: str,
    source: str,
    namespace_prefix: str | None = None,
    root_class: str | None = None,
    path_prefix: str | None = None,
    max_classes: int = 500,
    graph: Any = None,
) -> tuple[uuid.UUID, dict[str, Any]]:
    """Install any published OWL/RDF ontology as a pack.

    Schema.org, FIBO, SKOS, PROV-O, a customer's own Protégé export — all one
    call. The import statistics are returned rather than logged, because the
    number that matters to a steward is how many relationships were DROPPED for
    want of a registry edge type, and that belongs on the screen.
    """
    from . import rdf_import

    # `graph` may be supplied pre-parsed. Schema.org is 18,000 triples and six
    # packs come out of it; re-parsing per pack would be six times the work for
    # an identical result.
    graph = graph if graph is not None else rdf_import.load_graph(source)
    concepts, edges, stats = rdf_import.extract(
        graph, namespace_prefix=namespace_prefix, root_class=root_class,
        path_prefix=path_prefix or key, max_classes=max_classes,
    )
    pack_id, counts = install_from_items(
        scoped, key=key, title=title, domain=domain,
        description=f"{description} · {stats.report()}",
        concepts=concepts, edges=edges,
        provenance="imported_rdf", source_urls=[source],
    )
    return pack_id, {**counts, "stats": stats.report()}


# ---------------------------------------------------------------------------
def catalogue_items(scoped: "TenantSession", pack_key: str) -> list[dict[str, Any]]:
    """A pack's items as stored, in install order.

    One reader for preview and accept, so the two can never disagree about what
    a pack contains — which is the whole basis of "approve what you previewed".
    """
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT i.item_kind, i.ordinal, i.node_type, i.path, i.title,
                   i.description, i.body_md, i.frontmatter,
                   i.edge_type, i.from_path, i.to_path, i.notes
              FROM helix_pack_items i
              JOIN helix_ontology_packs p
                ON p.id = i.pack_id AND p.org_id = i.org_id
             WHERE i.org_id = :org AND p.key = :k
             ORDER BY i.ordinal
            """
        ),
        {"org": scoped.org_id, "k": pack_key},
    ).all()
    if not rows:
        known = scoped.session.execute(
            sqltext("SELECT key FROM helix_ontology_packs WHERE org_id = :org ORDER BY key"),
            {"org": scoped.org_id},
        ).scalars().all()
        raise ValueError(
            f"Unknown pack {pack_key!r}. Installed: {', '.join(known) or '(none)'}"
        )
    return [
        {"item_kind": r.item_kind, "ordinal": r.ordinal, "node_type": r.node_type,
         "path": r.path, "title": r.title, "description": r.description,
         "body_md": r.body_md, "frontmatter": r.frontmatter or {},
         "edge_type": r.edge_type, "from_path": r.from_path, "to_path": r.to_path,
         "notes": r.notes}
        for r in rows
    ]


def preview(scoped: "TenantSession", *, pack_key: str, lake_id: uuid.UUID,
            product_id: uuid.UUID | None = None) -> Preview:
    """What accepting this pack into this lake would do — before deciding.

    Items are read from the **catalogue**, not from the Python module registry.
    That registry holds only the hand-authored packs, so resolving through it
    made nineteen of the twenty installed packs unpreviewable and therefore
    unproposable: every OGIT vertical, every W3C vocabulary and every
    Schema.org branch raised ``Unknown pack``. A catalogue whose contents
    cannot be accepted is a list, not a hub.

    Reading the stored items is also the only correct source. An imported pack's
    concepts were type-reconciled and filtered at install; re-deriving them from
    the module would preview something other than what a steward approved.
    """
    items = catalogue_items(scoped, pack_key)
    pack_title = scoped.session.execute(
        sqltext("SELECT title FROM helix_ontology_packs WHERE org_id = :org AND key = :k"),
        {"org": scoped.org_id, "k": pack_key},
    ).scalar()

    concept_items = [i for i in items if i["item_kind"] == "concept"]
    edge_items = [i for i in items if i["item_kind"] == "edge"]
    paths = [i["path"] for i in concept_items]

    rows = scoped.session.execute(
        sqltext(
            """
            SELECT c.path, c.title, c.description
              FROM helix_concepts c
             WHERE c.org_id = :org AND c.lake_id = :lake
               AND c.recorded_to IS NULL
               AND c.product_id IS NOT DISTINCT FROM :pid
               AND c.path = ANY(:paths)
            """
        ),
        {"org": scoped.org_id, "lake": lake_id, "pid": product_id, "paths": paths},
    ).all()
    existing = {r.path: r for r in rows}

    out = Preview(pack_key=pack_key, pack_title=pack_title or pack_key, lake_id=lake_id)
    for item in concept_items:
        if item["path"] in existing:
            e = existing[item["path"]]
            out.collisions.append(Collision(
                path=item["path"], pack_title=item["title"],
                existing_title=e.title,
                existing_description=e.description,
            ))
        else:
            out.new_concepts.append({
                "path": item["path"], "title": item["title"],
                "node_type": item["node_type"], "description": item["description"],
                "source": (item.get("frontmatter") or {}).get("source"),
            })

    # An edge resolves if each endpoint will exist afterwards — either it is in
    # this pack, or the lake already has it.
    will_exist = set(paths) | set(existing)
    for e in edge_items:
        record = {"edge_type": e["edge_type"], "from": e["from_path"],
                  "to": e["to_path"], "note": e.get("notes")}
        if e["from_path"] in will_exist and e["to_path"] in will_exist:
            out.edges.append(record)
        else:
            missing = [p for p in (e["from_path"], e["to_path"]) if p not in will_exist]
            out.unresolvable_edges.append({**record, "missing": missing})

    # Which of these the estate's own schema actually evidences. Scored against
    # the sources the TARGET reads — a product-scoped preview must not claim
    # evidence from a database that product has excluded, or the fit report
    # recommends concepts the compile will find nothing to ground.
    from . import pack_fit  # noqa: PLC0415

    connection_ids = None
    if product_id is not None:
        from ..api.product_routes import product_connection_ids  # noqa: PLC0415

        connection_ids = product_connection_ids(scoped, product_id)

    out.fit = pack_fit.fit_pack(
        scoped,
        concepts=[{"path": i["path"], "title": i["title"]} for i in concept_items],
        connection_ids=connection_ids,
    ).as_dict()
    return out


# ---------------------------------------------------------------------------
def propose(scoped: "TenantSession", *, pack_key: str, lake_id: uuid.UUID,
            requested_by: uuid.UUID | None = None,
            product_id: uuid.UUID | None = None) -> dict[str, Any]:
    """Raise ONE review-queue item for the whole pack. Writes no concepts."""
    pack_id = scoped.session.execute(
        sqltext("SELECT id FROM helix_ontology_packs WHERE org_id = :org AND key = :k"),
        {"org": scoped.org_id, "k": pack_key},
    ).scalar()
    if not pack_id:
        # A pack must be IN the catalogue before it can be proposed. It used to
        # be installed on demand from a registry of shipped modules; there is no
        # such registry now, because the platform ships no packs. Getting one
        # into the catalogue is `install_pack` with a definition, or
        # `install_from_rdf` with a published standard's URL.
        raise ValueError(
            f"Pack {pack_key!r} is not in this org's catalogue. Install it first "
            f"— from a JSON definition, from a published ontology by URL, or "
            f"from items an agent produced."
        )

    view = preview(scoped, pack_key=pack_key, lake_id=lake_id, product_id=product_id)

    queue_id = uuid.uuid4()
    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_review_queue_items
              (id, org_id, lake_id, product_id, kind, dedupe_key, title,
               summary, origin_signal, channel, evidence_refs, confidence,
               state, data_class)
            VALUES (:id, :org, :lake, :pid, 'ontology_pack', :dedupe, :title, :summary,
                    'ontology_pack', 'concept_draft', CAST(:ev AS jsonb),
                    1.0, 'open', 'operational_metadata')
            ON CONFLICT DO NOTHING
            """
        ),
        {
            "id": queue_id, "org": scoped.org_id, "lake": lake_id,
            "pid": product_id,
            # Dedupe on pack+lake: re-proposing the same pack into the same lake
            # bumps the existing item rather than stacking identical decisions.
            "dedupe": f"pack:{pack_key}:{lake_id}:{product_id or ''}",
            "title": f"Import ontology pack — {view.pack_title}",
            "summary": (
                f"{view.summary}. Nothing is written until this is accepted; "
                f"collisions are shown side by side rather than overwritten."
            ),
            "ev": json.dumps(view.as_dict()),
        },
    )

    import_id = uuid.uuid4()
    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_pack_imports
              (id, org_id, pack_id, lake_id, product_id, proposal_id, state,
               requested_by, preview)
            VALUES (:id, :org, :p, :lake, :pid, :prop, 'proposed', :by,
                    CAST(:preview AS jsonb))
            """
        ),
        {"id": import_id, "org": scoped.org_id, "p": pack_id, "lake": lake_id,
         "pid": product_id, "prop": queue_id, "by": requested_by,
         # Stored so "what did I approve?" is answerable from the record rather
         # than recomputed against a lake that has since moved.
         "preview": json.dumps(view.as_dict())},
    )

    return {
        "import_id": str(import_id),
        "proposal_id": str(queue_id),
        "state": "proposed",
        "preview": view.as_dict(),
        "concepts_written": 0,
    }


def list_packs(scoped: "TenantSession") -> list[dict[str, Any]]:
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT key, title, domain, description, version, provenance,
                   source_urls, concept_count, edge_count
              FROM helix_ontology_packs
             WHERE org_id = :org AND enabled
             ORDER BY domain, title
            """
        ),
        {"org": scoped.org_id},
    ).all()
    return [dict(r._mapping) for r in rows]


# ---------------------------------------------------------------------------
#  Accept — the only place a pack becomes graph
# ---------------------------------------------------------------------------
def accept(
    scoped: "TenantSession",
    *,
    import_id: uuid.UUID,
    actor: Any,
    decided_by: uuid.UUID,
    skip_paths: set[str] | None = None,
) -> dict[str, Any]:
    """Write an approved pack's concepts and edges into the lake.

    **Everything goes through the existing write path.** `write_concept` and
    `write_edge` are where certification reset, revision history, content
    hashing, the vocabulary check and the ledger entry already live. A second
    writer here would be a second set of rules, and the two would drift — the
    first time somebody edits one and not the other, a pack-authored concept
    stops behaving like every other concept in the lake.

    Three properties this function has to hold:

    *Concepts before edges, in one pass.* `write_edge` needs both endpoint ids,
    so the concept pass populates a path→id map the edge pass reads. An edge
    whose endpoint was skipped is **reported, not silently dropped** — a steward
    who declined one concept should be told which relationships went with it.

    *Collisions are skipped, never overwritten.* `skip_paths` carries the
    steward's decision about concepts that already exist. Overwriting authored
    meaning with a shipped default is the fastest way to make a team distrust
    the platform, so the default when a path already exists is to leave it alone
    and say so.

    *The decision is recorded with its decider.* `decided_by` is required and
    the table CHECKs that it travels with `decided_at` — half a decision
    recorded is a record that cannot answer "who accepted this?".
    """
    from .repository import ConceptWrite, write_concept, write_edge

    row = scoped.session.execute(
        sqltext(
            """
            SELECT i.id, i.pack_id, i.lake_id, i.product_id, i.state, p.key, p.title
              FROM helix_pack_imports i
              JOIN helix_ontology_packs p ON p.org_id = i.org_id AND p.id = i.pack_id
             WHERE i.org_id = :org AND i.id = :id
            """
        ),
        {"org": scoped.org_id, "id": import_id},
    ).first()
    if row is None:
        raise ValueError(f"No pack import {import_id}")
    if row.state != "proposed":
        # Not an error worth raising twice over: a second click on Accept
        # should be a no-op, not a duplicate import.
        return {"state": row.state, "concepts_written": 0, "edges_written": 0,
                "note": f"This import was already {row.state}."}

    items = scoped.session.execute(
        sqltext(
            """
            SELECT item_kind, ordinal, node_type, path, title, description, body_md,
                   frontmatter, edge_type, from_path, to_path, notes
              FROM helix_pack_items
             WHERE org_id = :org AND pack_id = :p
             ORDER BY ordinal
            """
        ),
        {"org": scoped.org_id, "p": row.pack_id},
    ).all()

    skip = skip_paths or set()
    namespace = row.key.replace("-", "_")

    # ---- existing concepts, so a re-import updates rather than duplicates ---
    existing = {
        r.path: r.id
        for r in scoped.session.execute(
            sqltext(
                """
                SELECT id, path FROM helix_concepts
                 WHERE org_id = :org AND lake_id = :lake AND recorded_to IS NULL
                   AND product_id IS NOT DISTINCT FROM :pid
                """
            ),
            {"org": scoped.org_id, "lake": row.lake_id, "pid": row.product_id},
        ).all()
    }

    by_path: dict[str, uuid.UUID] = dict(existing)
    written = skipped = 0

    for item in items:
        if item.item_kind != "concept":
            continue
        if item.path in skip or item.path in existing:
            skipped += 1
            continue
        # A pack may declare `draft`, and a pack shipping Entities, Metrics or
        # Business Rules MUST.
        #
        # `helix_type_constraints` requires, at severity `error`:
        #   Entity        -> a `grounded_in` edge
        #   Metric        -> `grounded_in` AND `measures`
        #   Business Rule -> an owner AND a citation
        #
        # A pack cannot supply any of those. Grounding names a tenant's own
        # tables, and guessing them is exactly what the healthcare pack refuses
        # to do; an owner is a person the pack has never heard of. So importing
        # them as `active` — which `constraints.evaluate_lake` filters on —
        # hands the adopting product a blocking release failure per concept, for
        # content it just installed and cannot fix without a steward.
        # Measured on the reference lake: 11 blocking violations, including
        # `entities/employee`.
        #
        # `draft` is exempt from the constraint sweep, which is the whole reason
        # the lifecycle has that value. The default stays `active` so
        # re-importing an existing pack behaves exactly as before.
        fm = dict(item.frontmatter or {})
        lifecycle = str(fm.pop("lifecycle", None) or "active")

        cid = write_concept(
            scoped, lake_id=row.lake_id, product_id=row.product_id,
            spec=ConceptWrite(
                path=item.path, node_type=item.node_type, namespace=namespace,
                title=item.title, description=item.description,
                body_md=item.body_md or item.description or "",
                # `uncertified` always: the pack is a starting point a steward
                # reviews, not a certified statement. Shipping it certified
                # would put a badge on content nobody has read.
                lifecycle=lifecycle,
                sensitivity="internal",
                frontmatter={**fm, "pack": row.key, "pack_title": row.title},
            ),
            actor=actor,
            # One entry for the import, written below, rather than one per
            # concept. Each per-concept entry costs an advisory lock, a chain
            # read and an insert — three round trips to a remote database — and
            # 15 concepts plus their edges took 39 seconds against Neon, past
            # the client's 30-second ceiling. The platform's own rule for bulk
            # work is one ledger entry per operation, not N.
            record_ledger=False,
        )
        by_path[item.path] = cid
        written += 1

    edges_written = 0
    edges_skipped: list[str] = []
    for item in items:
        if item.item_kind != "edge":
            continue
        src, dst = by_path.get(item.from_path), by_path.get(item.to_path)
        if not src or not dst:
            missing = [p for p in (item.from_path, item.to_path) if p not in by_path]
            edges_skipped.append(
                f"{item.from_path} -{item.edge_type}-> {item.to_path} "
                f"(missing: {', '.join(missing)})"
            )
            continue
        write_edge(
            scoped, lake_id=row.lake_id, product_id=row.product_id,
            from_id=src, to_id=dst, edge_type=item.edge_type, actor=actor,
            # `human`: a steward accepted this pack, and its relationships are
            # their assertion. Marking them `inferred` would put them in the
            # propose-only lane and require a second approval for something
            # already approved.
            provenance="human",
            properties={"pack": row.key, "note": item.notes} if item.notes else {"pack": row.key},
            record_ledger=False,
        )
        edges_written += 1

    scoped.session.execute(
        sqltext(
            """
            UPDATE helix_pack_imports
               SET state = :state, decided_by = :by, decided_at = now(), updated_at = now()
             WHERE org_id = :org AND id = :id
            """
        ),
        {"state": "partially_accepted" if (skipped or edges_skipped) else "accepted",
         "by": decided_by, "org": scoped.org_id, "id": import_id},
    )

    # THE entry for this import. The per-concept and per-edge entries are
    # suppressed above, so this one carries the whole act — what was written,
    # what was declined, and which relationships went with the declines. A
    # bulk operation that ledgers N times buries the decision it recorded.
    from .. import ledger as _ledger

    _ledger.write(
        scoped,
        event_type="ontology.pack.accepted",
        actor=actor,
        subject_kind="ontology_pack",
        subject_id=import_id,
        lake_id=row.lake_id,
        payload={
            "pack": row.key,
            "pack_title": row.title,
            "product_id": str(row.product_id) if row.product_id else None,
            "concepts_written": written,
            "concepts_skipped": skipped,
            "edges_written": edges_written,
            "edges_skipped": edges_skipped,
            "paths": sorted(by_path),
            "decided_by": str(decided_by),
        },
    )

    return {
        "state": "partially_accepted" if (skipped or edges_skipped) else "accepted",
        "concepts_written": written,
        "concepts_skipped": skipped,
        "edges_written": edges_written,
        # Named, never a count alone: a steward who declined one concept needs
        # to know which relationships went with it.
        "edges_skipped": edges_skipped,
    }
