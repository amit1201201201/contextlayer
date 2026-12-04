"""The evidence base every proposal has to bind back to.

Deterministic by construction — no model is called in this file. It reads what
the estate actually contains: tables, their columns and types, the foreign keys
the sources themselves declare, the concepts already in the layer, and the
document passages connected to the lake.

**Why this is a separate module rather than a prompt-building helper.** The
profile is the thing `verify.py` checks proposals against. If the profile were
assembled inside the prompt, a hallucinated column would be checked against the
model's own idea of the schema, which is not a check at all. Building it once,
deterministically, and passing the same object to both the proposer and the
verifier is what makes the verification mean something.
"""

from __future__ import annotations

import re

import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from sqlalchemy import text as sqltext

if TYPE_CHECKING:  # pragma: no cover
    from ...db.session import TenantSession


@dataclass
class Column:
    name: str
    type: str | None = None
    nullable: bool | None = None

    def as_prompt(self) -> str:
        return f"{self.name}:{(self.type or '?').lower()}"


@dataclass
class Table:
    id: uuid.UUID | None
    name: str
    source: str
    columns: list[Column] = field(default_factory=list)
    #: Normalised declared FKs: {"columns": [{"from","to"}], "table": str}
    foreign_keys: list[dict[str, Any]] = field(default_factory=list)
    row_estimate: int | None = None
    description: str | None = None

    @property
    def qualified(self) -> str:
        return f"{self.source}.{self.name}"


@dataclass
class Passage:
    id: str
    text: str
    document: str


