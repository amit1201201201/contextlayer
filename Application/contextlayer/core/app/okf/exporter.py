"""
A lake, as an OKF bundle — in memory, so it can be checked before it is written.

The writer materialises a bundle on disk. This assembles the same bundle as an
object, which is what lets conformance and health run *before* an export rather
than after: a steward should see "this would export with 3 broken links" on the
screen where they press Export, not discover it from a file somebody else
opened a week later.

**One assembly path, two destinations.** `bundle_for_lake` builds it; the writer
serialises it; conformance reads it. If the export path built its files
differently from the path we validate, the report would describe a bundle
nobody ever receives — which is worse than no report, because it is a report
that is believed.

The directory layout mirrors the concept's own `path`, which is already a
`namespace/kind/name` shape. OKF §3 is explicit that structure is the
producer's choice, so we keep the one the graph already uses rather than
inventing a second hierarchy that would have to be kept in step.
"""

from __future__ import annotations

import hashlib
import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import text as sqltext

from .reader import Bundle, OKFConcept
from . import changelog, trust
from .writer import OKF_VERSION, generate_indexes, generate_log

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession


def source_digest(
    scoped,
    *,
    lake_id,
    product_id,
    rows: list[tuple[str, str | None]] | None = None,
) -> str:
    """"Has anything moved?" — computed once, called by both sides.

    **Why this is a function and not two expressions.** The renderer stores this
    number; `method_okf._is_stale` recomputes it on every graph read and compares.
    The freshness signal IS the assertion that the two agree, so two
    implementations of it cannot be kept in step by intention — one gains a term
    the other lacks and every bundle reads stale for ever, which is exactly what
    happened when edges were added to the check alone. A permanently-on warning
    carries no information, and teaches the reader to ignore the one that counts.

    **Edges are in it because they are in the projection.** Hashing concepts
    alone left an edge write, deletion or acceptance invisible: the bundle
    reported current while its relationships had moved, and relationships are
    the half of this graph that changes most often.

    **A count and a max, not every row.** This runs on a hot path, and hashing
    thousands of edge ids to answer "has anything moved" would put a full scan
    on it. `recorded_from` moves on insert and `accepted_at` on promotion, so
    the pair catches both a new edge and the proposed -> accepted transition
    that a count alone would miss.

    `rows` is the concept set when the caller already has it, so the renderer
    does not read the same rows twice.
    """
    if rows is None:
        rows = [
            (r.path, r.content_hash)
            for r in scoped.session.execute(
                sqltext(
                    """
                    SELECT DISTINCT ON (c.path) c.path, c.content_hash
                      FROM helix_concepts c
                     WHERE c.lake_id = :l AND c.recorded_to IS NULL
                       AND c.lifecycle <> 'retired'
                       AND (c.product_id IS NULL OR c.product_id = :p)
                     ORDER BY c.path, c.product_id NULLS LAST
                    """
                ),
                {"l": lake_id, "p": product_id},
            ).mappings().all()
        ]

    edge = scoped.session.execute(
        sqltext(
            """
            SELECT count(*) AS n,
                   max(GREATEST(e.recorded_from,
                                COALESCE(e.accepted_at, e.recorded_from))) AS latest
              FROM helix_edges e
             WHERE e.lake_id = :l
               AND e.recorded_to IS NULL
               AND (e.product_id IS NULL OR e.product_id = :p)
            """
        ),
        {"l": lake_id, "p": product_id},
    ).mappings().first() or {}

    concept_part = "\n".join(f"{path}:{h or ''}" for path, h in rows)
    edge_part = f"edges:{edge.get('n') or 0}:{edge.get('latest') or ''}"
    return hashlib.sha256((concept_part + "\n" + edge_part).encode()).hexdigest()


