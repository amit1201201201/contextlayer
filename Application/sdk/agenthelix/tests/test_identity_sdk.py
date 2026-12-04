"""Phase 4: a deployed app with no key trades its managed identity for a short app token, once, and reuses it."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest


class _Platform(BaseHTTPRequestHandler):
    seen: list = []

    def _json(self, body):
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def do_GET(self):
        _Platform.seen.append((self.path.split("?")[0], self.headers.get("Authorization"), self.headers.get("X-IDENTITY-HEADER")))
        if self.path.startswith("/msi"):
            return self._json({"access_token": "entra-mi-token"})
        return self._json({"data": [{"id": "gpt-6.1-sol", "type": "chat"}]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        _Platform.seen.append((self.path, body.get("subject_token"), None))
        return self._json({"access_token": "hxt_app_token", "token_type": "Bearer", "expires_in": 900})

    def log_message(self, *args):
        pass


@pytest.fixture
def platform(monkeypatch):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Platform)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    monkeypatch.delenv("HELIX_API_KEY", raising=False)
    monkeypatch.setenv("HELIX_LLM_BASE_URL", base)
    monkeypatch.setenv("HELIX_TOKEN_AUDIENCE", "api://agenthelix-gateway")
    monkeypatch.setenv("IDENTITY_ENDPOINT", f"{base}/msi")
    monkeypatch.setenv("IDENTITY_HEADER", "aca-secret-header")
    from agenthelix import _gateway

    _gateway._app_token.clear()
    _Platform.seen = []
    yield _Platform
    httpd.shutdown()


def test_no_key_means_the_identity_is_exchanged_once(platform):
    from agenthelix import llm

    assert llm.models() == ["gpt-6.1-sol"] and llm.models() == ["gpt-6.1-sol"]
    paths = [p for p, _, _ in platform.seen]
    assert paths.count("/msi") == 1 and paths.count("/token") == 1                   # exchanged once, then reused
    assert ("/token", "entra-mi-token", None) in platform.seen
    assert all(auth == "Bearer hxt_app_token" for p, auth, _ in platform.seen if p == "/models")
    assert next(h for p, _, h in platform.seen if p == "/msi") == "aca-secret-header"


def test_an_agent_knows_who_is_asking():
    from agenthelix import agent

    body = {"input": "my leave?", "user": {"id": "u1", "email": "priya@pwc.test", "name": "Priya", "person_id": "p1"}}
    assert agent.caller(body) == body["user"]
    assert agent.caller({"input": "x", "user": {"id": None, "email": None}}) is None     # a trigger: nobody
    assert agent.caller({"input": "x"}) is None and agent.caller(None) is None


def test_index_url_signs_the_gateway_address_with_a_fresh_token(monkeypatch, tmp_path):
    """`pip install agenthelix --index-url $(helix index-url)`: the platform's gateway, the saved sign-in refreshed
    first (the token lasts minutes), and never an Azure credential."""
    import json

    from agenthelix import client

    monkeypatch.delenv("HELIX_TOKEN", raising=False)
    monkeypatch.delenv("HELIX_URL", raising=False)
    monkeypatch.setattr(client, "CREDENTIALS", tmp_path / "credentials.json")
    (tmp_path / "credentials.json").write_text(json.dumps({
        "api": "https://agenthelix.example.io", "platform": "https://agenthelix.example.io",
        "access_token": "old", "refresh_token": "r1"}))

    def refresh(self):
        self.creds["access_token"] = "fresh"
        return True

    monkeypatch.setattr(client.Client, "_refresh", refresh)
    assert client.index_url() == "https://__token__:fresh@agenthelix.example.io/api/sdk/pypi/simple/"


def test_helix_auth_signs_in_at_one_address(monkeypatch):
    """`helix auth --url <platform>`: in the cloud the sign-in is behind the same address, so --platform follows."""
    from agenthelix import cli, client

    seen = {}
    monkeypatch.setattr(client, "login", lambda api, platform, email, password: seen.update(api=api, platform=platform)
                        or {"api": api})
    monkeypatch.setattr("getpass.getpass", lambda *_a: "pw")
    assert cli.main(["auth", "--url", "https://agenthelix.example.io", "--email", "a@b.c"]) == 0
    assert seen == {"api": "https://agenthelix.example.io", "platform": "https://agenthelix.example.io"}
    assert cli.main(["login", "--email", "a@b.c"]) == 0                 # the old name, laptop defaults
    assert seen == {"api": "http://localhost:7860", "platform": "http://localhost:8007"}
