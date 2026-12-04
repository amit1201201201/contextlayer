"""Which of the three graphs a node or edge belongs to.

A semantic model is not one graph, and drawing it as one is why the canvas read
as a schema diagram. Three graphs share the same store:

* **technical** — what the estate physically contains. Source tables, documents,
  foreign keys, joins. Always the most numerous by a wide margin, which is why
  it swamps everything when the three are drawn together.
* **business** — what the organisation *is*. Entities and the domain predicates
  between them. This is the graph a business reader came to see, and until the
  `domain` family existed it was nearly empty.
* **semantic** — what things *mean* and what must be *true*. Glossary terms,
  metrics, business rules, anti-patterns, skills, and the governance edges that
  bind them to the business layer.
* **context** — what the organisation has DECIDED about all of it. Policies and
  guardrails approved from real documents, each cited to the sentence it came
  from and each linked to the concepts it governs. Separate from `semantic` on
  purpose: a business rule the build derived from the data and a policy a person
  approved from a PDF answer different questions, and a reader who cannot tell
  them apart can audit neither.

**The bridge is a first-class idea, not a leftover.** `grounded_in` runs from
the business and semantic layers down to the technical one, and it is the only
edge that crosses. That crossing IS the mapping layer — the answer to "which
column is this concept actually made of" — so it is labelled as its own thing
rather than being filed under whichever end you happened to be looking at.

Classification is by node type and edge family, never by name. Nothing here
knows what an Employee or an Invoice is, and nothing here should: a domain verb
registered next Tuesday for a supply chain lands in the business layer because
of its family, with no code change.
"""

from __future__ import annotations

from typing import Literal

Layer = Literal["business", "context", "semantic", "technical"]

#: Node types that describe the organisation itself.
_BUSINESS_NODES = {"Entity"}

#: Node types that describe the estate.
_TECHNICAL_NODES = {"Source Table", "Document"}

#: Node types that carry an approved decision about the rest of the model.
#: Written only by the Context Studio's sync, and only after a person approved
#: them — nothing lands here that an extraction produced on its own.
_CONTEXT_NODES = {"Policy", "Guardrail"}

#: Edge families whose members relate business things to each other.
#: `domain` is the whole point; `structure` carries hierarchy (`part_of`) and
#: the class/instance line (`instance_of`), both of which are business
#: statements when their endpoints are entities.
_BUSINESS_FAMILIES = {"domain", "structure"}

#: Members of an otherwise-business family that are not business statements.
#:
#: `joins_via` is filed under `structure` because structurally that is what it
#: is — but it runs Source Table to Source Table and says "these two tables have
#: a declared foreign key". That is the single most numerous edge in any estate
#: and it is exactly the `references`-between-tables noise that made the
#: business graph unreadable in the first place. Letting the family alone decide
#: put it straight back.
_TECHNICAL_EDGES = {"joins_via"}

#: Families that carry meaning and obligation rather than shape.
_SEMANTIC_FAMILIES = {"governance", "quality", "expertise", "time"}

#: The one edge that deliberately crosses layers: concept -> the column or
#: document it is made of.
BRIDGE_EDGES = {"grounded_in"}


#: The one directory the Context Studio's sync writes into. Its `FOLDER` map
#: puts every published artifact under it, whatever node type the artifact lands
#: on, so this prefix is an exact answer where the node type alone is not.
_CONTEXT_PREFIX = "context/"


def node_layer(node_type: str | None, path: str | None = None) -> Layer:
    """Everything that is not clearly business or technical is meaning.

    Defaulting to `semantic` rather than to `technical` is deliberate. A node
    type this function has not heard of is almost certainly a governed concept
    someone registered — a custom type is an approved act in this product — and
    filing an unknown governed concept under "physical estate" would hide it
    from the reader most likely to be looking for it.

    THE PATH IS CONSULTED FIRST, because the node type cannot answer this alone.
    The sync publishes nine context kinds onto five node types: `Policy` and
    `Guardrail`, which are listed below, and `Process`, `Glossary Term` and
    `Anti-Pattern`, which are not — they already existed, and the semantic build
    writes them too. Classified by type, 43 of 110 published artifacts were
    drawn in the meaning layer, mixed in with the model they were approved to
    govern, and the Atlas reported `Context · 67` over a product with 110.

    Listing those three types as context instead would file every Glossary Term
    the SEMANTIC build produced as context as well, which is the same error in
    the other direction. The path separates them exactly: `context/` is written
    by the sync and by nothing else.
    """
    if (path or "").strip().lstrip("/").startswith(_CONTEXT_PREFIX):
        return "context"

    t = (node_type or "").strip()
    if t in _BUSINESS_NODES:
        return "business"
    if t in _CONTEXT_NODES:
        return "context"
    if t in _TECHNICAL_NODES:
        return "technical"
    return "semantic"


def edge_layer(edge_type: str | None, family: str | None,
               *, source_type: str | None = None) -> Layer:
    """Where an edge is drawn. `grounded_in` reports `technical` — see below.

    The bridge edge is filed with the technical layer rather than given a fourth
    value, because the reader turning the technical layer OFF is saying "hide
    the plumbing", and a business entity left dangling from an arrow into
    nothing is worse than no arrow. `is_bridge` exists separately for anyone who
    wants to style or count it.
    """
    key = (edge_type or "").strip()
    fam = (family or "").strip()
    # AN EDGE OUT OF A POLICY IS A CONTEXT EDGE, whatever its family. `governs`
    # is filed under governance and belongs to the semantic layer when a
    # Business Rule draws it; the same verb from an approved Policy is the
    # context layer reaching down. Turning the context layer off has to take
    # its arrows with it, or the reader is left with lines into nothing.
    if (source_type or "").strip() in _CONTEXT_NODES:
        return "context"
    if key in BRIDGE_EDGES or key in _TECHNICAL_EDGES:
        return "technical"
    if fam == "grounding":
        # `measures` and `sliced_by` bind a metric to what it quantifies; both
        # are statements about meaning. `derived_from` and `joins_via` are about
        # how data moves, which is plumbing.
        return "semantic" if key in ("measures", "sliced_by") else "technical"
    if fam in _BUSINESS_FAMILIES:
        return "business"
    if fam in _SEMANTIC_FAMILIES:
        return "semantic"
    if fam == "consumption":
        return "technical"
    return "semantic"


def is_bridge(edge_type: str | None) -> bool:
    return (edge_type or "").strip() in BRIDGE_EDGES