def bundle_for_lake(
    scoped: "TenantSession",
    *,
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None = None,
    include_proposed: bool = False,
    include_log: bool = False,
    bundle_name: str | None = None,
    coord: "TemporalCoordinate | None" = None,
) -> Bundle:
    """Assemble the OKF bundle this scope would export.

    ``include_proposed`` defaults False for the same reason the RDF export does:
    a proposed edge is a suggestion nobody has accepted, and shipping it as an
    ordinary link presents the platform's guesses as the organisation's facts.

    ``product_id`` narrows to what THAT product resolves — its own concepts plus
    the lake's shared ones it has not forked — which is the same overlay every
    other product-scoped read walks. Without it, a product's export was the
    whole lake under the product's name: every sibling product's private
    meaning shipped inside it, and a reader looking at a product repository was
    shown concepts that product does not resolve.

    **With NO product this is the shared layer, not the whole lake** — and that
    correction closed a live leak. The predicate here used to short-circuit TRUE
    when `product_id` was NULL, so the lake Atlas Repository tab (which passes
    no product: `rdf_routes.py` defaults it, and the lake-scope caller omits it)
    listed every product's private concepts. Measured on the reference lake: 46
    concepts shown where the compiled ZIP correctly shipped 18. Three other
    implementations of this overlay — `graph.api._layer_predicate`,
    `method_okf._render` and every graph read — already treat "no product" as
    "the shared layer", so this was the one outlier, and the one on screen.

    `_layer_predicate` is reused rather than restated for exactly that reason:
    four hand-written copies of one rule is how the fourth came to disagree.
    """

    # F1 — THE PIN REACHES THE BUNDLE. This function had no temporal parameter
    # at all and emitted `recorded_to IS NULL` throughout, so a consumer who
    # fetched the bundle for a frozen version got Dev. `mcp_routes` even READ
    # the grant's version id and recorded it in the trace metadata as proof of
    # what was served, then served live rows anyway.
    #
    # `source_digest` above deliberately stays live: it answers "has the source
    # changed since the last compile", which is a question about now.
    from ..graph.asof import TemporalCoordinate, temporal_sql  # noqa: PLC0415

    coord = coord or TemporalCoordinate.live()
    ct, ctp = temporal_sql("c", coord)
    at, atp = temporal_sql("a", coord)
    bt, btp = temporal_sql("b", coord)
    et, etp = temporal_sql("e", coord, kind="edge")
    tparams = {**ctp, **atp, **btp, **etp}
    from ..graph.api import _layer_predicate  # noqa: PLC0415

    layer_sql, layer_params = _layer_predicate(product_id, alias="c")

    rows = scoped.session.execute(
        sqltext(
            f"""
            SELECT DISTINCT ON (c.path)
                   c.id, c.path, c.title, c.description, c.body_md, c.frontmatter,
                   c.namespace, c.lifecycle, c.effective_from,
                   c.owner_user_id, c.not_definitions, c.updated_at, c.created_at,
                   c.sensitivity, c.content_hash,
                   nt.key AS node_type
              FROM helix_concepts c
              JOIN helix_node_type_registry nt
                ON nt.id = c.node_type_id AND nt.org_id = c.org_id
             WHERE c.org_id = :org AND c.lake_id = :lake AND {ct}
               -- A retired concept is out of the bundle entirely, and it is the
               -- ONE value of `helix_lifecycle_t` this filter removes — so
               -- `draft` and `active` are the only two `_okf_status` can ever be
               -- handed here. §5.4's `deprecated` is unreachable from this query;
               -- it stays in the map because `retired` is what it means, not
               -- because a bundled row can carry it.
               AND c.lifecycle <> 'retired'
               -- The overlay, in one predicate: the product's own rows plus the
               -- lake's shared rows on paths it has NOT forked. `DISTINCT ON`
               -- below keeps the product's copy when both define the same path.
               AND {layer_sql}
             ORDER BY c.path, (c.product_id IS NULL)
            """
        ),
        {"org": scoped.org_id, "lake": lake_id, **layer_params, **tparams},
    ).all()

    # Every accepted edge, so a concept body can carry real markdown links. The
    # graph is the source of relationships; the body is where OKF expresses
    # them, and §6.1 says a link IS the relationship assertion.
    #
    # TWO FIXES HERE, and each closes a different leak.
    #
    # (a) THE LAYER. Concepts above overlay correctly; edges did not filter on
    #     product at all, and `:product` was not even bound. A product's bundle
    #     could therefore carry another product's relationships -- shipped, in a
    #     file that leaves the building.
    #
    # (b) CONTAINMENT BY ID, not by path. `DISTINCT ON (c.path)` above collapses
    #     a forked path to ONE concept: where a product overrides a shared
    #     concept, both rows exist and only the product's survives. Joining
    #     edges by path then attributes the SHARED concept's edges to the
    #     product's copy -- silently, because the paths match. Keying on
    #     concept ids and containing both endpoints to the selected set is what
    #     `method_okf._render` already does; this is the same shape.
    ids = [r.id for r in rows]

    edge_layer_sql, _ = _layer_predicate(product_id, alias="e")

    edges = scoped.session.execute(
        sqltext(
            f"""
            SELECT e.from_concept_id, e.to_concept_id,
                   b.path AS to_path, b.title AS to_title,
                   r.key AS edge_type, e.properties AS props,
                   -- Same source or a different one. A reader cannot tell from
                   -- the title alone, and the difference is the whole point of
                   -- a cross-source join: this one was MEASURED and approved by
                   -- a person, where a same-source key was declared by the
                   -- database and needed nobody.
                   (split_part(a.path::text, '/', 1)
                    IS DISTINCT FROM split_part(b.path::text, '/', 1)) AS cross_source
              FROM helix_edges e
              JOIN helix_edge_type_registry r
                ON r.id = e.edge_type_id AND r.org_id = e.org_id
              JOIN helix_concepts a ON a.id = e.from_concept_id
               AND a.org_id = e.org_id AND {at}
              JOIN helix_concepts b ON b.id = e.to_concept_id
               AND b.org_id = e.org_id AND {bt}
             WHERE e.org_id = :org AND e.lake_id = :lake AND {et}
               AND (:proposed OR e.proposal_state = 'accepted')
               AND {edge_layer_sql}
               AND e.from_concept_id = ANY(:ids)
               AND e.to_concept_id = ANY(:ids)
             ORDER BY b.path, r.key
            """
        ),
        {
            "org": scoped.org_id, "lake": lake_id,
            "proposed": include_proposed,
            "ids": ids,
            **layer_params, **tparams,
        },
    ).all() if ids else []

    outgoing: dict[Any, list[Any]] = {}
    for e in edges:
        outgoing.setdefault(e.from_concept_id, []).append(e)

    # §10 — the sanctioned computation, for concepts that have one.
    #
    # `helix_attested_computations` has been fully modelled since it was
    # written, and no renderer ever joined it: the §10 keys survived only as
    # blob pass-through, so a computation could exist in the platform and leave
    # it as an ordinary concept with no runtime, no parameters and no attester.
    # A metric that says "consumers MUST run and attest this" while the bundle
    # carries no contract to run is worse than one that stays silent.
    #
    # `detached_at IS NULL` because deprecation REMOVES a computation from the
    # sanctioned set — a retired definition that stayed attestable would keep
    # producing numbers that look governed.
    computations = {
        r.concept_id: r
        for r in (
            scoped.session.execute(
                sqltext(
                    """
                    SELECT concept_id, runtime, parameters, computation_inline,
                           computation_path, executor_resource, receipt_fields,
                           attester_resource
                      FROM helix_attested_computations
                     WHERE org_id = :org AND concept_id = ANY(:ids)
                       AND detached_at IS NULL
                    """
                ),
                {"org": scoped.org_id, "ids": ids},
            ).all()
            if ids else []
        )
    }

    concepts: list[OKFConcept] = []
    for r in rows:
        fm: dict[str, Any] = dict(r.frontmatter or {})
        # The registry is the truth about type, not whatever an older
        # frontmatter blob happens to hold.
        fm["type"] = r.node_type
        if r.title:
            fm["title"] = r.title
        if r.description:
            fm["description"] = r.description
        if r.not_definitions:
            # The anti-definition. Always retrieved with its concept and never
            # ranked out, so it exports too — "attrition is not turnover" is
            # exactly the correction a model needs and similarity search
            # discards.
            fm["not"] = r.not_definitions
        # §5.4 status, read off the LIFECYCLE column — the one state axis OKF
        # also has. `trust.LIFECYCLE_TO_OKF` owns the mapping and
        # `trust.OKF_TO_LIFECYCLE` is literally that dict inverted, so the state
        # a consumer imports is the state a steward exported.
        fm["status"] = _okf_status(r.lifecycle)
        fm.setdefault("generated", {
            "by": "helix/0.1.0",
            "at": (r.updated_at or r.created_at).isoformat()
            if (r.updated_at or r.created_at) else None,
        })

        # ---- two Helix extensions, carried over from the renderer this one
        # ---- replaced. §12 permits producer extensions, and these are not
        # ---- decoration: `method_okf.graph()` reads `domain` back out of the
        # ---- rendered bundle to group the graph, so dropping them in the
        # ---- collapse would have silently flattened the Graph tab.
        fm["sensitivity"] = r.sensitivity
        if r.namespace:
            fm["domain"] = r.namespace

        ac = computations.get(r.id)
        if ac is not None:
            fm["runtime"] = ac.runtime
            fm["parameters"] = ac.parameters or []
            if ac.executor_resource:
                fm["executor"] = {
                    "resource": ac.executor_resource,
                    "receipt": ac.receipt_fields or [],
                }
            if ac.attester_resource:
                fm["attester"] = {"resource": ac.attester_resource}
            # §10.3 — EXACTLY one of a `computation:` path or an inline fence.
            # The schema already refuses both, so this reads whichever was
            # stored; emitting a path key alongside a body fence would make the
            # bundle ambiguous about which SQL is the sanctioned one.
            if ac.computation_path:
                fm["computation"] = ac.computation_path

        concepts.append(OKFConcept(
            path=_file_path(r.path),
            frontmatter=fm,
            body=_body(r, outgoing.get(r.id, []), computation=ac),
            warnings=[],
        ))

    # `bundle_name` is a PARAMETER now, not `str(lake_id)`. Every caller already
    # rebuilt the indexes with the lake's real name afterwards and threw these
    # away — so conformance was validating a UUID-titled index set that nobody
    # was ever served. One parameter deletes both the duplicate render and the
    # divergence.
    name = bundle_name or str(lake_id)

    # The source digest — see `source_digest` below, which both this and the
    # staleness check call. It is over the INPUTS, never the rendered bytes, so
    # a renderer change does not read as a content change.
    digest = source_digest(
        scoped, lake_id=lake_id, product_id=product_id,
        rows=[(r.path, r.content_hash) for r in rows],
    )

    return Bundle(
        concepts=concepts,
        # §12 — declared so a consumer knows what it is reading. The only place
        # frontmatter is permitted in an index.
        okf_version=OKF_VERSION,
        indexes=generate_indexes(concepts, bundle_name=name),
        # Opt-in: this function is also on the health path and the MCP tool
        # path, and neither should pay for a ledger scan to answer "how many
        # concepts are unverified". The RELEASE paths pass True — that is where
        # §9 makes log.md an invariant.
        log=(
            generate_log(
                changelog.log_events(scoped, lake_id=lake_id, product_id=product_id),
                name,
            )
            if include_log else None
        ),
        warnings=[],
        source_digest=digest,
        edge_count=len(edges),
    )


