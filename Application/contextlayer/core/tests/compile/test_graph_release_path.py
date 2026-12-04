"""A graph product must reach UAT by the same road as every other product.

Release is method-agnostic but concept-DEPENDENT: `versions:freeze` refuses a
product with no `dev_manifest_digest`, and the digest comes from a Dev pack
compile. For OKF that compile happens inside the Atlas approval. A Neo4j product
has no Atlas — so a fully built, perfectly releasable graph arrived at the
Release page unable to cut a candidate, under a banner telling its owner to
approve something their method does not have.
"""

from __future__ import annotations

import inspect

from app.api import release_routes, steward_routes
from app.graph import graph_pipeline


class TestABuiltGraphIsReleasable:
    def test_the_build_compiles_a_dev_pack(self) -> None:
        """Without a digest, `versions:freeze` refuses — so a graph could be
        built and still have nothing to release."""
        src = inspect.getsource(graph_pipeline.build)
        assert "compile_dev_pack" in src

    def test_it_calls_the_route_rather_than_reimplementing_it(self) -> None:
        """What a pack CONTAINS, how its digest is computed and which readiness
        checks run must not fork by method, or a graph product would be released
        against different rules from every other product."""
        src = inspect.getsource(graph_pipeline.build)
        assert "from ..api.steward_routes import compile_dev_pack" in src

    def test_packing_never_fails_a_graph_that_built(self) -> None:
        src = inspect.getsource(graph_pipeline.build)
        after = src[src.index("compile_dev_pack"):]
        assert "except Exception" in after

    def test_the_build_does_not_publish_to_dev_by_itself(self) -> None:
        """Publishing runs the readiness checks and acknowledges advisories.
        That is a person's decision on the Release page — building a graph is
        not consent to serve it."""
        src = inspect.getsource(graph_pipeline.build)
        assert "dev-publish" not in src and "dev_publish" not in src

    def test_freeze_still_requires_a_digest(self) -> None:
        """The precondition this whole path exists to satisfy."""
        src = inspect.getsource(release_routes.freeze_candidate)
        assert "dev_manifest_digest" in src

    def test_freeze_snapshots_the_graph_for_the_version(self) -> None:
        """Neo4j cannot be read 'as of' a timestamp the way concepts can, so a
        pinned consumer would otherwise read whatever dev last rebuilt."""
        src = inspect.getsource(release_routes.freeze_candidate)
        assert "_snapshot_graph_for_version" in src


class TestRemediationTheReaderCanActOn:
    def test_the_checks_know_which_method_is_asking(self) -> None:
        src = inspect.getsource(steward_routes._readiness)
        assert "compilation_method" in src
        assert 'graph = method == "neo4j_graphrag"' in src

    def test_a_graph_product_is_not_sent_to_atlas(self) -> None:
        """Atlas is where an OKF steward fixes a description. A graph product's
        owner cannot go there, and the concepts are generated from an ontology
        they would edit instead. A remedy the reader cannot perform looks
        actionable and wastes the attempt."""
        src = inspect.getsource(steward_routes._readiness)
        # Checked against the whole source, not line by line: the string is
        # wrapped, and a test that assumes otherwise fails on reformatting.
        assert "description in the ontology" in src
        assert "rebuild the graph" in src

    def test_okf_wording_is_untouched(self) -> None:
        """The other method's instructions must not move."""
        src = inspect.getsource(steward_routes._readiness)
        assert "Describe the remaining concepts in Atlas" in src
