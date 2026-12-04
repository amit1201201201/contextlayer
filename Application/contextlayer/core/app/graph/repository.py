"""The concept and edge write path — **supersede-and-insert, never UPDATE**.

Everything that changes the graph goes through here: the Atlas editors, the
Autopilot's UNIFY phase, Pulse derivation, bulk operations. One write path means
one place where the retention guarantee, the type constraints and the edge
vocabulary are enforced, rather than five places that agree until one of them
does not.

**Editing a concept creates a new row and closes the previous one.** The old row
keeps its body text forever. That is the entire basis of the frozen-version
guarantee: a product version pinned to last Tuesday resolves to a record-time
coordinate and keeps reading last Tuesday's graph while stewards carry on
curating underneath — with no duplication and no second copy to keep consistent.

``DELETE`` is revoked from the application role, so this is enforced by the
database rather than by everyone remembering.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any, Iterable, Sequence

from sqlalchemy import text as sqltext

from .. import ledger
from ..db.session import TenantSession
from ..errors import (
    edge_crosses_product,
    edge_direction_invalid,
    edge_type_unregistered,
    not_found,
)
from .registry_seed import valid_targets_for


#: Frontmatter paths that record WHEN a write happened rather than what the
#: concept says. Excluded from the digest — see `content_hash`.
#:
#: Deliberately tiny and dotted rather than a blanket "drop every `at`":
#: `verified.at` is when a HUMAN verified, which is a real change in trust, and
#: `sources[].last_modified` is a fact about the source. Only the automated
#: write's own clock is noise.
_VOLATILE_PATHS: tuple[tuple[str, ...], ...] = (
    ("generated", "at"),
)


def _stable(frontmatter: dict[str, Any]) -> dict[str, Any]:
    """`frontmatter` with the write's own timestamps removed."""
    import copy  # noqa: PLC0415

    out = copy.deepcopy(frontmatter or {})
    for path in _VOLATILE_PATHS:
        node: Any = out
        for key in path[:-1]:
            node = node.get(key) if isinstance(node, dict) else None
            if node is None:
                break
        if isinstance(node, dict):
            node.pop(path[-1], None)
    return out


#: Least to most restrictive. The SAME order the gateway's `MaskingPolicy` uses;
#: two orderings of one vocabulary is how a concept comes to be readable by a
#: policy that was meant to exclude it.
_SENSITIVITY_ORDER = ("public", "internal", "confidential", "pii")


def _most_restrictive(a: str | None, b: str | None) -> str | None:
    """The stricter of two sensitivity classes.

    An UNKNOWN class wins over a known one. A tag nobody registered is exactly
    the case where failing open turns a new label into a leak, and this function
    is used on the write path where that decision becomes durable.
    """
    if a is None:
        return b
    if b is None:
        return a
    if a == b:
        return a
    try:
        return a if _SENSITIVITY_ORDER.index(a) > _SENSITIVITY_ORDER.index(b) else b
    except ValueError:
        # One of them is not in the vocabulary. Prefer the unrecognised one.
        return a if a not in _SENSITIVITY_ORDER else b


def content_hash(frontmatter: dict[str, Any], body: str) -> str:
    """Stable digest of what a concept *says*.

    Used to skip no-op writes and to short-circuit re-embedding. Sorted keys,
    because a re-serialised dict with the same content must hash the same or
    every save looks like a change.

    **The write's own clock is excluded, and that is the whole point.** EXTRACT
    stamps `generated.at` with `datetime.now()` on every run, so the digest of
    an unchanged concept differed on every build and the no-op guard below could
    never fire — not once, for any concept, ever. Measured on the reference
    lake: three builds that changed nothing produced three versions of all 36
    concepts.

    Two harms, and the second is the serious one:

    * **Churn.** Every build superseded every concept, wrote a revision row and
      a ledger entry, and re-embedded. "What changed since the last build" was
      unanswerable because everything had.
    * **A steward's decision was silently reverted.** `sensitivity_upgrade`
      raises a concept's sensitivity in place; the next build wrote a new row
      carrying the machine's suggestion instead, with no conflict and no notice.
      The human override lasted until the next compile.
    """
    material = json.dumps(_stable(frontmatter), sort_keys=True,
                          separators=(",", ":"), default=str)
    return hashlib.sha256((material + "\n" + (body or "")).encode("utf-8")).hexdigest()


