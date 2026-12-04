"""OKF v0.2 files — the bundle is the artifact, and links are the graph.

**What makes this a different representation rather than a different export.**

A relationship here is `[patients](patients.md)` inside a concept's body. That is
all it is. :meth:`graph` does not read the edge table — it parses the rendered
bundle and follows its links, so what you see is what the bundle contains. If
the rendering ever lost a relationship, the graph would show the loss instead of
covering it with a query against a store the bundle does not include.

That is also the guarantee being sold: a customer unzips the archive and has a
git-able markdown tree that explains itself to any reader, with no platform, no
schema and no licence in the way.

**The concepts themselves still go through `repository.write_concept`.** Bypassing
it to write files directly would drop eight things at once — supersede-and-insert
retention, the content-hash no-op, the revision row, the ledger entry, registry
validation, cross-product containment, the propose-only rule. The bundle is
rendered *from* the record; it does not replace it.

**Rendered, then read back.** :meth:`compile` renders and stores; :meth:`graph`
and :meth:`retrieve` read the stored bundle. The round trip is the point — it
proves the archive is complete rather than asserting it.
"""

from __future__ import annotations

import hashlib
import io
import json
import uuid
import zipfile
from typing import TYPE_CHECKING, Any

from sqlalchemy import text as sqltext

from ..okf import exporter as okf_exporter
from ..okf import reader as okf_reader
from ..okf import trust as okf_trust
from ..okf import writer as okf_writer
from ..okf.reader import _LINK_RE, OKFConcept
from .registry import CompilationMethod, CompileOutcome, GraphView, register

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession


#: Refuse rather than truncate. The archive lives in a bytea column until the
#: object-store backend exists, and a bundle silently cut in half is a bundle
#: whose missing half nobody notices until they need it.
MAX_INLINE_BYTES = 64 * 1024 * 1024

#: Bumped whenever the RENDERED BYTES change for unchanged content. It rides in
#: the manifest so a consumer diffing two bundles can tell "the renderer moved"
#: from "the meaning moved" — `source_digest` covers the inputs and cannot.
#: `2` is the collapse onto one renderer. `3` is `status:` moving from the
#: certification ladder to the lifecycle column — identical content, different
#: bytes, which is exactly the case this constant exists to disambiguate.
_RENDERER_VERSION = "3"


def _rel(from_path: str, to_path: str) -> str:
    """A bundle-relative link target, so a moved bundle still resolves."""
    from_dir = from_path.rsplit("/", 1)[0] if "/" in from_path else ""
    to_dir = to_path.rsplit("/", 1)[0] if "/" in to_path else ""
    if from_dir == to_dir:
        return to_path.rsplit("/", 1)[-1]
    up = "../" * (len(from_dir.split("/")) if from_dir else 0)
    return f"{up}{to_path}"