@dataclass
class EstateProfile:
    """Everything a proposal may cite. Nothing outside this is admissible."""

    lake_id: uuid.UUID
    product_id: uuid.UUID | None
    tables: list[Table] = field(default_factory=list)
    #: Document objects, counted but NOT in `tables` — see `build()`. Held as
    #: names so the count can be explained rather than merely asserted.
    documents: list[str] = field(default_factory=list)
    passages: list[Passage] = field(default_factory=list)
    #: Concepts already in the layer — path -> (title, node_type).
    existing: dict[str, tuple[str, str]] = field(default_factory=dict)
    #: The adopted pack's vocabulary, offered as a PRIOR for naming. It biases
    #: the model toward the standard word without dictating what exists.
    vocabulary: list[str] = field(default_factory=list)
    #: Entities ALREADY modelled in this layer. Categorically different from the
    #: prior above: these are not suggestions, they are the names this product
    #: has already committed to. A second run that renames `Dose Schedule` to
    #: `Recommended Dose Schedule` does not improve anything — it creates a
    #: second concept for one thing, and no later step merges them.
    modelled: list[str] = field(default_factory=list)
    #: What `docs.router` decided, and what did NOT fit. Reported by the stage
    #: rather than kept: evidence the model never saw is a fact about the run,
    #: and the truncation this replaced was invisible precisely because nothing
    #: carried it out of the query.
    passage_plan: dict = field(default_factory=dict)

    # -- lookups the verifier uses ------------------------------------------
    def table(self, name: str) -> Table | None:
        n = (name or "").strip().lower()
        for t in self.tables:
            if t.name.lower() == n or t.qualified.lower() == n:
                return t
        return None

    def has_column(self, table: str, column: str) -> bool:
        t = self.table(table)
        if t is None:
            return False
        c = (column or "").strip().lower()
        return any(col.name.lower() == c for col in t.columns)

    def passage(self, pid: str) -> Passage | None:
        return next((p for p in self.passages if p.id == str(pid)), None)

    def cited(self, pid: str, quote: str) -> Passage | None:
        """The passage a citation refers to, repairing a mistyped id.

        THE QUOTE IS THE EVIDENCE. THE ID IS A POINTER TO IT.

        Passages are fenced to the model as `id=<uuid>`, so citing one means
        transcribing thirty-six characters exactly. A model that reads a
        sentence correctly, quotes it verbatim, and fumbles one character of
        the uuid has produced a TRUE claim with a broken pointer -- and it was
        being discarded as though it had invented the sentence.

        Measured: on one synthesis, five records were refused with "cites a
        passage that does not exist", among them
        `Talent and Performance Council owned_by Executive Committee` -- a
        governance edge stated word for word in the source and available
        nowhere else, because no schema holds a committee.

        So: exact id first. Failing that, fall back to the quote, and accept it
        ONLY when it appears verbatim in exactly ONE passage. That is a repair,
        not a relaxation --

          * the standard is unchanged: the sentence must really be in a real
            passage, whitespace-insensitively, as `verify_records` has always
            required;
          * ambiguity refuses. A quote matching two passages could be attributed
            to either, and guessing which would put a citation on a claim that
            points somewhere nobody chose;
          * an invented sentence still matches nothing and is still refused,
            which is the case the citation gate exists for.
        """
        exact = self.passage(pid)
        if exact is not None:
            return exact
        needle = re.sub(r"\s+", " ", str(quote or "")).strip().lower()
        # A near-empty quote would match almost anything; it is not evidence.
        if len(needle) < 24:
            return None
        hits = [
            p for p in self.passages
            if needle in re.sub(r"\s+", " ", p.text or "").strip().lower()
        ]
        if len(hits) == 1:
            return hits[0]
        if hits:
            return None          # ambiguous within one passage: refuse

        # A QUOTE MAY SPAN A CHUNK BOUNDARY AND STILL BE A QUOTE.
        #
        # Passages are chunks, and the chunker splits a table mid-row: one
        # passage ends "...Minimum engagement **" and the next opens
        # "evidence** = Two dated examples...". A sentence drawn from one
        # logical row is then present in the DOCUMENT and in no single passage,
        # so a verbatim check per passage can never match it however exactly
        # the model copied it.
        #
        # Measured: seventeen records refused as "the quote does not appear in
        # the cited passage", every one of them a row of the evidence-pack
        # table in `Rating_Descriptors_and_Evidence_Standards.docx`.
        #
        # So the text is joined per document and searched once. The citation is
        # attributed to the passage the match STARTS in, which is the passage a
        # reader opens to check it. Two documents carrying the same sentence is
        # still ambiguous and still refuses.
        owners: list[Passage] = []
        for doc in {p.document for p in self.passages}:
            here = [p for p in self.passages if p.document == doc]
            starts: list[tuple[int, Passage]] = []
            parts: list[str] = []
            cursor = 0
            for p in here:
                t = re.sub(r"\s+", " ", p.text or "").strip().lower()
                starts.append((cursor, p))
                parts.append(t)
                cursor += len(t) + 1        # +1 for the joining space
            at = " ".join(parts).find(needle)
            if at < 0:
                continue
            owner = here[0]
            for start, p in starts:
                if start <= at:
                    owner = p
                else:
                    break
            owners.append(owner)
        return owners[0] if len(owners) == 1 else None

    @property
    def column_count(self) -> int:
        return sum(len(t.columns) for t in self.tables)

    def as_prompt(self, max_tables: int = 40, max_cols: int = 24) -> str:
        """The schema, rendered compactly enough to fit beside instructions."""
        out: list[str] = []
        for t in self.tables[:max_tables]:
            cols = ", ".join(c.as_prompt() for c in t.columns[:max_cols])
            more = "" if len(t.columns) <= max_cols else f", …(+{len(t.columns) - max_cols})"
            line = f"- {t.qualified}({cols}{more})"
            if t.foreign_keys:
                fks = "; ".join(
                    f"{','.join(c['from'] for c in fk['columns'])}->{fk['table']}"
                    for fk in t.foreign_keys[:4]
                )
                line += f"  FK: {fks}"
            out.append(line)

        # THE TABLE CAP ANNOUNCES ITSELF, as the column cap already did.
        #
        # `self.tables[:max_tables]` truncated in silence, so a product with
        # sixty tables was modelled from forty and nothing — not the prompt, not
        # the build log, not the proposal pack — recorded that twenty were never
        # offered. The model cannot report a gap it was never shown, so the
        # result read as a complete ontology of a smaller estate.
        #
        # Told to the MODEL as well as to the log, because a model that knows
        # its view is partial can say so instead of asserting completeness.
        omitted = len(self.tables) - max_tables
        if omitted > 0:
            out.append(
                f"- …and {omitted} further table(s) NOT shown here. This view of "
                f"the estate is partial: do not describe the schema as complete, "
                f"and do not infer that an entity is absent because no table "
                f"above evidences it."
            )
        return "\n".join(out)

    def omitted_tables(self, max_tables: int = 40) -> int:
        """How many tables `as_prompt` leaves out at this bound. For the log."""
        return max(0, len(self.tables) - max_tables)


