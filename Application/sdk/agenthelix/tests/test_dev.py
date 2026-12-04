"""Sections 1.4 (--containers) and 1.5 (native): routing, secrets and generated compose."""
from pathlib import Path

import yaml

from agenthelix.dev import Route, local_secrets, match, plan_native, resolve_env, write_compose
from agenthelix.init import init_template
from agenthelix.spec import load


def test_longest_prefix_wins_and_prefixes_are_whole_segments():
    routes = [Route("/", "web"), Route("/api", "api"), Route("/api/admin", "admin")]
    assert match(routes, "/").service == "web"
    assert match(routes, "/api").service == "api"
    assert match(routes, "/api/hello").service == "api"
    assert match(routes, "/api/admin/users").service == "admin"
    assert match(routes, "/apix").service == "web"
    assert match([Route("/api", "api")], "/other") is None


def test_secrets_come_from_env_local_and_missing_ones_are_reported(tmp_path):
    (tmp_path / ".env.local").write_text("# local only\ndb-url=postgres://u:p@localhost/db\n")
    missing = set()
    env = resolve_env({"DATABASE_URL": "${secret:db-url}", "KEY": "${secret:api-key}", "LOG": "info"},
                      local_secrets(tmp_path), missing)
    assert env == {"DATABASE_URL": "postgres://u:p@localhost/db", "KEY": "", "LOG": "info"}
    assert missing == {"api-key"}


def test_native_plan_for_web_api_template(tmp_path):
    root = tmp_path / "demo"
    init_template(root, "web-api")
    routes, procs, notes = plan_native(root, load(root), 8080)
    web = next(r for r in routes if r.prefix == "/")
    api = next(r for r in routes if r.prefix == "/api")
    assert web.folder == (root / "web").resolve() and web.port is None     # plain files served directly
    p = procs[0]
    assert p.name == "api" and api.port == 8000 and p.env["PORT"] == "8000"
    assert p.command == "uv run -- uvicorn app.main:app --host 127.0.0.1 --port 8000"
    assert p.watch  # helix restarts it on change: no framework reloader involved


def test_snapshot_sees_code_changes_but_not_dependencies(tmp_path):
    from agenthelix.dev import snapshot
    (tmp_path / "app.py").write_text("a = 1")
    (tmp_path / ".venv/lib").mkdir(parents=True)
    (tmp_path / ".venv/lib/x.py").write_text("")
    before = snapshot(tmp_path)
    assert list(before) == [str(tmp_path / "app.py")]
    import os, time
    os.utime(tmp_path / "app.py", ns=(time.time_ns(), time.time_ns() + 10**9))
    assert snapshot(tmp_path) != before


def test_layout_a_plan_notes_jobs_and_release(layout):
    _, procs, notes = plan_native(layout("a"), load(layout("a")), 8080)
    assert {p.name for p in procs} == {"web", "api", "agent-runtime"}      # knowledge has only a Dockerfile CMD
    assert any("jobs are not started" in n for n in notes)
    assert any("knowledge" in n for n in notes)


def test_containers_compose_uses_platform_images_behind_a_router(layout):
    root = layout("c")
    compose = yaml.safe_load(write_compose(root, load(root)).read_text(encoding="utf-8"))
    svc = compose["services"]
    # Compose resolves `dockerfile` relative to the build context, not to the compose file
    assert svc["backend"]["build"] == {"context": "../backend", "dockerfile": "Dockerfile"}         # their own
    assert svc["frontend"]["build"] == {"context": "../frontend",
                                        "dockerfile": "../.helix/dockerfiles/frontend.Dockerfile"}  # generated
    compose_dir = root / ".helix"
    for s in ("backend", "frontend"):                       # every path resolves to a real file
        b = svc[s]["build"]
        assert (compose_dir / b["context"] / b["dockerfile"]).resolve().is_file()
    assert (root / ".helix/dockerfiles/frontend.Dockerfile.dockerignore").is_file()
    assert svc["router"]["ports"] == ["8080:8080"]
    conf = (root / ".helix/router.conf").read_text()
    assert conf.index("location /api") < conf.index("location / ")                                  # longest first


def test_services_find_each_other_locally_like_in_the_cloud(tmp_path):
    for d in ("api", "agent"):
        (tmp_path / d).mkdir()
    (tmp_path / "helix.yaml").write_text(
        "name: duo\nservices:\n"
        "  api: { path: api, route: /api, port: 8100, start: 'python -m http.server 8100' }\n"
        "  agent: { path: agent, port: 8101, start: 'python -m http.server 8101' }\n")
    _, procs, _ = plan_native(tmp_path, load(tmp_path), 8080)
    env = {p.name: p.env for p in procs}
    assert env["api"]["HELIX_SERVICE_AGENT_URL"] == f"http://127.0.0.1:{env['agent']['PORT']}"
    assert env["agent"]["HELIX_SERVICE_API_URL"] == f"http://127.0.0.1:{env['api']['PORT']}"
    assert env["api"]["HELIX_APP"] == "duo" and env["api"]["HELIX_ENV"] == "local"


def test_router_tunnels_websockets(tmp_path):
    import socket
    import threading
    from http.server import ThreadingHTTPServer

    from agenthelix.dev import make_handler

    upstream = socket.create_server(("127.0.0.1", 0))

    def accept_and_echo():  # a minimal WebSocket server: answer the handshake, then echo bytes
        conn, _ = upstream.accept()
        request = b""
        while b"\r\n\r\n" not in request:
            request += conn.recv(1024)
        assert b"Upgrade: websocket" in request
        conn.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n")
        conn.sendall(conn.recv(1024))
        conn.close()

    threading.Thread(target=accept_and_echo, daemon=True).start()
    router = ThreadingHTTPServer(("127.0.0.1", 0), make_handler([Route("/", "ws", port=upstream.getsockname()[1])]))
    threading.Thread(target=router.serve_forever, daemon=True).start()
    try:
        client = socket.create_connection(router.server_address, timeout=5)
        client.sendall(b"GET /ws HTTP/1.1\r\nHost: localhost\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n")
        reply = b""
        while b"\r\n\r\n" not in reply:
            reply += client.recv(1024)
        assert reply.startswith(b"HTTP/1.1 101")
        client.sendall(b"ping")
        assert client.recv(1024) == b"ping"
    finally:
        router.shutdown()


def test_vite_dev_server_listens_where_the_router_connects(layout):
    root = layout("a")
    _, procs, _ = plan_native(root, load(root), 8080)
    web = next(p for p in procs if p.name == "web")
    assert "--host 127.0.0.1" in web.command   # Vite's default "localhost" is IPv6-only on Windows


def test_the_gateway_variables_match_the_platform():
    from agenthelix.dev import gateway_env

    assert gateway_env(None, "", {}) == {}                                   # not signed in: nothing set
    full = gateway_env("hxa_k", "http://af/api/llm/v1", {"LOG_LEVEL": "info"})
    assert full == {"HELIX_API_KEY": "hxa_k", "HELIX_LLM_BASE_URL": "http://af/api/llm/v1",
                    "OPENAI_BASE_URL": "http://af/api/llm/v1", "OPENAI_API_KEY": "hxa_k"}
    own = gateway_env("hxa_k", "http://af/api/llm/v1", {"OPENAI_API_KEY": "${secret:openai}"})
    assert "OPENAI_API_KEY" not in own and own["HELIX_API_KEY"] == "hxa_k"   # the app's own OpenAI key wins
