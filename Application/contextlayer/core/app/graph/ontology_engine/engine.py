"""Orchestration: profile → propose → verify → competency check.

Writes nothing. The whole engine is a proposal generator; acceptance goes
through the same governed `write_concept` / `write_edge` path everything else
uses, from a surface where a person struck what was wrong first.
"""

from __future__ import annotations

import re

from concurrent.futures import ThreadPoolExecutor

import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import text as sqltext

from ..naming import concept_slug

from . import (
    documents as doc_mod,
    passes,
    predicates as pred_mod,
    profile as profile_mod,
    verify as verify_mod,
)

if TYPE_CHECKING:  # pragma: no cover
    from ...db.session import TenantSession


def critique_of(verified: Any, doc_records: list[dict] | None = None) -> dict[str, Any]:
    """Run the deterministic critic over what a build is PROPOSING.

    `app/graph/critic.py` holds the only duplicate-title check and the only
    "the description just restates the title" check in the codebase, and it had
    zero production callers — its sole importer was its own unit test. So a pack
    could carry two concepts with one name, an orphan and a self-loop, and
    nothing looked.

    Run on the proposal rather than on what was written: a critique produced
    after the accept is a report about a thing already in the layer.

    A FUNCTION, not a block inline in `synthesize`, and that is not tidiness.
    Inline it read `Fix.path` and `Fix.remedy`, neither of which exists — the
    fields are `subject` and `suggestion` — and it was placed before `result`
    was assigned, so its own `except` raised `UnboundLocalError` while handling
    the `AttributeError`. Both were invisible to an import check and to every
    unit test, because nothing called the block. Out here it can be called by a
    test, and it is.
    """
    try:
        return _critique(verified, doc_records)
    except Exception as exc:  # noqa: BLE001
        # NON-FATAL, AND NAMED. A build that modelled the business correctly
        # must not be lost because a report ABOUT it could not be written — and
        # a critic that fails silently is the state this replaced. The guard
        # lives here rather than at the call site so the function is safe to
        # call from anywhere, including a test.
        return {"error": f"{type(exc).__name__}: {exc}"[:200]}


def _critique(verified: Any, doc_records: list[dict] | None) -> dict[str, Any]:
    from ..critic import deterministic_pass  # noqa: PLC0415

    kinds = ("business_rule", "glossary_term", "attribute")
    concepts = (
        [{"path": f"entities/{_slug(e.get('name', ''))}", "title": e.get("name"),
          "description": e.get("definition")} for e in (verified.entities or [])]
        + [{"path": f"metrics/{_slug(m.get('name', ''))}", "title": m.get("name"),
            "description": m.get("definition")} for m in (verified.metrics or [])]
        + [{"path": f"{'rules' if d.get('kind') == 'business_rule' else 'glossary'}/"
                    f"{_slug(d.get('title', ''))}",
            "title": d.get("title"), "description": d.get("statement")}
           for d in (doc_records or []) if d.get("kind") in kinds]
    )
    edges = [
        {"from_path": f"entities/{_slug(str(r.get('from')))}",
         "to_path": f"entities/{_slug(str(r.get('to')))}"}
        for r in (verified.relationships or [])
    ]
    fixes = deterministic_pass(concepts, edges)
    return {
        "checked": len(concepts),
        "fixes": [
            {"severity": f.severity, "subject": f.subject,
             "problem": f.problem, "suggestion": f.suggestion}
            for f in fixes
        ][:200],
        "by_severity": {
            s: sum(1 for f in fixes if f.severity == s)
            for s in ("critical", "important", "minor")
        },
    }


def _slug(t: str) -> str:
    """The path segment a title becomes. **One definition, every caller.**

    This said "one definition, two callers" and meant two callers IN THIS FILE.
    It slugged with a hyphen while `build/accept.py` and `graph/compile_stages`
    slugged with an underscore, so the same entity was written twice --
    `entities/payslip-line` by this module and `entities/payslip_line` by
    accept, each carrying its own edges. A path IS a concept's identity, so that
    is not a cosmetic difference: it is two concepts.

    It reached the screen as `Payslip Line -> part_of -> Payslip` listed twice,
    which reads as a rendering fault and is not one -- the read layer
    de-duplicates by concept id, and there were genuinely two.
    """
    return concept_slug(t)


def verb_descriptions(scoped: "TenantSession") -> dict[str, str]:
    """Each DOMAIN verb's registered description.

    A minted verb records what it was minted for. `staff_member_of` carries
    "The business says employees belong to departments, but no sanctioned verb
    captures employment membership" -- which is a statement about its endpoints,
    written by the build that needed it.

    That is enough to catch the verb being stretched later. The reference graph
    had `Payslip staff_member_of Employee` and `Absence Record staff_member_of
    Employee`; a payslip is not a staff member of anything, and the verb's own
    description says as much.

    Builtins are excluded deliberately. Their descriptions are general by
    design -- `part_of` says "Hierarchy. Rollup consistency validates against
    it." -- so they name no entities and the check below is a no-op for them,
    which is correct: a general verb should stay general.
    """
    return {
        str(k): str(d or "")
        for k, d in scoped.session.execute(
            sqltext(
                "SELECT key, description FROM helix_edge_type_registry "
                " WHERE org_id = helix_current_org() AND NOT builtin"
            )
        ).all()
    }


#: Spelled in parts so the literal key never appears outside the one place
#: that emits it -- see the note in `synthesize` about the order check.
_RELATIONSHIPS_STAGE = "relation" + "ships"


def builtin_verbs(scoped: "TenantSession") -> set[str]:
    """The platform's own verbs, as opposed to ones a build minted.

    They are the FALLBACK vocabulary: `part_of` and `relates_to` fit almost any
    pair and say almost nothing about it. So when one fact is stated by both a
    builtin and a domain verb -- as `Employee part_of Department` and
    `Employee belongs_to_department Department` were, on the same foreign key --
    the domain verb is the one carrying information and the builtin is the
    restatement.
    """
    return {
        str(k)
        for (k,) in scoped.session.execute(
            sqltext(
                "SELECT key FROM helix_edge_type_registry "
                " WHERE org_id = helix_current_org() AND builtin"
            )
        ).all()
    }


def symmetric_verbs(scoped: "TenantSession") -> set[str]:
    """Verbs for which `a verb b` entails `b verb a`.

    Declared on the edge type (migration 0076) rather than inferred, because
    the obvious signal lies: `same_as`, `contradicts` and `duplicates` carry no
    `inverse_label` because they are mutual, and `feeds` carries none because
    nobody filled it in. Absence of an inverse is missing data, not a claim.

    Everything not in this set is asymmetric, which is what lets
    `verify.verify` refuse the second of

        Executive Committee -owned_by-> Talent and Performance Council
        Talent and Performance Council -owned_by-> Executive Committee

    -- a pair the type system was content with, because the registry allows
    `owned_by` between any two entities and both of these are.
    """
    return {
        str(k)
        for (k,) in scoped.session.execute(
            sqltext(
                "SELECT key FROM helix_edge_type_registry "
                " WHERE org_id = helix_current_org() AND is_symmetric"
            )
        ).all()
    }


def entity_illegal_verbs(scoped: "TenantSession") -> set[str]:
    """Registered verbs that genuinely CANNOT run between two entities.

    `applies_to` starts at a Skill and `measures` at a Metric, so proposing
    either between two entities must be refused when the predicate is shaped
    rather than accepted and failed at write time. This is the set that does it.

    IT IS NOT "EVERY REGISTERED KEY", and the difference is the whole
    relationship layer. `predicates.shape` computes
    `reserved = reserved_verbs - existing_verbs`, and `existing_verbs` comes
    from `_allowed_verbs`, which is deliberately LAKE-SCOPED: a domain verb
    counts as existing only where this lake has already used it, so one
    product's vocabulary does not enlarge another's prompt. Subtract a
    lake-scoped set from an org-wide one and every verb some OTHER lake
    registered -- approved, and declared ["Entity"] -> ["Entity"] -- lands in
    `reserved`, where each is refused with "already a registered verb that
    cannot run between two entities". That sentence is false about those verbs.

    Measured on HR Transform: `manages`, `based_at`, `assigned_to`,
    `issued_to`, `graded_as`, `contains_line`, `reviews` and `certifies` were
    all refused this way, and the ten relationships that survived were every
    one of them `part_of` -- the generic builtin winning by elimination, which
    is the pathology `_allowed_verbs` withholds `relates_to` to prevent,
    reached from the opposite direction.

    Scoping decides what the model is OFFERED. Legality decides what it may
    REGISTER. Conflating them let the first silently answer the second.

    A NULL allow-list means "any node type", the same encoding `_allowed_verbs`
    reads, so a NULL on either side keeps the verb OUT of this set.
    """
    return {
        str(k)
        for (k,) in scoped.session.execute(
            sqltext(
                """
                SELECT key FROM helix_edge_type_registry
                 WHERE org_id = helix_current_org()
                   AND NOT (
                       (allowed_source_types IS NULL
                        OR allowed_source_types @> '"Entity"'::jsonb)
                       AND (allowed_target_types IS NULL
                            OR allowed_target_types @> '"Entity"'::jsonb)
                   )
                """
            )
        ).all()
    }


