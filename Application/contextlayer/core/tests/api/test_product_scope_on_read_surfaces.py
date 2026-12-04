"""Read surfaces must carry product scope, or a product's own meaning is invisible.

Two more copies of one defect, both found by running a real product end to end:

* `POST /lakes/{id}/retrieve` had no `product_id` field at all, so the layer
  predicate resolved to `product_id IS NULL`. A product that compiles its own
  meaning layer matched NOTHING — and the endpoint reported "no concept matched
  this question, a coverage-gap item was raised", filing a coverage gap against
  content that was there all along.
* `time-travel` compared a product-scoped query against a LAKE-scoped baseline,
  so `delta` reported every concept in the product as a change at the live
  coordinate, where by definition nothing has changed.

The same omission was already found and fixed inside `gateway.modes.ask`. These
are the second and third copies, which is why they get a test rather than a
comment.
"""
from __future__ import annotations

import inspect


class TestRetrieveCarriesProductScope:
    def test_the_request_model_accepts_a_product(self):
        from app.api.routes import RetrieveRequest

        assert "product_id" in RetrieveRequest.model_fields

    def test_the_route_passes_it_to_the_pipeline(self):
        from app.api import routes

        src = inspect.getsource(routes.retrieve)
        assert "product_id=body.product_id" in src, (
            "without this the layer predicate is `product_id IS NULL` and a "
            "product that owns its meaning layer retrieves nothing"
        )


class TestTimeTravelBaselineMatchesTheQuery:
    def test_the_baseline_uses_the_same_scope_as_the_rows(self):
        from app.api import steward_surfaces

        src = inspect.getsource(steward_surfaces)
        i = src.index("live_count = scoped.session.execute")
        window = src[i:i + 600]
        assert "IS NOT DISTINCT FROM :pid" in window, (
            "the baseline counts a different population from the rows, so "
            "`delta` is a number about two different things"
        )
        assert "product_id IS NULL AND recorded_to" not in window

    def test_read_only_reflects_the_coordinate(self):
        """It was unconditional, so the LIVE view told a steward they were
        looking at history — on the screen where editing is the point."""
        from app.api import steward_surfaces

        src = inspect.getsource(steward_surfaces)
        assert '"read_only": not (recorded_at is None and valid_at is None)' in src
        assert "Live coordinate. This is the present, and it is editable." in src
