"""Phase 2 of the SDK plan, client side: bound MCP servers and context products through the gateway, `mcp_tools`,
and `helix bind` keeping helix.yaml's `uses:` in step without touching the rest of the file."""
import json
import threading
from http.server import ThreadingHTTPServer

import pytest
from test_runtime import Gateway


class Bound(Gateway):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Gateway.seen.append((self.path, self.headers["Authorization"]))
        if self.path == "/mcp/jira":
            if body["method"] == "tools/list":
                return self._json(200, {"jsonrpc": "2.0", "id": 1, "result": {"tools": [
                    {"name": "search", "description": "Find issues",
                     "inputSchema": {"type": "object", "properties": {"q": {"type": "string"}}, "required": ["q"]}}]}})
            args = body["params"]["arguments"]
            return self._json(200, {"jsonrpc": "2.0", "id": 1, "result": {
                "content": [{"type": "text", "text": f"3 issues for {args['q']}"}], "isError": False}})
        if self.path == "/context/HR%20Policy":
            return self._json(200, {"jsonrpc": "2.0", "id": 1, "result": {
                "structuredContent": {"answer": "90 days", "citations": []}, "content": []}})
        return self._json(403, {"error": {"message": "not bound", "code": "not_bound"}})


@pytest.fixture
def gateway(monkeypatch):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Bound)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    monkeypatch.setenv("HELIX_LLM_BASE_URL", f"http://127.0.0.1:{httpd.server_address[1]}")
    monkeypatch.setenv("HELIX_API_KEY", "hxa_test")
    monkeypatch.delenv("HELIX_CONTEXT_URL", raising=False)
    Gateway.seen, Gateway.spans = [], []
    yield Gateway
    httpd.shutdown()


def test_a_bound_mcp_server_through_the_gateway(gateway):
    from agenthelix import mcp
    from agenthelix._gateway import HelixError

    assert [t["name"] for t in mcp.tools("jira")] == ["search"]
    assert mcp.call("jira", "search", q="bugs")["content"][0]["text"] == "3 issues for bugs"
    conn = mcp.connection("jira")
    assert conn["url"].endswith("/mcp/jira") and conn["headers"] == {"Authorization": "Bearer hxa_test"}
    with pytest.raises(HelixError) as refused:
        mcp.tools("github")
    assert refused.value.code == "not_bound"


def test_a_bound_context_product_needs_no_credentials_in_the_app(gateway):
    from agenthelix import context

    assert context.ask("Probation?", product="HR Policy")["answer"] == "90 days"
    assert context.mcp_client("HR Policy")["url"].endswith("/context/HR%20Policy")
    assert gateway.seen[-1] == ("/context/HR%20Policy", "Bearer hxa_test")


def test_mcp_tools_are_langchain_tools(gateway):
    pytest.importorskip("langchain_openai")
    from agenthelix.langchain import mcp_tools

    (search,) = mcp_tools("jira")
    assert search.name == "search" and search.invoke({"q": "open"}) == "3 issues for open"


def test_helix_bind_keeps_uses_in_step_and_the_rest_of_the_file(tmp_path, monkeypatch):
    from agenthelix.cli import _write_uses

    yaml_text = "# my app\nname: demo\nservices:\n  api:\n    path: api   # the API\n"
    (tmp_path / "helix.yaml").write_text(yaml_text, encoding="utf-8")
    assert _write_uses(tmp_path, "mcp", "jira", {"tools": ["search"]})
    assert _write_uses(tmp_path, "context_products", "HR Policy", {"scopes": []})
    text = (tmp_path / "helix.yaml").read_text(encoding="utf-8")
    assert text.startswith(yaml_text) and "jira:" in text and "HR Policy:" in text
    from agenthelix.spec import parse

    assert parse(text).uses.mcp["jira"].tools == ["search"]
    _write_uses(tmp_path, "mcp", "jira", None)
    _write_uses(tmp_path, "context_products", "HR Policy", None)
    assert (tmp_path / "helix.yaml").read_text(encoding="utf-8").rstrip("\n") == yaml_text.rstrip("\n")


def test_helix_policy_prints_each_verdict(monkeypatch, capsys):
    from agenthelix import cli

    paths = []

    class _Client:
        def call(self, _method, path):
            paths.append(path)
            return {"models": ["gpt-6.1-sol"], "embeddings": [], "guardrails": ["pii-mask"],
                    "bindings": [{"kind": "connector", "name": "hr-db", "allowed": False,
                                  "reason": "it is no longer shared with this app"}],
                    "promotion": {"allowed": False, "errors": ["connector hr-db: it is no longer shared with this app"]}}

    monkeypatch.setattr(cli, "_target", lambda _args: (_Client(), {"id": "a1", "name": "hr-bot"}))
    assert cli.main(["policy", "--env", "prod", "--project", "p9"]) == 0
    out = capsys.readouterr().out
    assert paths == ["/apps/a1/policy?environment=prod&project=p9"]
    assert "hr-bot in PROD, as if in project p9" in out and "refused: it is no longer shared" in out
    assert "next promotion: refused" in out and "embeddings       none" in out