@dataclass
class ConceptWrite:
    """One concept to create or supersede."""

    path: str
    node_type: str
    title: str | None = None
    description: str | None = None
    body_md: str | None = None
    frontmatter: dict[str, Any] | None = None
    namespace: str | None = None
    lifecycle: str = "draft"
    sensitivity: str = "internal"
    owner_user_id: uuid.UUID | None = None
    steward_user_id: uuid.UUID | None = None
    effective_from: date | None = None
    effective_to: date | None = None
    ai_summary: str | None = None
    not_definitions: list[dict[str, Any]] | None = None
    connector_version: str | None = None


def _node_type_id(scoped: TenantSession, key: str) -> uuid.UUID:
    # `org_id = helix_current_org()`, not `key` alone.
    #
    # This relied on RLS for the tenant boundary, which is correct under the
    # application role and NOT correct under a superuser — and every local
    # service connects as one. The lookup then returned ANOTHER org's type id,
    # and `helix_concepts`/`helix_edges` carry composite foreign keys on
    # `(org_id, *_type_id)` that rejected it: a compile died on
    # `Key (org_id, edge_type_id)=(…) is not present in helix_edge_type_registry`,
    # which reads as a corrupt registry rather than a cross-tenant read.
    #
    # Defence in depth, not a replacement for RLS: with the predicate here the
    # answer is right whoever is connected.
    row = scoped.session.execute(
        sqltext("SELECT id FROM helix_node_type_registry "
                " WHERE org_id = helix_current_org() AND key = :k"),
        {"k": key},
    ).first()
    if row is None:
        raise not_found(
            message=f"Unknown node type {key!r}.",
            remediation="Register the type through the approval engine first.",
        )
    return row.id


def get_open_concept(
    scoped: TenantSession,
    *,
    lake_id: uuid.UUID,
    path: str,
    namespace: str | None = None,
    product_id: uuid.UUID | None = None,
):
    """The current row for a logical concept in one layer.

    ``IS NOT DISTINCT FROM`` rather than ``=`` on the nullable columns:
    ``namespace = NULL`` matches nothing, so a canonical concept would be
    invisible to its own lookup and every save would insert a duplicate.
    """
    return scoped.session.execute(
        sqltext(
            """
            SELECT * FROM helix_concepts
            WHERE lake_id = :lake AND path = :path
              AND namespace IS NOT DISTINCT FROM :ns
              AND product_id IS NOT DISTINCT FROM :pid
              AND recorded_to IS NULL
            """
        ),
        {"lake": lake_id, "path": path, "ns": namespace, "pid": product_id},
    ).first()


def _repoint_proposals(scoped: TenantSession, *, old_id: uuid.UUID,
                       new_id: uuid.UUID) -> int:
    """Move UNDECIDED proposals from a superseded revision onto its replacement.

    Exactly the argument `_repoint_edges` makes, for the other table that holds
    concept ids. A reconciliation proposal asks "are these two concepts the same
    thing"; a concept is its path, so a new revision at the same path is the
    same subject and the question is unchanged.

    Without this the question quietly rots. `write_edge` resolves endpoints with
    `recorded_to IS NULL`, so applying a proposal whose endpoint has since been
    superseded fails with

        One or both endpoints do not exist in this lake.

    and UNIFY refuses the whole batch. That is what happened to a real Pulse
    refresh: nine questions were raised, a context sync superseded
    `performance_reviews` while they waited for a human, and the answer to all
    nine was then unapplyable because ONE of them pointed at a revision that had
    moved. The reviewer had done nothing wrong and nothing on any screen
    explained it.

    **Only undecided proposals move.** A decided one is history: it recorded an
    answer about the revisions it named, and re-pointing it would rewrite what
    somebody actually agreed to.
    """
    moved = 0
    for column in ("left_concept_id", "right_concept_id"):
        moved += scoped.session.execute(
            sqltext(
                f"UPDATE helix_graph_proposals SET {column} = :new "
                f" WHERE {column} = :old AND state = 'proposed'"
            ),
            {"old": old_id, "new": new_id},
        ).rowcount or 0
    return moved


