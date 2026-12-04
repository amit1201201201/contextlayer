"""Phase 4: `helix login --device`. Entra's device code is shown, the token is polled for, and the Entra ID token is traded
at the control plane's own Azure sign-in, so no password reaches the machine. Entra and the control plane are stand-ins."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

import pytest


class _Idp(BaseHTTPRequestHandler):
    polls = 0
    traded = []

    def _send(self, status, body, cookies=()):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        for c in cookies:
            self.send_header("Set-Cookie", c)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"])).decode()
        if self.path.endswith("/devicecode"):
            return self._send(200, {"device_code": "dc", "user_code": "ABCD-EFGH", "interval": 0, "expires_in": 60,
                                    "verification_uri": "https://microsoft.com/devicelogin",
                                    "message": "Open https://microsoft.com/devicelogin and enter ABCD-EFGH"})
        if self.path.endswith("/token"):
            assert parse_qs(raw)["device_code"] == ["dc"]
            _Idp.polls += 1
            if _Idp.polls < 3:
                return self._send(400, {"error": "authorization_pending"})
            return self._send(200, {"id_token": "entra-id-token"})
        if self.path == "/platform/v1/auth/sso/azure":
            _Idp.traded.append(json.loads(raw)["idToken"])
            return self._send(200, {"email": "dev@example.com"},
                              ["access_token_ag=access-1; Path=/; HttpOnly", "refresh_token_ag=refresh-1; Path=/; HttpOnly"])
        self._send(404, {})

    def log_message(self, *args):
        pass


@pytest.fixture
def idp(monkeypatch, tmp_path):
    from agenthelix import client

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Idp)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    monkeypatch.setattr(client, "HOME", tmp_path)
    monkeypatch.setattr(client, "CREDENTIALS", tmp_path / "credentials.json")
    _Idp.polls, _Idp.traded = 0, []
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


def test_device_code_sign_in_trades_the_entra_token_at_the_control_plane(idp, tmp_path):
    from agenthelix.client import device_login

    shown = []
    creds = device_login("http://af", idp, "tenant-1", "client-1", show=shown.append, authority=idp)
    assert shown == ["Open https://microsoft.com/devicelogin and enter ABCD-EFGH"]
    assert _Idp.polls == 3 and _Idp.traded == ["entra-id-token"]
    assert creds["access_token"] == "access-1" and creds["email"] == "dev@example.com"
    assert json.loads((tmp_path / "credentials.json").read_text())["refresh_token"] == "refresh-1"
