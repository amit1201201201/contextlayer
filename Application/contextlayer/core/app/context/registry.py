"""Persisting artifacts, binding them to the model, and handling a re-upload.

Two things here are load-bearing and neither is obvious.

**Binding is what makes an artifact enforceable.** An extractor returns the
words the document used — "Compensation", "Associate", "Partner". Until those
resolve to concepts this product actually models, the artifact is a sentence in
a table. Worse: at runtime it would never match, and a policy that never matches
is indistinguishable from permission. So an artifact with no resolved binding is
surfaced as UNBOUND and cannot be approved.

**A re-upload must not silently double the policy.** Somebody returns in ten
days with `Leave Policy v2`. If v1 stays live beside it the resolver now holds
two instructions about the same thing, and which one wins depends on row order.
`supersede` closes the old one at the moment the new one takes effect — record
time, so the old row is still readable and "what did we enforce in August" stays
answerable, which is the property the whole bitemporal model exists for.
"""
from __future__ import annotations

import logging
import uuid
from datetime import date
from typing import Any, Iterable

from sqlalchemy import text as sqltext

from .artifacts import Artifact, Binding, normalise_role, sanitise

log = logging.getLogger(__name__)


# --------------------------------------------------------------------------- #
#  Binding
# --------------------------------------------------------------------------- #
def bind(scoped, artifacts: Iterable[Artifact], *, lake_id: uuid.UUID,
         product_id: uuid.UUID | None) -> None:
    """Resolve every mention against the product's concepts, in place.

    Matched on TITLE, case-folded, then on alias. Title first because that is
    what a document says — a policy names "Compensation", not
    `org_hrcore_db/tables/public--payslips`. The path is how the model stores
    it; the title is how a person refers to it, and these artifacts are written
    by people.
    """
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT c.id, c.title, c.frontmatter
              FROM helix_concepts c
             WHERE c.lake_id = :lake
               AND (c.product_id IS NULL OR c.product_id = :pid)
               AND c.recorded_to IS NULL
               AND c.lifecycle <> 'retired'
            """
        ),
        {"lake": lake_id, "pid": product_id},
    ).mappings().all()

    by_name: dict[str, uuid.UUID] = {}
    for r in rows:
        title = str(r["title"] or "").strip().lower()
        if title:
            by_name.setdefault(title, r["id"])
        # Aliases are how house language reaches the model — the Terminology
        # agent's whole purpose — so they resolve here too.
        for alias in (r["frontmatter"] or {}).get("aliases") or []:
            key = str(alias).strip().lower()
            if key:
                by_name.setdefault(key, r["id"])

    for art in artifacts:
        for b in art.bindings:
            b.concept_id = by_name.get(b.mention.strip().lower())


# --------------------------------------------------------------------------- #
#  Writing
# --------------------------------------------------------------------------- #
def save(scoped, artifacts: Iterable[Artifact], *, lake_id: uuid.UUID,
         product_id: uuid.UUID | None, run_id: uuid.UUID | None) -> list[uuid.UUID]:
    """Write drafts. They land `proposed`; nothing here enforces anything yet."""
    ids: list[uuid.UUID] = []
    for art in artifacts:
        # CORRECTED BEFORE POSTGRES REFUSES IT. Four CHECKs on this table are
        # reachable from model output, and each one fails the INSERT inside the
        # transaction carrying every artifact written before it — so one bad
        # value costs the entire run, not the sentence that produced it.
        for note in sanitise(art):
            log.info("context: %r — %s", art.title, note)
        row = scoped.session.execute(
            sqltext(
                """
                INSERT INTO helix_context_artifacts
                    (org_id, lake_id, product_id, run_id, kind, title, statement,
                     condition, effect, scope, jurisdiction, priority, authority,
                     effective_from, effective_to, source_document, quote,
                     extracted_by, confidence, state)
                VALUES (helix_current_org(), :lake, :pid, :run, :kind, :title, :stmt,
                        CAST(:cond AS jsonb), CAST(:eff AS jsonb), :scope, :juris,
                        :prio, :auth, :eff_from, :eff_to, :doc, :quote, :by,
                        :conf, 'proposed')
                RETURNING id
                """
            ),
            {
                "lake": lake_id, "pid": product_id, "run": run_id,
                "kind": art.kind, "title": art.title, "stmt": art.statement,
                "cond": _json(art.condition), "eff": _json(art.effect),
                "scope": art.scope, "juris": art.jurisdiction,
                "prio": art.priority, "auth": art.authority,
                "eff_from": art.effective_from, "eff_to": art.effective_to,
                "doc": art.source_document, "quote": art.quote,
                "by": art.extracted_by, "conf": art.confidence,
            },
        ).first()
        if row is None:  # pragma: no cover - INSERT ... RETURNING always returns
            continue
        artifact_id = row.id
        ids.append(artifact_id)
        for b in art.bindings:
            # Normalised again rather than trusted. `record` runs for every
            # caller, not only the extractor, and the CHECK below it fails the
            # WHOLE RUN — this is the last place a bad role is still cheap.
            role, _ = normalise_role(b.role)
            scoped.session.execute(
                sqltext(
                    """
                    INSERT INTO helix_context_bindings
                        (org_id, artifact_id, concept_id, mention, role)
                    VALUES (helix_current_org(), :a, :c, :m, :r)
                    """
                ),
                {"a": artifact_id, "c": b.concept_id, "m": b.mention, "r": role},
            )
    return ids


def _json(value: Any) -> str:
    import json
    return json.dumps(value or {})


# --------------------------------------------------------------------------- #
#  Supersession — the half that makes a second upload safe
# --------------------------------------------------------------------------- #
def supersede(scoped, *, lake_id: uuid.UUID, product_id: uuid.UUID | None,
              new_ids: Iterable[uuid.UUID]) -> list[dict[str, Any]]:
    """Close older artifacts that the new ones replace.

    **What counts as "replaces".** Same kind, same resolved concepts, same
    effect action. That triple is the claim an artifact makes — *who*, *about
    what*, *with what consequence* — and two live rows making the same claim is
    the ambiguity this exists to remove.

    Deliberately NOT matched on title or wording: `v2` of a policy is reworded
    precisely because it changed, so matching on text would let the pair coexist
    and the resolver would then hold both.

    Deliberately NOT automatic across DIFFERENT effects: a document that adds a
    new refusal alongside an old one is adding, not replacing, and collapsing
    those would delete a control nobody agreed to remove.

    Closes on RECORD time. The old row stays readable, so "what did we enforce
    in August" keeps its answer — which is the only reason to carry a bitemporal
    model at all.
    """
    ids = list(new_ids)
    if not ids:
        return []

    incoming = scoped.session.execute(
        sqltext(
            """
            SELECT a.id, a.kind, a.effect->>'action' AS action, a.effective_from,
                   coalesce(
                     (SELECT array_agg(DISTINCT b.concept_id::text ORDER BY b.concept_id::text)
                        FROM helix_context_bindings b
                       WHERE b.artifact_id = a.id AND b.concept_id IS NOT NULL),
                     ARRAY[]::text[]
                   ) AS concepts
              FROM helix_context_artifacts a
             WHERE a.id = ANY(:ids)
               -- ONLY AN APPROVED ARTIFACT MAY CLOSE ANOTHER.
               --
               -- Found by running it: uploading v2 of a policy closed the
               -- APPROVED v1 while v2 was still only `proposed`, so the control
               -- lapsed the moment a new document arrived. An Associate who had
               -- been refused was allowed, and nothing said so — the most
               -- dangerous shape a security change can take, because the
               -- screen showed a successful upload.
               --
               -- Supersession is therefore an effect of APPROVAL, not of
               -- ingestion. v1 keeps enforcing until a person agrees that v2
               -- replaces it, and the overlap is the safe direction: two live
               -- policies that say nearly the same thing refuse slightly too
               -- much, where a gap refuses nothing at all.
               AND a.state = 'approved'
            """
        ),
        {"ids": ids},
    ).mappings().all()

    closed: list[dict[str, Any]] = []
    for new in incoming:
        if not new["concepts"]:
            # An unbound artifact supersedes nothing. It cannot be enforced, so
            # letting it close a policy that CAN be would remove a live control
            # and replace it with one that never fires.
            continue
        older = scoped.session.execute(
            sqltext(
                """
                SELECT a.id, a.title, a.effective_from
                  FROM helix_context_artifacts a
                 WHERE a.lake_id = :lake
                   AND a.product_id IS NOT DISTINCT FROM :pid
                   AND a.recorded_to IS NULL
                   AND a.id <> :new
                   AND a.kind = :kind
                   AND a.effect->>'action' IS NOT DISTINCT FROM :action
                   AND a.state IN ('proposed','approved')
                   AND coalesce(
                         (SELECT array_agg(DISTINCT b.concept_id::text ORDER BY b.concept_id::text)
                            FROM helix_context_bindings b
                           WHERE b.artifact_id = a.id AND b.concept_id IS NOT NULL),
                         ARRAY[]::text[]
                       ) = :concepts
                """
            ),
            {
                "lake": lake_id, "pid": product_id, "new": new["id"],
                "kind": new["kind"], "action": new["action"],
                "concepts": new["concepts"],
            },
        ).mappings().all()

        for old in older:
            # A DATED HANDOVER, NOT A DELETION.
            #
            # Found by running it with a real document: v2 said "Effective 1
            # October", the Temporal agent read that correctly, and the resolver
            # correctly refused to apply a policy not yet in force. Closing v1
            # on RECORD time at the moment v2 was approved therefore left SIX
            # WEEKS WITH NO POLICY AT ALL — an Associate could read compensation
            # from late August until October, and every screen said the change
            # had succeeded.
            #
            # Valid time is exactly the tool for this. v1 stays live and keeps
            # enforcing until the day before v2 takes effect; v2 takes over on
            # its own date. The handover is continuous by construction rather
            # than by whoever remembers to check.
            # ...BUT ONLY WHERE THERE IS A WINDOW TO HAND OVER.
            #
            # Found by running it: v2 carried the same start date as v1, so
            # "keep v1 until the day before" asked for an artifact that ends
            # 2025-12-31 and begins 2026-01-01. The table's own check constraint
            # refused it and the whole approval failed with a 500 — the policy
            # stayed unapproved and the steward saw a platform error, not a
            # decision they could act on.
            #
            # A replacement that starts on or before the incumbent's own start
            # leaves the incumbent no day in force at all. There is nothing to
            # date, so the handover is immediate and record time is the right
            # clock — the same branch a replacement with no date takes.
            _starts = new["effective_from"]
            _dated = _starts is not None and (
                old["effective_from"] is None or _starts > old["effective_from"]
            )
            if _dated:
                scoped.session.execute(
                    sqltext(
                        """
                        UPDATE helix_context_artifacts
                           SET effective_to = LEAST(
                                 COALESCE(effective_to,
                                          CAST(:starts AS date) - 1),
                                 CAST(:starts AS date) - 1),
                               superseded_by_id = :new
                         WHERE id = :old
                        """
                    ),
                    {"new": new["id"], "old": old["id"],
                     "starts": _starts},
                )
                closed.append({
                    "superseded": str(old["id"]), "title": old["title"],
                    "by": str(new["id"]), "handover": str(new["effective_from"]),
                    "note": (
                        "kept in force until the day before the replacement "
                        "takes effect"
                    ),
                })
                continue

            # No date on the replacement — or a date no later than the one it
            # replaces — means it is in force NOW, so the handover is immediate
            # and record time is the right clock.
            scoped.session.execute(
                sqltext(
                    """
                    UPDATE helix_context_artifacts
                       SET recorded_to = now(),
                           superseded_by_id = :new,
                           state = 'superseded'
                     WHERE id = :old
                    """
                ),
                {"new": new["id"], "old": old["id"]},
            )
            scoped.session.execute(
                sqltext(
                    "UPDATE helix_context_artifacts SET overrides_id = :old WHERE id = :new"
                ),
                {"old": old["id"], "new": new["id"]},
            )
            closed.append({"superseded": str(old["id"]), "title": old["title"],
                           "by": str(new["id"]), "handover": "immediate"})
    return closed


# --------------------------------------------------------------------------- #
#  Reading
# --------------------------------------------------------------------------- #
def published_ids(scoped, *, lake_id: uuid.UUID,
                  product_id: uuid.UUID | None) -> set[str]:
    """Which approved artifacts have actually REACHED the repository.

    Approving an artifact makes it enforce. It does NOT put it in the
    repository, the graph or the Atlas — `context:sync` does that, and it is a
    separate action on a different screen. Somebody who approves a hundred
    policies and then looks at the Atlas sees `Context · 0` and reasonably
    concludes the product lost their work.

    Nothing recorded the difference, so nothing could show it. This reads it
    back from the concepts themselves: `sync` stamps `context_artifact_id` into
    the frontmatter of every concept it writes, which is a truer answer than a
    `synced_at` column would be — a concept deleted or superseded afterwards
    stops counting, exactly as it should.
    """
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT DISTINCT frontmatter->>'context_artifact_id' AS aid
              FROM helix_concepts
             WHERE lake_id = :lake
               AND product_id IS NOT DISTINCT FROM :pid
               AND recorded_to IS NULL
               AND frontmatter ? 'context_artifact_id'
            """
        ),
        {"lake": lake_id, "pid": product_id},
    ).scalars().all()
    return {r for r in rows if r}


