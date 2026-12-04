"""Turn an accepted synthesis pack into concepts and edges.

`write_pack` gave the proposals an owner and a history. It did not give them a
**door**: every pack ever produced sat at `state='proposed'` because nothing
could move it, so a product could finish synthesis with nine entities and forty
rules and still show an empty business layer. Synthesis was the expensive half
of a two-half feature that only had one half.

This is the second half, and it is the only place in the pipeline that writes
business meaning into the graph. That is deliberate: the engine proposes and
writes nothing, a person accepts, and *acceptance* is the write. Standing rule 2
says extraction and reasoning emit candidates -- it does not say candidates may
never land, only that a machine may not land them by itself.

**Nothing here knows what domain it is reading.** The buckets, the verbs, the
entity names and the grounding all come out of the pack; `_BUCKETS` maps a
bucket to a registered node type and a path prefix, and that map is the whole of
the domain knowledge involved. A pack about shipping lands exactly the same way
as a pack about payroll.

Two rules the counts exist to enforce:

* **Nothing is dropped in silence.** Anything unwritable is counted with a
  reason and returned. A report saying "17 relationships, 3 skipped: verb not
  registered" is worth more than one saying "14 relationships".
* **Re-accepting is a no-op, not a duplicate.** `write_concept` already
  short-circuits on an unchanged content hash, so a second accept of the same
  generation writes nothing and says so.
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from sqlalchemy import text as sqltext

from ..graph.naming import concept_slug

from .. import ledger
from ..db.session import keep_going
from ..graph import repository

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession


def _slug(name: str) -> str:
    """One spelling, shared. See `graph/naming.concept_slug`.

    This docstring used to say "the same spelling `compile_stages` uses, so
    paths line up across stages" -- true, and it did not mention the ontology
    engine, which spelled it with a hyphen. Two writers, two identities for one
    concept. The rule now lives in one module so a third writer cannot repeat it.
    """
    return concept_slug(name)


#: bucket -> (node type key, path prefix, title field). The node type keys are
#: the builtin ones seeded per org; a pack naming a bucket that is not here is
#: reported as unknown rather than guessed at.
_BUCKETS: dict[str, tuple[str, str, str]] = {
    "entities": ("Entity", "entities", "name"),
    "metrics": ("Metric", "metrics", "name"),
    "glossary": ("Glossary Term", "glossary", "title"),
    "rules": ("Business Rule", "rules", "title"),
    "attributes": ("Attribute", "attributes", "title"),
}


def _body_for(bucket: str, item: dict[str, Any]) -> str:
    """A readable body. The frontmatter carries the machine-readable copy."""
    lines: list[str] = []
    text = item.get("definition") or item.get("means") or item.get("statement")
    if text:
        lines += [str(text), ""]

    if bucket == "entities":
        attrs = item.get("attributes") or []
        if attrs:
            lines.append("## Attributes")
            lines.append("")
            for a in attrs:
                maps = a.get("maps_to")
                role = a.get("semantic_role") or ""
                suffix = f" — `{maps}`" if maps else ""
                role_s = f" _({role})_" if role else ""
                lines.append(f"- **{a.get('name')}**{role_s}{suffix}")
            lines.append("")
        if item.get("tables"):
            lines += ["## Grounded in", "",
                      *[f"- `{t}`" for t in item["tables"]], ""]

    elif bucket == "metrics":
        for label, key in (("Measures", "measures"), ("Grain", "grain"),
                           ("Unit", "unit"), ("Numerator", "numerator"),
                           ("Denominator", "denominator")):
            if item.get(key):
                lines.append(f"- **{label}:** {item[key]}")
        if item.get("dimensions"):
            lines.append(f"- **Dimensions:** {', '.join(item['dimensions'])}")
        if item.get("missing"):
            lines += ["", "> Not computable from the sources connected today: "
                          + ", ".join(str(m) for m in item["missing"])]

    else:  # glossary terms and rules are quotations first
        if item.get("quote"):
            lines += [f"> {item['quote']}", ""]
        if item.get("condition"):
            lines += [f"**Condition.** {item['condition']}", ""]
        if item.get("document"):
            lines.append(f"Source: `{item['document']}`")

    return "\n".join(lines).strip()


def _frontmatter(bucket: str, item: dict[str, Any]) -> dict[str, Any]:
    """Everything the pack knew, minus the prose that became the body."""
    fm = {k: v for k, v in item.items()
          if k not in ("name", "title", "definition", "means", "statement")
          and v not in (None, "", [], {})}
    fm["proposed_by"] = "synthesis"
    return fm


def _ensure_verbs(
    scoped: TenantSession,
    relationships: list[dict[str, Any]],
    predicates: list[dict[str, Any]],
) -> tuple[int, int]:
    """Register every verb the relationships actually use.

    `write_edge` refuses an unregistered type -- correctly, because an unchecked
    verb is how a graph stops meaning anything. The engine proposes domain verbs
    precisely *because* the builtin twenty-five do not cover a domain, so
    accepting a pack has to accept its vocabulary or every domain relationship
    in it is unwritable by construction.

    **Driven by `relationships`, not by `predicates`, because on real packs the
    two buckets do not agree.** Measured on a nine-entity pack: thirteen verbs
    used, eleven proposed, and the intersection was EMPTY -- the engine wrote
    `assigned_to` into a relationship while proposing `employed_by` as the
    predicate for the same idea. Registering the proposed list alone therefore
    registered eleven verbs nothing referenced and left all thirteen real ones
    unregistered, which is how a pack lands nine entities and zero edges.

    A verb with a matching predicate spec gets its label, cardinality and
    inverse. One without is registered from what the relationship itself says,
    and counted separately so the divergence stays visible.
    """
    spec_for = {str(p.get("verb") or "").strip(): p for p in predicates or []}
    verbs: dict[str, dict[str, Any]] = {}
    for rel in relationships or []:
        verb = str(rel.get("verb") or "").strip()
        if verb and verb not in verbs:
            verbs[verb] = spec_for.get(verb) or {
                "verb": verb,
                "why": rel.get("why"),
                "from_type": "Entity", "to_type": "Entity",
            }

    added, unspecified = 0, 0
    for verb, p in verbs.items():
        if verb not in spec_for:
            unspecified += 1

        exists = scoped.session.execute(
            sqltext("SELECT 1 FROM helix_edge_type_registry "
                    " WHERE org_id = helix_current_org() AND key = :k"),
            {"k": verb},
        ).first()
        if exists:
            continue  # already known -- builtin, or a previous accept

        src = [p["from_type"]] if p.get("from_type") else None
        tgt = [p["to_type"]] if p.get("to_type") else None
        scoped.session.execute(
            sqltext(
                """
                INSERT INTO helix_edge_type_registry
                  (id, org_id, key, family, label, description, builtin,
                   allowed_source_types, allowed_target_types, cardinality,
                   inferable, propose_only, inverse_label, data_class)
                VALUES (:id, helix_current_org(), :k, :f, :l, :d, false,
                        CAST(:src AS jsonb), CAST(:tgt AS jsonb), :card,
                        false, false, :inv, 'operational_metadata')
                """
            ),
            {
                "id": uuid.uuid4(), "k": verb,
                "f": p.get("family") or "domain",
                "l": p.get("label") or verb.replace("_", " "),
                "d": p.get("why") or "Proposed by synthesis and accepted.",
                "src": json.dumps(src) if src else None,
                "tgt": json.dumps(tgt) if tgt else None,
                "card": p.get("cardinality"),
                "inv": p.get("inverse_label"),
            },
        )
        added += 1
    return added, unspecified


def accept_pack(
    scoped: TenantSession,
    *,
    lake_id: uuid.UUID,
    product_id: uuid.UUID,
    pack_id: uuid.UUID,
    actor: ledger.Actor,
) -> dict[str, Any]:
    """Land one proposed pack. Returns a report of what was written and skipped."""
    row = scoped.session.execute(
        sqltext(
            """
            SELECT id, pack, state, generation FROM helix_synthesis_packs
             WHERE id = :id AND product_id = :p AND org_id = helix_current_org()
            """
        ),
        {"id": pack_id, "p": product_id},
    ).mappings().first()

    if row is None:
        raise LookupError(f"no synthesis pack {pack_id} for this product")
    if row["state"] == "accepted":
        return {"already_accepted": True, "generation": row["generation"]}

    pack: dict[str, Any] = row["pack"] or {}
    report: dict[str, Any] = {
        "generation": row["generation"],
        "written": {}, "skipped": [], "edges": 0, "edge_types_added": 0,
    }

    # 1. THE VOCABULARY FIRST -- relationships cannot be written without it.
    added, unspecified = _ensure_verbs(
        scoped, pack.get("relationships") or [], pack.get("predicates") or [],
    )
    report["edge_types_added"] = added
    report["verbs_without_a_predicate"] = unspecified

    # 2. THE CONCEPTS. One pass per bucket, entity names remembered so the
    #    relationships in step 3 can resolve their endpoints.
    by_name: dict[str, uuid.UUID] = {}
    terms_by_name: dict[str, uuid.UUID] = {}
    # Every concept written, by path -- the citation pass below needs to find
    # a rule it has just created, and name is not unique across buckets.
    by_path: dict[str, uuid.UUID] = {}
    for bucket, (node_type, prefix, title_key) in _BUCKETS.items():
        items = pack.get(bucket) or []
        count = 0
        for item in items:
            title = str(item.get(title_key) or "").strip()
            if not title:
                report["skipped"].append(
                    {"kind": bucket, "what": "(untitled)", "why": "no name"})
                continue

            spec = repository.ConceptWrite(
                path=f"{prefix}/{_slug(title)}",
                node_type=node_type,
                title=title,
                description=(item.get("definition") or item.get("means")
                             or item.get("statement") or None),
                body_md=_body_for(bucket, item),
                frontmatter=_frontmatter(bucket, item),
                # ACTIVE, NOT DRAFT. Retrieval serves `lifecycle = 'active'`
                # only (`gateway/modes.py`), so a pack accepted as draft is
                # written, visible in the Atlas, and invisible to every
                # question asked of the product.
                #
                # Measured: accepting generation 3-7 left 932 draft concepts
                # against 18 active, and the Playground's retrieval for one
                # question fell from 119 sources to 8 -- the graph had grown
                # and what could be answered from it had shrunk.
                #
                # There is ONE approval in this product and it is the release
                # to UAT/Prod. A second, per-concept gate between accepting a
                # pack and serving it is not that gate; it is a draft state
                # with nothing that promotes it, which is how 932 concepts came
                # to sit where nothing would ever read them.
                lifecycle="active",
            )
            cid = None
            with keep_going(scoped, what=f"{bucket} {title}"):
                cid = repository.write_concept(
                    scoped, lake_id=lake_id, spec=spec, actor=actor,
                    product_id=product_id, via_autopilot=True,
                    reason=f"accepted synthesis generation {row['generation']}",
                    record_ledger=False,
                )
            if cid is None:
                report["skipped"].append(
                    {"kind": bucket, "what": title, "why": "write refused"})
                continue
            by_path[spec.path] = cid
            if bucket == "entities":
                by_name[title] = cid
            elif bucket == "glossary":
                # Remembered for step 4b. A term and the entity it names are
                # two concepts and were never joined; see there for why.
                terms_by_name[title] = cid
            count += 1
        report["written"][bucket] = count

    # 3. WHAT EACH RULE AND TERM CAME FROM.
    #
    # 714 passages were extracted and embedded, and not one edge pointed at a
    # Document concept. So "what does sick leave mean" answered -- retrieval
    # found the term by meaning -- while "which document governs this rule"
    # had no path through the graph at all. The evidence was in the pack the
    # whole time: every rule and glossary term carries the `document` it was
    # quoted from and the `passage_id` of the sentence.
    #
    # `grounded_in` already allows a Document as its target. Nothing wrote it.
    documents = {
        str(r.title): r.id
        for r in scoped.session.execute(
            sqltext(
                """
                SELECT c.id, c.title FROM helix_concepts c
                  JOIN helix_node_type_registry nt ON nt.id = c.node_type_id
                 WHERE c.lake_id = :lake AND c.recorded_to IS NULL
                   -- EITHER TYPE, and that is a workaround with a reason.
                   --
                   -- A policy file SHOULD be a Document. On this estate the
                   -- compile filed six of them -- .pdf, .docx, .xlsx -- as
                   -- `Source Table` instead, so a `Document`-only lookup found
                   -- nothing and every citation was skipped while the rules
                   -- quoting those files landed fine. `grounded_in` accepts
                   -- both types, so a citation still points at whatever
                   -- concept represents that file.
                   --
                   -- The mis-typing is a separate defect and is NOT fixed
                   -- here; citations should not stay broken while it is.
                   AND nt.key IN ('Document', 'Source Table')
                   -- The overlay: documents may sit in the lake's shared layer
                   -- and a product reads over it.
                   AND (c.product_id = :pid OR c.product_id IS NULL)
                 ORDER BY (nt.key = 'Document') DESC,
                          (c.product_id IS NOT NULL) DESC
                """
            ),
            {"lake": lake_id, "pid": product_id},
        ).all()
    }

    cited = 0
    # ATTRIBUTES CITE THEIR SOURCE TOO. They are extracted from a passage under
    # the same verbatim-quote contract as a rule, so the citation edge is owed
    # for the same reason — an attribute nobody can trace back is a value set
    # somebody has to take on trust.
    for bucket in ("glossary", "rules", "attributes"):
        for item in pack.get(bucket) or []:
            title = str(item.get("title") or "").strip()
            doc = str(item.get("document") or "").strip()
            src_id = by_path.get(f"{_BUCKETS[bucket][1]}/{_slug(title)}")
            doc_id = documents.get(doc)
            if not (src_id and doc_id):
                continue
            sp = scoped.session.begin_nested()
            try:
                repository.write_edge(
                    scoped, lake_id=lake_id, from_id=src_id, to_id=doc_id,
                    edge_type="grounded_in", actor=actor, product_id=product_id,
                    provenance="inferred",
                    inferred_by_rule="synthesis:document_citation",
                    # The passage is the sentence a reader can go and check.
                    # Without it the edge says "this came from that file",
                    # which is a citation nobody can follow.
                    properties={
                        "passage_id": item.get("passage_id"),
                        "quote": item.get("quote"),
                        "document": doc,
                    },
                    record_ledger=False,
                )
                sp.commit()
                cited += 1
            except Exception as exc:  # noqa: BLE001 -- recorded, never hidden
                if sp.is_active:
                    sp.rollback()
                else:
                    scoped.session.rollback()
                scoped.renew_context()
                report["skipped"].append({
                    "kind": "citation", "what": f"{title} -> {doc}",
                    "why": f"{type(exc).__name__}: {str(exc).splitlines()[0][:120]}",
                })
    report["citations"] = cited

    # EVERY CURRENT CONCEPT THAT CAN BE A RELATIONSHIP ENDPOINT.
    #
    # Step 4 resolved endpoints from `by_name`, which holds ENTITIES written by
    # THIS pack -- so a relationship naming anything else was dropped as
    # "endpoint not among the accepted entities" however true it was.
    #
    # Measured: `Rating Descriptors and Evidence Standards owned_by Talent and
    # Performance Council` was refused every generation, because the standard
    # is a GLOSSARY TERM (a document defines it) while the Council is an
    # Entity. The concept ended with 93 edges, every one of them `grounded_in`
    # a document, and not one saying who owns it -- so a question that reached
    # the standard could not walk to the Council, let alone to the Executive
    # Committee beyond it.
    #
    # A glossary term is a legitimate end of a relationship. `same_as` (below)
    # joins a term to the entity of the same name, so resolving to either lands
    # in one connected neighbourhood.
    current = {"Glossary Term": {}, "Entity": {}}
    for kind, title, cid in scoped.session.execute(
        sqltext(
            """
            SELECT nt.key, c.title, c.id
              FROM helix_concepts c
              JOIN helix_node_type_registry nt ON nt.id = c.node_type_id
             WHERE c.org_id = helix_current_org()
               AND c.product_id = :p
               AND c.recorded_to IS NULL
               AND nt.key IN ('Glossary Term', 'Entity')
            """
        ),
        {"p": product_id},
    ).all():
        current.setdefault(str(kind), {})[str(title)] = cid


    def _endpoint(name: str | None) -> uuid.UUID | None:
        """This pack's entities first, then any current Entity, then a term."""
        key = str(name or "")
        return (by_name.get(key)
                or current.get("Entity", {}).get(key)
                or current.get("Glossary Term", {}).get(key))

    # 4. THE RELATIONSHIPS. A verb that still will not resolve is counted, not
    #    swallowed -- that count is the difference between "the model is thin"
    #    and "the model is thin and nobody said why".
    for rel in pack.get("relationships") or []:
        src, tgt = _endpoint(rel.get("from")), _endpoint(rel.get("to"))
        verb = str(rel.get("verb") or "").strip()
        if not (src and tgt and verb):
            report["skipped"].append({
                "kind": "relationship",
                "what": f"{rel.get('from')} -{verb}-> {rel.get('to')}",
                "why": "endpoint is not a concept in this product"
                       if verb else "no verb",
            })
            continue
        # A SAVEPOINT, not a bare try. `write_edge` refusing an edge raises,
        # and on PostgreSQL a raised statement aborts the WHOLE transaction --
        # so catching the Python exception and carrying on writes nothing more
        # and still reports success. An earlier draft did exactly that and then
        # failed on the closing UPDATE with the real error long out of sight.
        #
        # Hand-rolled rather than `keep_going` for one reason: the reason a
        # relationship was refused has to reach the report. `keep_going`
        # swallows the exception and logs it, which left this function
        # *inventing* a reason -- it reported "refused by the edge vocabulary"
        # for edges whose verb was registered and whose real problem was a
        # constraint two layers down. A fabricated reason is worse than none.
        sp = scoped.session.begin_nested()
        try:
            repository.write_edge(
                scoped, lake_id=lake_id, from_id=src, to_id=tgt,
                edge_type=verb, actor=actor, product_id=product_id,
                # The CHECK allows human/inferred/reconciled/imported/mined --
                # `machine` is not a value and cost every edge in an earlier
                # run. And an inferred edge must NAME what inferred it
                # (`ck_helix_edges_inference_names_its_rule`), which is a fair
                # demand: an inference nobody can trace is a guess with a
                # timestamp. The pack records how it knew, so say that.
                provenance="inferred",
                inferred_by_rule=f"synthesis:{rel.get('evidence') or 'proposed'}",
                properties={k: v for k, v in rel.items()
                            if k in ("via", "why", "evidence")},
                record_ledger=False,
            )
            sp.commit()
            report["edges"] += 1
        except Exception as exc:  # noqa: BLE001 -- recorded, never hidden
            if sp.is_active:
                sp.rollback()
            else:
                scoped.session.rollback()
            scoped.renew_context()
            report["skipped"].append({
                "kind": "relationship",
                "what": f"{rel.get('from')} -{verb}-> {rel.get('to')}",
                "why": f"{type(exc).__name__}: {str(exc).splitlines()[0][:160]}",
            })

    # 4b. A TERM AND THE ENTITY IT NAMES ARE THE SAME SUBJECT. JOIN THEM.
    #
    # The engine writes `Talent and Performance Council` twice -- once as a
    # Glossary Term, because a document defines it, and once as an Entity,
    # because it takes part in relationships -- and nothing joined the two.
    # They are separate nodes with separate neighbourhoods, and which one a
    # question reaches decides what can be answered from it.
    #
    # Measured, end to end. Asked "who is ultimately accountable for the rating
    # descriptors", retrieval matched the GLOSSARY term (it carries the
    # definition, so it wins on meaning) and answered "the Talent and
    # Performance Council" -- correct, and one hop short. The second hop,
    # `reports_through -> Executive Committee`, hangs off the ENTITY, and no
    # path led from the term to it. Nine sources retrieved, the right answer
    # unreachable, and nothing anywhere reporting a gap.
    #
    # This is the modelling half of the defect whose query-time half was
    # already worked around in `gateway/hybrid.py` -- the catalogue card that
    # named a table's entity so a planner could pick it. That fix taught ONE
    # consumer to bridge the split. This removes the split.
    #
    # `same_as` is the platform's own builtin and its allow-lists are NULL --
    # any node type to any node type -- so it needs no new vocabulary and no
    # approval. Matching is on the exact title the engine itself minted both
    # rows from, not a fuzzy comparison: two concepts the pack named
    # identically are the same subject, and anything looser would merge a term
    # with an entity that merely resembles it.
    # RESOLVED ON BOTH SIDES, ACROSS THE WHOLE PRODUCT.
    #
    # Matching only what THIS generation wrote repairs a split created in one
    # run and leaves every older one standing -- and older is the normal case,
    # because the two rows are minted generations apart: a term arrives when a
    # document defines it, the entity later, when something relates to it.
    #
    # Both sides therefore come from the database, not from this pack's maps.
    # Fixing only the entity side was measured and was not enough: a pack
    # carrying the Council as an Entity still joined nothing, because its
    # Glossary Term had been written two generations earlier and so was absent
    # from `terms_by_name`.
    # Already-linked pairs, so a re-accept does not attempt the same edge every
    # generation and fill `skipped` with duplicate-key noise.
    linked = {
        (a, b) for a, b in scoped.session.execute(
            sqltext(
                """
                SELECT e.from_concept_id, e.to_concept_id
                  FROM helix_edges e
                 WHERE e.org_id = helix_current_org()
                   AND e.product_id = :p
                   AND e.inferred_by_rule = 'synthesis:term_names_entity'
                """
            ),
            {"p": product_id},
        ).all()
    }

    joined = 0
    for title, term_id in current.get("Glossary Term", {}).items():
        entity_id = current.get("Entity", {}).get(title)
        if entity_id is None or entity_id == term_id:
            continue
        if (term_id, entity_id) in linked:
            continue
        sp = scoped.session.begin_nested()
        try:
            repository.write_edge(
                scoped, lake_id=lake_id, from_id=term_id, to_id=entity_id,
                edge_type="same_as", actor=actor, product_id=product_id,
                provenance="inferred",
                inferred_by_rule="synthesis:term_names_entity",
                properties={"why": "a glossary term and an entity the pack "
                                   "named identically are one subject"},
                record_ledger=False,
            )
            sp.commit()
            joined += 1
            report["edges"] += 1
        except Exception as exc:  # noqa: BLE001 -- recorded, never hidden
            if sp.is_active:
                sp.rollback()
            else:
                scoped.session.rollback()
            scoped.renew_context()
            report["skipped"].append({
                "kind": "term_entity_link", "what": title,
                "why": f"{type(exc).__name__}: {str(exc).splitlines()[0][:160]}",
            })
    report["terms_joined_to_entities"] = joined


    # 5. INDEX WHAT WAS JUST WRITTEN.
    #
    # Indexing lives at the end of Generate, which indexes what GENERATE
    # produced -- the source tables and documents. Everything accepted here is
    # newer than that run, so on a real product 64 business concepts (40 rules,
    # 10 glossary terms, 9 entities, 5 metrics) sat with zero embeddings while
    # the 15 technical ones were fully indexed.
    #
    # The effect is quiet rather than broken: concepts still carry
    # `search_tsv`, so lexical retrieval finds them and an answer can still
    # cite a glossary term. What is missing is the SEMANTIC half -- a question
    # that does not share words with a rule will not reach it. The meaning
    # layer being the least searchable part of a meaning product is not a
    # trade-off anyone chose.
    #
    # Bounded and non-fatal: a failed embed must not lose an accepted pack.
    # The concepts are written and the decision is recorded; an unindexed
    # concept is degraded, an unaccepted one is gone.
    # REPORTED WHETHER IT WORKED OR NOT. `keep_going` is right — a failed embed
    # must not lose an accepted pack — but it used to leave `indexed` absent,
    # and an absent key reads to every caller as zero embedded rather than as
    # "this did not run". The reference product ended up with 316 unembedded
    # concepts and nothing anywhere recording that the index had been skipped;
    # semantic retrieval and reconciliation's meaning matcher were both silently
    # unreachable, and the pack said `accepted`.
    report["indexed"] = 0
    report["indexed_ok"] = False
    with keep_going(scoped, what="indexing accepted concepts"):
        from ..graph import embedding_job  # noqa: PLC0415

        indexed = embedding_job.run(
            scoped, lake_id=lake_id, product_id=product_id, limit=2000,
        )
        report["indexed"] = getattr(indexed, "embedded", 0) or 0
        report["indexed_ok"] = bool(getattr(indexed, "ok", False))
        if getattr(indexed, "remediation", None):
            report["index_remediation"] = str(indexed.remediation)[:400]

    # 6. THE PACK IS NOW OWNED.
    scoped.session.execute(
        sqltext(
            """
            UPDATE helix_synthesis_packs
               SET state = 'accepted', reviewed_by = :by, reviewed_at = :at
             WHERE id = :id AND org_id = helix_current_org()
            """
        ),
        {"id": pack_id, "by": actor.actor_id, "at": datetime.now(timezone.utc)},
    )

    # One ledger entry for the operation, because every write above passed
    # `record_ledger=False`. The chain is what makes the ledger evidence.
    ledger.write(
        scoped, event_type="synthesis.accepted", actor=actor,
        subject_kind="synthesis_pack", subject_id=pack_id, lake_id=lake_id,
        payload={"product_id": str(product_id), **report},
    )
    return report