def _file_path(concept_path: str) -> str:
    """A concept path as a bundle-relative `.md` file."""
    p = str(concept_path).strip("/")
    return p if p.endswith(".md") else f"{p}.md"


def _okf_status(lifecycle: str | None) -> str:
    """Our lifecycle, expressed in OKF §5.4's three values.

    OKF has `draft | stable | deprecated` and we have more states than that.
    Mapping down rather than exporting our own vocabulary keeps the file
    readable by any OKF consumer; the richer state stays in the platform, which
    is where it is actionable.

    **The map is `trust.LIFECYCLE_TO_OKF`, and this defers to it rather than
    restating it.** `trust.OKF_TO_LIFECYCLE` is that same dict inverted, so the
    export and the read-back cannot drift apart. They had drifted: this used to
    answer from `certification`, a ladder with no inverse anywhere in the
    codebase, so nothing could turn `stable` back into a platform state, and the
    value in the bundle described a review rather than the lifecycle the platform
    actually moves.

    `helix_lifecycle_t` is a CHECK-constrained domain over exactly
    `draft | active | retired`, so the default is reached only by a NULL — and a
    concept with no lifecycle is a draft, never a stable one.
    """
    return trust.LIFECYCLE_TO_OKF.get((lifecycle or "").lower(), trust.STATUS_DRAFT)