def _repoint_edges(scoped: TenantSession, *, old_id: uuid.UUID,
                   new_id: uuid.UUID, now) -> int:
    """Move live edges from a superseded concept revision onto its replacement.

    An edge relates two CONCEPTS, and a concept is its path — a new revision at
    the same path is the same concept restated, so the relationship is unchanged
    and the edge is updated in place rather than superseded. Superseding each
    edge on every concept rewrite would double the table per compile to record
    something that did not happen.

    **Only live edges move.** A retired edge is history: it was true of the
    revision it names, and re-pointing it would rewrite what the ledger says was
    asserted at the time.

    **Collisions retire the older row rather than raising.**
    `uq_helix_edges_natural` covers (org, lake, product, from, to, type,
    effective_from). Where a re-point would duplicate an edge that already
    reaches the new revision, the older one is closed — it says the same thing
    about the same pair. Letting the UPDATE fail would abort the surrounding
    compile over a duplicate assertion, which is a far worse outcome than
    collapsing one.
    """
    moved = 0
    for column in ("from_concept_id", "to_concept_id"):
        # Retire what would collide, before moving anything onto the tuple.
        scoped.session.execute(
            sqltext(
                f"""
                UPDATE helix_edges e
                   -- STRICTLY AFTER `recorded_from`, which the table checks.
                   -- Inside one transaction `now()` is the transaction stamp, so
                   -- an edge written moments ago in this same transaction has
                   -- `recorded_from = :now` and closing it at `:now` violates
                   -- `recorded_to > recorded_from` — taking the whole compile
                   -- with it, to collapse one duplicate assertion.
                   SET recorded_to = GREATEST(
                         CAST(:now AS timestamptz),
                         e.recorded_from + interval '1 microsecond')
                 WHERE e.org_id = :org
                   AND e.{column} = :old
                   AND e.recorded_to IS NULL
                   AND EXISTS (
                         SELECT 1 FROM helix_edges d
                          WHERE d.org_id = e.org_id
                            AND d.lake_id = e.lake_id
                            AND d.product_id IS NOT DISTINCT FROM e.product_id
                            AND d.edge_type_id = e.edge_type_id
                            AND d.effective_from IS NOT DISTINCT FROM e.effective_from
                            AND d.recorded_to IS NULL
                            AND d.id <> e.id
                            AND d.{column} = :new
                            AND d.{'to_concept_id' if column == 'from_concept_id'
                                   else 'from_concept_id'}
                              = e.{'to_concept_id' if column == 'from_concept_id'
                                   else 'from_concept_id'}
                   )
                """
            ),
            {"now": now, "org": scoped.org_id, "old": old_id, "new": new_id},
        )
        result = scoped.session.execute(
            sqltext(
                f"""
                UPDATE helix_edges
                   SET {column} = :new, updated_at = now()
                 WHERE org_id = :org
                   AND {column} = :old
                   AND recorded_to IS NULL
                """
            ),
            {"org": scoped.org_id, "old": old_id, "new": new_id},
        )
        moved += result.rowcount or 0
    return moved


