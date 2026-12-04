"""The server said `streamable_http` and did not speak it.

`mcp_routes.client_config` shipped a LangGraph snippet reading
`"transport": "streamable_http"` and an Agent Fabric registration blob saying
the same, while the server answered `2024-11-05`, three methods, no session
header, and a 404 on `GET`. A developer who believed the configuration got a
handshake that half-worked and no way to tell whose fault it was.

Meanwhile AgentFabric's MCP catalogue could not accept a Context Product at all:
`mcp-service` offered `stdio` and `sse`, chose between them by whether the config
had a `command` or a `url`, and therefore assumed every HTTP server spoke the
2024 two-endpoint transport. "No MCP servers found" was not an empty catalogue.

These tests hold both ends shut — the protocol we claim, and the honesty of what
we advertise.
"""

from __future__ import annotations

import uuid

import pytest

from app.mcp import protocol, resources, tools, workflows


class TestVersionNegotiation:
    def test_the_latest_version_is_the_one_we_implement(self):
        assert protocol.LATEST_PROTOCOL_VERSION == "2025-11-25"
        assert protocol.LATEST_PROTOCOL_VERSION in protocol.SUPPORTED_PROTOCOL_VERSIONS

    def test_an_older_client_keeps_the_version_it_asked_for(self):
        """The whole point of negotiation: an upgrade here must not break the
        agent somebody shipped last quarter."""
        assert protocol.negotiate("2024-11-05") == "2024-11-05"
        assert protocol.negotiate("2025-06-18") == "2025-06-18"

    def test_an_unknown_version_is_answered_with_ours_not_echoed(self):
        """Echoing a version back is a promise to speak something we cannot."""
        assert protocol.negotiate("2099-01-01") == protocol.LATEST_PROTOCOL_VERSION
        assert protocol.negotiate(None) == protocol.LATEST_PROTOCOL_VERSION


class TestCapabilitiesAreNotOversold:
    def test_we_do_not_claim_resource_subscriptions_we_never_send(self):
        """A client that waits for updates that never arrive reports the server
        as broken, and the dishonesty costs more than the missing feature."""
        caps = protocol.capabilities()
        assert caps["resources"]["subscribe"] is False
        assert caps["tools"]["listChanged"] is False

    def test_prompts_and_resources_are_declared_because_they_exist(self):
        caps = protocol.capabilities()
        assert "prompts" in caps and "resources" in caps
        assert workflows.listing(), "prompts are declared, so there must be some"


class TestSessions:
    def test_a_session_belongs_to_the_account_that_opened_it(self):
        """A session id travels in a header and is not secret. Without the
        ownership check, presenting somebody else's id attaches this request to
        their conversation — and the ledger is the product."""
        store = protocol.SessionStore()
        s = store.create(service_account_id="account-a", protocol_version="2025-11-25")
        assert store.get(s.id, service_account_id="account-a") is not None
        assert store.get(s.id, service_account_id="account-b") is None

    def test_ending_a_session_twice_is_not_an_error_the_second_time(self):
        store = protocol.SessionStore()
        s = store.create(service_account_id="a", protocol_version="2025-11-25")
        assert store.end(s.id, service_account_id="a") is True
        assert store.end(s.id, service_account_id="a") is False

    def test_a_notification_expects_no_reply(self):
        """A response to a notification is an unmatched message on the client's
        wire, and several frameworks close the connection over it."""
        assert protocol.is_notification({"jsonrpc": "2.0",
                                         "method": "notifications/initialized"})
        assert not protocol.is_notification({"jsonrpc": "2.0", "id": 1,
                                             "method": "tools/list"})


class TestToolAnnotations:
    def test_every_read_tool_says_it_is_read_only(self):
        """Unannotated, a well-behaved client must assume the worst of every
        tool — so eleven read tools produce eleven confirmation dialogs for one
        question, and the user switches the server to 'always allow', which
        disables the confirmation on the one tool that writes."""
        for tool in tools.catalogue("P", "policy"):
            assert "annotations" in tool, f"{tool['name']} carries no annotations"
        readers = [t for t in tools.catalogue("P", "policy")
                   if t["annotations"]["readOnlyHint"]]
        writers = [t for t in tools.catalogue("P", "policy")
                   if not t["annotations"]["readOnlyHint"]]
        assert len(readers) >= 10
        assert [t["name"] for t in writers] == ["rate_answer"], (
            "the write gate is only meaningful while it is the only one a user "
            "is ever asked about"
        )

    def test_no_tool_is_marked_destructive_because_none_is(self):
        for tool in (*tools.catalogue("P", "p"), *tools.org_catalogue()):
            assert tool["annotations"]["destructiveHint"] is False

    def test_the_scope_never_reaches_the_wire(self):
        """`scope` and `requires` are policy, not protocol."""
        for tool in tools.wire(tools.catalogue("P", "p")):
            assert "scope" not in tool and "requires" not in tool

    def test_discovery_tools_exist_for_a_client_with_no_product_id(self):
        """`build me an agent using the context in Helix` starts before you know
        which product. Without these, discovery happened outside the protocol."""
        names = {t["name"] for t in tools.org_catalogue()}
        assert names == {"search_products", "request_product_access"}

    def test_a_multi_scope_tool_is_hidden_unless_every_scope_is_held(self):
        hybrid = next(t for t in tools.catalogue("P", "p") if t["name"] == "ask_with_live_data")
        assert tools.visible(hybrid, may=lambda s: True)
        assert not tools.visible(hybrid, may=lambda s: s != "data:query")


