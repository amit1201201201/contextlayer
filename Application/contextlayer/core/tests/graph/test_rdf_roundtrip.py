"""RDF in, RDF out — and the two things that silently corrupted the trip.

An ontology team's first move with a new platform is to export the graph, look
at it in their own tools, and import it back. Two mappings made that trip
lossy in ways nothing would have reported:

* the exporter wrote `synonym_of` as `skos:exactMatch`, and the importer read
  `skos:exactMatch` as `same_as` — which drives canonical merging. A round trip
  therefore proposed merging every synonym pair in the lake.
* `skos:broader` and `skos:narrower` are exact inverses and both mapped to
  `part_of` with the subject as the source, so every `narrower` edge imported
  pointing the wrong way. A hierarchy imported upside down still walks, still
  retrieves, and answers "what is this part of" with the children.

Both are tested against the mapping tables rather than a live graph, because
both are decisions about vocabulary rather than about data.
"""
from __future__ import annotations

from app.graph import rdf_export, rdf_import

SKOS = "http://www.w3.org/2004/02/skos/core#"
OWL = "http://www.w3.org/2002/07/owl#"


def test_a_synonym_survives_the_round_trip_as_a_synonym():
    """Export then import must return the relationship it started with.

    This is the whole claim of an RDF projection: that it is the same graph in
    another notation.
    """
    exported = rdf_export.PREDICATES["synonym_of"] if hasattr(rdf_export, "PREDICATES") else None
    if exported is None:
        # The export map lives under whatever name this module gives it; find
        # the one that maps synonym_of.
        exported = next(
            v for k, v in vars(rdf_export).items()
            if isinstance(v, dict) and v.get("synonym_of")
        )["synonym_of"]

    assert exported == f"{SKOS}exactMatch"
    assert rdf_import.map_predicate(exported) == "synonym_of", (
        "a synonym exported as skos:exactMatch came back as something else"
    )


def test_exact_match_is_not_imported_as_identity():
    """SKOS is deliberate that `exactMatch` is not `owl:sameAs`.

    It asserts interchangeability in retrieval, not that two concepts are one
    thing. Importing it as identity contradicts this module's own stated rule —
    that identity is a merge decision a human makes — and feeds the canonical
    merge in `compile_stages`.
    """
    assert rdf_import.map_predicate(f"{SKOS}exactMatch") != "same_as"


def test_owl_sameas_still_means_identity():
    """The fix must not overshoot. `owl:sameAs` IS an identity claim, and
    reading it as a synonym would lose a real assertion."""
    assert rdf_import.map_predicate(f"{OWL}sameAs") == "same_as"


def test_close_match_is_declined_rather_than_guessed():
    """"Similar enough for some applications" is not a stated relationship."""
    assert rdf_import.map_predicate(f"{SKOS}closeMatch") is None
    assert "closematch" in rdf_import.DELIBERATELY_UNMAPPED


def test_narrower_is_marked_as_an_inverse():
    """`broader` and `narrower` cannot both run subject-to-object.

    They are exact inverses mapped to the same edge type, so without this one
    of the two is necessarily backwards.
    """
    assert f"{SKOS}narrower" in rdf_import.INVERSE_PREDICATES
    assert f"{SKOS}broader" not in rdf_import.INVERSE_PREDICATES
    assert rdf_import.map_predicate(f"{SKOS}broader") == \
        rdf_import.map_predicate(f"{SKOS}narrower"), (
        "both still map to one edge type — which is exactly why one must invert"
    )


def test_every_inverse_predicate_is_actually_mapped():
    """An inverse for a predicate nothing imports is a rule that never runs.

    It would look like coverage and provide none — the same shape as a shape
    keyed on an unregistered node type.
    """
    for iri in rdf_import.INVERSE_PREDICATES:
        assert rdf_import.map_predicate(iri) is not None, (
            f"{iri} is declared an inverse but is not imported at all"
        )


def test_no_predicate_is_both_mapped_and_deliberately_unmapped():
    """The two tables must not disagree.

    `map_predicate` checks the full IRI first, so a predicate in both would be
    imported while the report claimed it had been deliberately declined.
    """
    for iri in rdf_import.PREDICATE_MAP:
        local = iri.rsplit("#", 1)[-1].rsplit("/", 1)[-1].lower()
        assert local not in rdf_import.DELIBERATELY_UNMAPPED, (
            f"{local} is both mapped and listed as deliberately unmapped"
        )