def write_concept(
    scoped: TenantSession,
    *,
    lake_id: uuid.UUID,
    spec: ConceptWrite,
    actor: ledger.Actor,
    product_id: uuid.UUID | None = None,
    via_autopilot: bool = False,
    model_registry_id: uuid.UUID | None = None,
    reason: str | None = None,
    record_ledger: bool = True,
) -> uuid.UUID:
    """Create or supersede. Returns the id of the **new** row.

    ``record_ledger=False`` is for **bulk** callers that write one entry for the
    whole operation instead of one per concept. That is the platform's own rule
    for bulk work — *one ledger entry per operation, not N* — and it is also
    what makes bulk work finish: each entry costs an advisory lock, a chain read
    and an insert, which is three round trips to a remote database per concept.
    A caller passing False **must** write a summary entry itself; the chain is
    what makes the ledger evidence rather than a log.

    A write whose content hash is unchanged is a no-op: re-running extraction
    against an unchanged source must not churn the graph, or every nightly Pulse
    cycle would produce a revision per concept and the history becomes unusable.
    """
    now = datetime.now(timezone.utc)
    frontmatter = dict(spec.frontmatter or {})
    frontmatter.setdefault("type", spec.node_type)
    if spec.title:
        frontmatter.setdefault("title", spec.title)
    if spec.not_definitions:
        frontmatter["not"] = spec.not_definitions

    digest = content_hash(frontmatter, spec.body_md or "")
    current = get_open_concept(
        scoped, lake_id=lake_id, path=spec.path, namespace=spec.namespace,
        product_id=product_id,
    )

    if current is not None and current.content_hash == digest:
        return current.id  # genuine no-op

    # ---- A REWRITE MUST NOT LOWER A SENSITIVITY A HUMAN RAISED ------------ #
    #
    # The no-op guard above now protects the common case, but a concept whose
    # body legitimately changed still gets rewritten — and it was rewritten with
    # `spec.sensitivity`, which for every EXTRACT write is the machine's
    # suggestion. A steward who used `sensitivity_upgrade` to mark a column
    # `pii` had that silently undone by the next build that touched the text.
    #
    # The rule is one-directional on purpose, and matches what the steward
    # operation is actually called ("Raise sensitivity"): a rewrite may make a
    # concept MORE restricted — new evidence can reveal PII that was not visible
    # before — and may never make it less. Lowering is a human decision, taken
    # on a surface that records who took it.
    effective_sensitivity = spec.sensitivity
    if current is not None:
        effective_sensitivity = _most_restrictive(
            getattr(current, "sensitivity", None), spec.sensitivity
        )

    new_id = uuid.uuid4()
    node_type_id = _node_type_id(scoped, spec.node_type)

    if current is not None:
        scoped.session.execute(
            sqltext(
                """
                UPDATE helix_concepts
                SET recorded_to = :now, superseded_by_id = :new_id
                WHERE id = :id AND recorded_to IS NULL
                """
            ),
            {"now": now, "new_id": new_id, "id": current.id},
        )

    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_concepts
              (id, org_id, lake_id, product_id, namespace, path, title,
               node_type_id, frontmatter, body_md, ai_summary, description,
               lifecycle, sensitivity, owner_user_id, steward_user_id,
               effective_from, effective_to, recorded_from,
               authored_by_user_id, authored_by_model_registry_id, via_autopilot,
               connector_version, content_hash, not_definitions, data_class)
            VALUES
              (:id, :org, :lake, :pid, :ns, :path, :title, :nt,
               CAST(:fm AS jsonb), :body, :summary, :descr, :life, :sens,
               :owner, :steward, :eff_from, :eff_to, :now,
               :author, :model, :via, :cv, :hash, CAST(:nots AS jsonb), 'content')
            """
        ),
        {
            "id": new_id, "org": scoped.org_id, "lake": lake_id, "pid": product_id,
            "ns": spec.namespace, "path": spec.path, "title": spec.title,
            "nt": node_type_id, "fm": json.dumps(frontmatter, default=str),
            "body": spec.body_md, "summary": spec.ai_summary,
            "descr": spec.description, "life": spec.lifecycle,
            # The steward-preserving value, not the raw spec — see the note above
            # the `new_id` assignment. A machine rewrite may raise a
            # sensitivity and may never lower one.
            "sens": effective_sensitivity, "owner": spec.owner_user_id,
            "steward": spec.steward_user_id, "eff_from": spec.effective_from,
            "eff_to": spec.effective_to, "now": now,
            # Dual attribution surface #3: the concept record itself carries
            # both the human and the model, so an AI-executed edit is never
            # anonymous in the Atlas history.
            "author": actor.on_behalf_of_user_id
            or (uuid.UUID(actor.actor_id) if _is_uuid(actor.actor_id) else None),
            "model": model_registry_id, "via": via_autopilot,
            "cv": spec.connector_version, "hash": digest,
            "nots": json.dumps(spec.not_definitions or [], default=str),
        },
    )

    # ---- THE EDGES FOLLOW THE CONCEPT ------------------------------------
    #
    # Supersede-and-insert gives the concept a NEW ID at the same path, and
    # every edge written against the old row would otherwise be left pointing at
    # a retired revision. The exporter, the projection and the graph all join
    # `recorded_to IS NULL` on both endpoints, so those edges do not come back
    # as broken — they come back as ABSENT, which is why a freshly generated
    # product could report "17 concepts and 0 relationships" while eight
    # accepted `joins_via` edges sat in the table.
    if current is not None:
        _repoint_edges(scoped, old_id=current.id, new_id=new_id, now=now)
        # The other table that holds concept ids. See `_repoint_proposals`: an
        # open question about a concept survives that concept being restated,
        # and a stale id makes the answer unapplyable.
        _repoint_proposals(scoped, old_id=current.id, new_id=new_id)

    _write_revision(scoped, concept_id=new_id, path=spec.path, digest=digest,
                    actor=actor, via_autopilot=via_autopilot,
                    model_registry_id=model_registry_id)

    if record_ledger:
        ledger.write(
            scoped,
            event_type="concept.created" if current is None else "concept.updated",
            actor=actor, subject_kind="concept", subject_id=new_id, lake_id=lake_id,
            payload={
                "path": spec.path, "namespace": spec.namespace,
                "product_id": str(product_id) if product_id else None,
                "superseded": str(current.id) if current is not None else None,
                "reason": reason, "content_hash": digest,
            },
        )
    return new_id


def _write_revision(
    scoped: TenantSession, *, concept_id: uuid.UUID, path: str, digest: str,
    actor: ledger.Actor, via_autopilot: bool, model_registry_id: uuid.UUID | None,
) -> None:
    next_no = scoped.session.execute(
        sqltext(
            "SELECT COALESCE(MAX(revision_no), 0) + 1 FROM helix_concept_revisions "
            "WHERE concept_path = :p"
        ),
        {"p": path},
    ).scalar_one()

    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_concept_revisions
              (id, org_id, concept_path, concept_id, revision_no, content_hash,
               author_id, via_autopilot, model_registry_id, data_class)
            VALUES (:id, :org, :p, :cid, :no, :hash, :author, :via, :model, 'content')
            """
        ),
        {
            "id": uuid.uuid4(), "org": scoped.org_id, "p": path, "cid": concept_id,
            "no": next_no, "hash": digest,
            "author": actor.on_behalf_of_user_id
            or (uuid.UUID(actor.actor_id) if _is_uuid(actor.actor_id) else None),
            "via": via_autopilot, "model": model_registry_id,
        },
    )


