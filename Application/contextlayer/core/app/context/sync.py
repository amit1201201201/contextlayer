"""The Context Sync Agent — approved instructions become part of the model.

Until this runs, an approved policy lives in `helix_context_artifacts` and
nowhere else. It enforces correctly at runtime and is invisible everywhere a
person actually looks: not in the repository, not in the Atlas, not in the
bundle a customer unzips. The product's own original complaint was that
documents sat unlinked; a governing layer that sits unlinked one level up is the
same defect wearing a better hat.

So this writes each approved artifact into the model as a first-class concept:

    helix_concepts     a Policy or Guardrail node under `context/`
    helix_edges        `governs` / `constrains` to what it binds,
                       `grounded_in` to the document it was quoted from
    the bundle         rendered from both, on the next compile

WHY IT IS A SEPARATE ACT FROM APPROVAL
--------------------------------------
Approval is a judgement about whether an instruction is right. Sync is a
write across the whole model — concepts, edges, a recompile — and binding one to
the other would mean a steward clicking Approve triggers a graph rewrite they
did not ask for and cannot preview. They are kept apart so the second one is
chosen, shown, and repeatable.

WHAT THE MODEL DECIDES, AND WHAT IT DOES NOT
--------------------------------------------
    the model     the prose body, and which relationship verb fits each target
    THIS CODE     the path, the node type, the identity, the citation, the
                  dates, and whether the edge is allowed at all

A verb outside the vocabulary is refused by `write_edge` against the registry,
not by a check here that could drift from it. A body that failed to generate
falls back to one written deterministically from the artifact's own fields —
because a concept with no body is a node a reader clicks and learns nothing
from, and that is worse than plain prose.

IDEMPOTENT BY CONSTRUCTION
--------------------------
The path is derived from the artifact id, so a re-run supersedes rather than
duplicates — `write_concept` already does content-hash no-op, revision and
ledger. Running this twice on an unchanged registry writes nothing and says so.
"""
from __future__ import annotations

import json
import logging
import re
import uuid
from typing import Any, Callable

from sqlalchemy import text as sqltext

from . import prompt_library

log = logging.getLogger(__name__)

#: Artifact kind -> the node type it becomes. Guardrails get their own shape
#: because they behave differently from everything else in the layer: nothing
#: written later reverses one, and a reader scanning the Atlas should be able to
#: see that without opening it.
NODE_TYPE: dict[str, str] = {
    "guardrail": "Guardrail",
    "policy": "Policy",
    "authority": "Policy",
    "exception": "Policy",
    "approval": "Policy",
    "temporal": "Policy",
    #: These three already have a home in the vocabulary. Minting near-duplicate
    #: types for them would split one idea across two names, and the Atlas would
    #: show a `Procedure` and a `Process` that mean the same thing.
    "procedure": "Process",
    "terminology": "Glossary Term",
    "anti_pattern": "Anti-Pattern",
}

#: Where each kind lands in the bundle. The path prefix IS the layer in a
#: rendered bundle — `context/` becomes a directory a customer can open — so
#: this is what answers the question of keeping technical, business and context
#: apart on disk without re-keying a single existing concept.
FOLDER: dict[str, str] = {
    "guardrail": "context/guardrails",
    "policy": "context/policies",
    "authority": "context/authority",
    "exception": "context/exceptions",
    "approval": "context/approvals",
    "temporal": "context/temporal",
    "procedure": "context/procedures",
    "terminology": "context/terminology",
    "anti_pattern": "context/anti_patterns",
}

#: Verbs the sync agent may choose between. Narrower than the registry on
#: purpose: these are the ones that mean something FROM an instruction, and
#: offering a model thirty verbs is offering it thirty ways to be wrong.
VERBS = ("governs", "constrains", "mitigates", "supersedes", "synonym_of")

