"""The Context Product node — governance survives the canvas, or it is decoration.

The generic MCP Connector can already reach a Context Product's endpoint. What it
cannot carry is the three things that make an answer *governed* rather than
merely returned: the citations behind it, the product version that produced it,
and an honest statement when the grant is not pinned to a version at all.

Those three are exactly what a node can silently drop, and dropping them fails
quietly — the flow keeps answering, the answers keep looking fine, and nobody
learns that the evidence stopped arriving or that "the same question" is now
being answered by a different release. So they are what these tests hold.

Nothing here touches the network. `httpx` is stubbed at the module the node
imports it into, so the tests assert the node's own behaviour rather than a
Gateway's.
"""

from __future__ import annotations

import sys
import types

import pytest

from conftest import requires_agentcore


@pytest.fixture
def node_cls():
    from agentcore.components.context_product import ContextProductComponent

    return ContextProductComponent


def _stub_httpx(monkeypatch, *, tool_payload, binding, token="tok", is_error=False):
    """A fake Gateway. Returns what the real one's contract says it returns."""

    class _Resp:
        def __init__(self, body, status=200):
            self._body = body
            self.status_code = status
            self.text = str(body)

        def json(self):
            return self._body

        def raise_for_status(self):
            if self.status_code >= 400:
                raise RuntimeError(f"HTTP {self.status_code}")

    calls = {"token": 0, "rpc": 0, "config": 0}

    def post(url, **kw):
        if url.endswith("/oauth/token"):
            calls["token"] += 1
            return _Resp({"access_token": token})
        calls["rpc"] += 1
        if is_error:
            return _Resp({"result": {
                "content": [{"type": "text", "text": "You may not read this product."}],
                "isError": True,
            }})
        return _Resp({"result": {
            "structuredContent": tool_payload,
            "content": [{"type": "text", "text": "rendered"}],
            "isError": False,
        }})

    def get(url, **kw):
        calls["config"] += 1
        return _Resp({"binding": binding})

    fake = types.ModuleType("httpx")
    fake.post = post
    fake.get = get
    monkeypatch.setitem(sys.modules, "httpx", fake)
    return calls


def _node(node_cls, **over):
    n = node_cls()
    defaults = {
        "gateway_url": "https://gw.example.com",
        "product_id": "11111111-1111-4111-8111-111111111111",
        "client_id": "cid",
        "client_secret": "sec",
        "operation": node_cls.inputs[4].options[0],
        "query": "what is the threshold?",
        "limit": 10,
        "depth": 2,
    }
    for k, v in {**defaults, **over}.items():
        setattr(n, k, v)
    return n


@requires_agentcore
class TestContract:
    """What the canvas needs before a builder can wire anything."""

    def test_the_node_declares_the_three_outputs_that_matter(self, node_cls):
        names = [o.name for o in node_cls.outputs]
        assert names == ["answer", "citations", "trace"], (
            "citations and trace are separate outputs on purpose — a flow that "
            "pipes only the prose into a prompt drops the evidence, and an "
            "uncited answer from a system built to cite is the failure mode"
        )

    def test_the_client_secret_is_a_secret_field(self, node_cls):
        secret = next(i for i in node_cls.inputs if i.name == "client_secret")
        assert type(secret).__name__ == "SecretStrInput", (
            "a credential in a plain field ends up in an exported flow"
        )

    def test_every_operation_maps_to_a_real_gateway_tool(self, node_cls):
        from agentcore.components.context_product import context_product_node as m

        options = next(i for i in node_cls.inputs if i.name == "operation").options
        assert set(options) == set(m._TOOL_FOR), (
            "an operation with no tool behind it fails at run time, on a canvas, "
            "in front of a user"
        )
        # The Gateway's own vocabulary, not a paraphrase of it. Two names for
        # one operation is how a transport starts to drift from its contract.
        assert set(m._TOOL_FOR.values()) == {
            "ask_question", "ask_with_live_data", "search_concepts", "get_concept",
            "list_concepts", "list_metrics", "traverse_graph",
        }


@requires_agentcore
class TestArgumentMapping:
    def test_each_operation_sends_the_field_its_tool_expects(self, node_cls):
        from agentcore.components.context_product import context_product_node as m

        n = _node(node_cls, query="employees.salary")
        assert n._arguments("ask_question") == {"question": "employees.salary"}
        assert n._arguments("ask_with_live_data") == {"question": "employees.salary"}
        assert n._arguments("get_concept") == {"path": "employees.salary"}
        assert n._arguments("search_concepts")["query"] == "employees.salary"
        assert n._arguments("traverse_graph")["from_path"] == "employees.salary"
        # Operations that take no input must send none, rather than an empty
        # question the server would have to interpret.
        assert n._arguments("list_concepts") == {}
        assert n._arguments("list_metrics") == {}
        assert m  # keep the import meaningful


