"""The runtime SDK (plan 5.2) against a stand-in gateway: retries, model calls, guardrails and trace nesting."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest


class Gateway(BaseHTTPRequestHandler):
    throttle_next = 0           # answer 429 this many times first
    guardrail_down = False
    spans: list = []
    seen: list = []

    def _json(self, status, body, headers=()):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Gateway.seen.append((self.path, self.headers["Authorization"]))
        if Gateway.throttle_next:
            Gateway.throttle_next -= 1
            return self._json(429, {"error": {"message": "slow down"}}, [("Retry-After", "0")])
        if self.path == "/traces":
            Gateway.spans += body["spans"]
            return self._json(200, {"accepted": len(body["spans"])})
        if self.path == "/guardrails/check":
            if Gateway.guardrail_down:
                return self._json(503, {"error": {"message": "guardrail service down"}})
            blocked = "attack" in body["text"]
            return self._json(200, {"guardrail": "NeMo", "action": "blocked" if blocked else "passthrough",
                                    "blocked": blocked, "output_text": body["text"]})
        if self.path == "/embeddings":
            return self._json(200, {"data": [{"index": i, "embedding": [float(i)]} for i in range(len(body["input"]))],
                                    "usage": {"prompt_tokens": 2}})
        if body.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for piece in ("Hel", "lo"):
                self.wfile.write(f'data: {json.dumps({"choices": [{"delta": {"content": piece}}]})}\n\n'.encode())
            self.wfile.write(b'data: {"choices": [], "usage": {"prompt_tokens": 3, "completion_tokens": 2}}\n\n')
            self.wfile.write(b"data: [DONE]\n\n")
            return
        return self._json(200, {"choices": [{"message": {"role": "assistant", "content": "Hi!"}}],
                                "usage": {"prompt_tokens": 5, "completion_tokens": 1}})

    def log_message(self, *args):
        pass


@pytest.fixture
def gateway(monkeypatch):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Gateway)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    monkeypatch.setenv("HELIX_LLM_BASE_URL", f"http://127.0.0.1:{httpd.server_address[1]}")
    monkeypatch.setenv("HELIX_API_KEY", "hxa_test")
    Gateway.throttle_next, Gateway.guardrail_down, Gateway.spans, Gateway.seen = 0, False, [], []
    from agenthelix import trace

    trace._buffer.clear()   # spans from other tests
    yield Gateway
    httpd.shutdown()


def test_calls_carry_the_app_key_and_retry_when_throttled(gateway):
    from agenthelix import llm

    gateway.throttle_next = 2
    reply = llm.chat("hi", model="m")
    assert str(reply) == "Hi!" and reply.usage["prompt_tokens"] == 5
    assert [p for p, _ in gateway.seen] == ["/chat/completions"] * 3 and gateway.seen[0][1] == "Bearer hxa_test"


def test_a_refusal_that_retrying_cannot_fix_is_raised_at_once(gateway):
    from agenthelix import guardrails
    from agenthelix._gateway import HelixError

    gateway.guardrail_down = True
    with pytest.raises(HelixError) as down:
        guardrails.check("hello", guardrail="NeMo")              # 503 is retried, then raised: fail closed
    assert down.value.status == 503
    passed = guardrails.check("hello", guardrail="NeMo", fail_open=True)
    assert passed.action == "unavailable" and not passed.blocked


def test_streaming_embeddings_and_guardrails(gateway):
    from agenthelix import embeddings, guardrails, llm

    assert "".join(llm.stream("hi", model="m")) == "Hello"
    assert embeddings.embed("x", model="e") == [0.0] and embeddings.embed(["a", "b"], model="e") == [[0.0], [1.0]]
    assert guardrails.check("an attack").blocked and not guardrails.check("hello").blocked


def test_model_calls_become_child_spans_of_the_current_span(gateway):
    from agenthelix import llm, trace

    with trace.span("answer", kind="agent", input="q") as root:
        llm.chat("hi", model="m")
        "".join(llm.stream("hi", model="m"))
        root.output = "done"
    trace.flush()
    by_kind = {s["kind"]: s for s in gateway.spans}
    llm_spans = [s for s in gateway.spans if s["kind"] == "llm"]
    assert by_kind["agent"]["parent_id"] is None and by_kind["agent"]["output"] == "done"
    assert len(llm_spans) == 2 and all(s["parent_id"] == by_kind["agent"]["span_id"] for s in llm_spans)
    assert {s["trace_id"] for s in gateway.spans} == {by_kind["agent"]["trace_id"]}
    assert llm_spans[1]["output"] == "Hello" and llm_spans[1]["usage"]["completion_tokens"] == 2


def test_an_error_marks_the_span_and_without_the_platform_nothing_is_sent(gateway, monkeypatch):
    from agenthelix import trace

    with pytest.raises(ValueError), trace.span("boom"):
        raise ValueError("bad input")
    trace.flush()
    assert gateway.spans[-1]["status"] == "error" and "bad input" in gateway.spans[-1]["output"]
    monkeypatch.delenv("HELIX_API_KEY")
    with trace.span("quiet"):
        pass
    trace.flush()
    assert gateway.spans[-1]["name"] == "boom"                   # not configured: dropped, no error


def test_the_agent_contract_helpers(monkeypatch):
    from agenthelix import agent

    monkeypatch.delenv("HELIX_API_KEY", raising=False)
    assert not agent.authorized("Bearer ")                       # no key: nothing is authorized
    monkeypatch.setenv("HELIX_API_KEY", "hxa_k")
    assert agent.authorized("Bearer hxa_k") and not agent.authorized("Bearer hxa_x") and not agent.authorized(None)
    events = [json.loads(e[6:]) for e in agent.events(iter(["Hel", "lo"]))]
    assert events == [{"type": "token", "text": "Hel"}, {"type": "token", "text": "lo"},
                      {"type": "end", "output": "Hello"}]

    def broken():
        yield "a"
        raise ValueError("model down")

    assert [json.loads(e[6:])["type"] for e in agent.events(broken())] == ["token", "error"]


class Platform(BaseHTTPRequestHandler):
    """The gateway's approval endpoints and a Context Helix gateway, for plan 6.6."""

    polls = 0
    tokens = 0
    expire_next = False
    seen: list = []
    tools: list = []

    _json = Gateway._json

    def do_GET(self):
        Platform.seen.append((self.path, self.headers.get("Authorization")))
        if self.path.startswith("/approvals/"):
            Platform.polls += 1
            done = Platform.polls >= 2
            return self._json(200, {"id": "coded-1", "status": "approved" if done else "pending",
                                    "decision": {"action": "Approve", "feedback": "fine"} if done else None})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Platform.seen.append((self.path, self.headers.get("Authorization")))
        if self.path == "/approvals":
            return self._json(200, {"id": "coded-1", "status": "pending"})
        if self.path == "/v2/oauth/token":
            Platform.tokens += 1
            return self._json(200, {"access_token": f"hlx_at_{Platform.tokens}", "expires_in": 3600})
        if Platform.expire_next:
            Platform.expire_next = False
            return self._json(401, {"error": {"code": "consumption.token_expired", "message": "expired"}})
        Platform.tools.append(body["params"]["name"])              # MCP tools/call, as the canvas node sends
        args = body["params"]["arguments"]
        if args.get("question") == "forbidden":
            return self._json(200, {"jsonrpc": "2.0", "id": 1, "result": {
                "isError": True, "content": [{"type": "text", "text": "No grant covers this product."}]}})
        return self._json(200, {"jsonrpc": "2.0", "id": 1, "result": {"structuredContent": {
            "answer": f"About {args.get('question') or args.get('query')}",
            "citations": [{"path": "hr/handbook", "title": "Handbook", "type": "Document"}]}}})

    def log_message(self, *args):
        pass


