"""`helix test`'s agent checks (plan 6.5) against stand-in agents: one that keeps the contract, one that does not."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from agenthelix.contract import check_agent


def agent(checks_key: bool, streams: bool):
    class Agent(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            if checks_key and self.headers.get("Authorization") != "Bearer hxa_k":
                self.send_response(401)
                self.end_headers()
                return
            if self.path == "/stream":
                if not streams:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'data: {"type": "token", "text": "hi"}\n\ndata: {"type": "end", "output": "hi"}\n\n')
                return
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"output": "hi"}).encode())

        def log_message(self, *args):
            pass
    return Agent


@pytest.fixture
def serve():
    servers = []

    def start(handler):
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        servers.append(httpd)
        return f"http://127.0.0.1:{httpd.server_address[1]}"
    yield start
    for s in servers:
        s.shutdown()


def test_an_agent_that_keeps_the_contract_passes(serve):
    results = check_agent(serve(agent(checks_key=True, streams=True)), "hxa_k")
    assert [r.ok for r in results] == [True, True, True]


def test_an_agent_that_answers_without_the_key_fails(serve):
    results = check_agent(serve(agent(checks_key=False, streams=False)), "hxa_k")
    assert results[0].ok is False and "must refuse" in results[0].detail
    assert results[2].ok is None                     # no /stream: skipped, orchestration falls back to /invoke