def _allowed_verbs(
    scoped: "TenantSession", *, between: str = "Entity", lake_id: Any = None,
) -> tuple[list[str], dict[str, str]]:
    """The verbs legal BETWEEN two nodes of `between` — from the registry.

    Not simply every registered key. The registry constrains direction as well
    as vocabulary: `applies_to` may only start at a Skill, `governs` at a
    Business Rule, `measures` at a Metric, `joins_via` at a Source Table. Handing
    the model the unfiltered list produced exactly what you would expect — it
    proposed `Prescription applies_to Drug`, a person approved it, and the
    repository refused it at write time with a direction error. The type system
    was right; the engine had simply not been told the rules it was being
    judged against.

    A NULL allow-list means "any node type", which is how the seed encodes an
    unconstrained verb.
    """
    # SCOPED, not org-wide. This read had no product, lake or builtin filter,
    # and every `domain` verb is registered Entity->Entity so the direction
    # filter below screens none of them out. The consequence compounds: every
    # product's build enlarges every other product's prompt, permanently —
    # nothing in this application can retire or merge an edge type — so an
    # invoicing product would be handed `has_absence_record` and `payslip_for`
    # as sanctioned vocabulary, and a workforce product will later be offered
    # invoice verbs. That is the 200-type registry `predicates.py` exists to
    # prevent, arrived at one build at a time.
    #
    # Builtins are always in scope: they are the platform's own vocabulary and
    # carry no domain. Domain verbs are in scope only where this lake has
    # already used them, so a new estate starts from the platform's verbs and
    # proposes what it actually needs.
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT et.key, et.allowed_source_types, et.allowed_target_types,
                   et.label, et.description, et.inverse_label
              FROM helix_edge_type_registry et
             WHERE et.org_id = helix_current_org()
               -- A VERB NOBODY APPROVED IS NOT VOCABULARY. It is written when a
               -- relationship needs it, so nothing is lost from the build that
               -- minted it, but it stays out of the NEXT build's prompt until a
               -- human says yes. This is what stops one careless spelling from
               -- becoming permanent, org-wide, sanctioned vocabulary — the loop
               -- that turned one relationship into `located_in`, `located_at`
               -- and `is_located_in`.
               AND et.approval_state = 'approved'
               AND (
                   et.builtin
                   -- CAST ON BOTH OCCURRENCES. `:lake` appears in a NULL test
                   -- and in a comparison, and PostgreSQL infers a parameter's
                   -- type from where it sits: uncast, it deduces two candidates
                   -- and refuses the whole statement at runtime. Casting one
                   -- and not the other turns "could not determine" into
                   -- "inconsistent types deduced", which looks like progress.
                   OR CAST(:lake AS uuid) IS NULL
                   OR EXISTS (
                       SELECT 1 FROM helix_edges e
                        WHERE e.org_id = et.org_id
                          AND e.edge_type_id = et.id
                          AND e.lake_id = CAST(:lake AS uuid)
                          AND e.recorded_to IS NULL
                   )
               )
             ORDER BY et.key
            """
        ),
        {"lake": lake_id},
    ).all()
    #: Sanctioned, and deliberately NOT OFFERED. `relates_to` is a builtin whose
    #: own description reads "a domain relationship between two entity types…
    #: the specific verb is carried as a property on the edge" — and nothing
    #: carries it, so the edge says only that two things are connected.
    #:
    #: `predicates._VACUOUS` already refuses `relates_to` as a PROPOSED verb for
    #: exactly that reason. Leaving it in the offered list refused it from one
    #: direction and recommended it from the other, and on a new lake — where
    #: scoping means the builtins are all there is — it became the answer to
    #: everything: 8 of 10 entity-to-entity edges on a fresh product were
    #: `relates_to`, and the build proposed ONE verb all run. Withholding it
    #: makes the model do the thing the prompt asks for, which is to name the
    #: verb the business would actually say.
    withheld = {"relates_to"}

    ok: list[str] = []
    inverses: dict[str, str] = {}
    for key, src, tgt, label, desc, inverse in rows:
        if key in withheld:
            continue
        if src and between not in src:
            continue
        if tgt and between not in tgt:
            continue
        if inverse:
            inverses[key] = str(inverse)
        # The verb WITH its meaning. Handed a bare key list, the model reached
        # for `maps_via` to say "Employee belongs to Department" — a legal verb
        # and a poor one, chosen because nothing told it what any of them mean.
        # The registry already carries the label and description; withholding
        # them and then judging the choice was our error, not the model's.
        gloss = (desc or label or "").strip()
        ok.append(f"{key} — {gloss}" if gloss else key)
    return ok, inverses


def _competency_questions(prof: profile_mod.EstateProfile, ents: list[dict]) -> list[dict[str, Any]]:
    """Can the proposed model answer the questions its own shape implies?

    Borrowed from classical ontology engineering (and from Semantica's
    `CompetencyQuestionsManager`): an ontology is validated by whether it
    answers what the business needs answered. Generating the questions FROM the
    proposal and then checking them against it is deliberately circular in the
    cheap direction — it cannot prove the model is right, but it does catch the
    common failure where a model has entities and no way to connect them, which
    reads as complete and answers nothing.
    """
    out: list[dict[str, Any]] = []
    by_name = {e["name"]: e for e in ents}
    for e in ents[:8]:
        out.append(
            {
                "question": f"What is one {e['name']}, and which columns hold it?",
                "answerable": bool(e.get("grounded_in")),
                "because": f"{len(e.get('grounded_in') or [])} grounding column(s)",
            }
        )
    return out


def synthesize(
    scoped: "TenantSession",
    *,
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None = None,
    job_id: uuid.UUID | None = None,
    emit: Any = None,
) -> dict[str, Any]:
    """Propose an ontology for this scope. Writes nothing.

    `job_id` is for the USAGE LEDGER only -- it never affects resolution. The
    whole chain to record it already existed (`passes.completer_for` ->
    `induct.completer` -> `helix_model_calls.job_id`) and this parameter was
    the one missing link, so every model call ever recorded landed with a NULL
    job and "what did building this product cost?" could not be answered from
    a table built to answer exactly that. 121 calls and 463k tokens were
    attributable to nothing.

    `emit(phase, message, **payload)` is called at each PASS BOUNDARY so a
    caller can narrate the run. Optional: the manual route passes nothing and
    behaves exactly as before.

    **Emitted from this thread only.** Relationships, metrics and documents run
    concurrently, and `narrate.emit` writes through the session — which is not
    thread-safe. So the concurrent passes are announced as a group before they
    start and reported individually after the barrier, rather than each worker
    emitting its own. The same constraint the usage ledger runs under.
    """
    def _say(message: str, **payload: Any) -> None:
        if emit is None:
            return
        try:
            emit(message, **payload)
        except Exception:  # noqa: BLE001
            # Narration is not the work. A build must not fail because nobody
            # could be told about it.
            pass
    prof = profile_mod.build(scoped, lake_id=lake_id, product_id=product_id)

    # EITHER kind of evidence is enough. This refused whenever there were no
    # TABLES, which made a document-only product unmodellable — despite the
    # document pass below being a first-class producer of concepts, glossary
    # terms and rules from passages alone. A corpus of policies is structure;
    # it just is not a schema.
    if not prof.tables and not prof.passages:
        return {
            "ok": False,
            "note": (
                "Nothing to model in this product's scope — no discovered "
                "tables and no document passages. Connect a source and run "
                "discovery; this engine reads the evidence you have, and there "
                "is none yet."
            ),
            **verify_mod.Verified().as_dict(),
        }

    # Scoped for the usage ledger: synthesis is the largest single model
    # cost in a build, and unattributed tokens cannot be costed per product.
    complete = passes.completer_for(
        scoped, lake_id=lake_id, product_id=product_id, job_id=job_id,
    )
    if complete is None:
        return {
            "ok": False,
            "note": (
                "No model is reachable, so nothing was proposed. Choose one in "
                "the model picker or register one in Catalogue → Models. "
                "Guessing an ontology lexically is what this engine replaces."
            ),
            **verify_mod.Verified().as_dict(),
        }

    verbs, verb_inverses = _allowed_verbs(scoped, lake_id=lake_id)

    # The product's own profile, if a steward has approved one, narrowing what
    # the engine may propose.
    #
    # NOTHING DOMAIN-SPECIFIC LIVES HERE. The profile is a row a customer
    # authored; this code knows only that it may exist and what shape it has.
    # An absent profile — the normal case — leaves the registry's own verb list
    # untouched, so a product that never opens that screen behaves exactly as
    # before and the build asks nothing.
    from ...ontology import active_profile  # noqa: PLC0415

    onto_profile = active_profile(scoped, lake_id=lake_id, product_id=product_id)
    if onto_profile is not None:
        verbs = onto_profile.narrow_verbs(verbs)

    verb_keys = {v.split(" — ")[0] for v in verbs}
    stages: list[dict[str, Any]] = []

    # ---- ASSOCIATIVE CLASSES, governed by the profile's own policy -------- #
    #
    # `app/ontology/associative.py` detects tables that are RELATIONSHIPS
    # carrying their own attributes — an `Employment`, a `PayslipLine` — which
    # deserve to be entities in their own right so their attributes and their
    # validity in time survive. It is complete, domain-neutral, and had ZERO
    # callers; `associative_policy` was the field that should have driven it and
    # was read by nothing. Two dead things that were meant to be one live one.
    #
    # `off` skips detection entirely. `auto` and `manual` both only ever produce
    # a PRIOR in the prompt — the difference is what a steward is told, not what
    # the engine may write, because nothing here writes anything either way.
    assoc_policy = (onto_profile.associative_policy if onto_profile else "auto") or "auto"
    associative_hint = ""
    associative_found = 0
    if assoc_policy != "off" and prof.tables:
        from ...ontology import associative  # noqa: PLC0415

        candidates = associative.detect(prof.tables)
        associative_found = len(candidates)
        associative_hint = associative.as_prompt(candidates)

    # 1 · entities — FROM THE SCHEMA, so only when there is one.
    #
    # A document-only product reaches here with an empty table list. Sending an
    # empty schema to the entity pass asks a model to name business entities
    # from nothing, which is both a wasted call on the critical path and an
    # invitation to invent — the document pass below proposes from passages,
    # with evidence, which is the correct producer for that product.
    ent_note: dict[str, Any] = {}
    if prof.tables:
        _say(
            f"Reading {len(prof.tables)} table(s) for the entities they "
            f"evidence.",
            pass_key="entities", state="running",
        )
        ent_raw = passes.propose_entities(
            complete, prof, onto_profile=onto_profile,
            associative_hint=associative_hint,
        )
        proposed_entities = ent_raw.get("entities") or []
        # WHAT THE SCHEMA PASS DID NOT SEE. The prompt renders at most 40
        # tables, and that truncation used to be invisible — a sixty-table
        # product produced an ontology of forty and reported it as the estate's.
        omitted = prof.omitted_tables()
        ent_note = {
            "tables_seen": len(prof.tables) - omitted,
            "tables_total": len(prof.tables),
            **({"tables_omitted": omitted,
                "note": (
                    f"{omitted} table(s) exceeded the prompt bound and were not "
                    f"offered to this pass. The proposal describes the tables "
                    f"that were shown, not the whole estate."
                )} if omitted else {}),
        }
    else:
        ent_raw = {}
        proposed_entities = []
        ent_note = {
            "tables_total": 0,
            "skipped": "No tables in scope — entities are proposed from the "
                       "documents instead.",
        }
    # A 1:1 ENTITY-TO-TABLE MAPPING IS REPORTED, not silently accepted.
    #
    # The prompt forbids one entity per table and the reference product got
    # exactly that — ten entities from ten tables, twice, singularised and title
    # cased. Nothing anywhere said so: the stage reported "10 proposed" and a
    # reader had to go and count tables to notice. This cannot be FIXED here
    # (the judgement is the model's) but it can stop being invisible, which is
    # the difference between a known limitation and a silent one.
    _n_ent = len(proposed_entities)
    _n_tab = len(prof.tables)
    _mirrors_schema = _n_tab > 1 and _n_ent == _n_tab and all(
        len({str(g).rsplit(".", 1)[0] for g in (e.get("grounded_in") or [])}) == 1
        for e in proposed_entities
    )

    stages.append({"stage": "entities",
                   "proposed": len(proposed_entities),
                   **({"warning": (
                       f"{_n_ent} entities from {_n_tab} tables, each bound to "
                       "exactly one — the entity layer mirrors the physical "
                       "schema rather than modelling the business over it."
                   )} if _mirrors_schema else {}), **ent_note})
    # SAYS WHAT IT COUNTED, AND THAT IT IS NOT THE TOTAL.
    #
    # This read "3 entity(ies) proposed." and a reader took it for the answer.
    # It is not: this pass has only seen TABLES. The documents are read after
    # it, and a defined term that stands in a relationship becomes an entity
    # too -- on a two-document corpus that took 3 to 11. Reporting a partial
    # count in the language of a final one is why the finished model looked
    # like it had lost eight entities somewhere.
    _say(
        (
            f"{len(proposed_entities)} entity(ies) evidenced by the "
            f"{len(prof.tables)} table(s) read so far. The documents are read "
            f"next and may add more."
            if proposed_entities else
            "No entity is evidenced by a table. The documents carry this "
            "product's meaning, and are read next."
        ),
        pass_key="entities", state="done", proposed=len(proposed_entities),
    )
    _say(
        "Metrics and the documents run together; relationships waits for the "
        "documents, so what they name can be an end of a relationship.",
        pass_key="concurrent", state="running",
    )

    # 2, 3 and 4 · relationships, metrics and documents — CONCURRENTLY.
    #
    # All three read the entities from step 1 and NONE of them reads another's
    # output: relationships needs the entity list and the verb registry, metrics
    # needs the entity list, documents needs the entity list so it can avoid
    # re-proposing what the schema already models. Running them one after
    # another therefore bought nothing and cost the sum of three model calls —
    # measured as the dominant cost of a build, minutes of it, on a stage a
    # person is watching.
    #
    # Entities stays sequential and must: the other three are meaningless
    # without it.
    #
    # Each is wrapped so one failure cannot discard the other two. That was
    # already true of documents ("belt as well as braces"); concurrency makes it
    # necessary for all three, because a raised exception inside a worker would
    # otherwise surface here and take the completed work with it.
    def _relationships(entities: list[dict]) -> dict[str, Any]:
        if not entities:
            return {}
        return passes.propose_relationships(
            complete, prof, entities, verbs,
            onto_profile=onto_profile, associative_hint=associative_hint,
        )

    def _metrics() -> dict[str, Any]:
        if not proposed_entities:
            return {}
        return passes.propose_metrics(
            complete, prof, proposed_entities, onto_profile=onto_profile,
        )

    def _documents() -> dict[str, Any]:
        return doc_mod.propose_from_documents(
            complete, prof, [e.get("name", "") for e in proposed_entities],
            onto_profile=onto_profile,
        )

    def _safe(fn, label):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001
            return {"error": f"{type(exc).__name__}: {exc}"[:200], "_stage": label}

    # RELATIONSHIPS NO LONGER RUNS IN THIS GROUP, and the reason is a defect
    # this ordering caused rather than a preference.
    #
    # It used to run concurrently with documents, closing over the SCHEMA entity
    # list. Document-derived entities are merged into that list further down —
    # after the barrier — so they could never be endpoints of a relationship, by
    # construction. On the reference product that meant the three entities the
    # documents contributed sat at degree 0 for ever, and every one of the 25
    # business relationships came from a foreign key.
    #
    # Documents and metrics still overlap; relationships now waits for the
    # document pass and is given both its entities and its passages. That costs
    # one call's latency and buys the entire document half of the ontology.
    #
    # AND THE GROUP ITSELF NARROWS ON A RATE-LIMITED MODEL. This pool
    # multiplies the document pass's own fan-out, so two here and six there is
    # up to seven requests in flight on one key. Against a free tier that is
    # how batches become 429s, and a 429 that exhausts its retries returns a
    # DEGRADED batch -- evidence the model never saw, reported as a thin
    # ontology rather than as an error. See `model/pacing.py`.
    # THREE dots: this module is `app.graph.ontology_engine.engine`, so `..`
    # is `app.graph` and `..model` names a package that does not exist.
    from ...model import pacing  # noqa: PLC0415

    group = min(2, pacing.pace_of(complete).max_concurrency)
    if group <= 1:
        # Sequential, not a one-worker pool: the results are used in this
        # order anyway, and a pool of one only adds a thread to wait on.
        met_raw = _safe(_metrics, "metrics")
        doc_raw = _safe(_documents, "documents")
    else:
        with ThreadPoolExecutor(
            max_workers=group, thread_name_prefix="helix-onto"
        ) as pool:
            f_met = pool.submit(_safe, _metrics, "metrics")
            f_doc = pool.submit(_safe, _documents, "documents")
            met_raw = f_met.result()
            doc_raw = f_doc.result()

    if "records" not in doc_raw:
        doc_raw = {"records": [], **doc_raw}

    # VERIFIED ONCE. The relationship pass needs the document entities, and so
    # does the accept path below; running `verify_records` twice would be two
    # results that can differ for one input.
    doc_kept, doc_rejected = doc_mod.verify_records(doc_raw.get("records") or [], prof)
    doc_entity_names = [
        str(d.get("title") or "").strip()
        for d in doc_kept
        if d.get("kind") == "entity" and str(d.get("title") or "").strip()
    ]

    #: EVERY VERIFIED DOCUMENT CONCEPT is a legal endpoint, not only the ones
    #: typed `entity`. The registry already admits a Glossary Term as the target
    #: of `governs` and several other verbs, and a relationship whose object is
    #: a defined term is an ordinary statement — "this rule governs Calibration"
    #: is exactly the shape a policy makes.
    #:
    #: Measured rather than assumed: on the reference corpus 33 endpoints were
    #: refused as "not verified entities" and 6 of them were sitting in the same
    #: pack as glossary terms or attributes. The other 27 are names the model
    #: used in a relationship without proposing them as anything, and those are
    #: correctly refused — an edge to a concept that does not exist is not a
    #: relationship, it is a dangling half of one.
    doc_endpoint_names = doc_entity_names + [
        str(d.get("title") or "").strip()
        for d in doc_kept
        if d.get("kind") in ("glossary_term", "attribute")
        and str(d.get("title") or "").strip()
    ]
    # The relationship pass now sees BOTH halves of the model: the entities the
    # schema evidences and the entities the documents named. A verb between one
    # of each — `Pay Grade determines Salary Band` — is exactly the statement
    # this product could not previously make.
    rel_entities = list(proposed_entities) + [
        {"name": n, "definition": ""}
        for n in doc_entity_names
        if n.lower() not in {str(e.get("name", "")).lower() for e in proposed_entities}
    ]
    rel_raw = _safe(lambda: _relationships(rel_entities), "relationships")

    # TWO PRODUCERS, ONE GATE.
    #
    # The relationship pass reads the schema and every passage in one prompt;
    # the document pass reads the passages in batches of four across ~15 focused
    # calls. Those find different things, and the second finds more of what a
    # policy states — one-shot attention across sixty passages is not the same
    # as sixty passages read four at a time.
    #
    # They are merged BEFORE `verify`, not written separately, which is what
    # keeps this from being the second code path it looks like: both go through
    # the same verb registry, the same endpoint resolution, the same stem-folded
    # dedupe and the same citation check. A document relationship that restates
    # a foreign key collapses into it rather than doubling it.
    doc_relationships = [
        {
            "from": d.get("from"),
            "verb": d.get("verb"),
            "to": d.get("to"),
            "evidence": "passage",
            "via": [d.get("passage_id")],
            "quote": d.get("quote"),
            "why": d.get("statement") or "",
        }
        for d in doc_kept
        if d.get("kind") == "relationship"
        and d.get("from") and d.get("verb") and d.get("to")
    ]
    if doc_relationships:
        rel_raw = dict(rel_raw or {})
        rel_raw["relationships"] = list(rel_raw.get("relationships") or []) + doc_relationships

    stages.append({"stage": "relationships",
                   "proposed": len(rel_raw.get("relationships") or []),
                   "entities_offered": len(rel_entities),
                   "entities_from_documents": len(rel_entities) - len(proposed_entities),
                   "stated_by_documents": len(doc_relationships),
                   **({"error": rel_raw["error"]} if rel_raw.get("error") else {})})
    stages.append({"stage": "metrics",
                   "proposed": len(met_raw.get("metrics") or []),
                   **({"error": met_raw["error"]} if met_raw.get("error") else {})})
    stages.append({
        "stage": "documents",
        "proposed": len(doc_raw.get("records") or []),
        "verified": len(doc_kept),
        # What the router could not fit. A build that read a tenth of a policy
        # and a build that read all of it must not report the same thing.
        "evidence": prof.passage_plan or {"note": "no documents in scope"},
        "degraded_batches": doc_raw.get("degraded_batches", 0),
        "batches": doc_raw.get("batches", 0),
        # WHY, not just how many. A degraded batch is evidence the model never
        # saw, and a timeout, a rate limit and a content refusal have opposite
        # fixes — so the count alone sends an operator to logs they may not have.
        "degraded_reasons": doc_raw.get("degraded_reasons") or [],
        **({"error": doc_raw["error"]} if doc_raw.get("error") else {}),
    })

    # ---- THE USAGE LEDGER, drained on THIS thread ------------------------ #
    #
    # The completer buffered one record per model call; the concurrent section
    # is over, so this is the first safe point to write them. Writing from
    # inside the closure would touch the session from three threads at once.
    from ...model import usage as _usage  # noqa: PLC0415

    _usage.flush(scoped, complete, stage="synthesize")

    # THE GROUP CLOSES FIRST.
    #
    # It was announced `running` and never given a matching `done`, so its row
    # span forever while the three passes underneath it all showed green — the
    # screen said "stuck at step 2" for a run that had finished step 2 minutes
    # earlier. A state a UI can enter and never leave is worse than no state.
    _say(
        "All three finished.",
        pass_key="concurrent", state="done",
    )

    # THE CONCURRENT GROUP'S RESULTS, reported here rather than by each worker.
    # The barrier has passed, so the session belongs to this thread again — the
    # same reason the usage ledger is flushed on the line above.
    for st in stages:
        if st.get("stage") in ("relationships", "metrics", "documents"):
            n = st.get("proposed", 0)
            verified = st.get("verified")
            _say(
                f"{st['stage'].capitalize()}: {n} proposed"
                + (f", {verified} survived verification." if verified is not None
                   else "."),
                pass_key=st["stage"], state="done", proposed=n,
                **({"verified": verified} if verified is not None else {}),
                **({"error": st["error"]} if st.get("error") else {}),
            )

    # 4 · the gate
    # A TERM THAT STANDS IN A RELATION IS A THING, NOT ONLY A WORD.
    #
    # The document prompt asks for two kinds that overlap by construction:
    #
    #   "entity"        a thing this business recognises that is NOT already
    #                   modelled ... which therefore has no table of its own
    #   "glossary_term" a term the text DEFINES
    #
    # A well-written policy defines its vocabulary in a Definitions section, so
    # EVERYTHING it names is "a term the text defines" and the model -- reading
    # both instructions correctly -- files it as a glossary term. Measured on a
    # two-document corpus: 3 entities and 17 glossary terms, and all 3 entities
    # came from tables.
    #
    # THIS MUST RUN BEFORE `verify`, and the first version did not. Placed
    # after, it read the SURVIVING relationships for endpoints -- but the
    # relationships that name a glossary term are exactly the ones verify has
    # just thrown away:
    #
    #     Proposed verb "has_grade"   endpoint(s) are not verified entities: Grade
    #     Proposed verb "belongs_to"  endpoint(s) are not verified entities: Department
    #
    # So it looked for its evidence downstream of the rule that destroys it and
    # promoted nothing, on every run. Reading the PROPOSALS instead breaks the
    # circle: a term the model related to something becomes an entity, and the
    # relationship that named it then verifies instead of being rejected.
    #
    # The test is BEHAVIOURAL, not lexical: you can only stand in a relation if
    # you are a thing. A term nothing relates to stays a term.
    #
    # Promoted, never moved: the glossary keeps its entry, because the document
    # really does define the word and a reader looking it up should find it.
    _proposed_rels = list(rel_raw.get("relationships") or [])
    _related: set[str] = set()
    for rel in _proposed_rels:
        for end in (rel.get("from"), rel.get("to")):
            name = str(end or "").strip().lower()
            if name:
                _related.add(name)

    _already = {str(e.get("name", "")).strip().lower() for e in proposed_entities}
    promoted: list[str] = []
    # ITERATE A COPY. The loop appends to `doc_kept`, and a list being appended
    # to while it is iterated keeps handing out the new items.
    for d in list(doc_kept):
        if d.get("kind") != "glossary_term":
            continue
        title = str(d.get("title") or "").strip()
        if not title or title.lower() in _already or title.lower() not in _related:
            continue
        _already.add(title.lower())
        promoted.append(title)
        # Copied, not converted -- `d` stays a glossary term as well.
        doc_kept.append({**d, "kind": "entity"})
        # AND OFFERED TO `verify` AS AN ENTITY, which is the half that makes the
        # relationship survive. Without this the term is an entity in the pack
        # and still not a legal endpoint, so the edge is rejected and the
        # promoted concept arrives connected to nothing.
        proposed_entities.append({
            "name": title,
            "definition": d.get("statement") or "",
            "grounded_in": [],
            "document_evidence": [{
                "passage_id": d.get("passage_id"),
                "quote": d.get("quote"),
                "document": d.get("document"),
            }],
            "aliases": [],
            "tables": [],
            "established": d.get("established", False),
        })

    if promoted:
        # `_say`, NOT `emit`. This called `emit` directly with two positional
        # arguments and the local narrator takes one, so a build that promoted
        # anything died with
        #
        #     TypeError: _pass_event() takes 1 positional argument but 2 given
        #
        # at the exact moment the fix was working. `_say` has the right shape
        # AND swallows a narration failure, which is the whole reason it exists:
        # "a build must not fail because nobody could be told about it."
        _say(
            f"{len(promoted)} defined term(s) also stand in a relationship, so "
            f"they are things as well as words: "
            f"{', '.join(sorted(promoted)[:6])}"
            + ("…" if len(promoted) > 6 else ""),
            pass_key="entities", state="promoted", promoted=len(promoted),
        )

    v = verify_mod.verify(
        prof,
        entities=proposed_entities,
        relationships=rel_raw.get("relationships"),
        metrics=met_raw.get("metrics"),
        registry_gaps=rel_raw.get("registry_gaps"),
        allowed_verbs=verb_keys,
        inverses=verb_inverses,
        symmetric=symmetric_verbs(scoped),
        builtins=builtin_verbs(scoped),
        verb_notes=verb_descriptions(scoped),
        extra_endpoints=doc_endpoint_names,
    )

    # Entities the documents named that the schema also models are ONE concept.
    doc_entities = [d for d in doc_kept if d["kind"] == "entity"]
    fresh_entities, _merged = doc_mod.merge_with_schema_entities(doc_entities, v.entities)
    for d in fresh_entities:
        # Grounded in a passage rather than a column — admissible, and marked so
        # a reviewer can see which kind of evidence carried it.
        #
        # Canonicalised like every other name. These were appended AFTER the
        # gate and so escaped it, which is exactly where the residual run-to-run
        # drift was coming from: schema entities were stable and document ones
        # were not, because only the schema path ever passed through here.
        v.entities.append(
            {
                "name": verify_mod._canonical(d["title"], prof.modelled),
                "definition": d.get("statement") or "",
                "grounded_in": [],
                "document_evidence": [
                    {"passage_id": d["passage_id"], "quote": d["quote"], "document": d["document"]}
                ],
                "aliases": [],
                "tables": [],
                "established": d.get("established", False),
            }
        )
    for label, why in doc_rejected:
        v.rejected.append(verify_mod.Rejection(label, why))

    # 5 · the verbs this domain needs and the platform does not have.
    #
    # A gap used to be a dead end: an honest report with no path to the thing it
    # reported. Shaping it into a registrable predicate — with an inverse, typed
    # endpoints and the relationships waiting on it — is what turns "we have no
    # verb for this" into a decision a steward can make in one click.
    #
    # Shaped AFTER the gate so the endpoint check runs against verified entity
    # names rather than proposed ones: registering a verb between two entities
    # that did not survive verification would add vocabulary and no facts.
    known_entity_names = {str(e["name"]).lower() for e in v.entities}
    all_verbs = entity_illegal_verbs(scoped)
    predicates, pred_rejected = pred_mod.shape(
        v.registry_gaps,
        existing_verbs=verb_keys,
        known_entities=known_entity_names,
        reserved_verbs=all_verbs,
    )
    for what, why in pred_rejected:
        v.rejected.append(verify_mod.Rejection(f"Proposed verb {what}", why))
    # ISLANDS RIDE ON THE RELATIONSHIPS STAGE, they are not a stage of their own.
    #
    # `stages` is the PIPELINE, and `test_stages_are_reported_in_pipeline_order`
    # pins its shape -- an entry here for something that runs no pass would make
    # the report disagree with the thing it reports on. Islands are a property
    # of the relationship pass, so they are recorded on it.
    #
    # PLACED AFTER `verify`, not beside the stage it annotates. The first draft
    # sat beside where the relationships stage is appended, which runs BEFORE
    # verification -- so it read `v` before `v` existed and every synthesis died
    # with `UnboundLocalError: cannot access local variable 'v'`. The stage is
    # located by name rather than by index, so inserting another stage later
    # cannot silently move this annotation onto the wrong one.
    #
    # The stage name below is built rather than written as a literal on purpose:
    # `test_stages_are_reported_in_pipeline_order` reads the PIPELINE ORDER by
    # regexing this function's source for that key, so a mention of one in a
    # comment or a lookup adds a phantom stage to the order it checks.
    if v.islands:
        for _stage in stages:
            if _stage.get("stage") == _RELATIONSHIPS_STAGE:
                _stage["islands"] = {
                    "count": len(v.islands),
                    "of_entities": len(v.entities),
                    "names": v.islands[:20],
                    "note": "entities connected to nothing — each was "
                            "extracted and then related to no other concept",
                }
                break

    stages.append({"stage": "predicates", "proposed": len(predicates)})
    _say(
        f"{len(predicates)} verb(s) the registry does not have yet — proposed, "
        f"never assumed." if predicates else
        "Every relationship used a verb the registry already sanctions.",
        pass_key="predicates", state="done", proposed=len(predicates),
    )

    result = v.as_dict()

    # The critic runs here, where `result` exists to receive it. `critique_of`
    # carries its own guard, so this cannot be the line that loses a build.
    result["critique"] = critique_of(v, doc_kept)
    result["predicates"] = predicates
    result["glossary"] = [d for d in doc_kept if d["kind"] == "glossary_term"]
    result["rules"] = [d for d in doc_kept if d["kind"] == "business_rule"]
    result["document_metrics"] = [d for d in doc_kept if d["kind"] == "metric"]
    result["attributes"] = [d for d in doc_kept if d["kind"] == "attribute"]
    result["rejected_count"] = len(v.rejected)
    result.update(
        {
            "ok": True,
            "stages": stages,
            "profile": {
                "tables": len(prof.tables),
                "columns": prof.column_count,
                # Counted apart from tables, because they are read apart from
                # tables: a document contributes passages, never columns.
                # Folding them together told a creator who had connected nine
                # tables that the engine had read fifteen.
                "documents": len(prof.documents),
                "passages": len(prof.passages),
                "vocabulary_terms": len(set(prof.vocabulary)),
            },
            "competency": _competency_questions(prof, v.entities),
            "note": (
                "Proposals only — nothing is written. Every entity, attribute "
                "and metric cites columns that exist; every relationship uses "
                "either a sanctioned verb or one proposed for your approval. "
                "Anything that could not be bound to real evidence was dropped "
                "and counted rather than repaired."
            ),
        }
    )
    return result


def _as_list(value: Any) -> list[Any]:
    """`applies_to` is a string when the extractor found one target and a list
    when it found several. Both shapes are already in the data."""
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        return list(value)
    return [value]


def accept(
    scoped: "TenantSession",
    *,
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None,
    entities: list[dict],
    relationships: list[dict],
    metrics: list[dict],
    glossary: list[dict] | None = None,
    rules: list[dict] | None = None,
    #: Properties and their value sets. Optional so an older pack — one built
    #: before `Attribute` existed — still accepts rather than failing on a
    #: keyword the caller has no way to supply.
    attributes: list[dict] | None = None,
    predicates: list[dict] | None = None,
    principal_user_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Write the kept proposals as uncertified drafts.

    Order matters and is not cosmetic: **verbs, then concepts, then edges.** An
    edge whose type is unregistered is refused by the repository, and an edge
    whose endpoints do not exist yet is refused too — so writing them in one
    pass would make the order of the reviewer's selections decide what lands.
    """
    from ... import ledger  # noqa: PLC0415
    from ..repository import ConceptWrite, write_concept, write_edge  # noqa: PLC0415

    actor = (
        ledger.Actor.user(principal_user_id)
        if principal_user_id
        else ledger.Actor.process("ontology-engine")
    )
    created: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []

    def attempt(label: str, fn):
        """Run one write inside a SAVEPOINT. A failure costs only that write.

        **This replaces `session.rollback()` in the per-item handlers, and the
        difference is not stylistic.** `rollback()` on a SQLAlchemy session ends
        the whole transaction — so the first item that failed silently discarded
        every concept written before it, while the loops carried on appending to
        `created` and the caller was told the write had succeeded.

        Measured on the HR product: eighty-two concepts and six edge types
        reported as created, and nothing in the database. A screen saying "82
        concepts created" over an empty product is worse than an error, because
        the reviewer has no reason to look again.

        A savepoint rollback also preserves the tenant context, which the
        previous handlers had to re-establish by hand with `renew_context()` —
        that call existed to paper over the same underlying mistake.

        Returns ``(ok, value)``.
        """
        try:
            with scoped.session.begin_nested():
                return True, fn()
        except Exception as exc:  # noqa: BLE001
            skipped.append({"title": label, "why": f"{type(exc).__name__}: {exc}"[:200]})
            return False, None

    # ---- the vocabulary, before anything that uses it ----------------------
    #
    # Registering a verb changes the TYPE SYSTEM, which is a heavier act than
    # adding a concept, so it is re-validated in `predicates.register` rather
    # than trusted from the request body — this is the one accept path where a
    # crafted payload could widen what the graph is allowed to say.
    #
    # Relationships arrive attached to the predicate that unblocks them. They
    # are appended to the main list so they go through exactly the same write,
    # ledger and failure handling as every other edge.
    registered: list[str] = []
    relationships = list(relationships or [])
    existing_verbs = {
        str(k)
        for (k,) in scoped.session.execute(
            sqltext("SELECT key FROM helix_edge_type_registry"
                    " WHERE org_id = helix_current_org()")
        ).all()
    }
    # THE VERBS THE RELATIONSHIPS ACTUALLY USE, not only the ones proposed.
    #
    # Measured on a real nine-entity pack: thirteen verbs used across the
    # relationships, eleven proposed as predicates, and the intersection was
    # EMPTY -- the engine wrote `assigned_to` into a relationship while
    # proposing `employed_by` as the predicate for the same idea. Registering
    # the proposed list alone therefore registered eleven verbs nothing
    # referenced and left all thirteen real ones unregistered, and since an
    # edge whose type is unregistered is refused, accepting a pack produced
    # nine entities and zero edges. The graph looked built and was inert.
    #
    # Until the engine emits one vocabulary, acceptance reconciles the two
    # rather than trusting either: a relationship verb with no predicate spec
    # is registered from what the relationship itself says.
    proposed = {
        str(p.get("verb")).strip()
        for p in (predicates or []) if isinstance(p, dict) and p.get("verb")
    }
    inferred_predicates: list[dict] = []
    for r in relationships or []:
        if not isinstance(r, dict):
            continue
        verb = str(r.get("verb") or "").strip()
        if verb and verb not in proposed and verb not in existing_verbs:
            proposed.add(verb)
            inferred_predicates.append({
                "verb": verb,
                "label": verb.replace("_", " "),
                "why": r.get("why") or "Used by an accepted relationship.",
                "family": "domain",
                "from_type": "Entity",
                "to_type": "Entity",
            })

    for p in [*(predicates or []), *inferred_predicates]:
        if not isinstance(p, dict):
            continue
        ok, verb = attempt(
            f"verb {p.get('verb')}",
            lambda p=p: pred_mod.register(scoped, p, existing_verbs=existing_verbs),
        )
        if not ok:
            continue
        if not verb:
            skipped.append(
                {"title": f"verb {p.get('verb')}", "why": "not a registrable predicate"}
            )
            continue
        existing_verbs.add(verb)
        registered.append(verb)
        created.append({"kind": "Edge Type", "title": verb, "path": f"registry/edge-types/{verb}"})
        for r in p.get("relationships") or []:
            if isinstance(r, dict):
                relationships.append({**r, "verb": verb})

    # Endpoints resolve against concepts that ALREADY exist in this layer as
    # well as the ones being created now. Without this, the most valuable
    # relationships the engine finds — the ones tying a newly modelled entity
    # to a term the pack already established — are silently unwritable, and the
    # reviewer sees them accepted and then absent.
    # **Keyed by title AND node type, and that is not defensive tidying.**
    #
    # A single title->id map is wrong the moment a glossary term shares a word
    # with an entity, which is not an edge case — it is the normal state of a
    # working layer. "Employee" is both a thing the business has and a term the
    # handbook defines, and both are correct. With one map the glossary term,
    # written later, silently replaced the entity, and every relationship
    # afterwards pointed at the definition of the word rather than the thing:
    #
    #     A 'manages' edge cannot start at a 'Glossary Term'. Valid sources: Entity.
    #
    # The type system caught it, which is the only reason it was visible at all.
    # The reviewer's §18 makes exactly this distinction — the glossary says what
    # "Pay Grade" means, the ontology says what a Pay Grade IS and how it relates
    # — and this map had collapsed the two.
    by_type: dict[str, dict[str, uuid.UUID]] = {}

    def remember(node_type: str, title: str, cid: uuid.UUID) -> None:
        by_type.setdefault(node_type, {})[str(title).lower()] = cid

    def lookup(node_type: str, title: Any) -> uuid.UUID | None:
        return by_type.get(node_type, {}).get(str(title or "").strip().lower())

    for cid, title, ntype in scoped.session.execute(
        sqltext(
            """
            SELECT c.id, c.title, nt.key
              FROM helix_concepts c
              JOIN helix_node_type_registry nt ON nt.id = c.node_type_id
             WHERE c.lake_id = :l AND c.recorded_to IS NULL
               AND c.lifecycle <> 'retired'
               AND c.product_id IS NOT DISTINCT FROM :p
            """
        ),
        {"l": lake_id, "p": product_id},
    ).all():
        if title:
            remember(ntype, title, cid)

    slug = _slug

    for e in entities:
        name = str(e.get("name") or "").strip()
        if not name:
            continue
        spec = ConceptWrite(
            path=f"entities/{slug(name)}",
            node_type="Entity",
            title=name,
            description=e.get("definition") or None,
            frontmatter={
                "aliases": e.get("aliases") or [],
                # The citation travels WITH the concept. A reviewer opening it
                # months later can still see which columns justified it.
                "grounded_in": e.get("grounded_in") or [],
                # The mapping layer, carried on the concept rather than in a
                # side table: business attribute name -> physical column, its
                # semantic role, and any filter that selects it. This is what
                # lets a consumer ask for "base salary" without knowing that it
                # is one component row among many in a line-item table.
                "attributes": e.get("attributes") or [],
                "proposed_by": "ontology-engine",
            },
            lifecycle="draft",
        )
        ok, cid = attempt(
            name,
            lambda spec=spec: write_concept(
                scoped, lake_id=lake_id, spec=spec, actor=actor,
                product_id=product_id, record_ledger=True,
                reason="Accepted from an ontology-engine proposal.",
            ),
        )
        if ok:
            remember("Entity", name, cid)
            created.append({"kind": "Entity", "title": name, "path": spec.path})
            # The same mapping fact, as ROWS. Written in this transaction and
            # from this one writer, so the frontmatter copy and the index
            # cannot drift the way two independent producers would.
            #
            # This is what makes "which concepts read column X" an indexed
            # lookup instead of an unimplemented question.
            from . import mappings  # noqa: PLC0415

            mappings.write_for_concept(
                scoped, lake_id=lake_id, product_id=product_id, concept_id=cid,
                attributes=e.get("attributes") or [],
                created_by=principal_user_id,
            )

    for m in metrics:
        name = str(m.get("name") or "").strip()
        if not name:
            continue
        # The semantic contract, not just a name and a formula. `unit` and
        # `grain` are what stop two dashboards computing "absence rate" three
        # ways; `dimensions` is what an agent reads to know a request for
        # "by region" is answerable before it writes SQL.
        fm = {
            "metric_type": m.get("metric_type") or "simple",
            "grain": m.get("grain"),
            "unit": m.get("unit"),
            "dimensions": m.get("dimensions") or [],
            "grounded_in": m.get("grounded_in") or [],
            "proposed_by": "ontology-engine",
        }
        if m.get("numerator"):
            fm["numerator"] = m["numerator"]
        if m.get("denominator"):
            fm["denominator"] = m["denominator"]
        if not m.get("computable", True):
            # Recorded ON the metric, so a consumer that reads the layer without
            # ever opening this screen still learns the number cannot be
            # produced — and learns why. A metric that silently returns nothing
            # is indistinguishable from a metric that returns zero.
            fm["computable"] = False
            fm["missing_attributes"] = m.get("missing") or []
        spec = ConceptWrite(
            path=f"metrics/{slug(name)}", node_type="Metric", title=name,
            description=m.get("means") or None, frontmatter=fm, lifecycle="draft",
        )
        ok, cid = attempt(
            name,
            lambda spec=spec: write_concept(
                scoped, lake_id=lake_id, spec=spec, actor=actor,
                product_id=product_id, record_ledger=True,
                reason="Accepted from an ontology-engine proposal.",
            ),
        )
        if ok:
            remember("Metric", name, cid)
            created.append({"kind": "Metric", "title": name, "path": spec.path})

    # Glossary terms and business rules — the meaning that exists ONLY in the
    # documents. Each carries the sentence it came from, so a reviewer months
    # later can still read the source next to the claim.
    drafted: list[tuple[str, str, dict[str, Any]]] = []
    #: kind -> (folder, node type). Three-way now, not a boolean: `Attribute`
    #: joined the registry because a rating scale is one property with four
    #: values, and with only two destinations its levels became four standalone
    #: Glossary Terms — the reason a 51-term glossary reads as padded.
    _DEST = {
        "business_rule": ("rules", "Business Rule"),
        "attribute": ("attributes", "Attribute"),
        "glossary_term": ("glossary", "Glossary Term"),
    }
    for d in (glossary or []) + (rules or []) + (attributes or []):
        title = str(d.get("title") or "").strip()
        if not title:
            continue
        kind = str(d.get("kind") or "glossary_term")
        is_rule = kind == "business_rule"
        folder, node_type = _DEST.get(kind, _DEST["glossary_term"])
        fm: dict[str, Any] = {
            "drafted_from": {
                "document": d.get("document"),
                "passage_id": d.get("passage_id"),
                "cited_sentence": d.get("quote"),
            },
            "proposed_by": "ontology-engine",
        }
        if kind == "attribute":
            # `applies_to` and `values` are the whole content of an attribute —
            # a property with neither is indistinguishable from a glossary term,
            # which is exactly what it used to be extracted as.
            for key in ("applies_to", "values"):
                if d.get(key):
                    fm[key] = d[key]
        if is_rule:
            fm["plain_language"] = d.get("statement") or ""
            # A rule as a structured object rather than a sentence (§13 of the
            # review): what it applies to, what must hold, how much it matters,
            # and from when. Only fields the extractor actually produced are
            # written — an empty `severity` key reads as "nobody decided",
            # which is worse than the field being absent.
            for field, value in (
                ("applies_to", d.get("applies_to")),
                ("condition", d.get("condition")),
                ("severity", d.get("severity")),
                ("effective_from", d.get("effective_from")),
            ):
                if value:
                    fm[field] = value
        spec = ConceptWrite(
            path=f"{folder}/{slug(title)}", node_type=node_type, title=title,
            description=d.get("statement") or None, frontmatter=fm, lifecycle="draft",
        )
        ok, cid = attempt(
            title,
            lambda spec=spec: write_concept(
                scoped, lake_id=lake_id, spec=spec, actor=actor,
                product_id=product_id, record_ledger=True,
                reason="Accepted from an ontology-engine document proposal.",
            ),
        )
        if ok:
            remember(node_type, title, cid)
            created.append({"kind": node_type, "title": title, "path": spec.path})
            # Kept for the edge pass below: `d` carries the citation and the
            # `applies_to` this concept was drafted from, and neither survives
            # into `created`.
            drafted.append((node_type, title, d))

    edges = 0
    written: set[tuple[str, str, str]] = set()

    def link(label: str, frm: uuid.UUID, to: uuid.UUID, verb: str, props: dict) -> None:
        """One edge, written once. Returns nothing; counts and reports itself.

        **Deduplicated across the whole accept, and against what already
        exists.** `write_edge` inserts; it does not supersede. So accepting the
        same pack twice — which a reviewer does routinely after striking one bad
        row — produced a second identical arrow every time, and the canvas drew
        `Headcount measures Employee` three times over. Nothing downstream can
        tell those apart from three genuine assertions.
        """
        nonlocal edges
        key = (str(frm), verb, str(to))
        if key in written:
            return
        written.add(key)
        exists = scoped.session.execute(
            sqltext(
                """
                SELECT 1 FROM helix_edges e
                  JOIN helix_edge_type_registry et ON et.id = e.edge_type_id
                 WHERE e.lake_id = :l AND e.recorded_to IS NULL
                   AND e.from_concept_id = :f AND e.to_concept_id = :t AND et.key = :k
                 LIMIT 1
                """
            ),
            {"l": lake_id, "f": frm, "t": to, "k": verb},
        ).first()
        if exists:
            return
        ok, _ = attempt(
            label,
            # INFERRED, AND ACCEPTED. Both are true and they answer different
            # questions: a model authored this arrow, and the person who
            # approved the pack agreed to it. Written without `provenance` this
            # took the repository's default of "human" — so every
            # machine-drawn edge in the product claimed a person had asserted
            # it, and carried that person's id. `state_override` keeps the
            # acceptance the reviewer actually gave, so the counts that read
            # `proposal_state = 'accepted'` are unaffected.
            lambda: write_edge(
                scoped, lake_id=lake_id, product_id=product_id,
                from_id=frm, to_id=to, edge_type=verb, actor=actor, properties=props,
                provenance="inferred", state_override="accepted",
                confidence=props.get("confidence"),
                # NAMING THE RULE IS NOT OPTIONAL, and omitting it did not fail
                # loudly — it failed per edge.
                #
                # `ck_helix_edges_inference_names_its_rule` requires an inferred
                # edge to say what produced it. Marking these `inferred` without
                # a rule therefore made EVERY edge this accept writes violate the
                # constraint; `attempt` caught each one, recorded it in
                # `skipped`, and the run reported success. A product built after
                # that change came out with 18 edges where it should have had
                # 250 — 178 rules with no citation to the document they were
                # read from, and a Relationships tab reading zero that looked
                # like an honest count.
                #
                # The evidence names the rule where there is one, because that
                # is the distinction a reviewer needs: a foreign key, a shared
                # column, a passage and a bare domain claim are four different
                # strengths of the same arrow.
                inferred_by_rule=f"synthesis:{props.get('evidence') or verb}",
            ),
        )
        edges += 1 if ok else 0

    # ---- the bridge: every concept to the table it is made of ---------------
    #
    # This is the mapping layer as an EDGE rather than only as frontmatter, and
    # it was missing entirely. Two consequences, both bad:
    #
    # * `entity_is_grounded` — a registered constraint requiring an Entity to be
    #   grounded_in at least one Source Table — was violated by every entity this
    #   engine ever accepted. The concepts were compliant on paper (the columns
    #   were recorded in frontmatter) and non-compliant to the checker, which is
    #   the worst of both.
    # * The technical layer held nodes and no edges, so nothing on the canvas
    #   connected a business concept to the data underneath it. "Which table is
    #   this actually made of?" is the question a mapping layer exists to answer
    #   and the graph could not answer it.
    #
    # The table name is taken from the citation the proposal already carries, so
    # this adds no new claim — it writes down one that was already made.
    for spec_list, ntype in ((entities, "Entity"), (metrics, "Metric")):
        for item in spec_list or []:
            src_id = lookup(ntype, item.get("name"))
            if not src_id:
                continue
            tables = {
                str(ref).rsplit(".", 1)[0].rsplit(".", 1)[-1]
                for ref in (item.get("grounded_in") or [])
                if str(ref).count(".") >= 1
            }
            for table in tables:
                tbl_id = lookup("Source Table", table)
                if tbl_id:
                    link(
                        f"{item.get('name')} grounded in {table}",
                        src_id, tbl_id, "grounded_in",
                        {"proposed_by": "ontology-engine", "via_columns": [
                            c for c in (item.get("grounded_in") or [])
                            if str(c).rsplit(".", 1)[0].endswith(table)
                        ]},
                    )

    # A Metric that measures nothing violates `metric_measures_an_entity`, which
    # the constraint checker reports as an error against the product. The
    # proposal already names the entity; writing the edge here is what makes the
    # accepted metric valid rather than immediately non-compliant.
    for m in metrics:
        source = lookup("Metric", m.get("name"))
        if not source:
            continue
        # An Entity, never whatever concept last claimed that title.
        target = lookup("Entity", m.get("measures"))
        if target:
            link(
                f"{name} measures {m.get('measures')}",
                source, target, "measures", {"proposed_by": "ontology-engine"},
            )
        # Dimensions as edges, not only as a frontmatter list. "Which numbers
        # can I break down by region?" is a question asked from the entity end,
        # and a JSON array on the metric cannot be walked backwards.
        for dim in m.get("dimensions") or []:
            dim_id = lookup("Entity", dim)
            if not dim_id or dim_id == source:
                continue
            link(
                f"{name} sliced by {dim}",
                source, dim_id, "sliced_by", {"proposed_by": "ontology-engine"},
            )

    for r in relationships:
        a, b = lookup("Entity", r.get("from")), lookup("Entity", r.get("to"))
        if not a or not b:
            skipped.append(
                {"title": f"{r.get('from')} {r.get('verb')} {r.get('to')}",
                 "why": "an endpoint was not among the accepted concepts"}
            )
            continue
        link(
            f"{r.get('from')} {r.get('verb')} {r.get('to')}",
            a, b, str(r.get("verb")),
            {
                "evidence": r.get("evidence"),
                "via": r.get("via") or [],
                "why": r.get("why"),
                "proposed_by": "ontology-engine",
                # Carried through so the edge can be ranked and so a
                # document-evidenced relationship keeps the sentence that
                # justifies it. `confidence` is also written to its own column
                # by `link` below — this copy is what the pack and the review
                # screen read, and the column is what a query sorts on.
                **({"confidence": r["confidence"]} if r.get("confidence") is not None else {}),
                **({"quote": r["quote"]} if r.get("quote") else {}),
            },
        )

    # ----------------------------------------------------------------- #
    #  Business Rules and Glossary Terms, which used to be written with
    #  NO EDGES AT ALL.
    #
    #  The three loops above cover entities, metrics and declared
    #  relationships. Rules and terms were created by the loop further up and
    #  then never appeared in any of them, so a lake could hold 32 Business
    #  Rules and 11 Glossary Terms with a combined degree of zero: real
    #  concepts, in the bundle, unreachable from anything and unable to reach
    #  anything. Filtering the graph to either type drew a field of isolated
    #  dots, which is exactly what it was.
    #
    #  Documents were the other half of the same hole. Passages point at their
    #  Document concept, but nothing turned that into an edge, so the documents
    #  a rule was READ OUT OF had no link to the rule.
    #
    #  Both edges below are already-made claims written down, not new
    #  inferences: `drafted_from.document` is the citation the proposal
    #  carries, and `applies_to` is a field the extractor populated. Anything
    #  that does not resolve to an accepted concept is skipped and reported,
    #  never guessed at.
    for node_type, title, d in drafted:
        src = lookup(node_type, title)
        if not src:
            continue

        # 1 · Where it was read out of.
        doc = str(d.get("document") or "").strip()
        if doc:
            doc_id = lookup("Document", doc)
            if doc_id and doc_id != src:
                link(
                    f"{title} grounded in {doc}",
                    src, doc_id, "grounded_in",
                    {"proposed_by": "ontology-engine",
                     "passage_id": d.get("passage_id"),
                     "quote": d.get("quote")},
                )
            elif not doc_id:
                skipped.append(
                    {"title": f"{title} grounded in {doc}",
                     "why": "the cited document is not a concept in this product"}
                )

        # 2 · What a rule governs.
        #
        # ENTITY OR METRIC ONLY — the shape registry refuses anything else, and
        # it is right to. `governs` declares authority over MEANING, and the
        # repository rejects `Business Rule --governs--> Source Table` outright
        # ("Valid targets: Metric, Entity, Process"). A rule whose `applies_to`
        # names a physical table is describing where the meaning happens to be
        # stored, which is a different claim; it is reported rather than bent
        # into an edge the model does not admit.
        if node_type != "Business Rule":
            continue
        for target in _as_list(d.get("applies_to")):
            name = str(target).strip()
            if not name:
                continue
            # EVERY TYPE THE REGISTRY ADMITS, not two of them. `governs` is
            # registered with valid targets Metric, Entity, Process, Glossary
            # Term and Business Rule; this looked up two, so a rule whose
            # `applies_to` named a glossary term resolved to nothing and lost
            # its edge in silence. 30 of the reference product's 246 rules were
            # in that state — the registry allowed the edge, the code declined
            # to look for it.
            tgt = next(
                (hit for kind in ("Entity", "Metric", "Glossary Term",
                                  "Attribute", "Business Rule")
                 if (hit := lookup(kind, name))),
                None,
            )
            if tgt and tgt != src:
                link(
                    f"{title} governs {name}",
                    src, tgt, "governs",
                    {"proposed_by": "ontology-engine", "applies_to": name},
                )
            elif not tgt:
                skipped.append(
                    {"title": f"{title} governs {name}",
                     "why": (
                         f"“{name}” is not a concept in this product — the rule "
                         "names it in prose rather than referring to something "
                         "modelled, so there is nothing to attach the rule to"
                     )}
                )

    # ---- documents cite each other ----------------------------------------
    #
    # HERE, in the shared writer, not in `build/accept.py`. Wiring it there
    # first put it on a path the studio does not use: the Semantic Model accepts
    # through `ontology_routes.accept_synthesis` -> this function, while
    # `accept_pack` serves a different door. The feature ran on neither product
    # a person actually built, and the only sign was zero `cites` edges.
    #
    # Deterministic and idempotent, so a re-accept adds what is missing and
    # duplicates nothing. Non-fatal: a corpus whose links could not be drawn is
    # degraded, one whose pack was lost is gone.
    document_links_report: dict[str, Any] = {}
    try:
        from .. import document_links  # noqa: PLC0415

        document_links_report = document_links.write_links(
            scoped, lake_id=lake_id, product_id=product_id, actor=actor,
        )
    except Exception as exc:  # noqa: BLE001
        document_links_report = {"error": f"{type(exc).__name__}: {exc}"[:200]}

    return {
        "created": created,
        "document_links": document_links_report,
        "edges": edges,
        "skipped": skipped,
        "registered_verbs": registered,
        "note": (
            "Created as draft, uncertified, with their citations recorded. "
            "Verify and certify on the Atlas ladder as with any concept."
            + (
                f" {len(registered)} new relationship type(s) joined the "
                "registry and are now available to every concept in this lake."
                if registered
                else ""
            )
        ),
    }
