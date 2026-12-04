"""Update the context graph in place — the CHANGED parts only.

── Why this exists ────────────────────────────────────────────────────────
`graph_pipeline.build` opens with `store.drop_graph(...)` and its own comment
calls it *"THE ONE REPLACE"*. That is the right shape for a build: one clear,
then two stages that only add, so the meaning layer is in place before the
records layer links into it.

It is the wrong shape for a refresh. A column added to one table re-surveys
every source, re-derives the whole schema layer, and re-extracts records from
every document — which is the only model-driven half of the pipeline and the
only expensive one. The graph is thrown away and rebuilt to answer a question
about one table.

This module is the incremental path. It never drops the graph.

── What "incremental" means here, precisely ──────────────────────────────
The three layers move for different reasons and at different costs, so each has
its own trigger:

  · SCHEMA moved      -> re-project the ontology's grounding over the existing
                         graph. Deterministic, model-free, and proportional to
                         schema size rather than row count.
  · A DOCUMENT moved  -> retract what that document used to state, then read it
                         again. The only stage that costs model time.
  · SOMETHING WENT    -> delete it. `MERGE` cannot express absence, which is the
                         whole reason `neo4j_store` grew targeted deletes.

  · ROWS moved        -> NOTHING. The graph holds what the estate MEANS and
                         where its data lives, never the data. A billion-row
                         table is one node, exactly like a ten-row one, so a
                         thousand rows changing cannot make this graph wrong.
                         This is the most common change class in any estate and
                         it must cost nothing at all.

── The retraction, and why a re-read is not just another MERGE ────────────
`merge_instances` accumulates: `i.mentions = coalesce(i.mentions, 0) + row.
mentions`. That is correct for a build that cleared first, and it double-counts
the moment the same document is read twice — silently, with the numbers staying
plausible, which is the hardest class of bug to notice.

So a document is RETRACTED before it is re-read (`delete_instances_from`), and
the merge that follows writes fresh counts. The full build is untouched and
still accumulates, because it still clears first.

**The known limit, stated rather than hidden.** `evidence` on an instance is
last-writer-wins, so a record named by both a changed and an unchanged document
is retracted with the changed one and comes back carrying only what the re-read
saw. Its count is then low rather than inflated. Fixing that properly needs
per-document attribution on the instance, which is a schema change; until then
low-and-honest beats high-and-compounding, and `full_rebuild_advised` is set so
a caller can decide.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession

log = logging.getLogger(__name__)

#: Change kinds that mean an object is GONE. Kept as its own set rather than
#: folded into the structural test, because everything else structural is
#: answered by re-projecting and this is the only class that must delete.
REMOVAL_KINDS = frozenset({"object_removed"})

#: Change kinds that mean STRUCTURE moved. Mirrors `pulse.product._STRUCTURAL`
#: minus the removals, which are handled separately above. Not imported from
#: there: this module must be callable without Pulse, and a copy that drifts is
#: caught by `test_graph_delta_kinds_match_pulse`.
STRUCTURAL_KINDS = frozenset({"schema_change", "object_added", "source_added"})


#: The three things a delta can do, named once. Pulse plans them as separate
#: stages and maps its own keys onto these; a hand-driven call just runs them
#: all. Kept as plain strings rather than an enum to match how every other
#: stage vocabulary in this codebase is written.
SCHEMA = "schema"
RECORDS = "records"
PRUNE = "prune"


class DeltaError(RuntimeError):
    """A delta that could not run. Carries `problems` like its build siblings."""

    def __init__(self, message: str, problems: list[str] | None = None):
        super().__init__(message)
        self.problems = problems or []


# --------------------------------------------------------------------------- #
#  Reading the change set
# --------------------------------------------------------------------------- #

def removed_objects(detected: dict[str, Any]) -> list[str]:
    """Object names a change event says are gone.

    Read from `structural`, where `detect()` files every kind it recognises as
    structure — including the removals, which is why this filters by kind rather
    than by list.
    """
    out: list[str] = []
    for item in detected.get("structural") or []:
        kind = str(item.get("kind") or "")
        op = str(item.get("op") or "")
        if kind in REMOVAL_KINDS or op in REMOVAL_KINDS:
            name = str(item.get("entity") or "").strip()
            if name:
                out.append(name)
    return list(dict.fromkeys(out))


def structural_moved(detected: dict[str, Any]) -> bool:
    """Whether anything about SHAPE changed, removals aside.

    An unrecognised kind counts. `detect()` files what it does not recognise as
    structural on the argument that a connector emitting a new kind has more
    likely found new structure than new rows — and treating the unknown as cheap
    is how a real change gets answered with nothing.
    """
    for item in detected.get("structural") or []:
        kind = str(item.get("kind") or "")
        if kind in REMOVAL_KINDS:
            continue
        if kind in STRUCTURAL_KINDS or item.get("unrecognised"):
            return True
    return False


def changed_documents(detected: dict[str, Any]) -> list[str]:
    """Concept paths of documents written since the watermark.

    These are `helix_concepts.path` values, which is exactly what
    `graph_build._passages` reports as a passage's `document` — so they can be
    handed straight to the extractor as a filter with no translation.
    """
    out = [
        str(d.get("path") or "").strip()
        for d in (detected.get("documents") or [])
        if (d.get("path") or "").strip()
    ]
    return list(dict.fromkeys(out))


def match_source_keys(known: list[str], names: list[str]) -> list[str]:
    """Map reported object names onto the source keys the graph actually holds.

    A change event names an object the way its connector does — sometimes
    `payslips`, sometimes `public.payslips`. The graph keys sources as
    `schema.table` lower-cased (`graph_context` builds both forms as catalogue
    aliases for the same reason).

    So the GRAPH is the authority on what it holds: this matches a reported name
    against the keys that are really there, on either the whole key or its last
    segment, and returns only keys that exist. A name that matches nothing is
    dropped rather than guessed at — deleting by a constructed key that happened
    to collide is precisely the mistake this avoids.
    """
    if not known or not names:
        return []
    wanted = {n.strip().lower() for n in names if n and n.strip()}
    hits: list[str] = []
    for key in known:
        k = (key or "").lower()
        if not k:
            continue
        tail = k.rsplit(".", 1)[-1]
        if k in wanted or tail in wanted:
            hits.append(key)
    return list(dict.fromkeys(hits))


# --------------------------------------------------------------------------- #
#  The delta
# --------------------------------------------------------------------------- #

def apply(
    scoped: "TenantSession",
    *,
    lake_id,
    product_id,
    detected: dict[str, Any],
    emit: Callable[[dict], None] | None = None,
    job_id=None,
    extract_records: bool = True,
    stages: set[str] | None = None,
) -> dict[str, Any]:
    """Bring the graph up to date with `detected`, without rebuilding it.

    `detected` is `pulse.product.detect()`'s output, but nothing here imports
    Pulse: the contract is the dict shape, so this is equally callable from the
    Build screen with a hand-built change set. That is deliberate — a pipeline
    only reachable through a scheduler is a pipeline nobody can test by hand.

    `stages` narrows the run to some of `SCHEMA`, `RECORDS`, `PRUNE`. It exists
    because Pulse plans the three SEPARATELY -- it must be able to report that
    one ran and another was skipped, and to attribute a failure to one of them --
    so each planned stage calls in for its own part. Omitted, everything the
    change set justifies runs, which is what a hand-driven call from the Build
    screen wants.

    Returns what moved, per stage, and never raises for a stage that had nothing
    to do. Raises `DeltaError` only where a BUILD would also have refused: no
    ontology, an unfrozen one, or no reachable Neo4j.
    """
    from ..compile import neo4j_store
    from . import graph_context, graph_ontology as go

    say = emit or (lambda _: None)

    # ---- the same two refusals a build makes, for the same reasons ---------
    ontology = go.live(scoped, lake_id=lake_id, product_id=product_id)
    if ontology is None:
        raise DeltaError("There is no ontology for this product yet.")
    if ontology["state"] != "frozen":
        raise DeltaError(
            "The ontology must be frozen before the graph can be updated.",
            problems=[
                "Freezing is the point at which somebody takes responsibility "
                "for what the graph will assert."
            ],
        )

    store = neo4j_store.open_store(scoped)
    if store is None:
        raise DeltaError("No active Neo4j connection is registered.")
    ok, why = store.available()
    if not ok:
        raise DeltaError("Neo4j is not reachable.", problems=[why or ""])

    graph_id = ontology["graph_id"]
    scope = neo4j_store.scope_key(lake_id, product_id)

    run = stages if stages is not None else {SCHEMA, RECORDS, PRUNE}
    wants_schema = SCHEMA in run and structural_moved(detected)
    gone = removed_objects(detected) if PRUNE in run else []
    docs = changed_documents(detected) if (extract_records and RECORDS in run) else []

    result: dict[str, Any] = {
        "graph_id": graph_id,
        "stages": [],
        "skipped": [],
        "schema": None,
        "records": None,
        "pruned": {"sources": 0, "matched": [], "unmatched": []},
        "full_rebuild_advised": False,
        "findings": [],
    }

    say({"phase": "DELTA_START", "graph_id": graph_id,
         "schema": wants_schema, "documents": len(docs), "removals": len(gone)})

    # ---- 1. schema, re-projected rather than rebuilt ------------------------
    #
    # `_replace=False` is the whole trick, and it is not a new code path: it is
    # the same flag `graph_pipeline` already passes so its own two stages do not
    # each clear the graph. Every write underneath is a MERGE, so re-projecting
    # over a live graph converges on the current ontology without a window in
    # which the graph is empty.
    if wants_schema:
        stats = graph_context.build(
            scoped, lake_id=lake_id, product_id=product_id,
            emit=say, _replace=False,
        )
        result["schema"] = stats
        result["stages"].append(SCHEMA)
        # DRIFT IS REPORTED, NOT SWALLOWED. An entity whose grounding names a
        # table discovery cannot see is the single most useful signal that the
        # ontology and the estate have moved apart, and a delta that quietly
        # wrote fewer nodes than last time would hide exactly that.
        if int(stats.get("unresolved_grounding") or 0) > 0:
            result["findings"].append({
                "kind": "unresolved_grounding",
                "count": int(stats["unresolved_grounding"]),
                "why": (
                    "the frozen ontology grounds entities in tables discovery "
                    "can no longer see — the ontology and the estate have drifted"
                ),
            })
    elif SCHEMA not in run:
        result["skipped"].append({
            "stage": SCHEMA, "why": "not part of this run",
        })
    else:
        result["skipped"].append({
            "stage": SCHEMA,
            "why": "no structural change — row movement cannot alter what an entity means",
        })

    # ---- 2. documents, retracted then re-read -------------------------------
    if docs:
        from . import graph_build

        withdrawn = store.delete_instances_from(scope, graph_id, docs)
        say({"phase": "RETRACT", "documents": len(docs), "withdrawn": withdrawn})
        try:
            record_stats = graph_build.build(
                scoped, lake_id=lake_id, product_id=product_id,
                emit=say, job_id=job_id, documents=docs,
            )
            record_stats["withdrawn"] = withdrawn
            result["records"] = record_stats
            result["stages"].append(RECORDS)
        except graph_build.BuildError as exc:
            # The schema layer stands, exactly as it does in a full build. A
            # context graph without its newest records is still a true answer to
            # "what does this estate mean", and failing the whole delta would
            # throw away a schema projection that succeeded.
            result["records"] = {
                "ok": False,
                "error": str(exc),
                "problems": getattr(exc, "problems", []),
                "withdrawn": withdrawn,
            }
            result["full_rebuild_advised"] = True
            say({"phase": "RECORDS", "state": "failed", "why": str(exc)[:200]})
    elif RECORDS not in run:
        result["skipped"].append({"stage": RECORDS, "why": "not part of this run"})
    elif extract_records:
        result["skipped"].append({
            "stage": RECORDS,
            "why": "no document has been written since the last run",
        })
    else:
        result["skipped"].append({
            "stage": RECORDS, "why": "record extraction was turned off for this run",
        })

    # ---- 3. removals ---------------------------------------------------------
    #
    # LAST, and only on explicit evidence. A source that merely failed to READ
    # is not a source that is gone, and deleting nodes because a database was
    # briefly unreachable would be both catastrophic and very hard to notice.
    # `detect()` already refuses to call an unreachable estate quiet; this
    # refuses to call it empty.
    if gone:
        known = store.source_keys(scope, graph_id)
        matched = match_source_keys(known, gone)
        unmatched = sorted(n for n in gone if not match_source_keys(known, [n]))
        removed = store.delete_sources(scope, graph_id, matched) if matched else 0
        result["pruned"] = {
            "sources": removed, "matched": matched, "unmatched": unmatched,
        }
        result["stages"].append(PRUNE)
        say({"phase": "PRUNE", "removed": removed, "unmatched": len(unmatched)})
        if unmatched:
            # Named rather than counted. "2 objects could not be matched" sends
            # nobody anywhere; the names are what an operator can act on.
            result["findings"].append({
                "kind": "unmatched_removal",
                "objects": unmatched,
                "why": (
                    "a change event reported these objects as removed and the "
                    "graph holds no source by that name — nothing was deleted"
                ),
            })
    elif PRUNE not in run:
        result["skipped"].append({"stage": PRUNE, "why": "not part of this run"})
    else:
        result["skipped"].append({
            "stage": PRUNE, "why": "nothing was reported as removed",
        })

    if not result["stages"]:
        say({"phase": "DELTA_DONE", "state": "no_changes"})
        return result

    counts = store.counts(scope, graph_id)
    result["nodes_in_graph"] = counts["nodes"]
    result["relationships_in_graph"] = counts["relationships"]
    say({"phase": "DELTA_DONE", "stages": result["stages"], **counts})
    return result
