"""Three ways an RDF import lied about itself.

Each of these produced a catalogue that looked correct from its own numbers,
which is why they survived twenty-six installs:

1. **A capped import took a different subset every run.** Classes were iterated
   from a `set`, and Python randomises string hashing per process, so the same
   pack key held different content on every install with nothing in the counts
   to show it.
2. **Six packs sliced from one file reported the same dropped-edge count.**
   Predicate-mapping statistics were collected before the endpoint-scope check,
   so every pack reported a number about the whole source.
3. **A truncation was reported as a filter.** Classes dropped by `max_classes`
   were counted as `out_of_scope`, so "300 classes" gave no hint that 76 more
   in-scope classes existed.
"""

from __future__ import annotations

import pytest

rdflib = pytest.importorskip("rdflib")

from app.graph import rdf_import  # noqa: E402

EX = "http://example.org/"


def _graph(triples: list[tuple[str, str, str]]):
    from rdflib import RDF, RDFS, Graph, OWL, URIRef

    g = Graph()
    seen: set[str] = set()
    for s, p, o in triples:
        pred = {"subClassOf": RDFS.subClassOf}.get(p, URIRef(EX + p))
        g.add((URIRef(EX + s), pred, URIRef(EX + o)))
        seen |= {s, o}
    for name in seen:
        g.add((URIRef(EX + name), RDF.type, OWL.Class))
    return g


def _tree(width: int, depth: int) -> list[tuple[str, str, str]]:
    """A balanced subclass tree rooted at `Root`, named by depth.

    The counter is explicit. Deriving each name from `len(nxt)` inside the loop
    reads the list AFTER earlier siblings were appended, which skips numbers and
    collides names across parents — so the tree silently had fewer nodes than
    its own parameters claimed.
    """
    out, level = [], ["Root"]
    for d in range(1, depth + 1):
        nxt = []
        n = 0
        for parent in level:
            for _ in range(width):
                child = f"D{d}N{n}"
                n += 1
                out.append((child, "subClassOf", parent))
                nxt.append(child)
        level = nxt
    return out


# --------------------------------------------------------------------------
#  1 · Determinism, and what a cap keeps
# --------------------------------------------------------------------------
def test_a_capped_import_is_identical_across_runs():
    """The same pack key must not hold different content on each install."""
    g = _graph(_tree(width=4, depth=4))

    runs = set()
    for _ in range(4):
        concepts, _, _ = rdf_import.extract(
            g, root_class=f"{EX}Root", path_prefix="p", max_classes=20)
        runs.add(tuple(c["path"] for c in concepts))

    assert len(runs) == 1, "a capped import selected a different subset between runs"


def test_a_cap_keeps_the_top_of_the_branch_not_an_alphabetical_slice():
    """A steward adopting `Security` wants `Security` and its immediate
    children, not three hundred leaves that happen to sort first."""
    g = _graph(_tree(width=3, depth=4))

    concepts, _, _ = rdf_import.extract(
        g, root_class=f"{EX}Root", path_prefix="p", max_classes=4)

    titles = {c["title"] for c in concepts}
    assert "Root" in titles, "the root of the requested branch was dropped"
    assert all(t == "Root" or t.startswith("D1") for t in titles), (
        f"the cap reached past depth 1 while depth-1 classes remained: {titles}")


def test_subclass_depths_measures_hops_from_the_root():
    g = _graph([("Child", "subClassOf", "Root"), ("Grandchild", "subClassOf", "Child")])

    depths = rdf_import.subclass_depths(g, f"{EX}Root")

    assert depths[f"{EX}Root"] == 0
    assert depths[f"{EX}Child"] == 1
    assert depths[f"{EX}Grandchild"] == 2


def test_subclass_closure_still_returns_every_descendant():
    """The closure is now derived from the depth map; it must not have narrowed."""
    g = _graph(_tree(width=2, depth=3))

    closure = rdf_import.subclass_closure(g, f"{EX}Root")

    assert len(closure) == 1 + 2 + 4 + 8


def test_a_subclass_cycle_terminates():
    """A published vocabulary can carry a cycle, and an unbounded walk over one
    does not return."""
    g = _graph([("A", "subClassOf", "B"), ("B", "subClassOf", "A")])

    depths = rdf_import.subclass_depths(g, f"{EX}A", max_depth=5)

    assert set(depths) == {f"{EX}A", f"{EX}B"}