@pytest.fixture
def platform(monkeypatch):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Platform)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{httpd.server_address[1]}"
    for name, value in (("HELIX_LLM_BASE_URL", url), ("HELIX_API_KEY", "hxa_test"), ("HELIX_CONTEXT_URL", url),
                        ("HELIX_CONTEXT_CLIENT_ID", "sa_client"), ("HELIX_CONTEXT_CLIENT_SECRET", "s3cret-value"),
                        ("HELIX_CONTEXT_PRODUCT", "prod-1")):
        monkeypatch.setenv(name, value)
    Platform.polls, Platform.tokens, Platform.expire_next, Platform.seen, Platform.tools = 0, 0, False, [], []
    from agenthelix import context

    context._token.clear()
    yield Platform
    httpd.shutdown()


def test_an_approval_waits_for_the_persons_decision(platform, monkeypatch):
    from agenthelix import approvals

    monkeypatch.setattr("time.sleep", lambda s: None)
    decision = approvals.ask("Send the offer letter?", context="Dear Priya, ...")
    assert decision.approved and decision.action == "Approve" and decision.feedback == "fine"
    assert platform.seen[0] == ("/approvals", "Bearer hxa_test") and platform.polls == 2
    assert approvals.ask("Again?", wait=False).status == "pending"


def test_context_helix_uses_one_token_until_it_is_refused(platform, monkeypatch):
    from agenthelix import context
    from agenthelix._gateway import HelixError

    found = context.ask("probation")
    assert found["answer"] == "About probation" and found["citations"][0]["title"] == "Handbook"
    context.search("notice period")
    context.concept(found["citations"][0]["path"])
    assert platform.tokens == 1
    assert platform.seen[0] == ("/v2/oauth/token", None)          # the secret goes in the body, never as a bearer
    assert platform.seen[1] == ("/v2/mcp/prod-1", "Bearer hlx_at_1")
    assert platform.tools == ["ask_question", "search_concepts", "get_concept"]    # the canvas node's tools
    platform.expire_next = True
    context.ask("leave")                                          # refused once: a fresh token, asked again
    assert platform.tokens == 2 and platform.seen[-1] == ("/v2/mcp/prod-1", "Bearer hlx_at_2")
    with pytest.raises(HelixError, match="No grant covers this product"):
        context.ask("forbidden")                                  # the gateway's refusal, in its own words
    monkeypatch.delenv("HELIX_CONTEXT_PRODUCT")
    with pytest.raises(HelixError, match="HELIX_CONTEXT_PRODUCT"):
        context.ask("anything")
