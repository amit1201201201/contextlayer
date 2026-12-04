"""`helix login` and token renewal against a stand-in that answers like the real control plane:
tokens arrive ONLY as cookies (the body is AuthOut, without them), and refresh tokens are single-use."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from agenthelix import client

COOKIE = "HttpOnly; Max-Age=600; Path=/; SameSite=lax; Secure"


class ControlPlane(BaseHTTPRequestHandler):
    issued = 0
    valid_access = set()
    valid_refresh = set()

    def _send(self, status, body, cookies=()):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        for c in cookies:
            self.send_header("Set-Cookie", c)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def _new_pair(self):
        ControlPlane.issued += 1
        access, refresh = f"access-{self.issued}", f"refresh-{self.issued}"
        ControlPlane.valid_access = {access}
        ControlPlane.valid_refresh = {refresh}
        return [f"access_token_ag={access}; {COOKIE}", f"refresh_token_ag={refresh}; {COOKIE}"]

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        auth_out = {"token_type": "Bearer", "expires_in": 600, "person_id": "p", "email": "dev@x.io", "is_root": False}
        if self.path == "/platform/v1/auth/login":
            return self._send(200, auth_out, self._new_pair())
        if self.path == "/platform/v1/auth/refresh":
            presented = self.headers.get("Cookie", "").removeprefix("refresh_token_ag=")
            if presented not in self.valid_refresh:  # spent or unknown
                return self._send(401, {"detail": {"error": {"message": "Sign in again."}}})
            return self._send(200, auth_out, self._new_pair())
        self._send(404, {})

    def do_GET(self):  # the coded-apps API
        token = self.headers.get("Authorization", "").removeprefix("Bearer ")
        if token not in self.valid_access:
            return self._send(401, {"detail": "Could not validate credentials"})
        self._send(200, [{"name": "my-agent", "org_id": "o"}])

    def log_message(self, *args):
        pass


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setattr(client, "HOME", tmp_path)
    monkeypatch.setattr(client, "CREDENTIALS", tmp_path / "credentials.json")
    monkeypatch.delenv("HELIX_TOKEN", raising=False)
    monkeypatch.delenv("HELIX_URL", raising=False)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), ControlPlane)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


def test_login_reads_both_tokens_from_cookies(server):
    creds = client.login(server, server, "dev@x.io", "pw")
    assert creds["access_token"].startswith("access-") and creds["refresh_token"].startswith("refresh-")
    assert json.loads(client.CREDENTIALS.read_text())["access_token"] == creds["access_token"]


def test_an_expired_session_renews_itself_and_keeps_the_new_refresh_token(server):
    client.login(server, server, "dev@x.io", "pw")
    ControlPlane.valid_access = set()  # the 10-minute access token has expired
    assert client.Client().call("GET", "/apps") == [{"name": "my-agent", "org_id": "o"}]
    saved = json.loads(client.CREDENTIALS.read_text())
    assert saved["refresh_token"] in ControlPlane.valid_refresh  # the rotated one, or the next renewal fails


def test_a_spent_session_asks_to_sign_in_again(server):
    client.login(server, server, "dev@x.io", "pw")
    ControlPlane.valid_access, ControlPlane.valid_refresh = set(), set()
    with pytest.raises(client.ApiError, match="helix login"):
        client.Client().call("GET", "/apps")


def test_a_new_app_goes_into_the_project_you_name_or_your_only_one():
    hr, sales = {"id": "1", "name": "HR"}, {"id": "2", "name": "Sales"}
    assert client.choose_project([hr, sales], "hr") == hr             # by name, any case
    assert client.choose_project([hr, sales], "2") == sales           # or by id
    assert client.choose_project([hr], None) == hr                    # the only one needs no flag
    with pytest.raises(client.ApiError, match="--project <name>. Your projects: HR, Sales"):
        client.choose_project([hr, sales], None)
    with pytest.raises(client.ApiError, match="no projects yet"):
        client.choose_project([], None)
    with pytest.raises(client.ApiError, match="no single project called 'finance'"):
        client.choose_project([hr, sales], "finance")


def test_promote_sends_the_uat_list_unless_told_who(monkeypatch, capsys):
    from agenthelix import cli

    sent = []

    class Fake:
        def call(self, method, path, body=None):
            sent.append((method, path, body["emails"]))
            return {"version": 3, "approver": "admin@x.io"}

    monkeypatch.setattr(cli, "_target", lambda args: (Fake(), {"id": "a1"}))
    assert cli.main(["promote", "--note", "ready"]) == 0                 # nobody named: the UAT list
    assert cli.main(["promote", "--access", "a@x.io, b@x.io"]) == 0
    assert cli.main(["promote", "--access", ""]) == 0                    # explicitly nobody
    assert sent == [("POST", "/apps/a1/promotions", None), ("POST", "/apps/a1/promotions", ["a@x.io", "b@x.io"]),
                    ("POST", "/apps/a1/promotions", [])]
    assert "Sent v3 for PROD approval to admin@x.io" in capsys.readouterr().out


def test_delete_needs_the_name_typed(monkeypatch, capsys):
    from agenthelix import cli

    calls = []

    class Fake:
        def call(self, method, path, body=None):
            calls.append((method, path))
            return {"deleted": "hr-assist", "removed": ["container app hr-assist-api-uat"]}

    monkeypatch.setattr(cli, "_target", lambda args: (Fake(), {"id": "a1", "name": "hr-assist"}))
    assert cli.main(["delete"]) == 1 and calls == []                      # nothing sent without the name
    assert cli.main(["delete", "--confirm", "hr-asist"]) == 1 and calls == []
    assert cli.main(["delete", "--confirm", "hr-assist"]) == 0
    assert calls == [("DELETE", "/apps/a1?confirm=hr-assist")]
