"""One governed contract, whichever transport a consumer connects over.

P8's claim is not "REST works and MCP works" — both did. It is that they behave
*identically* on policy, citations and versioning. That claim is only worth
something if something checks it, because the way it fails is not a crash: two
implementations agree on the happy path and disagree at the edge, so the
divergence is invisible until a consumer hits it.

Two were found and fixed:

* `rate_answer` / `answer_feedback` — voting on a ledger id that was not yours
  returned a 404 with a remediation over REST and `{"recorded": false}` with no
  explanation over MCP. An agent was told nothing and could only guess whether it
  had made a typo or hit a permission boundary.
* the metrics registry existed on MCP alone, so a REST consumer building a
  dashboard could not read the sanctioned formula and would compute its own —
  the exact divergence a certified metrics registry exists to prevent.

These tests are source-level where behavioural coverage would need a live
consumer with a grant, and they are written to fail if either operation grows a
second implementation again.
"""
from __future__ import annotations

import inspect

import pytest

from app.api import gateway_routes, mcp_routes
from app.gateway import modes


class TestOneImplementation:
    def test_feedback_has_exactly_one_implementation(self):
        """Both transports must reach `modes.record_feedback`.

        The tell that this regressed is an UPDATE statement appearing in a route
        again, so that is what is asserted — not merely that the shared function
        is called somewhere.
        """
        for mod, fn in (
            (gateway_routes, gateway_routes.answer_feedback),
            (mcp_routes, mcp_routes._dispatch),
        ):
            src = inspect.getsource(fn)
            assert "modes.record_feedback" in src, f"{mod.__name__} must delegate"

        assert "helix_consumption_calls" not in inspect.getsource(
            gateway_routes.answer_feedback
        ), "the route wrote its own UPDATE again"
        assert "helix_consumption_calls" not in inspect.getsource(
            mcp_routes._dispatch
        ), "the MCP dispatcher wrote its own UPDATE again"

    def test_metrics_has_exactly_one_implementation(self):
        for fn in (gateway_routes.product_metrics, mcp_routes._dispatch):
            assert "modes.metrics" in inspect.getsource(fn)

        assert "helix_node_type_registry" not in inspect.getsource(
            mcp_routes._dispatch
        ), "the MCP dispatcher grew its own metrics query again"

    def test_a_refusal_is_the_same_refusal_on_both(self):
        """The behaviour that differed.

        `record_feedback` raises rather than returning a falsy flag, so both
        transports render the same message — REST as a 404 body, MCP as a tool
        result the model can read and relay.
        """
        src = inspect.getsource(modes.record_feedback)
        assert "raise not_found" in src
        assert "may only vote on its own answers" in src


class TestNoCapabilityAsymmetry:
    """Anything one transport can do, the other can — or the contract is not
    one contract."""

    def test_every_mcp_tool_has_a_rest_equivalent(self):
        tools = {t["name"] for t in mcp_routes._tools("", "")}
        rest_paths = " ".join(
            r.path for r in gateway_routes.router.routes if hasattr(r, "path")
        )
        # The mapping is named rather than inferred, so adding an MCP tool with
        # no REST route fails here instead of silently widening the asymmetry
        # this test was written to close.
        equivalent = {
            "ask_question": "/consume/ask",
            "ask_with_live_data": "/consume/ask-hybrid",
            "search_concepts": "/consume/products/{product_id}/search",
            "get_concept": "/consume/products/{product_id}/concepts/{path:path}",
            "list_concepts": "/consume/products/{product_id}/index",
            "traverse_graph": "/consume/traverse",
            "list_metrics": "/consume/products/{product_id}/metrics",
            "rate_answer": "/consume/answers/{ledger_id}/feedback",
            # The governed row read. Both transports call `dataquery.run`, so
            # the row filter and the field masking are literally the same code
            # — which is the property this test exists to keep.
            "query_table": "/consume/query",
            "validate_product_structure": None,   # bundle conformance — see below
            "check_product_health": None,
        }
        missing = sorted(tools - set(equivalent))
        assert not missing, (
            f"MCP tools with no declared REST equivalent: {missing}. Add the "
            f"route, or record here why the asymmetry is deliberate."
        )
        for tool, path in equivalent.items():
            if path:
                assert path in rest_paths, f"{tool} has no REST route at {path}"

    def test_the_two_declared_asymmetries_are_justified(self):
        """`okf_validate` / `okf_health` are agent affordances over a bundle a
        REST consumer can already fetch and check itself. Recorded as a decision
        rather than left as a gap — if either grows policy of its own, it needs a
        route."""
        tools = {t["name"]: t for t in mcp_routes._tools("", "")}
        for name in ("validate_product_structure", "check_product_health"):
            assert tools[name]["scope"] == "index:read", (
                "if these ever need a scope of their own they are no longer a "
                "convenience over public bundle state and need a REST route"
            )


class TestScopeParity:
    def test_both_transports_gate_feedback_on_the_same_scope(self):
        tools = {t["name"]: t["scope"] for t in mcp_routes._tools("", "")}
        assert tools["rate_answer"] == "feedback:write"
        assert 'require("feedback:write")' in inspect.getsource(
            gateway_routes.answer_feedback
        )

    def test_metrics_is_index_read_on_both(self):
        tools = {t["name"]: t["scope"] for t in mcp_routes._tools("", "")}
        assert tools["list_metrics"] == "index:read"
        assert '"index:read"' in inspect.getsource(gateway_routes.product_metrics)

    def test_no_mcp_tool_is_ungated(self):
        """A tool with no declared scope is dispatched without authorisation."""
        for t in mcp_routes._tools("", ""):
            assert t.get("scope"), f"{t['name']} declares no scope"
