"""Where the ontology proposals go now that no browser is holding them.

`engine.synthesize` writes nothing and returns its proposals in the response
body. That worked while the caller was a browser — `synthesisCache.ts` caught
the response in a module-level `Map` and handed it to the Ontology tab. A
server-side build has no response to catch, so without this the most expensive
stage in the pipeline would spend a minute of model calls and discard the
result.

Two properties the in-memory cache could not have, and which are the actual
reason to persist rather than merely to cache for longer:

* **Generations.** The engine is non-deterministic by construction, so
  *"what changed since the last build"* is a real question and needs the
  previous answer to still exist.
* **An owner.** `state` / `reviewed_by` / `reviewed_at` are what stop a
  half-reviewed set from being a queue nobody owns — which is the objection
  `synthesisCache.ts` raises against persisting at all, and it is a fair one
  until those columns exist.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import text as sqltext

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession

#: Bumped when the stored shape changes meaning. A reader that finds a version
#: it does not know must say so rather than guess at the keys.
PACK_SCHEMA_VERSION = 1

#: The engine's proposal buckets. `predicates` is in the list deliberately: the
#: dialog summed five buckets while the studio rendered six, so "N proposals
#: are waiting" and the review screen disagreed by however many predicates the
#: engine had proposed.
BUCKETS = ("entities", "relationships", "metrics", "predicates", "glossary", "rules")


def digest(pack: dict[str, Any]) -> str:
    """Canonical hash, so build-over-build comparison is one string compare."""
    return hashlib.sha256(
        json.dumps(pack, sort_keys=True, separators=(",", ":"), default=str).encode()
    ).hexdigest()


def write_pack(
    scoped: "TenantSession",
    *,
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None,
    job_id: uuid.UUID | None,
    result: dict[str, Any],
    created_by: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Persist one proposal set, superseding the previous live one.

    **Written even when `result['ok']` is false.** The engine returns
    `{ok: False, note: ...}` for its two stated absences — no discovered
    structure, and no reachable model — and those are exactly the outcomes the
    browser's swallowing `.catch(() => null)` destroyed. A recorded "the engine
    had nothing to work with" is worth more than a missing row, because the
    missing row is indistinguishable from a build that was never run.
    """
    stored = {
        "schema_version": PACK_SCHEMA_VERSION,
        # Verbatim, and never re-keyed: the review UI identifies a proposal by
        # its index within its bucket, so re-ordering here would silently
        # invalidate a reviewer's struck set.
        **{b: list(result.get(b) or []) for b in BUCKETS},
        "document_metrics": list(result.get("document_metrics") or []),
        "attributes": list(result.get("attributes") or []),
        # The critic's findings travel WITH the pack, so the review screen
        # can show them beside what they are about.
        "critique": result.get("critique") or {},
        "stages": result.get("stages") or [],
        "rejected": result.get("rejected") or [],
    }
    counts = {b: len(stored[b]) for b in BUCKETS}

    # One live pack per layer. Superseding in the SAME transaction as the
    # insert is what makes `uq_helix_synthesis_packs_live` satisfiable rather
    # than a constraint the writer trips over.
    scoped.session.execute(
        sqltext(
            """
            UPDATE helix_synthesis_packs
               SET state = 'superseded', updated_at = now()
             WHERE org_id = :org AND lake_id = :lake
               AND product_id IS NOT DISTINCT FROM :pid
               AND state = 'proposed'
            """
        ),
        {"org": scoped.org_id, "lake": lake_id, "pid": product_id},
    )

    generation = (
        scoped.session.execute(
            sqltext(
                """
                SELECT COALESCE(max(generation), 0) + 1
                  FROM helix_synthesis_packs
                 WHERE org_id = :org AND lake_id = :lake
                   AND product_id IS NOT DISTINCT FROM :pid
                """
            ),
            {"org": scoped.org_id, "lake": lake_id, "pid": product_id},
        ).scalar_one()
    )

    row_id = uuid.uuid4()
    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_synthesis_packs
              (id, org_id, lake_id, product_id, generation, job_id, engine_ok,
               note, pack, pack_digest, entities, relationships, metrics,
               predicates, glossary, rules, document_metrics, rejected_count,
               degraded_batches, state, created_by, data_class)
            VALUES
              (:id, :org, :lake, :pid, :gen, :job, :ok, :note,
               CAST(:pack AS jsonb), :dig, :entities, :relationships, :metrics,
               :predicates, :glossary, :rules, :docm, :rej, :degraded,
               'proposed', :by, 'content')
            """
        ),
        {
            "id": row_id, "org": scoped.org_id, "lake": lake_id, "pid": product_id,
            "gen": generation, "job": job_id,
            "ok": bool(result.get("ok")), "note": result.get("note"),
            "pack": json.dumps(stored, default=str),
            "dig": digest(stored),
            **counts,
            "docm": len(stored["document_metrics"]),
            "rej": len(stored["rejected"]),
            "degraded": sum(
                int(s.get("degraded_batches") or 0)
                for s in stored["stages"] if isinstance(s, dict)
            ),
            "by": created_by,
        },
    )
    return {
        "pack_id": str(row_id),
        "generation": generation,
        "engine_ok": bool(result.get("ok")),
        "note": result.get("note"),
        "counts": counts,
        "total": sum(counts.values()),
        "digest": digest(stored),
    }


#: The proposal families a synthesis pack carries. Counted together, because
#: "nothing at all" is the only total that distinguishes a failed reading from
#: a document that genuinely stated nothing new.
_PROPOSAL_KEYS = ("entities", "relationships", "metrics", "glossary",
                  "rules", "attributes", "predicates")


def proposed_total(pack: dict | None) -> int:
    """How many proposals this pack actually carries."""
    pack = pack or {}
    return sum(len(pack.get(key) or []) for key in _PROPOSAL_KEYS)


def unusable_reason(*, engine_ok: bool | None, degraded_batches: int | None,
                    total: int) -> str | None:
    """Why this pack must not become the product's meaning, or None.

    `engine_ok` WAS THE ONLY GUARD, AND IT IS THE WRONG SIGNAL. It is
    `bool(result["ok"])` -- the engine reporting that it ran -- and it stays
    True when every batch inside it failed. Measured on `New HR bot`:
    generations 2 through 7 each carried `degraded_batches = 7`, zero entities,
    zero relationships, zero rules and zero glossary, `engine_ok = True`, and
    three of them were ACCEPTED. An empty reading became the product's meaning,
    the refresh reported success, and the watermark moved past documents nobody
    had actually read. The cause was mundane -- the provider account had no
    credit, so every call returned 429 -- and nothing in the accept path was
    looking at the column that recorded it.

    THE DISCRIMINATOR IS DEGRADATION PLUS EMPTINESS, not emptiness alone. A
    pack with no proposals and no degraded batches is an honest answer: the
    documents said nothing this build did not already know, and refusing it
    would block a product that has simply settled. A pack whose batches
    degraded and which produced nothing is not an answer at all.

    A DEGRADED PACK THAT STILL PRODUCED SOMETHING IS ALLOWED THROUGH. It is a
    partial reading, and refusing it would discard proposals that were verified
    against real evidence. `degraded_batches` is on the row for a reviewer to
    see, and `resync` sets the precedent this follows: hold what cannot be
    trusted, pass what can.
    """
    if not engine_ok:
        # A degraded pack is a partial reading of the estate. Writing it as
        # drafts would put half a model into the product and make the gap look
        # like a decision somebody made.
        return "the synthesis engine did not complete; nothing accepted"
    if (degraded_batches or 0) > 0 and total == 0:
        return (
            f"every batch of this synthesis degraded ({degraded_batches}) and "
            "it proposed nothing, so it is a failed reading rather than an "
            "empty one. Accepting it would record 'these documents mean "
            "nothing' as a decision. Fix what the batches reported -- most "
            "often the model's provider -- and build again."
        )
    return None


def diff_generations(
    scoped: "TenantSession",
    *,
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None,
    newer: int | None = None,
    older: int | None = None,
) -> dict[str, Any]:
    """What the last build changed about what the engine proposes.

    Before packs were persisted this question was unanswerable: `:synthesize`
    returned its proposals in the response body, so the previous answer did not
    exist to compare against and a second build produced *an unrelated new set*
    rather than a diff.

    **Compared by NAME within each bucket, not by index.** The engine is
    non-deterministic, so ordering carries no meaning and an index-wise
    comparison would report every generation as wholly rewritten. A name is the
    only stable identity a proposal has before it is accepted — it has no id
    until a steward writes it.

    `pack_digest` short-circuits the common case: two generations that hash the
    same are identical, and that is one string comparison rather than a walk.
    """
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT generation, pack, pack_digest, engine_ok, created_at, state
              FROM helix_synthesis_packs
             WHERE org_id = :org AND lake_id = :lake
               AND product_id IS NOT DISTINCT FROM :pid
               AND (CAST(:newer AS bigint) IS NULL OR generation <= :newer)
             ORDER BY generation DESC
             LIMIT 2
            """
        ),
        {"org": scoped.org_id, "lake": lake_id, "pid": product_id, "newer": newer},
    ).all()

    if not rows:
        return {"available": False, "why": "This product has never been built."}
    if len(rows) == 1:
        return {
            "available": False,
            "why": (
                f"Generation {rows[0].generation} is the first build, so there "
                f"is nothing to compare it against."
            ),
            "generation": rows[0].generation,
        }

    new, old = rows[0], rows[1]
    if older is not None and old.generation != older:
        return {"available": False, "why": f"Generation {older} is not the one before {new.generation}."}

    if new.pack_digest == old.pack_digest:
        return {
            "available": True,
            "identical": True,
            "from_generation": old.generation,
            "to_generation": new.generation,
            "note": (
                "The engine proposed exactly the same set. Re-running changed "
                "nothing, which for a non-deterministic engine is worth knowing."
            ),
        }

    def named(pack: dict[str, Any], bucket: str) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for item in (pack or {}).get(bucket) or []:
            if not isinstance(item, dict):
                continue
            name = item.get("name") or item.get("title") or item.get("key")
            if name:
                out[str(name)] = item
        return out

    buckets: dict[str, Any] = {}
    for bucket in BUCKETS:
        a, b = named(old.pack, bucket), named(new.pack, bucket)
        added = sorted(set(b) - set(a))
        removed = sorted(set(a) - set(b))
        # "Changed" is decided on the serialised item, so a reworded rationale
        # counts. A steward re-reading a proposal wants to know it was reworded.
        changed = sorted(
            n for n in (set(a) & set(b))
            if json.dumps(a[n], sort_keys=True, default=str)
            != json.dumps(b[n], sort_keys=True, default=str)
        )
        if added or removed or changed:
            buckets[bucket] = {
                "added": added, "removed": removed, "changed": changed,
                "unchanged": len(set(a) & set(b)) - len(changed),
                # THE BODIES, not only the names.
                #
                # Names alone make this a counter: a reviewer reads "entity
                # Payslip changed" and cannot see WHAT changed, which is the
                # only question a diff is asked. `fields` names the keys that
                # differ so a renderer can lead with them instead of asking the
                # reader to compare two blobs.
                #
                # Shaped as {before, after, fields} to match the `PlanDiff`
                # contract this codebase already has, so plan and pack diffs
                # read the same rather than being two dialects.
                "items": {
                    "added": [b[n] for n in added],
                    "removed": [a[n] for n in removed],
                    "changed": [
                        {
                            "name": n,
                            "before": a[n],
                            "after": b[n],
                            "fields": sorted(
                                k for k in set(a[n]) | set(b[n])
                                if json.dumps(a[n].get(k), sort_keys=True, default=str)
                                != json.dumps(b[n].get(k), sort_keys=True, default=str)
                            ),
                        }
                        for n in changed
                    ],
                },
            }

    return {
        "available": True,
        "identical": False,
        "from_generation": old.generation,
        "to_generation": new.generation,
        "from_digest": old.pack_digest[:16],
        "to_digest": new.pack_digest[:16],
        "buckets": buckets,
        "totals": {
            "added": sum(len(b["added"]) for b in buckets.values()),
            "removed": sum(len(b["removed"]) for b in buckets.values()),
            "changed": sum(len(b["changed"]) for b in buckets.values()),
        },
    }