#: The budget for a small corpus, unchanged: a handful of documents should not
#: pay for machinery a thousand need.
DEFAULT_PASSAGE_BUDGET = 60

#: The ceiling, whatever the corpus size. A budget that grew without bound would
#: turn one build into an unbounded model spend; this is the point at which a
#: corpus is too large to model in one pass and the plan says so instead of
#: quietly reading a tenth of it.
MAX_PASSAGE_BUDGET = 1_200


def build(
    scoped: "TenantSession",
    *,
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None = None,
    max_passages: int | None = None,
) -> EstateProfile:
    """Read the estate. One pass, indexed reads, no model."""
    from ..lineage import _normalise_fk  # noqa: PLC0415

    prof = EstateProfile(lake_id=lake_id, product_id=product_id)

    # The sources THIS product compiles from — not everything the org owns.
    #
    # Without this the profile read every discovered object in the tenant, so a
    # product bound to three HR systems was modelled over the clinical databases
    # as well: the engine dutifully proposed `Patient`, `Allergy` and
    # `Prescription` into a workforce product, each correctly grounded in real
    # columns of a database this product has explicitly excluded. Every
    # individual proposal was defensible and the result was nonsense — the
    # failure mode that reads as a bad model rather than a bad query, and the
    # one the product's own source-selection screen exists to prevent.
    connection_ids: list[uuid.UUID] | None = None
    if product_id is not None:
        from ...api.product_routes import product_connection_ids  # noqa: PLC0415

        try:
            connection_ids = product_connection_ids(scoped, product_id)
        except Exception:  # noqa: BLE001
            # A resolution failure must not silently widen the scope back to the
            # whole org — that is the bug this block exists to close.
            connection_ids = []

    # ---- discovered structure ---------------------------------------------
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT o.id, o.object_name, o.columns, o.declared_foreign_keys,
                   o.row_count_estimate, o.object_kind, c.name AS source_name
              FROM helix_discovered_objects o
              JOIN helix_connections c ON c.id = o.connection_id
             WHERE o.org_id = :org
               -- An object the source no longer has must not shape the model.
               -- Proposing an entity over a dropped table produces a concept
               -- that can never be grounded again, and the citation would
               -- point at nothing.
               AND o.disappeared_at IS NULL
               {scope}
             ORDER BY c.name, o.object_name
            """.format(
                # Composed rather than bound with a cast. SQLAlchemy's bind
                # regex refuses `:conns::uuid[]` — the trailing `(?!:)` exists
                # to protect PostgreSQL `::` casts, so the parameter is never
                # recognised and the statement fails to compile. The predicate
                # is a fixed string chosen here; the VALUES are still bound.
                scope="AND o.connection_id = ANY(:conns)" if connection_ids is not None else ""
            )
        ),
        {"org": scoped.org_id, **({"conns": connection_ids} if connection_ids is not None else {})},
    ).all()
    from ...autopilot.compose import DOCUMENT_KINDS  # noqa: PLC0415

    for r in rows:
        # A DOCUMENT IS NOT A TABLE, and the discovery layer describes both with
        # the same row shape. A connected policy folder produces one object per
        # file whose `columns` are the file's own metadata — `filename`,
        # `extension`, `size_bytes`, `relative_path`.
        #
        # Left in, those became six pseudo-tables and twenty-four pseudo-columns
        # in the schema handed to the entity pass. Two harms, and the second is
        # the serious one:
        #
        # * The Studio reported "15 tables · 87 columns" to somebody who had
        #   connected nine tables. This product has already been caught counting
        #   documents as tables once; this was the same fault in a second path.
        # * `size_bytes` is a real column of a real object, so an entity grounded
        #   in `Job_Grade_Matrix_2026.xlsx.size_bytes` would have passed the
        #   binding gate. The citation would resolve and mean nothing — the one
        #   way a verified proposal can still be worthless.
        #
        # Documents reach this engine through `passages` below, which is the
        # path that carries what they SAY. Their file metadata is not a schema
        # and must not be offered as one.
        if str(r.object_kind or "").lower() in DOCUMENT_KINDS:
            prof.documents.append(r.object_name)
            continue
        cols = [
            Column(
                name=str(c.get("name") or c.get("column_name") or ""),
                type=c.get("type") or c.get("data_type"),
                nullable=c.get("nullable"),
            )
            for c in (r.columns or [])
            if (c.get("name") or c.get("column_name"))
        ]
        fks = [f for f in (_normalise_fk(x) for x in (r.declared_foreign_keys or [])) if f]
        prof.tables.append(
            Table(
                id=r.id,
                name=r.object_name,
                source=r.source_name,
                columns=cols,
                foreign_keys=fks,
                row_estimate=r.row_count_estimate,
            )
        )

    # ---- concepts already in this layer ------------------------------------
    for path, title, node_type in scoped.session.execute(
        sqltext(
            """
            SELECT c.path, c.title, t.key
              FROM helix_concepts c
              JOIN helix_node_type_registry t ON t.id = c.node_type_id
             WHERE c.lake_id = :l AND c.recorded_to IS NULL
               AND c.lifecycle <> 'retired'
               AND c.product_id IS NOT DISTINCT FROM :p
            """
        ),
        {"l": lake_id, "p": product_id},
    ).all():
        prof.existing[path] = (title, node_type)
        # Pack-adopted terms are the naming prior. Source Tables are not — they
        # are the raw material, and naming an entity after a table is the
        # failure this engine exists to avoid.
        if node_type in ("Entity", "Glossary Term", "Metric"):
            prof.vocabulary.append(title)
        if node_type == "Entity":
            prof.modelled.append(title)

    # ---- document evidence --------------------------------------------------
    #
    # THE ASYMMETRY THIS CLOSES. The schema half above is scoped twice over --
    # by the product's chosen connections and by the layer -- while this half
    # read every passage in the lake. So the ontology engine profiled one
    # product's tables against ANOTHER product's documents, and proposed
    # concepts grounded in text that product cannot see.
    #
    # Both keys are applied, and both are needed. Connection scope alone is not
    # enough: `product_connection_ids` is many-to-many, so two products
    # legitimately share a source, and Product A would still read the passages
    # Product B wrote at B's own layer from it.
    #
    # `_layer_predicate` is the OVERLAY -- reused rather than re-written,
    # because a third hand-rolled copy of it is how the three drift apart. The
    # lake-shared layer must still be returned: a product's ontology is
    # genuinely allowed to be informed by shared documents.
    #
    # The connection scope is composed into the string via `.format`, not bound
    # as a cast, for the reason documented on the schema query above --
    # SQLAlchemy's bind regex refuses `:conns::uuid[]`.
    from ..api import _layer_predicate  # noqa: PLC0415

    layer_sql, layer_params = _layer_predicate(product_id, alias="p")

    # No LIMIT here, and no ORDER BY ordinal. `ordinal` is a passage's position
    # WITHIN ITS OWN DOCUMENT, so ordering the corpus by it and taking the first
    # sixty returned the opening chunks of every document -- a long policy
    # contributed its cover page and table of contents while every obligation in
    # it was silently dropped. It was also non-deterministic: ordinal is not
    # unique across documents and there was no tie-break, in a stage whose
    # output feeds a content hash.
    #
    # The corpus is read with its structure attached and `docs.router` decides
    # what fits: short documents whole, long ones by breadth over their own
    # heading tree. See app/docs/router.py for why that beats a flat window.
    # **THE SCAN CARRIES NO TEXT.**
    #
    # This selected `p.text` for every passage in the product and then used it
    # for the ~60 the router chose. On this corpus that is harmless; on a real
    # one — twenty thousand documents at a hundred passages each — it is the
    # whole corpus in the worker's memory to select a third of a percent of it,
    # on a stage that runs inside a request.
    #
    # The router plans from STRUCTURE ALONE: id, document, ordinal and heading
    # path are the only fields `candidates` below carries, and none of them is
    # the text. So the text is fetched afterwards, for the chosen ids only.
    #
    # Still no LIMIT and still no ORDER BY ordinal alone — see the note above.
    # Bounding the SCAN is what broke this before; bounding the PAYLOAD is what
    # was actually needed.
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT p.id, c.title, p.ordinal, p.heading_path
              FROM helix_passages p
              JOIN helix_concepts c ON c.id = p.document_concept_id
             WHERE p.lake_id = :l AND c.recorded_to IS NULL
               AND {layer}
               {scope}
             ORDER BY c.title, p.ordinal, p.id
            """.format(
                layer=layer_sql,
                scope=(
                    "AND p.connection_id = ANY(:conns)"
                    if connection_ids is not None else ""
                ),
            )
        ),
        {
            "l": lake_id,
            **layer_params,
            **({"conns": connection_ids} if connection_ids is not None else {}),
        },
    ).all()

    from ...docs import router  # noqa: PLC0415

    # PageIndex gets a model ONLY when the corpus actually contains a long
    # structured document. Resolving a completer for a handful of short notes
    # would spend a round trip to rank an outline that breadth already covers,
    # and this stage is on the interactive build path.
    long_doc_present = len(rows) > router.WHOLE_DOCUMENT_MAX_PASSAGES * 2
    complete = None
    if long_doc_present:
        from ..induct import completer  # noqa: PLC0415

        # Through the task slot like every other model call — never a direct
        # provider path. `None` when nothing is bound, and selection then stays
        # structural and says so.
        complete = completer(scoped, "graph.induct", fallback="[]", max_tokens=800)

    candidates = [
        {"id": str(r.id), "document": r.title or "", "ordinal": r.ordinal or 0,
         "heading_path": r.heading_path}
        for r in rows
    ]
    # ---- THE BUDGET SCALES WITH THE CORPUS ------------------------------- #
    #
    # It was the literal 60, and neither call site ever overrode it. On a
    # 1,000-document corpus the router computes
    # `share = max(1, 60 // 1000) = 1`, spends its whole budget on the 60
    # SHORTEST documents at one passage each, and every remaining document gets
    # `allowance = 0` — so 940 documents contributed nothing at all, and the
    # ontology was proposed as though they did not exist.
    #
    # A floor of one passage per document is the structural guarantee that
    # matters: every document is at least SEEN. `documents.py` already batches
    # and runs six batches concurrently, so the cost of a larger budget is
    # linear work rather than one oversized prompt.
    #
    # Capped, and the cap is stated rather than silent — see `documents_unread`
    # in the plan. A corpus past the ceiling is a real limit and must read as
    # one.
    n_docs = len({c["document"] for c in candidates})
    budget = max_passages if max_passages is not None else min(
        MAX_PASSAGE_BUDGET, max(DEFAULT_PASSAGE_BUDGET, n_docs)
    )

    chosen = router.plan(
        candidates, budget=budget, complete=complete,
        use_pageindex=bool(complete),
    )
    keep = set(chosen["passage_ids"])

    # THE TEXT, for the chosen passages only. One indexed lookup by id, so the
    # bytes read are proportional to what the model will actually see rather
    # than to the size of the corpus.
    texts: dict[str, str] = {}
    if keep:
        texts = {
            str(r.id): (r.text or "")
            for r in scoped.session.execute(
                sqltext(
                    "SELECT id, text FROM helix_passages "
                    " WHERE org_id = helix_current_org() AND id = ANY(:ids)"
                ),
                {"ids": [uuid.UUID(p) for p in keep]},
            ).all()
        }
    docs = {str(r.id): (r.title or "") for r in rows}
    for pid in chosen["passage_ids"]:
        prof.passages.append(
            Passage(id=pid, text=texts.get(pid, ""), document=docs.get(pid, ""))
        )

    # Carried so the stage can report it. A corpus that did not fit is a fact
    # about the evidence the model saw, and the defect this replaced was that
    # nobody was ever told.
    prof.passage_plan = {k: v for k, v in chosen.items() if k != "passage_ids"}

    return prof