@requires_agentcore
class TestVersionHonesty:
    """The guarantee that cannot be recovered later.

    Following the current release is a legitimate configuration. Believing you
    are pinned when you are not is not — and this node is the only place in a
    flow where a builder would ever find out.
    """

    def test_a_pinned_grant_reports_its_version(self, monkeypatch, node_cls):
        _stub_httpx(monkeypatch,
                    tool_payload={"answer": "42", "citations": []},
                    binding={"stage": "prod", "product_version_id": "abc-123"})
        trace = _node(node_cls).build_trace().data
        assert trace["pinned"] is True
        assert trace["product_version_id"] == "abc-123"
        assert "abc-123" in trace["version_note"]

    def test_an_unpinned_grant_says_so_loudly(self, monkeypatch, node_cls):
        _stub_httpx(monkeypatch,
                    tool_payload={"answer": "42", "citations": []},
                    binding={"stage": "prod", "product_version_id": None})
        trace = _node(node_cls).build_trace().data
        assert trace["pinned"] is False
        assert "NOT pinned" in trace["version_note"]
        assert "answers will change" in trace["version_note"]

    def test_a_failed_binding_lookup_is_not_reported_as_pinned(
        self, monkeypatch, node_cls
    ):
        """The one outcome worse than reporting nothing.

        If the lookup fails, the version is unknown — and defaulting an unknown
        to "pinned" would put a reassuring value in an audit field that nothing
        established.
        """
        _stub_httpx(monkeypatch,
                    tool_payload={"answer": "42"},
                    binding={"unavailable": "boom"})
        n = _node(node_cls)
        trace = n.build_trace().data
        assert trace["pinned"] is False
        assert trace["product_version_id"] is None
        assert "version unknown" in n._status_line(n._payload())


@requires_agentcore
class TestCitations:
    def test_citations_come_out_on_their_own_output(self, monkeypatch, node_cls):
        cites = [{"path": "a.b", "version": "2", "anchor": "p.4"}]
        _stub_httpx(monkeypatch,
                    tool_payload={"answer": "yes", "citations": cites},
                    binding={"product_version_id": "v1"})
        out = _node(node_cls).build_citations().data
        assert out["count"] == 1
        assert out["citations"] == cites
        assert "a.b" in out["text"]

    def test_a_grounded_answer_with_no_citations_is_stated_not_blank(
        self, monkeypatch, node_cls
    ):
        """An empty list and "this operation has no citations" are different
        findings, and rendering both as blank hides the first."""
        _stub_httpx(monkeypatch,
                    tool_payload={"answer": "yes", "citations": []},
                    binding={"product_version_id": "v1"})
        out = _node(node_cls).build_citations().data
        assert "No citations were returned" in out["note"]

    def test_an_operation_that_has_no_citations_says_that_instead(
        self, monkeypatch, node_cls
    ):
        _stub_httpx(monkeypatch,
                    tool_payload={"index": [{"title": "A"}]},
                    binding={"product_version_id": "v1"})
        n = _node(node_cls, operation="List index")
        n.operation = next(
            o for o in node_cls.inputs[4].options if o.startswith("List index")
        )
        out = n.build_citations().data
        assert "does not produce citations" in out["note"]


@requires_agentcore
class TestRefusalAndCost:
    def test_a_refusal_is_surfaced_as_a_refusal_not_an_answer(
        self, monkeypatch, node_cls
    ):
        """The Gateway returns a refusal as a tool RESULT so a model can read it.

        A node that let that text through as an ordinary answer would put "You
        may not read this product" into a flow as though it were knowledge.
        """
        _stub_httpx(monkeypatch, tool_payload={}, binding={}, is_error=True)
        n = _node(node_cls)
        msg = n.build_answer()
        assert "could not answer" in msg.text
        assert "may not read this product" in msg.text
        assert n.status.startswith("Refused:")

    def test_wiring_all_three_outputs_calls_the_product_once(
        self, monkeypatch, node_cls
    ):
        """Three outputs, one question.

        Without memoisation a flow using answer, citations and trace would ask
        three times — three ledger entries, three charges, and three chances for
        the three outputs to describe different answers.
        """
        calls = _stub_httpx(monkeypatch,
                            tool_payload={"answer": "42", "citations": []},
                            binding={"product_version_id": "v1"})
        n = _node(node_cls)
        n.build_answer(); n.build_citations(); n.build_trace()
        assert calls["rpc"] == 1, f"asked the product {calls['rpc']} times"

    def test_an_unreachable_gateway_does_not_raise_into_the_canvas(
        self, monkeypatch, node_cls
    ):
        fake = types.ModuleType("httpx")

        def boom(*a, **k):
            raise OSError("connection refused")

        fake.post = boom
        fake.get = boom
        monkeypatch.setitem(sys.modules, "httpx", fake)

        n = _node(node_cls)
        msg = n.build_answer()
        assert "could not answer" in msg.text
        assert n.status.startswith("Refused:")