def _rel(from_path: str, to_path: str) -> str:
    """A bundle-relative link target, so a moved bundle still resolves.

    Relative, not root-absolute. Two reasons, and the second is the decisive
    one: every reference bundle links this way (`./gross-margin-legacy.md`,
    `../computations/gross-margin-period.md`), and the official viewer skips
    absolute `/…` links — so a bundle full of them reads as a bundle full of
    broken links to the one tool most likely to open it.
    """
    from_dir = from_path.rsplit("/", 1)[0] if "/" in from_path else ""
    to_dir = to_path.rsplit("/", 1)[0] if "/" in to_path else ""
    if from_dir == to_dir:
        return to_path.rsplit("/", 1)[-1]
    up = "../" * (len(from_dir.split("/")) if from_dir else 0)
    return f"{up}{to_path}"


def _body(row: Any, edges: list[Any], *, computation: Any = None) -> str:
    """The concept body, with its relationships as typed markdown links.

    **`body_md` first, and that is the whole point of the collapse.** The
    release renderer never selected this column, so every concept a steward
    edited through the Repository had a body that appeared on screen and was
    absent from every ZIP that shipped. The download was not a lesser view of
    the browser — it was different content.

    Relationships are grouped under a `## {edge type}` heading rather than
    listed under one `# Relationships`. §6.1 is explicit that a markdown link
    carries no type of its own, so the heading is where the type survives; and
    `method_okf.graph()` recovers the edge type by reading exactly these
    headings back, which is why flattening them would have quietly degraded
    every typed edge in the Graph tab to `links_to`.
    """
    parts: list[str] = []
    body = (row.body_md or "").strip()
    if body:
        parts.append(body)
    elif row.description:
        # `# Definition` is the reference bundle's own opening heading.
        parts.append(f"# Definition\n\n{row.description.strip()}")

    # §10.3 inline form: the sanctioned SQL, in a fenced block under a
    # `# Computation` heading — the shape the reference bundle uses and the one
    # `conformance` checks for. Placed before relationships because it IS the
    # concept; the links are context around it.
    if computation is not None and computation.computation_inline:
        lang = "sql" if str(computation.runtime) in ("postgres", "bigquery", "dbt") else ""
        parts.append(
            f"# Computation\n\n```{lang}\n"
            f"{computation.computation_inline.strip()}\n```"
        )

    here = _file_path(row.path)
    grouped: dict[str, list[str]] = {}
    for e in edges:
        target = _file_path(e.to_path)
        # WHICH COLUMNS, AND WHETHER IT CROSSES A SOURCE.
        #
        # This wrote the target's title and nothing else, so a join read as
        # "payslips … employees" and left the reader asking the obvious
        # question: joined on WHAT? The columns are the entire content of the
        # finding, and for a cross-source join they are also the evidence — the
        # pair was proposed from measured value containment and approved by a
        # person, where a same-source key was declared by the database and
        # needed nobody's opinion.
        props = getattr(e, "props", None) or {}
        detail = ""
        frm, to = props.get("from_column"), props.get("to_column")
        if frm and to:
            detail = f" — `{frm}` → `{to}`"
        if getattr(e, "cross_source", False):
            detail += " *(across sources, approved)*" if detail                 else " *(across sources, approved)*"
        grouped.setdefault(e.edge_type, []).append(
            f"- [{e.to_title or target}]({_rel(here, target)}){detail}"
        )

    for etype in sorted(grouped):
        lines = [f"## {etype.replace('_', ' ')}", ""]
        lines.extend(grouped[etype])
        parts.append("\n".join(lines))

    return "\n\n".join(parts).strip() + "\n"