class OkfFiles:
    key = "okf_files"
    #: NAMES BOTH HALVES OF WHAT THIS ACTUALLY IS.
    #:
    #: "OKF v0.2 files" told a reader the version of a format they had never
    #: heard of and nothing about where it came from or how it is searched.
    #: The format is Google's Open Knowledge Format — this module's authoring
    #: rules are adapted from their reference agent (Apache 2.0), as
    #: `graph/authoring.py` records — and similarity comes from pgvector, the
    #: same store `method_fuseki` and `neo4j_store` reach into. The `key` is
    #: untouched: it is written into `helix_context_products.compilation_method`
    #: and renaming it would orphan every row.
    label = "Google Open Knowledge Format + pgvector"
    description = (
        "Concepts as markdown with YAML frontmatter, relationships as in-body "
        "links, per-directory index.md. The bundle is the artifact, and "
        "pgvector answers similarity over it."
    )
    best_at = (
        "Portability and provenance — the bundle explains itself to any reader "
        "and survives this platform."
    )

    def available(self, scoped: "TenantSession") -> tuple[bool, str | None]:
        return True, None

    # ---------------------------------------------------------------- render
    def _concept_paths(
        self, scoped: "TenantSession", *, lake_id: uuid.UUID, product_id: uuid.UUID | None
    ):
        """The resolved overlay: this scope's own layer over the lake's shared one."""
        return scoped.session.execute(
            sqltext(
                """
                SELECT DISTINCT ON (c.path)
                       c.id, c.path, c.title, c.description, c.namespace,
                       nt.key AS node_type, c.sensitivity,
                       c.lifecycle, c.frontmatter, c.content_hash,
                       CASE WHEN c.product_id IS NULL THEN 'lake' ELSE 'product' END AS layer
                  FROM helix_concepts c
                  JOIN helix_node_type_registry nt ON nt.id = c.node_type_id
                 WHERE c.lake_id = :l AND c.recorded_to IS NULL
                   AND c.lifecycle <> 'retired'
                   AND (c.product_id IS NULL OR c.product_id = :p)
                 ORDER BY c.path, c.product_id NULLS LAST
                """
            ),
            {"l": lake_id, "p": product_id},
        ).mappings().all()

    def _render(
        self, scoped: "TenantSession", *, lake_id: uuid.UUID, product_id: uuid.UUID | None
    ) -> tuple[list[OKFConcept], str, int]:
        """Concepts and their typed edges, rendered as an OKF bundle.

        **One renderer, and it is not this one.** This method used to assemble
        the bundle a second time, and the two implementations disagreed on every
        single concept file — measured, not estimated: 46 of 46 on the reference
        lake, across `sensitivity`, `domain`, the `generated` trust block, and
        the body itself.

        The body was the serious one. This renderer never selected `body_md`, so
        a steward's authored definition appeared in the Repository browser and
        was silently absent from the ZIP that shipped. The download was not a
        lesser view of the same thing; it was different content, and nothing
        anywhere compared them.

        `exporter.bundle_for_lake` is the survivor because it had the strictly
        larger correct set — authored bodies, `not:` anti-definitions, §5.4's
        three-value `status` including `deprecated`, and deterministic edge
        ordering. What THIS renderer got right (the retired filter, the
        `sensitivity`/`domain` extensions, relative links, typed `##` headings,
        the content-hash digest) moved across with it.

        The signature is unchanged so `render` and `compile` keep working, and
        so this stays a seam rather than a rewrite.
        """
        from ..okf import exporter  # noqa: PLC0415

        lake_name = scoped.session.execute(
            sqltext("SELECT name FROM helix_lakes WHERE id = :l"), {"l": lake_id}
        ).scalar() or "bundle"

        bundle = exporter.bundle_for_lake(
            scoped, lake_id=lake_id, product_id=product_id, bundle_name=lake_name,
        )
        return bundle.concepts, bundle.source_digest or "", bundle.edge_count

    def _archive(
        self,
        concepts: list[OKFConcept],
        bundle_name: str,
        *,
        log: str | None = None,
        manifest: dict[str, Any] | None = None,
    ) -> tuple[bytes, int]:
        """The zip: every concept, the index tree, the history, the manifest."""
        buf = io.BytesIO()
        files = 0
        entries: list[dict[str, Any]] = []

        def _write(z, name: str, text: str) -> None:
            nonlocal files
            data = text.encode("utf-8")
            z.writestr(name, data)
            files += 1
            entries.append({
                "path": name,
                "sha256": hashlib.sha256(data).hexdigest(),
                "bytes": len(data),
            })

        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for c in concepts:
                _write(z, c.path, okf_writer.to_markdown(c))
            # §8 progressive disclosure: one index per directory, generated —
            # never stored — so an index cannot disagree with what it indexes.
            for directory, text in okf_writer.generate_indexes(concepts, bundle_name).items():
                _write(z, f"{directory}/index.md" if directory else "index.md", text)
            # §9 — the history. A release that cannot say what changed since the
            # last one is not a release, it is a snapshot; `generate_log` has
            # been able to write this since the writer was written and had no
            # caller with a ledger to hand.
            if log:
                _write(z, "log.md", log)

            if manifest is not None:
                # `okf.json`, deliberately NOT `manifest.json`: this codebase
                # already calls the `helix_okf_bundles` ROW the manifest, in the
                # DDL comment and in an error message, and giving a file the
                # same name makes that overload permanent.
                #
                # Every fact here was previously stranded in a database column
                # and left the building attached to nothing. A ZIP on someone
                # else's disk could not say which generation it was, what it was
                # rendered from, or whether a file in it had been altered.
                #
                # `bundle_digest` is deliberately ABSENT: it is the hash of the
                # archive that would contain it. Per-file hashes give the same
                # tamper-evidence without the circularity.
                _write(z, "okf.json", json.dumps(
                    {**manifest, "files": sorted(entries, key=lambda e: e["path"])},
                    indent=2, sort_keys=True,
                ))
        return buf.getvalue(), files

    # --------------------------------------------------------------- compile
    def compile(
        self,
        scoped: "TenantSession",
        *,
        lake_id: uuid.UUID,
        product_id: uuid.UUID | None,
        connection_ids: list[uuid.UUID],
        actor: Any,
        job_id: uuid.UUID | None = None,
    ) -> CompileOutcome:
        from .registry import run_shared_spine  # noqa: PLC0415

        state = "rendered"
        if job_id is not None:
            result = run_shared_spine(scoped, job_id=job_id, actor=actor)
            state = result.get("state", "")
            if state == "blocked":
                # Do NOT render. A bundle built over open identity questions
                # asserts merges nobody approved — and unlike the graph, a
                # bundle leaves the building.
                #
                # The render is NOT lost by stopping here: `render()` below is
                # a separate entry point, and the resume path calls it once the
                # questions are settled. It used to be lost — resume re-enters
                # the runner rather than the method, so a compile that paused
                # here never rendered at all, and the product's Graph tab stayed
                # empty forever over a complete set of concepts.
                return CompileOutcome(
                    method=self.key,
                    location=None,
                    detail={"state": state},
                    warnings=[
                        "Not rendered yet: the compile is blocked at MEDIATE. "
                        "Settle the identity questions; the bundle renders when "
                        "the run resumes."
                    ],
                )

        return self.render(
            scoped, lake_id=lake_id, product_id=product_id, job_id=job_id,
            _state=state,
        )

    # ---------------------------------------------------------------- render
    def render(
        self,
        scoped: "TenantSession",
        *,
        lake_id: uuid.UUID,
        product_id: uuid.UUID | None,
        job_id: uuid.UUID | None = None,
        _state: str = "rendered",
    ) -> CompileOutcome:
        """Serialise the committed concepts into a new bundle generation.

        Reads only what is already in Postgres — no source reads, no spine — so
        it is cheap to re-run and safe to call from the resume path or from an
        explicit re-render.
        """
        from ..errors import invalid_action  # noqa: PLC0415

        state = _state
        lake = scoped.session.execute(
            sqltext("SELECT name FROM helix_lakes WHERE id = :l"), {"l": lake_id}
        ).scalar() or "bundle"

        concepts, source_digest, edge_count = self._render(
            scoped, lake_id=lake_id, product_id=product_id
        )

        # §9 — the history, read from the hash-chained ledger. Scoped exactly as
        # the concepts above are, so the log cannot describe a layer the bundle
        # does not contain.
        from ..okf import changelog  # noqa: PLC0415

        log_md = okf_writer.generate_log(
            changelog.log_events(scoped, lake_id=lake_id, product_id=product_id), lake
        )

        # SERIALISED PER PRODUCT, because the next two statements are a
        # check-then-act across a slow middle.
        #
        # `max(generation) + 1` is read here and inserted several hundred
        # milliseconds later, after the archive has been built — and two renders
        # of one product can overlap: the build renders as part of COMPILE and
        # `compile_routes.render_projection` is a separate HTTP call the studio
        # also makes. Both then read the same max, both compute generation 1,
        # and the second insert dies on `uq_helix_okf_bundles_generation` with
        # an IntegrityError the caller sees as "the request failed inside the
        # platform".
        #
        # A transaction-scoped advisory lock rather than a retry: two concurrent
        # renders of ONE product are not a race to resolve, they are work that
        # should happen one after the other. The lock releases on commit or
        # rollback, so a failed render cannot hold it.
        scoped.session.execute(
            sqltext("SELECT pg_advisory_xact_lock(hashtext(CAST(:k AS text)))"),
            {"k": f"okf-bundle:{lake_id}:{product_id or ''}"},
        )

        # Read BEFORE the archive is built, because the generation number goes
        # inside it. A bundle that cannot say which generation it is cannot be
        # compared with the one before it once it has left the database.
        generation = scoped.session.execute(
            sqltext(
                "SELECT coalesce(max(generation), 0) + 1 FROM helix_okf_bundles "
                " WHERE lake_id = :l AND product_id IS NOT DISTINCT FROM :p"
            ),
            {"l": lake_id, "p": product_id},
        ).scalar_one()

        archive, files = self._archive(
            concepts, lake, log=log_md,
            manifest={
                "okf_version": okf_writer.OKF_VERSION,
                "bundle_name": lake,
                "generation": generation,
                "source_digest": source_digest,
                "scope": "product" if product_id else "lake",
                "lake_id": str(lake_id),
                "product_id": str(product_id) if product_id else None,
                "counts": {
                    "concepts": len(concepts), "relationships": edge_count,
                },
                # The renderer that produced these bytes. Required, not
                # decorative: `source_digest` covers the INPUTS, so two bundles
                # with identical content but different renderers have the same
                # source digest and different bytes. Without this a consumer
                # diffing them attributes a renderer change to a content change.
                "renderer": {"name": self.key, "version": _RENDERER_VERSION},
            },
        )
        # ---- OVERSIZED BUNDLES GO TO THE OBJECT STORE ---------------------- #
        #
        # This used to raise "the backend is not implemented yet", which meant a
        # product whose bundle exceeded 64 MB could not be released AT ALL —
        # not degraded, not partial: no release. `helix_object_store_refs` and
        # `helix_okf_bundles.object_ref_id` were both already there waiting for
        # a writer.
        #
        # The inline column stays the fast path for ordinary bundles: one row
        # read, no second system, no credential. Only what does not fit goes out
        # of line, and the row then carries a reference instead of the bytes.
        object_ref_id = None
        inline: bytes | None = archive
        if len(archive) > MAX_INLINE_BYTES:
            from .. import store  # noqa: PLC0415

            if not store.available():
                d = store.describe()
                raise invalid_action(
                    message=(
                        f"The rendered bundle is {len(archive) // (1024 * 1024)} MB, "
                        f"over the {MAX_INLINE_BYTES // (1024 * 1024)} MB inline "
                        f"limit, and the object store is not usable."
                    ),
                    remediation=(
                        f"Configure the object store and compile again. "
                        f"Backend {d.get('backend')!r}: {d.get('note')}"
                    ),
                )
            try:
                object_ref_id = store.put(
                    scoped,
                    data=archive,
                    purpose="okf_bundle",
                    content_type="application/zip",
                    original_filename=f"{lake_name or 'bundle'}-gen{generation}.zip",
                    uploaded_by=compiled_by,
                )
            except store.ObjectStoreError as exc:
                # NOT swallowed into a warning. A release row that claims a
                # bundle which was never stored is worse than a failed compile.
                raise invalid_action(
                    message=f"The bundle could not be stored: {exc}",
                    remediation=(
                        "Check the object store configuration and connectivity, "
                        "then compile again."
                    ),
                ) from exc
            inline = None

        scoped.session.execute(
            sqltext(
                """
                INSERT INTO helix_okf_bundles
                    (org_id, lake_id, product_id, generation, source_digest,
                     bundle_digest, concepts, relationships, files,
                     archive, archive_bytes, object_ref_id, job_id, compiled_by)
                VALUES (helix_current_org(), :l, :p, :g, :sd, :bd, :c, :r, :f,
                        :arc, :n, :ref, :job, :by)
                """
            ),
            {
                "l": lake_id, "p": product_id, "g": generation,
                "sd": source_digest,
                # The digest is of the WHOLE archive either way, so an inline
                # bundle and a stored one are comparable and a consumer diffing
                # two generations never has to know which path was taken.
                "bd": hashlib.sha256(archive).hexdigest(),
                "c": len(concepts), "r": edge_count, "f": files,
                "arc": inline, "n": len(archive), "ref": object_ref_id,
                "job": job_id, "by": scoped.principal.user_id,
            },
        )

        return CompileOutcome(
            method=self.key,
            concepts=len(concepts),
            relationships=edge_count,
            location=(
                f"okf-bundle:generation-{generation}"
                if object_ref_id is None else
                f"okf-bundle:generation-{generation}@object:{object_ref_id}"
            ),
            detail={
                "generation": generation,
                "files": files,
                "archive_bytes": len(archive),
                "state": state,
                # Stated, because where a release lives changes how it is
                # recovered — an inline bundle is in the database backup, a
                # stored one is not.
                "storage": "inline" if object_ref_id is None else "object_store",
                **({"object_ref_id": str(object_ref_id)} if object_ref_id else {}),
            },
        )

    # ------------------------------------------------------------- read back
    def _latest(
        self, scoped: "TenantSession", *, lake_id: uuid.UUID, product_id: uuid.UUID | None
    ):
        return scoped.session.execute(
            sqltext(
                "SELECT generation, source_digest, archive, object_ref_id "
                "  FROM helix_okf_bundles "
                " WHERE lake_id = :l AND product_id IS NOT DISTINCT FROM :p "
                " ORDER BY generation DESC LIMIT 1"
            ),
            {"l": lake_id, "p": product_id},
        ).mappings().first()

    def _archive_of(self, scoped: "TenantSession", row) -> bytes | None:
        """The bundle's bytes, wherever this generation happens to keep them.

        Every reader goes through here. A reader that only knew about the
        inline column would report "never rendered" for a large product that
        released perfectly well — the exact failure the object-store fallback
        exists to remove, reintroduced at the read side.
        """
        if row is None:
            return None
        if row["archive"] is not None:
            return bytes(row["archive"])
        ref = row["object_ref_id"]
        if ref is None:
            return None

        from .. import store  # noqa: PLC0415

        # A stored bundle that cannot be read is a real failure and is raised.
        # Returning None here would render it as "never compiled", which is the
        # one answer guaranteed to send somebody looking in the wrong place.
        return store.get(scoped, ref)

    def _read_bundle(self, archive: bytes) -> list[OKFConcept]:
        out: list[OKFConcept] = []
        with zipfile.ZipFile(io.BytesIO(archive)) as z:
            for name in z.namelist():
                if not name.endswith(".md") or okf_reader.is_reserved(name):
                    continue
                out.append(okf_reader.parse(z.read(name).decode("utf-8"), name))
        return out

    def _is_stale(
        self, scoped: "TenantSession", *, lake_id: uuid.UUID, product_id: uuid.UUID | None,
        stored: str,
    ) -> bool:
        """Compare against the digest THE RENDERER STORED, computed the same way.

        This used to restate the computation, and the restatement drifted: it
        gained an edge term the exporter's did not have, so the two could never
        match and every bundle reported stale for ever — including immediately
        after a successful re-render, which is the one moment the signal has to
        be right.

        Two implementations of one number cannot be kept in step by intention.
        `exporter.source_digest` is the single owner; this asks it.
        """
        return okf_exporter.source_digest(
            scoped, lake_id=lake_id, product_id=product_id
        ) != stored

    def graph(
        self,
        scoped: "TenantSession",
        *,
        lake_id: uuid.UUID,
        product_id: uuid.UUID | None,
        limit: int = 400,
    ) -> GraphView:
        """Parsed from the bundle's own links — never from the edge table.

        Unresolved targets become **ghost nodes** rather than being dropped. A
        link to something the bundle does not contain is a real fact about the
        bundle, and hiding it would make an incomplete export look complete.
        """
        row = self._latest(scoped, lake_id=lake_id, product_id=product_id)
        archive = self._archive_of(scoped, row)
        if archive is None:
            # NEVER RENDERED — not "rendered and empty". Said explicitly,
            # because `stale` cannot carry it: there is no snapshot to compare,
            # so staleness is False and the caller would otherwise be told a
            # current projection answered with nothing in it.
            return GraphView(rendered=False)

        concepts = self._read_bundle(archive)
        known = {c.path: c for c in concepts}
        nodes: list[dict[str, Any]] = []
        edges: list[dict[str, Any]] = []
        ghosts: set[str] = set()
        #: Relationships already drawn, so a link listed twice is one arrow.
        drawn: set[tuple[str, str, str]] = set()

        # `id` stays the bundle's own key (edges reference it, and the walk has
        # to match). `path` is the CONCEPT's address — what a drawer opens and
        # what "Open profile" navigates to — so the file extension comes off.
        # Emitting `…/drugs.md` there sent every click to a concept that does
        # not exist under that name.
        def _addr(p: str) -> str:
            return p[:-3] if p.endswith(".md") else p

        for c in concepts[:limit]:
            fm = c.frontmatter or {}
            nodes.append(
                {
                    "id": c.path, "path": _addr(c.path), "title": c.display_title(),
                    "type": c.type or "Concept",
                    "namespace": fm.get("domain") or c.path.split("/", 1)[0],
                    "sensitivity": fm.get("sensitivity"),
                    "layer": "product" if product_id else "lake",
                }
            )

        # The registry, so a PROSE heading cannot mint an edge type.
        #
        # This became load-bearing when the renderers collapsed: the release
        # bundle now carries authored `body_md`, and an authored body contains
        # ordinary headings — the reference bundle's own metric has
        # `## What changed in FY2026`. Read as a type, that heading would label
        # every link after it `What_changed_in_FY2026` and the Graph tab would
        # sprout invented relationship kinds from a steward's prose. Unknown
        # headings now fall back to `links_to` instead, which is the same honest
        # answer this parser already gives a bundle with no headings at all.
        known_types = {
            str(k) for k in scoped.session.execute(
                sqltext("SELECT key FROM helix_edge_type_registry WHERE org_id = :o"),
                {"o": scoped.org_id},
            ).scalars().all()
        }

        shown = {n["id"] for n in nodes}
        for c in concepts:
            if c.path not in shown:
                continue
            # The edge type is the heading the link sits under, which is how the
            # rendering encoded it. Falls back to `links_to` when a bundle was
            # hand-written without headings — still a relationship, honestly
            # untyped rather than guessed.
            etype = "links_to"
            for line in c.body.splitlines():
                if line.startswith("## "):
                    candidate = line[3:].strip().replace(" ", "_")
                    etype = candidate if candidate in known_types else "links_to"
                    continue
                for _text, target in _LINK_RE.findall(line):
                    resolved = okf_reader.resolve_link(target, from_path=c.path)
                    if not resolved:
                        continue
                    if resolved not in known and resolved not in ghosts:
                        ghosts.add(resolved)
                        nodes.append(
                            {
                                "id": resolved, "path": _addr(resolved),
                                "title": _addr(resolved).rsplit("/", 1)[-1],
                                "type": "Ghost", "namespace": resolved.split("/", 1)[0],
                                "sensitivity": None,
                                "layer": "ghost",
                            }
                        )
                    if resolved in known or resolved in ghosts:
                        # ONE RELATIONSHIP PER (from, to, verb).
                        #
                        # A bundle can legitimately list the same link twice —
                        # the exporter writes one line per edge row, and the
                        # semantic build can leave two identical `synonym_of`
                        # rows behind. Drawn as two arrows that is a graph
                        # claiming a relationship exists twice, and in React it
                        # is two children with the same key, which is a warning
                        # on every render and a canvas that can duplicate nodes
                        # as it updates.
                        key = (c.path, resolved, etype)
                        if key in drawn:
                            continue
                        drawn.add(key)
                        edges.append(
                            {"from": c.path, "to": resolved, "edge_type": etype,
                             "family": "okf-link", "state": "accepted"}
                        )

        return GraphView(
            nodes=nodes,
            edges=edges,
            truncated=len(concepts) > limit,
            stale=self._is_stale(
                scoped, lake_id=lake_id, product_id=product_id, stored=row["source_digest"]
            ),
            generation=row["generation"],
        )

    def retrieve(
        self,
        scoped: "TenantSession",
        *,
        lake_id: uuid.UUID,
        product_id: uuid.UUID | None,
        question: str,
        limit: int = 12,
    ) -> list[dict[str, Any]]:
        """Text search over the rendered bodies — how a bundle is actually read."""
        row = self._latest(scoped, lake_id=lake_id, product_id=product_id)
        archive = self._archive_of(scoped, row)
        if archive is None:
            return []

        terms = [t for t in question.lower().split() if len(t) > 2]
        scored: list[tuple[float, dict[str, Any]]] = []
        for c in self._read_bundle(archive):
            hay = f"{c.display_title()} {c.description or ''} {c.body} {c.path}".lower()
            hits = [t for t in terms if t in hay]
            if not hits:
                continue
            # Title matches weigh more: a concept named for the question is a
            # better answer than one that merely mentions it in passing.
            title_hits = [t for t in terms if t in c.display_title().lower()]
            score = len(hits) + 2 * len(title_hits)
            scored.append(
                (
                    score,
                    {
                        "path": c.path, "title": c.display_title(),
                        "type": c.type or "Concept", "score": score,
                        "why": f"bundle text match on {', '.join(sorted(set(hits))[:4])}",
                    },
                )
            )
        scored.sort(key=lambda x: -x[0])
        return [d for _, d in scored[:limit]]

    def teardown(
        self, scoped: "TenantSession", *, lake_id: uuid.UUID, product_id: uuid.UUID | None
    ) -> dict[str, Any]:
        """Drop this scope's bundles. The concepts they were rendered from stay."""
        n = scoped.session.execute(
            sqltext(
                "DELETE FROM helix_okf_bundles "
                " WHERE lake_id = :l AND product_id IS NOT DISTINCT FROM :p"
            ),
            {"l": lake_id, "p": product_id},
        ).rowcount
        return {"removed": n, "location": "helix_okf_bundles"}


METHOD: CompilationMethod = register(OkfFiles())
