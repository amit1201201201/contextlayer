"""RDF out, and a SPARQL door.

An enterprise ontology team lives in Turtle and SPARQL. Telling them to learn a
REST API is how a platform gets rejected by the people it is for — so the graph
projects into RDF on demand, answers, and throws the projection away.

**PostgreSQL stays the system of record.** There is no synchronised triple
store here and there will not be: two systems of record for one graph is two
answers to every question, and the second one is always stale.

Every response carries its fidelity note. An export that does not say what it
dropped will be re-imported, and the review history will be gone.
"""

from __future__ import annotations

import json
import re
import uuid
from typing import Any

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field
from sqlalchemy import text as sqltext

from .. import ledger
from ..db.session import TenantSession
from ..errors import invalid_action, not_found
from ..graph import rdf_export, shapes
from ..okf import conformance, schemas
from .deps import get_scoped, requires

router = APIRouter(prefix="/helix/api/v1", tags=["rdf"])


@router.get("/lakes/{lake_id}/export.ttl")
def export_turtle(
    lake_id: uuid.UUID,
    include_proposed: bool = False,
    product_id: uuid.UUID | None = None,
    scoped: TenantSession = Depends(get_scoped),
) -> Response:
    """The lake as Turtle.

    `include_proposed` defaults to False: a proposed edge is a suggestion nobody
    has accepted, and exporting it as an ordinary triple presents the platform's
    guesses as the organisation's facts.
    """
    ttl, report = rdf_export.to_turtle(
        scoped, lake_id=lake_id, product_id=product_id,
        include_proposed=include_proposed)

    # The fidelity note rides on the response itself, not only in a sibling
    # endpoint nobody calls. A file that travels without it is a file whose
    # limits travel nowhere.
    header = (
        "# Exported from PwC AgentHelix.\n"
        "#\n"
        f"# {report.concepts} concepts, {report.edges} relationships, "
        f"{report.triples} triples.\n"
        "#\n"
        "# FIDELITY: concepts export whole. Edge REASONING does not — proposal\n"
        "# state, confidence and the inference rule behind an edge have no RDF\n"
        "# equivalent and are dropped. Re-importing this file will not restore\n"
        "# your review history.\n"
        "#\n"
    ) + "".join(f"#   dropped: {d}\n" for d in report.dropped_properties) + "#\n\n"

    return Response(
        content=header + ttl,
        media_type="text/turtle",
        headers={
            "Content-Disposition": f'attachment; filename="lake-{lake_id}.ttl"',
            "X-Helix-Triples": str(report.triples),
            "X-Helix-Fidelity": "concepts-whole; edge-reasoning-dropped",
        },
    )