@requires_agentcore
class TestEmptyQuery:
    def test_an_operation_needing_a_query_refuses_before_spending_a_call(
        self, monkeypatch, node_cls
    ):
        """Checked here rather than left to the server.

        An empty question comes back as a malformed request — which bills a
        ledger entry, spends a round trip, and tells the builder less than this
        message does.
        """
        calls = _stub_httpx(monkeypatch, tool_payload={}, binding={})
        n = _node(node_cls, query="   ")
        msg = n.build_answer()
        assert "needs a question" in msg.text
        assert calls["rpc"] == 0, "it called the product with an empty question"

    def test_an_operation_that_takes_no_query_runs_without_one(
        self, monkeypatch, node_cls
    ):
        calls = _stub_httpx(monkeypatch,
                            tool_payload={"index": [{"title": "A"}]},
                            binding={"product_version_id": "v1"})
        n = _node(node_cls, query="")
        n.operation = next(
            o for o in node_cls.inputs[4].options if o.startswith("List index")
        )
        n.build_answer()
        assert calls["rpc"] == 1


@requires_agentcore
class TestReadOnly:
    def test_the_node_offers_no_write_operation(self, node_cls):
        """Standing rule: nothing reaching a Context Product from a flow may
        edit it. Feedback is a signal and belongs to a human, not to a graph
        node that would fire it on every run."""
        from agentcore.components.context_product import context_product_node as m

        assert "rate_answer" not in set(m._TOOL_FOR.values())
        assert "okf_validate" not in set(m._TOOL_FOR.values())

    def test_the_docstring_does_not_promise_a_write_it_does_not_offer(self):
        """Prose describing absent code is the defect this codebase keeps
        producing. The module says read-only; the tool map must agree."""
        from agentcore.components.context_product import context_product_node as m

        assert "Read-only, deliberately" in (m.__doc__ or "")


@requires_agentcore
class TestToolMode:
    """The multi-agent case: a supervisor delegating to this node as a tool.

    Both of these were found by invoking the tool the way a supervisor does,
    and neither is visible from the canvas path.
    """

    def test_a_second_question_does_not_return_the_first_answer(
        self, monkeypatch, node_cls
    ):
        """The serious one.

        As a tool, a supervisor reuses ONE instance: set `query`, read, set a new
        `query`, read again. An unkeyed cache returns the first question's answer
        to every later question — with real citations attached to the wrong
        thing, which is worse than an error because it is plausible.
        """
        seen = []

        def _fake(self):
            seen.append(self.query)
            return {"answer": f"answer for {self.query}", "citations": [],
                    "_operation": "ask_question", "_binding": {}}

        monkeypatch.setattr(node_cls, "_invoke", _fake)
        n = _node(node_cls, query="first")
        a = n.build_answer().text
        n.query = "second"
        b = n.build_answer().text

        assert a != b, "the cache is not keyed on the question"
        assert seen == ["first", "second"]

    def test_one_question_is_still_asked_only_once(self, monkeypatch, node_cls):
        """The memoisation must survive being keyed — three outputs, one call."""
        calls = []
        monkeypatch.setattr(
            node_cls, "_invoke",
            lambda self: (calls.append(1), {"answer": "a", "citations": [],
                                            "_operation": "ask_question",
                                            "_binding": {}})[1],
        )
        n = _node(node_cls, query="one question")
        n.build_answer(); n.build_citations(); n.build_trace()
        assert len(calls) == 1

    def test_exactly_one_tool_is_exposed(self, node_cls):
        """AgentCore derives a tool's description from the COMPONENT, not the
        output, so three tool-mode outputs would give a supervisor three tools
        with identical descriptions and no way to choose."""
        tool_outputs = [o for o in node_cls.outputs
                        if getattr(o, "tool_mode", True)]
        assert len(tool_outputs) == 1, (
            f"{[o.name for o in tool_outputs]} would all become tools"
        )
        assert tool_outputs[0].name == "answer"

    def test_the_index_payload_shape_is_rendered(self, monkeypatch, node_cls):
        """`list_index` returns `concepts_by_type` — a dict, not a flat list.

        The flat-list-only renderer reported "no records" over a live
        104-concept index.
        """
        monkeypatch.setattr(node_cls, "_invoke", lambda self: {
            "concepts_by_type": {"Source Table": [{"title": "orders"},
                                                  {"title": "customers"}]},
            "total": 2, "_operation": "list_concepts", "_binding": {},
        })
        n = _node(node_cls, query="")
        n.operation = next(o for o in node_cls.inputs[4].options
                           if o.startswith("List index"))
        text = n.build_answer().text
        assert "orders" in text and "customers" in text
        assert "no records" not in text
