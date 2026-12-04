"""Which layer an Interchange export carries.

**This was a disclosure, not just a scoping gap.** `to_turtle` had no
`product_id` predicate at all, so a *lake-level* export emitted every product's
private overlay into one file. A Finance product's private redefinition of
`revenue` left the building inside a download somebody reasonably took for the
lake's shared vocabulary — and an RDF file, once exported, is exactly the
artefact that gets mailed around.

The fix is one predicate, which is why it needs a test: it is trivially
re-broken by anyone adding a column to that SELECT without noticing the WHERE.
"""

from __future__ import annotations

import inspect

import pytest

pytestmark = pytest.mark.graph


def test_the_concept_projection_filters_by_layer():
    from app.graph import rdf_export

    src = inspect.getsource(rdf_export.to_turtle)
    assert "c.product_id IS NULL OR c.product_id = :pid" in src, (
        "without this a lake export carries every product's private overlay"
    )


def test_the_edge_projection_filters_by_layer_too():
    """Edges carry meaning as much as concepts do. Filtering one and not the
    other exports a product's private *relationships* between shared nodes."""
    from app.graph import rdf_export

    src = inspect.getsource(rdf_export.to_turtle)
    assert "e.product_id IS NULL OR e.product_id = :pid" in src


def test_an_override_is_emitted_once_not_twice():
    """A product override and the lake concept it overrides share a path, and a
    path is the IRI. Emitting both produces two `rdfs:label` triples on one
    subject and a consumer with no way to choose."""
    from app.graph import rdf_export

    src = inspect.getsource(rdf_export.to_turtle)
    assert "DISTINCT ON (c.path)" in src
    assert "c.product_id NULLS LAST" in src, (
        "the ordering decides which row DISTINCT ON keeps — product first, or "
        "the override loses to the lake's version"
    )


def test_sparql_queries_the_same_projection_it_would_export():
    """Otherwise a query answers about triples no download would contain, which
    is the worst kind of disagreement: both sides look right in isolation."""
    from app.graph import rdf_export

    src = inspect.getsource(rdf_export.sparql)
    assert "to_turtle(scoped, lake_id=lake_id, product_id=product_id)" in src


@pytest.mark.parametrize(
    "route",
    ["export_turtle", "export_fidelity", "run_sparql", "validate_shapes", "okf_health"],
)
def test_every_interchange_route_accepts_the_scope(route):
    """All five, or the one that does not becomes the way around the others."""
    from app.api import rdf_routes

    fn = getattr(rdf_routes, route)
    assert "product_id" in inspect.signature(fn).parameters, (
        f"{route} cannot be scoped, so it exports the lake layer regardless of "
        "which product the caller is looking at"
    )