def deprecate_concept(
    scoped: TenantSession, *, lake_id: uuid.UUID, concept_id: uuid.UUID,
    actor: ledger.Actor, reason: str,
) -> None:
    """Retire a concept — and **detach any sanctioned computation**.

    *"When it was retired, its SQL was deleted from the sanctioned set."* A
    deprecated metric that stays attestable keeps producing numbers that still
    look governed, which is worse than one that visibly stops working.
    """
    # `updated_at` IS STAMPED BECAUSE THIS IS AN IN-PLACE EDIT. Every other
    # concept write supersedes -- the outgoing row gets `recorded_to`, a new
    # row gets a fresh `recorded_from` -- so "when did this concept last move"
    # is normally answerable from `recorded_from` alone. A retire is the one
    # write that mutates the live row without replacing it, which left it
    # invisible to anything measuring change against the row clock:
    # `graph/resync.status()` reported "nothing has changed" over a product
    # whose concept had just been retired, so nobody was told to re-sync and
    # the projection kept carrying it.
    scoped.session.execute(
        sqltext(
            "UPDATE helix_concepts SET lifecycle = 'retired', updated_at = now() "
            "WHERE id = :id"
        ),
        {"id": concept_id},
    )
    scoped.session.execute(
        sqltext(
            """
            UPDATE helix_attested_computations
            SET detached_at = now(), detached_reason = :reason
            WHERE concept_id = :id AND detached_at IS NULL
            """
        ),
        {"id": concept_id, "reason": reason},
    )
    ledger.write(
        scoped, event_type="concept.deprecated", actor=actor,
        subject_kind="concept", subject_id=concept_id, lake_id=lake_id,
        payload={"reason": reason, "computation_detached": True},
    )


