"""
Infer node types from the edges that use them, then drop what stays illegal.

An importer reading an arbitrary vocabulary has to decide a node type for every
class it meets, and it has almost nothing to go on: OWL classes carry a label, a
comment and a place in a subclass tree, none of which says "this is a Metric".
So both importers default to ``Entity`` — which is honest, and which produced 98
edges the write path refuses, because the registry constrains `governs` to start
at a Business Rule and `measures` to start at a Metric.

The fix is to read the edge as evidence about its endpoints. That is not a trick;
it is what ``rdfs:domain`` means. A vocabulary asserting *X regulates Y* has told
you X is a governance artifact, in the only way an OWL file can. Promoting X from
the generic default to `Business Rule` is strictly more information than leaving
it `Entity`, and it makes the edge legal for the same reason it makes it true.

Two guards keep this from becoming invention:

* **Only the generic default is promoted.** A concept a pack author typed by hand
  is never overwritten — a hand-typed node type is a decision, and an inference
  that overrides a decision is a bug.
* **Ambiguity demotes rather than guesses.** A concept that is the source of both
  a `governs` edge and a `measures` edge cannot be both; the type backing more
  edges wins and the losing edges are dropped, counted and reported. Silently
  keeping one and rewriting the other would make the graph assert something the
  source never said.

What survives neither step is dropped, because a pack that installs carrying
illegal edges fails half-way through accept — with concepts written and no
relationships — which is the worst moment to discover it.
"""

from __future__ import annotations

from collections import defaultdict

#: The node type the registry's default `Entity` may be promoted to. Anything
#: outside this set is left alone: promoting a concept to `Document` or
#: `Source Table` would claim it is grounded in something we never read.
PROMOTABLE = {"Business Rule", "Metric", "Skill", "Process", "Anti-Pattern"}

#: The type an importer assigns when it has no evidence. Only this value is ever
#: overwritten.
GENERIC = "Entity"


def _required(allowed: list[str]) -> str | None:
    """The single node type an edge end demands, or None if it demands nothing.

    An empty list means "any" in the registry, and a list of several means the
    edge admits a family — neither is evidence about one concept, so neither
    promotes.
    """
    if len(allowed) == 1 and allowed[0] in PROMOTABLE:
        return allowed[0]
    return None


def reconcile_types(
    concepts: list[dict],
    edges: list[dict],
    constraints: dict[str, tuple[list[str], list[str]]],
) -> tuple[list[dict], list[dict], dict]:
    """Promote generically-typed concepts, then drop edges still illegal.

    Returns ``(concepts, edges, stats)`` with new lists; the inputs are not
    mutated, so a caller can report the before-and-after.
    """
    by_path = {c["path"]: dict(c) for c in concepts}
    stats = {"promoted": 0, "dropped_ambiguous": 0, "dropped_illegal": 0,
             "promotions": defaultdict(int), "drops": defaultdict(int)}

    # ---- pass 1 · what does each concept's outgoing edge set demand? --------
    demands: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for e in edges:
        allowed = constraints.get(e["edge_type"])
        if not allowed:
            continue
        want = _required(allowed[0])
        if want:
            demands[e["from_path"]][want] += 1

    # ---- pass 2 · promote where the demand is unambiguous -------------------
    winner: dict[str, str] = {}
    for path, counts in demands.items():
        c = by_path.get(path)
        if c is None or c.get("node_type", GENERIC) != GENERIC:
            # Either a dangling endpoint (a separate finding) or a hand-typed
            # concept, which is a decision and not ours to overwrite.
            continue
        # Ranked by edge count, then alphabetically so the result does not
        # depend on dict ordering — a pack that reinstalls must be identical.
        best = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
        winner[path] = best
        c["node_type"] = best
        stats["promoted"] += 1
        stats["promotions"][best] += 1

    # ---- pass 3 · drop what is still illegal --------------------------------
    kept: list[dict] = []
    for e in edges:
        allowed = constraints.get(e["edge_type"])
        if allowed is None:
            stats["dropped_illegal"] += 1
            stats["drops"][f"{e['edge_type']} (unregistered)"] += 1
            continue
        src_ok, tgt_ok = allowed
        st = by_path.get(e["from_path"], {}).get("node_type")
        tt = by_path.get(e["to_path"], {}).get("node_type")
        if src_ok and st and st not in src_ok:
            # The concept was promoted to back a different edge family, or it
            # was hand-typed. Either way this edge lost.
            stats["dropped_ambiguous" if e["from_path"] in winner else "dropped_illegal"] += 1
            stats["drops"][e["edge_type"]] += 1
            continue
        if tgt_ok and tt and tt not in tgt_ok:
            stats["dropped_illegal"] += 1
            stats["drops"][e["edge_type"]] += 1
            continue
        kept.append(e)

    stats["promotions"] = dict(stats["promotions"])
    stats["drops"] = dict(stats["drops"])
    return list(by_path.values()), kept, stats


def describe(stats: dict) -> str:
    """A sentence for the pack description, so the loss is visible to a steward.

    A pack that quietly ships 54 fewer relationships than its source reads as a
    faithful import. Saying so is the difference between a catalogue entry a
    steward can trust and one they cannot check.
    """
    bits = []
    if stats["promoted"]:
        detail = ", ".join(f"{n} to {t}" for t, n in sorted(stats["promotions"].items()))
        bits.append(
            f"{stats['promoted']} concept(s) were typed from the relationships that use "
            f"them ({detail}) — a vocabulary asserting 'X regulates Y' is stating X is a "
            f"governance artifact, which is more than the generic default records."
        )
    dropped = stats["dropped_ambiguous"] + stats["dropped_illegal"]
    if dropped:
        bits.append(
            f"{dropped} relationship(s) were dropped because no node typing makes them "
            f"legal under the edge-type registry; forcing one would make the graph "
            f"assert something the source never said."
        )
    return " ".join(bits)