#: The default when the model's choice is unusable — and only where the schema
#: permits it. `constrains` was a bare constant here, chosen because it "accepts
#: any target type"; the check it actually fails is on the SOURCE type, and its
#: sources are `Business Rule, Anti-Pattern, Policy, Guardrail`. A `Process` or
#: `Glossary Term` reaching for it was refused, and the retry re-sent the same
#: verb, so every retry failed identically: 78 edges dropped from a graph the
#: caller had just been told was written. `_verb_for` asks the registry instead.
FALLBACK_VERB = "constrains"

#: Preferred verb by NODE TYPE, most meaningful first. Consulted only after the
#: sync agent's own choice, and every candidate is still checked against the
#: registry before use — this orders the options, it does not authorise them.
#:
#: A `Glossary Term` names things; it governs nothing. `synonym_of` accepts any
#: source and is what terminology actually asserts, which is why terminology is
#: fixed here rather than by widening `governs` to accept it.
PREFERRED: dict[str, tuple[str, ...]] = {
    "Glossary Term": ("synonym_of", "supersedes"),
    "Process": ("governs", "constrains"),
    "Anti-Pattern": ("constrains", "mitigates"),
}

#: Preferred verb by TARGET type, consulted before the source-type preference.
#: What a policy asserts about a physical table is a constraint on it; what it
#: asserts about a document is that it comes FROM it. Left to the source-side
#: order a policy "constrains" its own source document, which reads as the
#: policy limiting the standard it was quoted from.
TARGET_PREFERRED: dict[str, tuple[str, ...]] = {
    "Document": ("grounded_in",),
    "Source Table": ("constrains", "grounded_in"),
}

#: Tried last, in this order, when neither the agent's verb nor the preference
#: for this node type is permitted between the pair. `grounded_in` is here
#: because it is the only verb the registry lets point at a `Source Table` or a
#: `Document` from any source, and those are precisely what a data policy binds
#: to. Without it a policy about `payslips` reached the physical table it is
#: about and was refused.
LAST_RESORT: tuple[str, ...] = ("constrains", "mitigates", "grounded_in",
                                "supersedes", "synonym_of")


def _permitted(scoped) -> dict[str, tuple[set[str] | None, set[str] | None]]:
    """What each verb accepts, as `(sources, targets)`. `None` means anything.

    BOTH ENDS, because the registry checks both and this module checked one.
    Fixing the source side alone moved the failure rather than removing it: the
    refusals became `a 'governs' edge from a 'Policy' cannot point at a 'Source
    Table'` — 105 of them, over exactly the physical tables a data policy is
    about. `constrains` accepts any target and `grounded_in` accepts `Source
    Table` and `Document`, so the schema always had a way to say it; nothing
    asked.

    Read once per sync, so widening a verb in the registry takes effect here
    with no change in this file.
    """
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT key, allowed_source_types AS src, allowed_target_types AS tgt
              FROM helix_edge_type_registry
             WHERE org_id = helix_current_org()
            """
        )
    ).mappings().all()
    out: dict[str, tuple[set[str] | None, set[str] | None]] = {}
    for r in rows:
        src, tgt = r["src"], r["tgt"]
        out[r["key"]] = ({str(v) for v in src} if src else None,
                         {str(v) for v in tgt} if tgt else None)
    return out


def _verb_for(node_type: str, target_type: str | None, chosen: str | None,
              permitted: dict[str, tuple[set[str] | None, set[str] | None]],
              ) -> str | None:
    """The most meaningful verb permitted between THESE TWO node types.

    Returns None when the registry allows nothing between the pair, which is a
    schema gap and is reported as a refusal rather than papered over.
    """
    def ok(verb: str) -> bool:
        if verb not in permitted:
            return False
        sources, targets = permitted[verb]
        if sources is not None and node_type not in sources:
            return False
        return target_type is None or targets is None or target_type in targets

    for verb in (
        *( (chosen,) if chosen in VERBS else () ),
        *TARGET_PREFERRED.get(target_type or "", ()),
        *PREFERRED.get(node_type, ("governs", "constrains")),
        *VERBS,
        *LAST_RESORT,
    ):
        if verb and ok(verb):
            return verb
    return None

_SLUG = re.compile(r"[^a-z0-9]+")


def _slug(text: str) -> str:
    return _SLUG.sub("-", str(text).lower()).strip("-") or "artifact"


def _path_for(artifact: dict[str, Any]) -> str:
    """Stable, readable, and unique — in that order of importance.

    The title makes it readable and the id makes it unique. Two policies named
    "Compensation access" from different documents are different instructions,
    and a path that collided would let the second silently supersede the first.
    """
    folder = FOLDER.get(str(artifact["kind"]), "context/policies")
    return f"{folder}/{_slug(artifact['title'])[:60]}-{str(artifact['id'])[:8]}"


def _condition_in_words(condition: dict[str, Any] | None) -> str:
    """The fallback body's version of the condition. Deterministic on purpose."""
    if not condition:
        return "It applies to everyone, in every case."
    parts: list[str] = []
    for key, value in condition.items():
        field = str(key).strip().lower()
        if field == "self":
            parts.append("the record is their own" if value
                         else "the record belongs to somebody else")
        elif field in ("role", "subject.role", "actor.role"):
            parts.append(f"the person asking is {value}")
        elif field in ("min_role", "role_at_least", "grade_at_least"):
            parts.append(f"the person asking is {value} or more senior")
        elif field in ("target_role", "subject_role"):
            parts.append(f"the person asked about is {value}")
        elif field in ("jurisdiction", "geography", "country"):
            parts.append(f"the request is in {value}")
        elif field in ("classification", "sensitivity"):
            parts.append(f"the information is classified {value}")
        else:
            parts.append(f"{field} is {value}")
    return "It applies when " + ", and ".join(parts) + "."