# --------------------------------------------------------------------------- #
#  Edges
# --------------------------------------------------------------------------- #
def write_edge(
    scoped: TenantSession,
    *,
    lake_id: uuid.UUID,
    from_id: uuid.UUID,
    to_id: uuid.UUID,
    edge_type: str,
    actor: ledger.Actor,
    product_id: uuid.UUID | None = None,
    properties: dict[str, Any] | None = None,
    provenance: str = "human",
    #: Overrides the state derived from `provenance`. Legal ONLY where a human
    #: has accepted the write in the same act that produced it — the ontology
    #: engine's accept path, where a person reviewed a pack and approved it. It
    #: exists because `provenance` and `proposal_state` answer different
    #: questions that this function used to conflate: who AUTHORED the edge, and
    #: who AGREED to it. A machine-authored edge a human approved is `inferred`
    #: AND `accepted`, and there was no way to say that — so the engine said
    #: `human`, and 447 machine-drawn arrows were recorded as human-asserted
    #: fact, stamped with the id of whoever clicked build.
    state_override: str | None = None,
    inferred_by_rule: str | None = None,
    confidence: float | None = None,
    effective_from: date | None = None,
    record_ledger: bool = True,
) -> uuid.UUID:
    """Create one typed edge, validated against the vocabulary.

    Three refusals, each with an error that says what *is* allowed — because
    "invalid edge type" tells an author nothing and teaches them to route around
    validation rather than satisfy it.
    """
    et = scoped.session.execute(
        sqltext(
            """
            SELECT id, family, allowed_source_types, allowed_target_types, propose_only
            FROM helix_edge_type_registry
             WHERE org_id = helix_current_org() AND key = :k
            """
        ),
        {"k": edge_type},
    ).first()

    if et is None:
        valid = scoped.session.execute(
            sqltext("SELECT key FROM helix_edge_type_registry "
                    " WHERE org_id = helix_current_org() ORDER BY family, key")
        ).scalars().all()
        raise edge_type_unregistered(
            message=f"{edge_type!r} is not a registered edge type.",
            details={"valid_types": valid},
        )

    types = scoped.session.execute(
        sqltext(
            """
            SELECT c.id, nt.key AS node_type, c.product_id
            FROM helix_concepts c
            JOIN helix_node_type_registry nt ON nt.id = c.node_type_id
            WHERE c.id = ANY(:ids) AND c.recorded_to IS NULL
            """
        ),
        {"ids": [from_id, to_id]},
    ).all()
    by_id = {r.id: r for r in types}
    src, tgt = by_id.get(from_id), by_id.get(to_id)

    if src is None or tgt is None:
        raise not_found(message="One or both endpoints do not exist in this lake.")

    # Cross-product containment. The trigger refuses it at the database too;
    # raising here produces a message a caller can act on rather than a
    # constraint-violation stack trace.
    if src.product_id and tgt.product_id and src.product_id != tgt.product_id:
        raise edge_crosses_product(
            details={"from_product": str(src.product_id), "to_product": str(tgt.product_id)}
        )

    if et.allowed_source_types and src.node_type not in et.allowed_source_types:
        raise edge_direction_invalid(
            message=(
                f"A {edge_type!r} edge cannot start at a {src.node_type!r}. "
                f"Valid sources: {', '.join(et.allowed_source_types)}."
            ),
            details={"valid_source_types": et.allowed_source_types},
        )

    allowed_targets = et.allowed_target_types or valid_targets_for(src.node_type, edge_type)
    if allowed_targets and tgt.node_type not in allowed_targets:
        raise edge_direction_invalid(
            message=(
                f"A {edge_type!r} edge from a {src.node_type!r} cannot point at a "
                f"{tgt.node_type!r}. Valid targets: {', '.join(allowed_targets)}."
            ),
            details={"valid_target_types": allowed_targets},
        )

    # Consumption-family edges are behaviour-derived and land as PROPOSALS, even
    # when created by a human path -- confirming a mined binding is a steward
    # decision, and letting one in as fact would make the graph assert something
    # nobody agreed to.
    state = "proposed" if (et.propose_only or provenance in ("inferred", "mined")) else "accepted"
    if state_override in ("accepted", "proposed"):
        # `propose_only` is not overridable. A consumption-family edge is a
        # proposal by the nature of the edge type, not by the nature of its
        # author, and confirming one is a separate steward decision.
        if not et.propose_only:
            state = state_override

    # An edge landing straight in `accepted` is an asserted fact, and a fact
    # needs an author. `accept_edge` demands a named human for exactly this
    # reason; a direct write reaching the same state without one produced rows
    # that read `accepted` with `accepted_by` NULL — an accepted fact nobody
    # accepted. The actor was already a required argument here and was simply
    # never read, so every caller passed one believing it was recorded.
    #
    # Autopilot's human comes first: `on_behalf_of_user_id` is the person, and
    # `actor_id` is the thread. Attributing an edge to a thread would be exactly
    # the anonymity dual attribution exists to prevent.
    human = actor.on_behalf_of_user_id or (
        uuid.UUID(actor.actor_id) if _is_uuid(actor.actor_id) else None
    )

    edge_id = uuid.uuid4()
    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_edges
              (id, org_id, lake_id, product_id, from_concept_id, to_concept_id,
               edge_type_id, family, properties, provenance, inferred_by_rule,
               confidence, proposal_state, accepted_by, accepted_at,
               effective_from, recorded_from, data_class)
            VALUES
              (:id, :org, :lake, :pid, :from, :to, :et, :fam,
               CAST(:props AS jsonb), :prov, :rule, :conf, :state,
               -- Cast at EVERY occurrence, including the null test. Referenced
               -- twice, PostgreSQL otherwise deduces a type from each context
               -- independently and refuses the statement at execution time,
               -- which no import check catches.
               CAST(:acc AS uuid),
               CASE WHEN CAST(:acc AS uuid) IS NULL THEN NULL ELSE now() END,
               :eff, now(), 'content')
            ON CONFLICT DO NOTHING
            """
        ),
        {
            "id": edge_id, "org": scoped.org_id, "lake": lake_id, "pid": product_id,
            "from": from_id, "to": to_id, "et": et.id, "fam": et.family,
            "props": json.dumps(properties or {}, default=str), "prov": provenance,
            "rule": inferred_by_rule, "conf": confidence, "state": state,
            # A proposed edge has no accepter yet -- that is what accept_edge is
            # for, and stamping one here would make the proposal look decided.
            "acc": human if state == "accepted" else None,
            "eff": effective_from,
        },
    )

    # Concepts were ledgered and edges were not, so the audit trail recorded
    # what a lake means and not how it is connected -- and a `supersedes` edge
    # is the most consequential thing a write can add.
    if record_ledger:
        ledger.write(
            scoped,
            event_type="edge.created" if state == "accepted" else "edge.proposed",
            actor=actor, subject_kind="edge", subject_id=edge_id, lake_id=lake_id,
            payload={
                "edge_type": edge_type, "family": et.family,
                "from_concept_id": str(from_id), "to_concept_id": str(to_id),
                "product_id": str(product_id) if product_id else None,
                "provenance": provenance, "inferred_by_rule": inferred_by_rule,
                "proposal_state": state,
            },
        )
    return edge_id


def accept_edge(
    scoped: TenantSession, *, edge_id: uuid.UUID, actor: ledger.Actor, accepted_by: uuid.UUID
) -> None:
    """Promote a proposed edge to active. **Requires a named human.**

    The database CHECK refuses an accepted inferred edge with a null
    ``accepted_by``, so this is the only route — propose-only is permanent, not
    a phase to graduate out of.
    """
    scoped.session.execute(
        sqltext(
            """
            UPDATE helix_edges
            SET proposal_state = 'accepted', accepted_by = :by, accepted_at = now()
            WHERE id = :id AND proposal_state = 'proposed'
            """
        ),
        {"id": edge_id, "by": accepted_by},
    )
    ledger.write(
        scoped, event_type="edge.accepted", actor=actor,
        subject_kind="edge", subject_id=edge_id,
        payload={"accepted_by": str(accepted_by)},
    )


def reject_edge(
    scoped: TenantSession, *, edge_id: uuid.UUID, actor: ledger.Actor, reason: str
) -> None:
    """Reject a proposal, **with a reason**, so it is not re-raised next compile.

    Re-raising a settled question is how a review queue loses its audience.
    """
    scoped.session.execute(
        sqltext(
            """
            UPDATE helix_edges
            SET proposal_state = 'rejected', rejection_reason = :why
            WHERE id = :id
            """
        ),
        {"id": edge_id, "why": reason},
    )
    ledger.write(
        scoped, event_type="edge.rejected", actor=actor,
        subject_kind="edge", subject_id=edge_id, payload={"reason": reason},
    )


def _is_uuid(value: Any) -> bool:
    try:
        uuid.UUID(str(value))
        return True
    except (ValueError, TypeError, AttributeError):
        return False