def live(scoped, *, lake_id: uuid.UUID, product_id: uuid.UUID | None,
         states: tuple[str, ...] = ("proposed", "approved"),
         on: date | None = None) -> list[dict[str, Any]]:
    """Artifacts as they stand, with their bindings and whether they resolved."""
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT a.*,
                   coalesce(
                     (SELECT jsonb_agg(jsonb_build_object(
                                'mention', b.mention, 'role', b.role,
                                'concept_id', b.concept_id,
                                'concept', c.title)
                             ORDER BY b.mention)
                        FROM helix_context_bindings b
                        LEFT JOIN helix_concepts c
                               ON c.id = b.concept_id AND c.recorded_to IS NULL
                       WHERE b.artifact_id = a.id),
                     '[]'::jsonb) AS bindings
              FROM helix_context_artifacts a
             WHERE a.lake_id = :lake
               AND a.product_id IS NOT DISTINCT FROM :pid
               AND a.recorded_to IS NULL
               AND a.state = ANY(:states)
             ORDER BY (a.kind IN ('guardrail','policy','authority','exception')) DESC,
                      a.kind, a.title
            """
        ),
        {"lake": lake_id, "pid": product_id, "states": list(states)},
    ).mappings().all()

    day = on or date.today()
    out: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        bindings = item.get("bindings") or []
        item["unbound"] = [b["mention"] for b in bindings if not b.get("concept_id")]
        # ENFORCEABLE MEANS WHAT THE RUNTIME DOES, and nothing else.
        #
        # `resolve._matches` fires on ANY overlap between an artifact's resolved
        # bindings and the request's subjects, and `decide` accepts an artifact
        # with at least one. This said "all mentions must resolve", so the UI
        # disabled Approve on artifacts the API would have accepted and the
        # runtime would have enforced — a flag that disagrees with the engine it
        # describes is worse than no flag, because it is believed.
        #
        # `unbound` stays, as the advisory it is: those mentions cannot
        # contribute to a match, which is worth seeing before approving.
        item["enforceable"] = any(b.get("concept_id") for b in bindings)
        item["in_force"] = (
            (r["effective_from"] is None or r["effective_from"] <= day)
            and (r["effective_to"] is None or r["effective_to"] >= day)
        )
        out.append(item)
    return out


def retire_all(scoped, *, lake_id: uuid.UUID, product_id: uuid.UUID | None,
               actor: uuid.UUID | None = None) -> int:
    """Close every live artifact on this layer. Returns how many were closed.

    WHAT "CLEAR" MEANS HERE, AND WHAT IT DOES NOT.

    `supersede` retires an artifact only when a NEW one makes the same claim —
    same kind, same concepts, same effect. That is right for re-reading the same
    policy, and it is why authoring a DIFFERENT document adds to the registry
    instead of replacing it: nothing in the new set claims what the old set
    claimed, so nothing is closed and the two accumulate. A steward who wants to
    start again has no way to say so.

    THIS CLOSES ON RECORD TIME, IT DOES NOT DELETE. Same mechanism `supersede`
    uses — `recorded_to = now()` — so the rows stay readable and "what was this
    product enforcing in August" keeps its answer. A DELETE would make that
    question unanswerable, and the whole reason these tables are bitemporal is
    that somebody eventually asks it.

    `superseded`, NOT a new `retired` state. The table's CHECK admits exactly
    four states — proposed, approved, rejected, superseded — so inventing a
    fifth means a migration, and this needs none of what a migration buys.
    `superseded` is also the honest word: the artifact is closed and not live,
    with no successor named because there is none. `rejected` would be wrong —
    that says a person judged the artifact incorrect, and clearing the layer
    says nothing about whether any individual artifact was right.

    SCOPED TO ONE LAYER. `product_id IS NOT DISTINCT FROM :prod` rather than
    `= :prod`, because a lake-level layer carries NULL there and `= NULL` is
    never true — the lake's own artifacts would silently survive a clear that
    reported success.
    """
    rows = scoped.session.execute(
        sqltext(
            """
            UPDATE helix_context_artifacts
               SET recorded_to = now(),
                   state = 'superseded' 
             WHERE lake_id = :lake
               AND product_id IS NOT DISTINCT FROM :prod
               AND recorded_to IS NULL
               AND state IN ('proposed', 'approved')
            RETURNING id
            """
        ),
        {"lake": lake_id, "prod": product_id},
    ).scalars().all()
    return len(rows)


def decide(scoped, artifact_id: uuid.UUID, *, state: str, actor: uuid.UUID | None,
           reason: str | None) -> list[dict[str, Any]]:
    """Approve or reject. Approval is what makes an artifact enforceable.

    Refuses to approve an UNBOUND artifact. At runtime it could never match, so
    approving it records agreement to a control that does not exist — which is
    worse than having no policy, because somebody believes there is one.
    """
    if state not in ("approved", "rejected"):
        raise ValueError(f"unknown decision {state!r}")

    if state == "approved":
        bound = scoped.session.execute(
            sqltext(
                """
                SELECT count(*) FILTER (WHERE concept_id IS NOT NULL) AS resolved,
                       count(*) AS total
                  FROM helix_context_bindings WHERE artifact_id = :a
                """
            ),
            {"a": artifact_id},
        ).mappings().first()
        if not bound or not bound["resolved"]:
            raise ValueError(
                "This artifact is not bound to any concept in this product, so it "
                "could never match at runtime. Bind it first, or reject it."
            )

    scoped.session.execute(
        sqltext(
            """
            UPDATE helix_context_artifacts
               SET state = :s, decided_by = :who, decided_at = now(),
                   decision_reason = :why
             WHERE id = :a AND recorded_to IS NULL
            """
        ),
        {"s": state, "who": actor, "why": reason, "a": artifact_id},
    )

    # APPROVAL IS WHAT RETIRES THE OLD VERSION, and the only thing that does.
    # Until this moment v1 was still enforcing, which is what kept the control
    # continuous across the upload of v2.
    if state == "approved":
        row = scoped.session.execute(
            sqltext(
                "SELECT lake_id, product_id FROM helix_context_artifacts "
                "WHERE id = :a"
            ),
            {"a": artifact_id},
        ).mappings().first()
        if row is not None:
            return supersede(scoped, lake_id=row["lake_id"],
                             product_id=row["product_id"], new_ids=[artifact_id])
    return []


def rebind(scoped, artifact_id: uuid.UUID, *, mention: str,
           concept_id: uuid.UUID | None) -> None:
    """Point one mention at a concept — or unbind it again.

    THE STEP THE EXTRACTOR CANNOT DO. A policy says "Compensation"; this product
    models `Pay Grade` and `Payslip`. Neither is a synonym in general and only a
    person here knows which the sentence meant, so the extractor reports the gap
    and a steward closes it.

    Deliberately not fuzzy-matched on the way in. A policy bound to the wrong
    concept is worse than one bound to none: the unbound artifact announces
    itself and refuses to be approved, while a mis-bound one is approved,
    enforced, and refuses the wrong people quietly.
    """
    scoped.session.execute(
        sqltext(
            """
            UPDATE helix_context_bindings
               SET concept_id = :c
             WHERE artifact_id = :a AND lower(mention) = lower(:m)
            """
        ),
        {"c": concept_id, "a": artifact_id, "m": mention},
    )


def bindable(scoped, *, lake_id: uuid.UUID,
             product_id: uuid.UUID | None) -> list[dict[str, Any]]:
    """Concepts a steward may bind to, business layer first.

    Ordered by node type rather than alphabetically because a policy is almost
    always about an Entity or a Glossary Term, and burying those under sixty
    Source Tables makes the right answer the hardest to find.
    """
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT c.id, c.title, nt.key AS node_type
              FROM helix_concepts c
              JOIN helix_node_type_registry nt ON nt.id = c.node_type_id
             WHERE c.lake_id = :lake
               AND (c.product_id IS NULL OR c.product_id = :pid)
               AND c.recorded_to IS NULL
               AND c.lifecycle <> 'retired'
             ORDER BY CASE nt.key
                        WHEN 'Entity' THEN 0 WHEN 'Glossary Term' THEN 1
                        WHEN 'Metric' THEN 2 WHEN 'Business Rule' THEN 3
                        ELSE 4 END,
                      c.title
            """
        ),
        {"lake": lake_id, "pid": product_id},
    ).mappings().all()
    return [{"id": str(r["id"]), "title": r["title"], "node_type": r["node_type"]}
            for r in rows]