def _fallback_body(artifact: dict[str, Any], targets: list[dict[str, Any]]) -> str:
    """A body written from the fields alone, used when the model call fails.

    Plainer than the generated one and always available. A concept with no body
    is a node somebody clicks and learns nothing from.
    """
    effect = artifact.get("effect") or {}
    action = str(effect.get("action") or "inform")
    lines = [
        "## What this says",
        "",
        str(artifact.get("statement") or "").strip(),
        "",
        "## When it applies",
        "",
        _condition_in_words(artifact.get("condition")),
    ]
    if artifact.get("effective_from") or artifact.get("effective_to"):
        lines += ["", f"In force {artifact.get('effective_from') or 'from the outset'}"
                      f" to {artifact.get('effective_to') or 'further notice'}."]
    if targets:
        lines += ["", "## Why it reaches what it reaches", ""]
        lines += [f"Applies to {t['title']}, which this instruction {action}s."
                  for t in targets]
    if artifact.get("quote"):
        lines += ["", "## Where it comes from", "",
                  f"> {str(artifact['quote']).strip()}", "",
                  f"— {artifact.get('source_document') or 'an authored document'}"]
    return "\n".join(lines).rstrip() + "\n"


def _parse(raw: Any) -> dict[str, Any]:
    # Shared extractor -- see `model/jsonish`.
    from ..model.jsonish import parse_object  # noqa: PLC0415

    return parse_object(raw) or {}


