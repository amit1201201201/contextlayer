"""Phase 3 of the SDK plan, client side: connectors, retrieval, graph search and OCR through the gateway."""
import base64
import json
import threading
from http.server import ThreadingHTTPServer

import pytest
from test_runtime import Gateway


class Data(Gateway):
    def do_GET(self):
        Gateway.seen.append((self.path, None))
        if self.path == "/connectors/hr-db/schema":
            return self._json(200, {"schema": "public", "tables": [{"table_name": "staff"}]})
        return self._json(404, {"error": {"message": "no"}})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Gateway.seen.append((self.path, body))
        if self.path == "/traces":
            return self._json(200, {"accepted": len(body["spans"])})
        routes = {
            "/connectors/hr-db/query": {"columns": ["n"], "rows": [[1]], "truncated": False},
            "/connectors/hr-sp/list": {"items": [{"id": "f1", "name": "policy.pdf"}]},
            "/connectors/hr-sp/read": {"name": "policy.pdf", "content_base64": base64.b64encode(b"PDF").decode()},
            "/connectors/hr-mail/send": {"sent": True},
            "/retrieval/hr%2Fhandbook/search": {"results": [{"text": "90 days", "score": 0.9, "metadata": {"p": 3}}]},
            "/graph/hr-graph/search": {"results": [{"entity_name": "Leave", "neighbors": []}]},
            "/ocr/read": {"text": "Claim 42", "characters": 8},
        }
        if self.path in routes:
            return self._json(200, routes[self.path])
        return self._json(403, {"error": {"message": "not bound", "code": "not_bound"}})


@pytest.fixture
def gateway(monkeypatch):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Data)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    monkeypatch.setenv("HELIX_LLM_BASE_URL", f"http://127.0.0.1:{httpd.server_address[1]}")
    monkeypatch.setenv("HELIX_API_KEY", "hxa_test")
    Gateway.seen = []
    yield Gateway
    httpd.shutdown()


def test_connector_actions(gateway):
    from agenthelix import connectors

    assert connectors.schema("hr-db")["tables"][0]["table_name"] == "staff"
    assert connectors.query("hr-db", "select 1 as n")["rows"] == [[1]]
    assert connectors.list_files("hr-sp", "Policies")[0]["name"] == "policy.pdf"
    assert connectors.read_file("hr-sp", "f1") == b"PDF"
    connectors.send_mail("hr-mail", to="a@b.com", subject="Hi")
    sent = next(b for p, b in gateway.seen if p == "/connectors/hr-mail/send")
    assert sent["to"] == ["a@b.com"]


def test_retrieval_graph_and_ocr(gateway, tmp_path):
    from agenthelix import ocr, retrieval

    assert retrieval.search("hr/handbook", "probation?")[0]["text"] == "90 days"
    asked = next(b for p, b in gateway.seen if p.startswith("/retrieval/"))
    assert "namespace" not in asked and "index_name" not in asked          # the platform picks them
    assert retrieval.graph_search("hr-graph", "leave")[0]["entity_name"] == "Leave"
    doc = tmp_path / "scan.pdf"
    doc.write_bytes(b"%PDF scan")
    assert ocr.read(doc) == "Claim 42"
    sent = next(b for p, b in gateway.seen if p == "/ocr/read")
    assert base64.b64decode(sent["content_base64"]) == b"%PDF scan" and sent["filename"] == "scan.pdf"


def test_helix_retriever_returns_documents(gateway):
    pytest.importorskip("langchain_openai")
    from agenthelix.langchain import HelixRetriever

    (doc,) = HelixRetriever("hr/handbook").invoke("probation?")
    assert doc.page_content == "90 days" and doc.metadata == {"p": 3, "score": 0.9}


class Step2(Gateway):
    """Streams an agent's answer the agent contract's way, and answers the two governed data tools."""

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Gateway.seen.append((self.path, body))
        if self.path == "/traces":
            return self._json(200, {"accepted": len(body["spans"])})
        if self.path == "/agents/hr-triage/stream":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for event in ({"type": "token", "text": "Report "}, {"type": "token", "text": "it to IT."},
                          {"type": "end", "output": "Report it to IT.", "session_id": "s1"}):
                self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())
            return None
        if self.path == "/agents/broken/stream":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(b'data: {"type": "error", "message": "The agent could not run: boom"}\n\n')
            return None
        if self.path == "/context/HR%20Policy":
            tool = body["params"]["name"]
            answer = {"query_table": {"rows": [{"name": "Priya", "salary": "****"}], "masked": ["salary"]},
                      "ask_with_live_data": {"answer": "12 days", "citations": []}}[tool]
            return self._json(200, {"jsonrpc": "2.0", "id": 1, "result": {"structuredContent": answer,
                                                                          "content": []}})
        return self._json(403, {"error": {"message": "not bound", "code": "not_bound"}})


@pytest.fixture
def step2(monkeypatch):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Step2)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    monkeypatch.setenv("HELIX_LLM_BASE_URL", f"http://127.0.0.1:{httpd.server_address[1]}")
    monkeypatch.setenv("HELIX_API_KEY", "hxa_test")
    monkeypatch.delenv("HELIX_CONTEXT_URL", raising=False)
    Gateway.seen = []
    yield Gateway
    httpd.shutdown()


def test_an_agent_streams_its_answer(step2):
    from agenthelix import agents
    from agenthelix._gateway import HelixError

    assert list(agents.stream("hr-triage", "My laptop was stolen")) == ["Report ", "it to IT."]
    with pytest.raises(HelixError, match="boom"):
        list(agents.stream("broken", "x"))


def test_governed_data_from_a_context_product(step2):
    from agenthelix import context

    rows = context.query("hr_db/tables/public--employees", columns=["name", "salary"], product="HR Policy")
    assert rows["masked"] == ["salary"]
    sent = next(b for p, b in step2.seen if p == "/context/HR%20Policy")
    assert sent["params"] == {"name": "query_table", "arguments": {
        "concept_path": "hr_db/tables/public--employees", "limit": 100, "columns": ["name", "salary"]}}
    assert context.ask_live("Priya's leave left?", product="HR Policy")["answer"] == "12 days"