class TestResourceUris:
    def test_a_concept_path_survives_the_round_trip(self):
        """Paths carry slashes; a URI that loses them addresses the wrong thing."""
        pid = uuid.uuid4()
        uri = resources.concept_uri(pid, "hr/glossary/sick-leave")
        kind, parsed, leaf, argument = resources.parse(uri)
        assert (kind, parsed, leaf) == ("product", pid, "concept")
        assert argument == "hr/glossary/sick-leave"

    @pytest.mark.parametrize("uri", [
        "https://example.com", "helix://", "helix://product",
        "helix://product/not-a-uuid/index",
    ])
    def test_an_unrecognised_uri_is_not_an_exception(self, uri):
        """It becomes MCP's own RESOURCE_NOT_FOUND, which a client understands,
        rather than a 500 it cannot act on."""
        assert resources.parse(uri)[0] in ("", "products")

    def test_every_listed_leaf_has_a_declared_scope(self):
        """A leaf absent from the scope map is unknown — never a permissive
        default."""
        pid = uuid.uuid4()
        for item in resources.listing(pid, "P", may=lambda s: True):
            leaf = item["uri"].rsplit("/", 1)[-1]
            assert leaf in resources.SCOPE_FOR_LEAF

    def test_resources_are_filtered_by_scope_like_tools_are(self):
        pid = uuid.uuid4()
        listed = resources.listing(pid, "P", may=lambda s: s != "concept:read")
        assert not any(i["uri"].endswith("/governance") for i in listed)


class TestTheWorkflows:
    def test_every_build_workflow_stops_for_a_human_before_it_builds(self):
        """The gate is the governance. A build that reaches `generate` without
        a person confirming scope is one nobody agreed to."""
        for name in ("build_agent", "build_analytics", "ground_in_source"):
            plan = workflows.WORKFLOWS[name]["build"]({"domain": "d", "system": "s"})
            ids = [s["id"] for s in plan["stages"]]
            assert "confirm_scope" in ids
            assert ids.index("confirm_scope") < ids.index("generate"), (
                f"{name} generates before anybody has confirmed the scope"
            )

    def test_the_kind_of_agent_changes_the_stages(self):
        """A voice dialler needs compliance and handoff design a batch job has no
        use for. One middle section for every build is how a collections dialler
        ends up architected like a chatbot."""
        voice = workflows.WORKFLOWS["build_agent"]["build"](
            {"domain": "collections", "agent_kind": "voice"})
        chat = workflows.WORKFLOWS["build_agent"]["build"](
            {"domain": "collections", "agent_kind": "conversational"})
        voice_ids = {s["id"] for s in voice["stages"]}
        assert "design_compliance" in voice_ids and "design_handoff" in voice_ids
        assert "design_compliance" not in {s["id"] for s in chat["stages"]}

    def test_a_workflow_is_both_prose_and_structure(self):
        """A client that renders only text still gets a readable plan; one that
        parses structure can drive a checklist and stop at the gates. Returning
        one of the two makes this useful to half the clients that ask."""
        out = workflows.render("build_agent", {"domain": "collections",
                                               "agent_kind": "voice"})
        text = out["messages"][0]["content"]["type"]
        assert text == "text"
        assert out["_meta"]["helix.stages"], "the machine-readable half is missing"
        assert out["_meta"]["helix.gates"], "the gates must be addressable"

    def test_the_gates_are_marked_in_the_prose_too(self):
        out = workflows.render("build_agent", {"domain": "d"})
        assert "STOP" in out["messages"][0]["content"]["text"]

    def test_an_unknown_workflow_raises_rather_than_returning_an_empty_plan(self):
        with pytest.raises(KeyError):
            workflows.render("build_something_else", {})

    def test_analytics_insists_on_certified_metrics(self):
        """A dashboard that recomputes a metric has created a second definition
        of it, and the two will disagree within a quarter."""
        plan = workflows.WORKFLOWS["build_analytics"]["build"]({"domain": "d"})
        adopt = next(s for s in plan["stages"] if s["id"] == "adopt_metrics")
        assert "list_metrics" in adopt["tools"]
        assert "re-derive" in adopt["intent"] or "recomputes" in adopt["intent"]

    def test_every_build_workflow_measures_before_it_ships(self):
        for name in ("build_agent", "build_analytics", "ground_in_source"):
            plan = workflows.WORKFLOWS[name]["build"]({"domain": "d", "system": "s"})
            assert "evaluate" in {s["id"] for s in plan["stages"]}, (
                f"{name} ships without measuring — that is a demo"
            )
