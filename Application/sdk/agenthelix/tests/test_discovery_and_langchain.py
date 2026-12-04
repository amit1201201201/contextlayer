"""Phase 1 of the SDK plan: discovery (catalog, models, `helix catalog`) and the LangChain / LangGraph adapters,
against the stand-in gateway from test_runtime."""
import json
import threading
from http.server import ThreadingHTTPServer

import pytest
from test_runtime import Gateway

CATALOG = {"models": [{"id": "1", "name": "gpt-6.1-sol", "kind": "chat", "provider": "azure"}],
           "embeddings": [{"id": "2", "name": "te3", "kind": "embedding", "provider": "azure"}],
           "guardrails": [{"id": "3", "name": "pii-mask", "kind": "guardrail"}]}


class Discovering(Gateway):
    def do_GET(self):
        Gateway.seen.append((self.path, self.headers["Authorization"]))
        if self.path.startswith("/catalog/"):
            kind = self.path.rsplit("/", 1)[1]
            return self._json(200, {"object": "list", "kind": kind, "environment": "uat", "data": CATALOG[kind]})
        if self.path == "/models":
            return self._json(200, {"object": "list", "data": [{"id": "gpt-6.1-sol", "type": "chat"},
                                                                {"id": "te3", "type": "embedding"}]})
        return self._json(404, {"error": {"message": "no such route"}})


@pytest.fixture
def gateway(monkeypatch):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Discovering)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    monkeypatch.setenv("HELIX_LLM_BASE_URL", f"http://127.0.0.1:{httpd.server_address[1]}")
    monkeypatch.setenv("HELIX_API_KEY", "hxa_test")
    Gateway.throttle_next, Gateway.guardrail_down, Gateway.spans, Gateway.seen = 0, False, [], []
    from agenthelix import trace

    trace._buffer.clear()
    yield Gateway
    httpd.shutdown()


# ----------------------------------------------------------------------------- discovery
def test_an_app_lists_what_it_may_use(gateway):
    from agenthelix import catalog, llm
    from agenthelix._gateway import HelixError

    assert [m["name"] for m in catalog.list()] == ["gpt-6.1-sol"]
    assert catalog.list("guardrails")[0]["name"] == "pii-mask"
    assert llm.models() == ["gpt-6.1-sol"]                      # chat models only
    with pytest.raises(HelixError):
        catalog.list("secrets")
    assert all(auth == "Bearer hxa_test" for _, auth in gateway.seen)


def test_helix_catalog_shows_the_developer_what_they_may_use(monkeypatch, capsys):
    from agenthelix import cli, client

    asked = []

    class Signed:
        def call(self, method, path):
            asked.append(path)
            return [{"display_name": "gpt-6.1-sol", "provider": "azure", "environments": ["uat", "prod"],
                     "visibility_scope": "department"},
                    {"display_name": "my-sandbox", "provider": "openai", "environments": ["uat"],
                     "visibility_scope": "private"}]

    monkeypatch.setattr(client, "Client", Signed)
    assert cli.main(["catalog", "models"]) == 0
    out = capsys.readouterr().out
    assert asked == ["/models/registry/?model_type=llm"]
    assert "gpt-6.1-sol" in out and "UAT/PROD" in out
    assert "my-sandbox" in out and "not usable by apps" in out


# ----------------------------------------------------------------------------- LangChain / LangGraph
def test_chat_and_embeddings_go_through_the_gateway_with_the_app_key(gateway):
    pytest.importorskip("langchain_openai")
    from agenthelix.langchain import ChatHelix, HelixEmbeddings

    chat = ChatHelix(model="gpt-6.1-sol")
    assert chat.invoke("hi").content == "Hi!"
    assert HelixEmbeddings(model="te3").embed_documents(["a", "b"]) == [[0.0], [1.0]]
    paths = [p for p, _ in gateway.seen]
    assert "/chat/completions" in paths and "/embeddings" in paths
    assert all(auth == "Bearer hxa_test" for _, auth in gateway.seen)


def test_a_guardrail_runnable_passes_or_blocks(gateway):
    pytest.importorskip("langchain_openai")
    from agenthelix.langchain import GuardrailBlocked, guardrail

    assert guardrail("NeMo").invoke("hello") == "hello"
    with pytest.raises(GuardrailBlocked):
        guardrail("NeMo").invoke({"input": "an attack"})


def test_langgraph_runs_become_nested_spans(gateway):
    pytest.importorskip("langgraph")
    from typing import TypedDict

    from langgraph.graph import END, START, StateGraph

    from agenthelix import trace
    from agenthelix.langchain import ChatHelix, HelixTracer

    class State(TypedDict):
        question: str
        answer: str

    def answer(state: State) -> dict:
        return {"answer": ChatHelix(model="gpt-6.1-sol").invoke(state["question"]).content}

    builder = StateGraph(State)
    builder.add_node("answer", answer)
    builder.add_edge(START, "answer")
    builder.add_edge("answer", END)
    graph = builder.compile()

    with trace.span("request", kind="agent") as root:
        out = graph.invoke({"question": "hi"}, config={"callbacks": [HelixTracer()]})
        root.output = out["answer"]
    trace.flush()

    spans = {s["span_id"]: s for s in gateway.spans}
    llm = next(s for s in spans.values() if s["kind"] == "llm")
    node = spans[llm["parent_id"]]
    assert node["name"] == "answer"                                   # the LangGraph node
    chain = node
    while chain["parent_id"] in spans and spans[chain["parent_id"]]["kind"] == "chain":
        chain = spans[chain["parent_id"]]
    assert spans[chain["parent_id"]]["name"] == "request"             # under the app's own span
    assert llm["usage"] == {"prompt_tokens": 5, "completion_tokens": 1}
    assert {s["trace_id"] for s in spans.values()} == {root.trace_id}
    assert json.loads(node["output"]) == {"answer": "Hi!"}