def approved(scoped, *, lake_id: uuid.UUID,
             product_id: uuid.UUID | None) -> list[dict[str, Any]]:
    """Approved artifacts with at least one resolved binding.

    An unbound artifact is excluded deliberately: it names something this
    product does not model, so there is nothing to link it to, and a node
    hanging off nothing in the Atlas reads as a modelling failure rather than as
    the unbound artifact it is. The registry already reports those.
    """
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT a.id, a.kind, a.title, a.statement, a.quote, a.condition,
                   a.effect, a.scope, a.priority, a.authority, a.jurisdiction,
                   a.effective_from, a.effective_to, a.source_document,
                   a.confidence, a.extracted_by,
                   coalesce(
                     (SELECT jsonb_agg(DISTINCT jsonb_build_object(
                                'concept_id', b.concept_id,
                                'mention', b.mention, 'role', b.role))
                        FROM helix_context_bindings b
                       WHERE b.artifact_id = a.id AND b.concept_id IS NOT NULL),
                     '[]'::jsonb) AS bindings
              FROM helix_context_artifacts a
             WHERE a.lake_id = :lake
               AND a.product_id IS NOT DISTINCT FROM :pid
               AND a.recorded_to IS NULL
               AND a.state = 'approved'
             ORDER BY a.kind, a.title
            """
        ),
        {"lake": lake_id, "pid": product_id},
    ).mappings().all()
    return [dict(r) for r in rows if r["bindings"]]


def _targets(scoped, bindings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Bound concepts, with the path and type an edge needs to be legal."""
    ids = [b["concept_id"] for b in bindings if b.get("concept_id")]
    if not ids:
        return []
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT c.id, c.path::text AS path, c.title, nt.key AS node_type
              FROM helix_concepts c
              JOIN helix_node_type_registry nt ON nt.id = c.node_type_id
             WHERE c.id = ANY(CAST(:ids AS uuid[]))
               AND c.recorded_to IS NULL
            """
        ),
        {"ids": [str(i) for i in ids]},
    ).mappings().all()
    return [dict(r) for r in rows]


def _document_concept(scoped, *, lake_id: uuid.UUID, product_id: uuid.UUID | None,
                      name: str | None) -> uuid.UUID | None:
    """The Document this artifact was quoted from, if it is still in the model.

    This is the citation, as an edge. A refusal that cites `HR Policy.pdf` is
    defensible only if a reader can get from the refusal to the passage, and
    `grounded_in` is the path they walk.
    """
    if not name:
        return None
    row = scoped.session.execute(
        sqltext(
            """
            SELECT c.id
              FROM helix_concepts c
              JOIN helix_node_type_registry nt ON nt.id = c.node_type_id
             WHERE c.lake_id = :lake
               AND c.product_id IS NOT DISTINCT FROM :pid
               AND c.recorded_to IS NULL
               AND nt.key = 'Document'
               AND c.title = :name
             LIMIT 1
            """
        ),
        {"lake": lake_id, "pid": product_id, "name": name},
    ).first()
    return row.id if row else None


#: Artifacts drafted at once. The model call per artifact is a 200-word
#: generation against a long prompt and the client allows it 300 seconds, so
#: running them one after another is how a five-artifact sync becomes a
#: twenty-minute request. They are independent readings, so they go together.
MAX_WORKERS = 4


def _draft(complete: Callable[[str], Any], artifact: dict[str, Any],
           targets: list[dict[str, Any]]) -> dict[str, Any]:
    """The model half: the prose body, the verbs, the summary.

    Pure — no session, no writes. That is what makes it safe to run several at
    once while the database work stays on one thread, and it is why the whole of
    `run` is not simply thrown at a pool.
    """
    raw = complete(prompt_library.fill(
        "sync",
        kind=artifact["kind"], title=artifact["title"],
        statement=artifact["statement"],
        condition=json.dumps(artifact.get("condition") or {}),
        effect=json.dumps(artifact.get("effect") or {}),
        quote=str(artifact.get("quote") or "").replace(chr(34), chr(39)),
        source_document=artifact.get("source_document") or "unknown",
        authority=artifact.get("authority") or "not stated",
        effective=(f"{artifact.get('effective_from') or 'the outset'} "
                   f"to {artifact.get('effective_to') or 'further notice'}"),
        targets="\n".join(
            f"  - {t['title']}  (a {t['node_type']}, at {t['path']})"
            for t in targets),
    ))
    parsed = _parse(raw)
    verbs: dict[str, str] = {}
    for e in parsed.get("edges") or []:
        if not isinstance(e, dict):
            continue
        verb = str(e.get("verb") or "").strip()
        # Kept as the agent wrote it. Whether it is USABLE depends on the
        # source node type, which this function does not know — `_verb_for`
        # decides, against the registry, at the point of writing.
        verbs[str(e.get("target") or "").strip()] = verb
    return {
        "body": str(parsed.get("body_md") or "").strip() or None,
        "summary": str(parsed.get("summary") or "").strip() or None,
        "verbs": verbs,
    }


def run(
    scoped,
    complete: Callable[[str], Any] | None,
    *,
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None,
    actor,
    narrate: Callable[[str, dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Write every approved artifact into the model. Idempotent."""
    from ..graph.repository import ConceptWrite, write_concept, write_edge

    say = narrate or (lambda *_a, **_k: None)
    items = approved(scoped, lake_id=lake_id, product_id=product_id)
    say("sync_start", {"artifacts": len(items)})
    if not items:
        return {"concepts": 0, "edges": 0, "artifacts": 0,
                "note": "No approved artifact is bound to a concept yet."}

    concepts = 0
    edges = 0
    refused: list[dict[str, Any]] = []
    written: list[dict[str, Any]] = []
    # Read ONCE. Every edge below is checked against it, so a verb widened in
    # the registry takes effect with no change here.
    permitted = _permitted(scoped)

    # Targets are read ONCE, on this thread, before anything is drafted. The
    # drafting runs on a pool and must not touch the session.
    plan = [(a, _targets(scoped, a["bindings"])) for a in items]
    plan = [(a, t) for a, t in plan if t]

    # ---- the model half, all at once ---------------------------------------
    drafts: dict[str, dict[str, Any]] = {}
    if complete is not None and plan:
        from concurrent.futures import ThreadPoolExecutor

        say("sync_drafting", {"artifacts": len(plan)})

        def _one(pair):
            artifact, targets = pair
            try:
                return str(artifact["id"]), _draft(complete, artifact, targets), None
            except Exception as exc:  # noqa: BLE001
                # NAMED, NEVER SWALLOWED. The artifact still lands, with a body
                # written from its own fields — a plainer node beats no node.
                log.warning("context/sync: model pass failed for %r: %s",
                            artifact["title"], exc)
                return str(artifact["id"]), None, type(exc).__name__

        # Ceiling from the model -- see `model/pacing.py`. A 429 here loses an
        # artifact's drafted body, which lands as a plainer node and looks like
        # a choice rather than a refusal.
        from ..model import pacing  # noqa: PLC0415

        workers = min(MAX_WORKERS, len(plan), pacing.pace_of(complete).max_concurrency)
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            for artifact_id, draft, failure in pool.map(_one, plan):
                if draft is not None:
                    drafts[artifact_id] = draft
                else:
                    say("sync_degraded", {"artifact": artifact_id, "why": failure})

    # ---- the database half, one thread -------------------------------------
    for artifact, targets in plan:
        path = _path_for(artifact)
        node_type = NODE_TYPE.get(str(artifact["kind"]), "Policy")

        say("sync_artifact", {"title": artifact["title"], "kind": artifact["kind"],
                              "path": path, "targets": len(targets)})

        draft = drafts.get(str(artifact["id"])) or {}
        chosen: dict[str, str] = draft.get("verbs") or {}
        summary = draft.get("summary")
        body = draft.get("body") or _fallback_body(artifact, targets)

        # ---- the concept ---------------------------------------------------
        concept_id = write_concept(
            scoped, lake_id=lake_id, product_id=product_id, actor=actor,
            record_ledger=True,
            reason=f"Context sync: approved {artifact['kind']}.",
            spec=ConceptWrite(
                path=path,
                node_type=node_type,
                title=artifact["title"],
                description=summary or artifact["statement"],
                body_md=body,
                # The frontmatter is what makes this auditable from the file
                # alone, with no platform in the way: which artifact it came
                # from, which sentence, which document, and whether it enforces.
                frontmatter={
                    "layer": "context",
                    "context_artifact_id": str(artifact["id"]),
                    "context_kind": artifact["kind"],
                    "enforces": artifact["kind"] in
                                ("guardrail", "policy", "authority", "exception"),
                    "condition": artifact.get("condition") or {},
                    "effect": artifact.get("effect") or {},
                    "scope": artifact.get("scope"),
                    "authority": artifact.get("authority"),
                    "jurisdiction": artifact.get("jurisdiction"),
                    "quote": artifact.get("quote"),
                    "source_document": artifact.get("source_document"),
                    "extracted_by": artifact.get("extracted_by"),
                    "confidence": artifact.get("confidence"),
                },
                # `active`, not `draft`: a person has already approved this and it
                # is enforcing at runtime. A concept the Atlas shows as a draft
                # while the resolver refuses people with it is the two halves of
                # the product disagreeing in public.
                lifecycle="active",
                effective_from=artifact.get("effective_from"),
                effective_to=artifact.get("effective_to"),
            ),
        )
        concepts += 1

        # ---- what it governs ------------------------------------------------
        for target in targets:
            # ASKED OF THE REGISTRY, NOT ASSUMED. The old line was
            # `chosen.get(path) or FALLBACK_VERB`, and the fallback was
            # `constrains` — whose permitted SOURCES are Business Rule,
            # Anti-Pattern, Policy and Guardrail. A procedure or a glossary term
            # was refused, retried with the same verb, and refused again.
            wanted = chosen.get(target["path"]) or None
            verb = _verb_for(node_type, target.get("node_type"), wanted, permitted)
            if verb is None:
                refused.append({"artifact": artifact["title"],
                                "target": target["title"], "verb": wanted,
                                "why": f"the registry permits no verb from a "
                                       f"{node_type!r} to a "
                                       f"{target.get('node_type')!r}"})
                continue

            props: dict[str, Any] = {"from_context_artifact": str(artifact["id"])}
            if wanted and wanted != verb:
                # The downgrade is RECORDED. An edge drawn with a weaker verb
                # than the sentence supports is still a claim somebody may have
                # to defend, and the reviewer should be able to see it was the
                # schema that narrowed it and not the reading.
                props["verb_downgraded_from"] = wanted
            try:
                write_edge(
                    scoped, lake_id=lake_id, product_id=product_id,
                    from_id=concept_id, to_id=target["id"], edge_type=verb,
                    actor=actor, provenance="human",
                    properties=props, record_ledger=False,
                )
                edges += 1
            except Exception as exc:  # noqa: BLE001
                # Still refused — a TARGET-side rule, or a cardinality the
                # registry enforces. Reported, never swallowed: a node the Atlas
                # draws floating is the failure this module exists to prevent.
                refused.append({"artifact": artifact["title"],
                                "target": target["title"], "verb": verb,
                                "why": str(exc)[:160]})

        # ---- the citation ---------------------------------------------------
        doc_id = _document_concept(scoped, lake_id=lake_id, product_id=product_id,
                                   name=artifact.get("source_document"))
        if doc_id:
            try:
                write_edge(
                    scoped, lake_id=lake_id, product_id=product_id,
                    from_id=concept_id, to_id=doc_id, edge_type="grounded_in",
                    actor=actor, provenance="human",
                    properties={"quote": artifact.get("quote")},
                    record_ledger=False,
                )
                edges += 1
            except Exception as exc:  # noqa: BLE001
                log.info("context/sync: citation edge refused: %s", exc)

        written.append({"title": artifact["title"], "kind": artifact["kind"],
                        "path": path, "concept_id": str(concept_id),
                        "node_type": node_type,
                        "governs": [t["title"] for t in targets]})

    say("sync_done", {"concepts": concepts, "edges": edges,
                      "refused": len(refused), "written": written[:12]})
    return {"artifacts": len(items), "concepts": concepts, "edges": edges,
            "refused": refused, "written": written}
