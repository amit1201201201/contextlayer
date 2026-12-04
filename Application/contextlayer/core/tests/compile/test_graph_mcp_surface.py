"""The MCP surface, from the other side: what a consumer sees, and what they don't.

`tools.catalogue` is a SHARED file. Every existing product is served from it, so
the graph work had one hard constraint — a product that is not a graph product
must be handed the identical catalogue it was handed before. These tests hold
that line from both directions, because a regression here is invisible in
development (a graph product looks right) and breaks every other product at once.
"""

from __future__ import annotations

from app.mcp import tools

GRAPH_TOOLS = {"traverse_context_graph", "locate_data"}


def _names(method):
    return [t["name"] for t in tools.catalogue("Widgets", "internal", method=method)]


class TestCatalogueIsolation:
    def test_an_existing_caller_gets_exactly_what_it_got_before(self) -> None:
        """`method` is optional, and every pre-existing call site omits it.

        If the default leaked graph tools, every OKF product on the platform
        would start advertising tools it cannot answer with.
        """
        assert tools.catalogue("Widgets", "internal") == tools.catalogue(
            "Widgets", "internal", method=None
        )
        assert not (set(_names(None)) & GRAPH_TOOLS)

    def test_another_method_sees_no_graph_tools(self) -> None:
        """A client that discovered one would call it once and be told the
        product has no graph — a wasted round trip and a confusing answer."""
        assert not (set(_names("okf_files")) & GRAPH_TOOLS)
        assert not (set(_names("pg_edges")) & GRAPH_TOOLS)

    def test_a_graph_product_sees_them(self) -> None:
        assert GRAPH_TOOLS <= set(_names("neo4j_graphrag"))

    def test_the_base_tools_survive_for_a_graph_product(self) -> None:
        """Graph tools are ADDITIVE. A graph product is still a context product,
        and a consumer who knows `ask_question` must not lose it by virtue of
        the product compiling somewhere else."""
        assert set(_names(None)) <= set(_names("neo4j_graphrag"))

    def test_the_only_difference_is_the_graph_tools(self) -> None:
        assert set(_names("neo4j_graphrag")) - set(_names(None)) == GRAPH_TOOLS


class TestToolContract:
    """What the wire requires of anything in the catalogue."""

    def test_graph_tools_are_declared_read_only(self) -> None:
        """An unannotated read tool makes a client prompt for confirmation.

        Two more dialogs per question is how users end up setting the server to
        'always allow' — which disables the prompt on the one tool that writes.
        """
        for t in tools.catalogue("Widgets", "internal", method="neo4j_graphrag"):
            if t["name"] in GRAPH_TOOLS:
                assert t["annotations"]["readOnlyHint"] is True

    def test_every_graph_tool_declares_its_input(self) -> None:
        for t in tools.catalogue("Widgets", "internal", method="neo4j_graphrag"):
            if t["name"] in GRAPH_TOOLS:
                assert t["inputSchema"]["type"] == "object"

    def test_every_graph_tool_carries_a_scope(self) -> None:
        """`visible()` reads `tool["scope"]` unconditionally.

        A graph tool without one would not be quietly un-gated — it would raise
        `KeyError` inside `tools/list`, and every graph product would fail to
        enumerate ANY tool. The authorisation bug and the outage are the same bug.
        """
        for t in tools.catalogue("Widgets", "internal", method="neo4j_graphrag"):
            if t["name"] in GRAPH_TOOLS:
                assert t["scope"]

    def test_a_consumer_without_the_scope_is_not_offered_the_tool(self) -> None:
        graph = [
            t
            for t in tools.catalogue("Widgets", "internal", method="neo4j_graphrag")
            if t["name"] in GRAPH_TOOLS
        ]
        assert graph
        assert not any(tools.visible(t, may=lambda _s: False) for t in graph)
        assert all(tools.visible(t, may=lambda _s: True) for t in graph)

    def test_internal_keys_never_reach_the_wire(self) -> None:
        """`scope` and `requires` are ours, for authorisation. A consumer that
        received them would learn the shape of the permission model.

        The catalogue keeps them; `wire()` is the boundary that removes them.
        """
        catalogue = tools.catalogue("Widgets", "internal", method="neo4j_graphrag")
        for t in tools.wire(catalogue):
            assert "scope" not in t and "requires" not in t

    def test_the_product_name_reaches_the_description(self) -> None:
        """The description is the ONLY prompting a consuming agent gets. A
        generic one leaves a model unable to tell two products apart."""
        for t in tools.catalogue("Widgets", "internal", method="neo4j_graphrag"):
            if t["name"] in GRAPH_TOOLS:
                assert "Widgets" in t["description"]


class TestBothCataloguesOfferTheGraphTools:
    """There are TWO MCP tool catalogues, and only one of them is mounted.

    `app.mcp.tools.catalogue` sits behind the streamable transport.
    `app.api.mcp_routes._tools` answers `POST /v2/mcp/{product_id}` — and that
    is the URL Helix's own `client-config` hands to every consumer, so it is the
    one an agent framework actually mounts.

    Wiring the graph tools into the first alone left them invisible to every
    real consumer while `tools/list` looked perfectly healthy: eleven tools, no
    error, nothing to notice. Verified against a live product before this test
    existed — the credential listed eleven and neither graph tool.
    """

    def test_the_mounted_route_can_offer_them(self) -> None:
        from app.api import mcp_routes

        assert hasattr(mcp_routes, "_graph_tools"), (
            "the endpoint client-config points at cannot offer the graph tools"
        )

    def test_it_offers_them_only_for_a_graph_product(self) -> None:
        """A product on any other method must get the identical eleven."""
        import inspect

        from app.api import mcp_routes

        src = inspect.getsource(mcp_routes._graph_tools)
        assert 'method != "neo4j_graphrag"' in src
        assert "return []" in src

    def test_listing_and_calling_agree(self) -> None:
        """`tools/list` offering a tool that `tools/call` reports as unknown is
        worse than not offering it: the agent has already committed to using
        it by the time it fails."""
        import inspect

        from app.api import mcp_routes

        src = inspect.getsource(mcp_routes.rpc)
        listing = src.index("tools/list")
        spec = src.index("tool_for = {")
        assert "_graph_tools(" in src[listing:spec], "listing does not include them"
        assert "_graph_tools(" in src[spec:], "tools/call cannot resolve them"

    def test_the_route_dispatches_them(self) -> None:
        import inspect

        from app.api import mcp_routes

        src = inspect.getsource(mcp_routes._dispatch)
        assert "graph_mcp.dispatch(" in src

    def test_discovery_survives_a_failed_lookup(self) -> None:
        """Tool discovery must not break because a lookup did. The worst case is
        a consumer not being offered a tool, which is where they were before it
        existed."""
        import inspect

        from app.api import mcp_routes

        src = inspect.getsource(mcp_routes._graph_tools)
        assert "except Exception" in src