@router.get("/lakes/{lake_id}/export/fidelity")
def export_fidelity(
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None = None,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """What an export would carry and what it would lose — before downloading."""
    _, report = rdf_export.to_turtle(scoped, lake_id=lake_id, product_id=product_id)
    return report.as_dict()


class SparqlBody(BaseModel):
    query: str = Field(min_length=1, max_length=20_000)
    limit: int = Field(default=500, ge=1, le=5000)


@router.post("/lakes/{lake_id}/sparql", dependencies=[Depends(requires("lake.read"))])
def run_sparql(
    lake_id: uuid.UUID,
    body: SparqlBody,
    product_id: uuid.UUID | None = None,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Answer one SPARQL query against a fresh, discarded projection."""
    try:
        return rdf_export.sparql(
            scoped, lake_id=lake_id, product_id=product_id,
            query=body.query, limit=body.limit)
    except rdf_export.SparqlUnavailable as exc:
        raise invalid_action(
            message=str(exc),
            remediation="Use the Turtle export and query it in your own tools.",
        ) from exc
    except ValueError as exc:
        # A read-only refusal is a 400 with a reason, not a 500. The caller did
        # something the door does not do, and they can act on being told which.
        raise invalid_action(
            message=str(exc),
            remediation="Use a SELECT, ASK, CONSTRUCT or DESCRIBE form. Writes "
                        "go through the Atlas concept editor, where they are "
                        "reviewed and versioned.",
        ) from exc


# ---------------------------------------------------------------------------
#  SHACL shapes — the constraints, where anyone can read them
# ---------------------------------------------------------------------------
@router.get("/shapes.ttl")
def shapes_turtle() -> Response:
    """The shapes as a real SHACL file.

    This is what makes the claim checkable. Shapes that exist only as Python
    dicts are "SHACL-inspired"; shapes a reference implementation can execute
    are SHACL, and an ontology team can tell the difference in about a minute.
    """
    return Response(
        content=shapes.to_shacl(),
        media_type="text/turtle",
        headers={"Content-Disposition": 'attachment; filename="helix-shapes.ttl"'},
    )


@router.get("/lakes/{lake_id}/shapes/validate")
def validate_shapes(
    lake_id: uuid.UUID,
    reference: bool = False,
    product_id: uuid.UUID | None = None,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Validate a lake against its node-type shapes.

    The native engine by default — it runs in milliseconds and is what every
    save uses. `reference=true` additionally runs pyshacl over the RDF
    projection, which is the call an ontology team makes to check that our
    shapes really are SHACL rather than merely SHACL-shaped.
    """
    # `product_id` was accepted here and passed nowhere — the exact shape of
    # the scoping defect this codebase has already been audited for once: a
    # parameter in the signature reads as a scoped endpoint, and the query
    # underneath it saw the whole lake. A product's shape report counted
    # violations on a sibling product's concepts, which the steward reading it
    # could neither open nor fix.
    report = shapes.validate(scoped, lake_id=lake_id, product_id=product_id).as_dict()
    report["severity_to_tier"] = shapes.SEVERITY_TIER
    report["scope"] = "product" if product_id else "lake"
    if reference:
        # Same scope as the native run above — otherwise the two "engines"
        # are comparing different corpora and any disagreement is unreadable.
        report["reference_implementation"] = shapes.validate_with_pyshacl(
            scoped, lake_id=lake_id, product_id=product_id)
    return report


# ---------------------------------------------------------------------------
#  OKF — conformance, health, and the schemas an export carries
# ---------------------------------------------------------------------------
@router.get("/okf/schemas")
def okf_schemas(scoped: TenantSession = Depends(get_scoped)) -> dict[str, Any]:
    """The `_schema/` directory an exported bundle carries.

    Generated from the node-type registry and the SHACL shapes that already
    govern every concept on the way in — so these are not a description of what
    we hope a bundle contains, they are the constraint the editor enforced,
    serialised for anyone else's tooling.
    """
    files = schemas.generate(scoped)
    return {
        "files": files,
        "count": len(files),
        "convention": (
            "One schema per node type, discovered by a concept's `type` field, "
            "following the okf-schema project's `_schema/` layout."
        ),
        "note": (
            "Every schema sets additionalProperties: true. OKF §4.1 says "
            "producers MAY add keys and consumers MUST NOT reject unrecognised "
            "ones, so a closed schema would make our own exports non-conformant."
        ),
    }


@router.get("/okf/schemas/{filename}")
def okf_schema_file(
    filename: str, scoped: TenantSession = Depends(get_scoped)
) -> Response:
    """One schema file, servable at a stable URL so `$ref` resolves."""
    files = schemas.generate(scoped)
    if filename not in files:
        raise not_found(
            message=f"No schema named {filename!r}.",
            remediation=f"Available: {', '.join(sorted(files))}",
        )
    return Response(content=files[filename], media_type="application/schema+json")


@router.get("/lakes/{lake_id}/okf/health")
def okf_health(
    lake_id: uuid.UUID,
    as_of: str | None = None,
    product_id: uuid.UUID | None = None,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Conformance and health for the bundle this lake would export.

    The two are reported separately and must stay that way. Conformance is the
    three rules of OKF §11; health is everything §11 explicitly forbids
    rejecting a bundle for. A screen that merged them into one score would tell
    a steward that a broken link makes their bundle illegal, which is the
    opposite of what the spec says.
    """
    from datetime import date  # noqa: PLC0415

    from ..okf import exporter  # noqa: PLC0415

    bundle = exporter.bundle_for_lake(scoped, lake_id=lake_id, product_id=product_id)
    when = date.fromisoformat(as_of) if as_of else None

    return {
        "conformance": conformance.check_conformance(bundle).as_dict(),
        "health": conformance.health(bundle, as_of=when).as_dict(),
        "graph": conformance.link_graph(bundle),
    }


# ---------------------------------------------------------------------------
#  Lineage and the ER view — derived on read, stored nowhere
# ---------------------------------------------------------------------------
@router.get("/lakes/{lake_id}/lineage")
def lake_lineage(
    lake_id: uuid.UUID,
    root_id: uuid.UUID | None = None,
    product_id: uuid.UUID | None = None,
    depth: int = 2,
    mode: str = "lineage",
    include_columns: bool = True,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """What feeds what (`mode=lineage`), how tables relate (`mode=er`), or
    which columns carry the water (`mode=columns`).

    All computed from the graph at request time. There is no stored lineage
    table, because a second copy of the truth goes stale the first time
    somebody re-runs EXTRACT — and it goes stale *silently*, which is the
    worst way for a lineage diagram to be wrong.

    `columns` traces individual columns from the discovered schemas into the
    meaning objects that read them: declared foreign keys, the joins and input
    mappings of governed sweep bindings (including cross-source join keys no
    SQL engine could express), and metric recipes parsed with sqlglot.
    """
    from ..graph import lineage  # noqa: PLC0415

    if mode not in ("lineage", "er", "columns"):
        from ..errors import invalid_action  # noqa: PLC0415

        raise invalid_action(
            message=f"{mode!r} is not a lineage mode.",
            details={"valid": ["lineage", "er", "columns"]},
        )

    if mode == "columns":
        from ..graph import column_lineage  # noqa: PLC0415

        return column_lineage.columns_graph(
            scoped, lake_id=lake_id, product_id=product_id,
        )

    return lineage.graph_for(
        scoped, lake_id=lake_id, root_id=root_id, product_id=product_id,
        depth=depth, mode=mode, include_columns=include_columns,
    )


# ---------------------------------------------------------------------------
#  The bundle, as files — the OKF repository over HTTP
# ---------------------------------------------------------------------------
#
# `exporter.bundle_for_lake` has always assembled the real thing, and
# `writer.write_bundle` has always been able to materialise it — but only onto a
# disk nobody can reach. Every reader of the bundle therefore had to
# RECONSTRUCT it: the browser assembled a plausible tree out of the health
# check's link graph plus the concept list, and the two files it could not
# reconstruct at all (`index.md`, `log.md`) were drawn as placeholders saying so.
#
# That is a second implementation of the exporter, written in TypeScript,
# guaranteed to drift from the first. These endpoints serialise the ACTUAL
# bundle — the same objects `write_bundle` would put on disk, with the same
# bytes — so the repository view is reading the artefact rather than a drawing
# of it.


def _bundle_files(
    scoped: TenantSession, lake_id: uuid.UUID, product_id: uuid.UUID | None = None
) -> tuple[Any, list[dict[str, Any]]]:
    """Every file the export would contain, with its text.

    Order is the order a reader wants to see: the root index, then each
    directory's index beside its concepts, then the log. That is also the order
    `write_bundle` writes them in, which keeps the two honest about each other.
    """
    from ..okf import exporter, writer  # noqa: PLC0415

    lake = scoped.session.execute(
        sqltext("SELECT name, key FROM helix_lakes WHERE id = :i"), {"i": lake_id}
    ).first()
    bundle_name = (lake.name if lake else None) or "context"

    # The name goes IN, so the indexes come back titled correctly and are used
    # as returned. They used to be built with `str(lake_id)`, thrown away, and
    # rebuilt here — which is why conformance validated a UUID-titled index set
    # that no caller was ever served.
    bundle = exporter.bundle_for_lake(
        scoped, lake_id=lake_id, product_id=product_id,
        include_log=True, bundle_name=bundle_name,
    )

    files: list[dict[str, Any]] = []

    # `generate_indexes` keys on the directory, '' being the bundle root.
    for directory, text in bundle.indexes.items():
        path = f"{directory}/index.md" if directory else "index.md"
        files.append(
            {
                "path": path,
                "kind": "index",
                "type": "Index",
                "title": directory or bundle_name,
                "text": text,
                "editable": False,
                # An index is GENERATED from the concepts beside it. Marking it
                # read-only is not a permission — it is a statement that editing
                # it would be overwritten by the next render, which is the kind
                # of thing a user should learn from the UI and not from losing
                # an afternoon's work.
                "generated_from": "the concepts in this directory",
            }
        )

    for c in bundle.concepts:
        files.append(
            {
                "path": c.path,
                "kind": "concept",
                "type": c.type,
                "title": c.display_title(),
                "text": writer.to_markdown(c),
                "editable": True,
                "concept_id": c.frontmatter.get("id") or c.concept_id,
                # Parsed here rather than in the browser. The frontmatter is
                # YAML and the client has no YAML parser; shipping one would put
                # a SECOND parser on the same bytes, and two parsers on one
                # format is how a field renders one way in the reader and
                # another in the editor.
                "frontmatter": c.frontmatter,
                "body": c.body,
                "warnings": c.warnings,
            }
        )

    if bundle.log:
        files.append(
            {
                "path": "log.md",
                "kind": "log",
                "type": "Log",
                "title": "Update history",
                "text": bundle.log,
                "editable": False,
                "generated_from": "the decision ledger",
            }
        )

    files.sort(key=lambda f: (f["path"].count("/"), f["path"]))
    return bundle, files


@router.get("/lakes/{lake_id}/bundle")
def get_bundle(
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None = None,
    include_text: bool = True,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """The OKF bundle this lake exports, as a file tree with its bytes.

    `include_text=false` returns the manifest alone, for a caller that wants the
    shape without the payload — a large bundle is a lot of markdown to send to
    something that only wanted to count it.

    Conformance travels WITH the files rather than on a separate endpoint,
    because the question a reader has while looking at a file is whether *that
    file* is the reason the bundle does or does not conform, and two round trips
    to two endpoints is how those two facts end up on screen disagreeing.
    """
    bundle, files = _bundle_files(scoped, lake_id, product_id)

    if not include_text:
        for f in files:
            f.pop("text", None)

    report = conformance.check_conformance(bundle).as_dict()
    health = conformance.health(bundle).as_dict()

    return {
        "okf_version": bundle.okf_version or "0.2",
        "files": files,
        "counts": {
            "files": len(files),
            "concepts": len(bundle.concepts),
            "indexes": sum(1 for f in files if f["kind"] == "index"),
            "bytes": sum(len(f.get("text") or "") for f in files),
        },
        "conformance": report,
        "health": health,
        "unresolved_links": bundle.unresolved_links(),
        "warnings": bundle.warnings,
        "scope": "product" if product_id else "lake",
        "note": (
            "These are the bundle's actual files, serialised from the same "
            "objects `write_bundle` puts on disk — not a reconstruction. "
            "index.md and log.md are generated on render; editing a concept "
            "edits the concept, and the indexes follow."
        ),
    }


@router.get("/lakes/{lake_id}/bundle/file")
def get_bundle_file(
    lake_id: uuid.UUID,
    path: str,
    product_id: uuid.UUID | None = None,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """One file, by its bundle-relative path, in the caller's scope."""
    _, files = _bundle_files(scoped, lake_id, product_id)
    for f in files:
        if f["path"] == path:
            return f
    raise not_found(
        message=f"No file at {path!r} in this bundle.",
        remediation="The bundle is regenerated on every read; the path may have been renamed.",
    )



#: A generated relationship bullet: ``* verb — [Title](/path.md)``.
_GENERATED_LINK = re.compile(r"^\*\s+.+\s+—\s+\[[^\]]+\]\(/[^)]+\.md\)\s*$")


def _strip_generated(body: str) -> str:
    """Remove every section the exporter GENERATES before persisting a body.

    `to_markdown` composes a file from the stored `body_md` **plus** a
    `# Relationships` section derived from the concept's edges. Saving the
    rendered file back verbatim therefore persisted that derived section into
    `body_md`, and the next render appended it again — so the section doubled
    on the first save and grew on every one after it.

    Two details this has to get right, both learned by getting them wrong:

    · **A section ends at the next heading, not at end-of-file.** Treating
      everything after the heading as the section meant a body that already
      carried two `# Relationships` blocks had the first one's "contents"
      include the second one's heading, which matches no bullet pattern — so
      only the last block was ever removed and the duplicate survived.
    · **It repeats until stable.** One pass cannot clean a body that has
      already been doubled by an earlier save.

    Only a block whose every line is a generated bullet is dropped, so a
    steward who writes their own `# Relationships` section in prose keeps it.
    """
    lines = body.splitlines()
    changed = True
    while changed:
        changed = False
        for i, line in enumerate(lines):
            if line.strip().lower() != "# relationships":
                continue
            j = i + 1
            while j < len(lines) and not lines[j].lstrip().startswith("# "):
                j += 1
            contents = [l for l in lines[i + 1 : j] if l.strip()]
            if contents and all(_GENERATED_LINK.match(l.strip()) for l in contents):
                del lines[i:j]
                changed = True
                break
    return chr(10).join(lines).rstrip() + chr(10)


class BundleFileIn(BaseModel):
    path: str
    text: str
    reason: str | None = None


@router.put("/lakes/{lake_id}/bundle/file", dependencies=[Depends(requires("concept.write"))])
def put_bundle_file(
    lake_id: uuid.UUID,
    body: BundleFileIn,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Save an edited concept file back to the concept it came from.

    **The file is the interface, the concept is the store.** A steward edits
    markdown with YAML frontmatter — the OKF representation — and this parses it
    back into the columns the graph actually holds. The alternative was a
    read-only viewer, which is what every "knowledge repository" degrades into
    when the round trip is not built.

    Three things are refused rather than silently accepted:
    · A generated file. `index.md` and `log.md` are rendered from their
      neighbours, so an edit would be discarded by the next render — and losing
      an afternoon's work to a background job is not a lesson anybody should
      learn the hard way.
    · A `type` change. Type decides which registry row a concept belongs to and
      what may point at it; that is a governed act with an impact preview, not
      a text edit.
    · A `path` change. The path IS the concept id under OKF §2, so renaming it
      in the frontmatter would silently fork the concept rather than move it.
    """
    from ..okf import reader  # noqa: PLC0415

    if body.path.endswith("index.md") or body.path == "log.md":
        raise invalid_action(
            message=f"{body.path} is generated from the concepts around it.",
            remediation=(
                "Edit those concepts instead — the index is re-rendered from "
                "them, so an edit here would be overwritten by the next render."
            ),
        )

    parsed = reader.parse(body.text, body.path)
    row = scoped.session.execute(
        sqltext(
            "SELECT c.id, c.path, nt.key AS node_type "
            "  FROM helix_concepts c "
            "  JOIN helix_node_type_registry nt "
            "    ON nt.id = c.node_type_id AND nt.org_id = c.org_id "
            " WHERE c.lake_id = :lake AND c.path = :path AND c.recorded_to IS NULL"
        ),
        {"lake": lake_id, "path": parsed.concept_id},
    ).first()
    if row is None:
        raise not_found(
            message=f"No concept at {parsed.concept_id!r} in this lake.",
            remediation="The path in the frontmatter must match the file being saved.",
        )

    incoming_type = parsed.type
    if incoming_type and incoming_type != row.node_type:
        raise invalid_action(
            message=(
                f"This concept is a {row.node_type!r}; the file says "
                f"{incoming_type!r}. Type is a governed change with an impact "
                f"preview, not a text edit."
            ),
            remediation="Change the type from the concept's own editor, where the blast radius is shown.",
        )

    fm = dict(parsed.frontmatter)
    title = fm.get("title")
    description = fm.get("description")
    not_defs = fm.get("not") or fm.get("not_definitions")

    scoped.session.execute(
        sqltext(
            """
            UPDATE helix_concepts
               SET title = COALESCE(:title, title),
                   description = COALESCE(:description, description),
                   body_md = :body,
                   not_definitions = COALESCE(CAST(:not_defs AS jsonb), not_definitions),
                   updated_at = now()
             WHERE id = :id AND lake_id = :lake
            """
        ),
        {
            "title": title,
            "description": description,
            "body": _strip_generated(parsed.body),
            "not_defs": json.dumps(not_defs) if not_defs is not None else None,
            "id": row.id,
            "lake": lake_id,
        },
    )

    ledger.write(
        scoped,
        event_type="concept.updated",
        actor=ledger.Actor.user(scoped.principal.user_id),
        subject_kind="concept",
        subject_id=row.id,
        lake_id=lake_id,
        payload={
            "path": parsed.concept_id,
            "via": "okf_file_editor",
            "reason": body.reason,
            "bytes": len(body.text),
        },
    )
    scoped.session.commit()

    return {
        "saved": parsed.concept_id,
        "warnings": parsed.warnings,
        "note": "Saved to the concept. The bundle's indexes re-render from it on the next read.",
    }
