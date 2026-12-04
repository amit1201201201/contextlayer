"""Pluggable compilation methods — how raw sources become a context graph.

**The representation is a choice; the governance is not.**

There is more than one defensible way to turn a customer's tables and documents
into meaning, and they are genuinely good at different things:

* **OKF v0.2 files** — the bundle *is* the artifact. Portable, diffable, and
  readable without this platform. Best provenance story; a git repository of
  markdown that a customer keeps when they stop paying us.
* **PostgreSQL typed edges** — best at scale, bitemporal queries and tenancy.
  Twenty-four typed edge families with per-type constraints, which a file tree
  cannot enforce.
* **RDF in a triple store** — best at *inference*: transitive closure, OWL
  reasoning, SPARQL over a standard vocabulary, and interop with everything
  else that speaks RDF.
* **A property graph** — best at multi-hop path finding over dense graphs.

Which of these produces the best answers on a **particular customer's corpus**
is an empirical question, not an architectural preference. So the Creator picks,
and :mod:`app.compile.evaluate` measures.

**What every method shares, and may not fork:**

* **Tenancy.** Every read and write goes through the scoped session. A method
  that reaches a customer's data outside RLS is not a method, it is a breach.
* **The ledger.** What was compiled, by whom, from which sources, is one chain
  regardless of where the output lands.
* **MEDIATE.** Identity questions stop and wait for a human. No representation
  makes an automatic merge acceptable.
* **The source set.** Methods read the connections the product chose; none of
  them widens that.

A method decides *how meaning is represented*. It decides nothing about who may
see it, what is recorded, or when a human is asked.
"""

from .registry import (
    METHODS,
    CompilationMethod,
    CompileOutcome,
    GraphView,
    MethodUnavailable,
    default_method,
    get_method,
    list_methods,
    resolve_method,
)

__all__ = [
    "METHODS",
    "CompilationMethod",
    "CompileOutcome",
    "GraphView",
    "MethodUnavailable",
    "default_method",
    "get_method",
    "list_methods",
    "resolve_method",
]