def read_live_pack(
    scoped: "TenantSession",
    *,
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None,
) -> dict[str, Any] | None:
    """The layer's one pack awaiting review, or None.

    Exact layer, not the overlay: a proposal set is work owned by one layer.
    Inheriting the lake's pack into a product would offer a reviewer decisions
    that their own accept path would not apply.
    """
    row = scoped.session.execute(
        sqltext(
            """
            SELECT id, generation, job_id, engine_ok, note, pack, pack_digest,
                   entities, relationships, metrics, predicates, glossary,
                   rules, document_metrics, rejected_count, degraded_batches,
                   created_at
              FROM helix_synthesis_packs
             WHERE org_id = :org AND lake_id = :lake
               AND product_id IS NOT DISTINCT FROM :pid
               AND state = 'proposed'
             ORDER BY generation DESC
             LIMIT 1
            """
        ),
        {"org": scoped.org_id, "lake": lake_id, "pid": product_id},
    ).first()
    if row is None:
        return None

    pack = row.pack or {}
    if pack.get("schema_version") != PACK_SCHEMA_VERSION:
        # Say so rather than guess at the keys. A reader that silently treats an
        # unknown shape as the current one turns a migration bug into missing
        # proposals, which reads as "the engine found nothing".
        return {
            "pack_id": str(row.id),
            "generation": row.generation,
            "unreadable": True,
            "note": (
                f"This pack was written by schema version "
                f"{pack.get('schema_version')!r}; this deployment reads "
                f"version {PACK_SCHEMA_VERSION}. Re-run the build to produce a "
                f"readable one."
            ),
        }

    return {
        "pack_id": str(row.id),
        "generation": row.generation,
        "job_id": str(row.job_id) if row.job_id else None,
        "ok": row.engine_ok,
        "note": row.note,
        "digest": row.pack_digest,
        "counts": {b: getattr(row, b) for b in BUCKETS},
        "total": sum(getattr(row, b) for b in BUCKETS),
        "degraded_batches": row.degraded_batches,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        **{b: pack.get(b, []) for b in BUCKETS},
        "document_metrics": pack.get("document_metrics", []),
        "stages": pack.get("stages", []),
    }