# --------------------------------------------------------------------------
#  2 · Statistics describe THIS pack
# --------------------------------------------------------------------------
def test_dropped_predicates_are_counted_only_within_the_imported_scope():
    """Two branches of one source must not report each other's losses."""
    from rdflib import OWL, RDF, RDFS, URIRef

    g = _graph([
        ("InA", "subClassOf", "RootA"),
        ("InB", "subClassOf", "RootB"),
    ])
    # Edges come from DECLARED object properties carrying a domain and a range,
    # so a bare triple is never visited — the property has to be declared the
    # way a real vocabulary declares one.
    prop = URIRef(EX + "wibbleFrobnicates")
    g.add((prop, RDF.type, OWL.ObjectProperty))
    g.add((prop, RDFS.domain, URIRef(EX + "InB")))
    g.add((prop, RDFS.range, URIRef(EX + "RootB")))

    _, _, stats_a = rdf_import.extract(g, root_class=f"{EX}RootA", path_prefix="a")
    _, _, stats_b = rdf_import.extract(g, root_class=f"{EX}RootB", path_prefix="b")

    assert stats_a.dropped_predicates == {}, (
        f"branch A reported branch B's dropped predicate: {stats_a.dropped_predicates}")
    assert sum(stats_b.dropped_predicates.values()) == 1, (
        "branch B, which owns both endpoints, must count its own dropped edge")


# --------------------------------------------------------------------------
#  3 · A truncation reads as a truncation
# --------------------------------------------------------------------------
def test_a_cap_is_reported_separately_from_a_scope_filter():
    g = _graph(_tree(width=5, depth=2))  # 1 + 5 + 25 = 31 classes

    _, _, stats = rdf_import.extract(
        g, root_class=f"{EX}Root", path_prefix="p", max_classes=10)

    assert stats.classes == 10
    assert stats.capped == 21, "in-scope classes dropped by the cap were miscounted"
    assert stats.out_of_scope == 0, "a cap is not a scope filter"

    report = stats.report()
    assert "TRUNCATED" in report, f"the loss is invisible in: {report}"
    assert "31-class branch" in report


def test_an_uncapped_import_reports_no_truncation():
    """The negative control: the warning must not fire on a complete import."""
    g = _graph(_tree(width=2, depth=2))

    _, _, stats = rdf_import.extract(
        g, root_class=f"{EX}Root", path_prefix="p", max_classes=500)

    assert stats.capped == 0
    assert "TRUNCATED" not in stats.report()


# --------------------------------------------------------------------------
#  4 · Labels a steward can read
# --------------------------------------------------------------------------
@pytest.mark.parametrize("raw,expected", [
    ("MedicalCondition", "Medical Condition"),
    ("ISINIdentifier", "ISIN Identifier"),
    ("OTCDerivative", "OTC Derivative"),
    ("XMLHttpRequest", "XML Http Request"),
    ("Security", "Security"),
    ("LEI", "LEI"),
])
def test_acronyms_survive_the_camel_case_fallback(raw, expected):
    """Splitting before every capital turned `ISINIdentifier` into
    "I S I N Identifier" — worse than the raw identifier, and the common case in
    exactly the financial and clinical vocabularies that matter."""
    assert rdf_import._split_camel(raw) == expected


@pytest.mark.parametrize("raw,expected", [
    # FIBO's house style is lowercase; Schema.org's is the CamelCase class name;
    # OGIT's is already sentence case. Side by side in one catalogue they read
    # as three different products.
    ("security", "Security"),
    ("equity instrument", "Equity instrument"),
    ("MedicalEntity", "Medical Entity"),
    ("MiFID regulated security", "MiFID regulated security"),
    ("OTC derivative", "OTC derivative"),
    ("ISIN", "ISIN"),
    # A single lowercase letter before a capital is a deliberate prefix, not a
    # word boundary.
    ("eCommerce", "eCommerce"),
    ("iPhone", "iPhone"),
])
def test_a_source_label_is_made_readable_without_being_rewritten(raw, expected):
    assert rdf_import._present(raw) == expected


def test_an_explicit_label_always_beats_the_fallback():
    from rdflib import RDF, RDFS, Graph, Literal, OWL, URIRef

    g = Graph()
    subject = URIRef(EX + "MiFIDRegulatedSecurity")
    g.add((subject, RDF.type, OWL.Class))
    g.add((subject, RDFS.label, Literal("MiFID regulated security")))

    concepts, _, _ = rdf_import.extract(g, namespace_prefix=EX, path_prefix="p")

    assert concepts[0]["title"] == "MiFID regulated security"
