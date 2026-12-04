"""`helix dev`: the whole app on one local URL, routed exactly like the platform routes it.

Native mode runs each service with its own dev command (hot reload). `--containers`
builds the same images the platform will build and runs them with Docker Compose.
"""
from __future__ import annotations

import http.client
import mimetypes
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

import yaml

from .detect import detect, with_port
from .dockerfile import DOCKERIGNORE, render
from .spec import SECRET_REF, Manifest, load

LOCAL_SECRETS = ".env.local"
HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers",
       "transfer-encoding", "upgrade", "host"}


@dataclass
class Route:
    prefix: str
    service: str
    port: int | None = None        # proxied to 127.0.0.1:port
    folder: Path | None = None     # or served straight from disk (plain static sites)


def match(routes: list[Route], path: str) -> Route | None:
    """Longest prefix wins; '/api' matches '/api' and '/api/x' but not '/apix'."""
    for r in sorted(routes, key=lambda r: len(r.prefix), reverse=True):
        if r.prefix == "/" or path == r.prefix or path.startswith(r.prefix + "/"):
            return r
    return None


def local_secrets(root: Path) -> dict[str, str]:
    f = root / LOCAL_SECRETS
    pairs = {}
    if f.is_file():
        for line in f.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, value = line.split("=", 1)
                pairs[key.strip()] = value.strip().strip('"').strip("'")
    return pairs


def resolve_env(env: dict[str, str], secrets: dict[str, str], missing: set[str]) -> dict[str, str]:
    def sub(match) -> str:
        name = match.group(1)
        if name not in secrets:
            missing.add(name)
        return secrets.get(name, "")
    return {k: SECRET_REF.sub(sub, v) for k, v in env.items()}


def _free(port: int) -> bool:
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) != 0


def _pick_port(wanted: int, taken: set[int]) -> int:
    port = wanted
    while port in taken or not _free(port):
        port += 1
    taken.add(port)
    return port


# ----------------------------------------------------------------------------- router
def make_handler(routes: list[Route]):
    class Router(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            print(f"[router] {self.command} {self.path} -> {args[1] if len(args) > 1 else ''}", flush=True)

        def _send(self, status: int, body: bytes, ctype: str = "text/plain; charset=utf-8") -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _static(self, route: Route) -> None:
            rel = unquote(urlsplit(self.path).path)[len(route.prefix.rstrip("/")):].lstrip("/")
            target = (route.folder / rel).resolve()
            if not target.is_relative_to(route.folder.resolve()) or not target.is_file():
                target = route.folder / "index.html"  # single-page app fallback
            if (target / "index.html").is_file() if target.is_dir() else False:
                target = target / "index.html"
            if not target.is_file():
                return self._send(404, b"not found")
            ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            self._send(200, target.read_bytes(), ctype)

        def _proxy(self) -> None:
            route = match(routes, urlsplit(self.path).path)
            if route is None:
                return self._send(404, b"no service has a route for this path")
            if route.folder is not None:
                return self._static(route)
            if self.headers.get("Upgrade"):
                return self._tunnel(route)
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else None
            headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP}
            headers["X-Forwarded-Host"] = self.headers.get("Host", "")
            headers["X-Forwarded-Proto"] = "http"
            conn = http.client.HTTPConnection("127.0.0.1", route.port, timeout=300)
            try:
                conn.request(self.command, self.path, body=body, headers=headers)
                resp = conn.getresponse()
            except OSError:
                return self._send(502, f"'{route.service}' is not answering on port {route.port} yet".encode())
            self.send_response(resp.status, resp.reason)
            for k, v in resp.getheaders():
                if k.lower() not in HOP:
                    self.send_header(k, v)
            self.end_headers()
            while chunk := resp.read1(65536) if hasattr(resp, "read1") else resp.read(65536):
                self.wfile.write(chunk)
                self.wfile.flush()  # keeps streamed answers (SSE, token streams) live
            conn.close()

        def _tunnel(self, route: Route) -> None:
            """WebSockets (Vite hot reload, app sockets): replay the handshake, then pipe raw bytes both ways."""
            try:
                upstream = socket.create_connection(("127.0.0.1", route.port), timeout=10)
            except OSError:
                return self._send(502, f"'{route.service}' is not answering on port {route.port} yet".encode())
            head = f"{self.command} {self.path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in self.headers.items())
            upstream.sendall((head + "\r\n").encode())
            upstream.settimeout(None)

            def pump(src: socket.socket, dst: socket.socket) -> None:
                try:
                    while data := src.recv(65536):
                        dst.sendall(data)
                except OSError:
                    pass
                for s in (src, dst):  # one side closed: close both so the other pump ends too
                    try:
                        s.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass

            back = threading.Thread(target=pump, args=(upstream, self.connection), daemon=True)
            back.start()
            pump(self.connection, upstream)
            back.join()
            upstream.close()
            self.close_connection = True

        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = do_HEAD = _proxy

    return Router


# ----------------------------------------------------------------------------- native
#: Restarting on change is done here, not by framework reloaders: uvicorn's reload on Windows
#: relies on console Ctrl+C events, which don't arrive when output is piped through helix.
WATCH_SUFFIXES = (".py", ".toml", ".yaml", ".yml", ".json", ".ini", ".cfg")
WATCH_SKIP = {"__pycache__", "node_modules", ".venv", "venv", ".git", ".pytest_cache", ".mypy_cache"}


@dataclass
class Proc:
    name: str
    command: str
    cwd: Path
    env: dict[str, str]
    watch: bool = False  # restart this service when its files change


def snapshot(folder: Path) -> dict[str, int]:
    """Modification times of the files whose change should restart a service."""
    stamps = {}
    for dirpath, dirnames, filenames in os.walk(folder):
        dirnames[:] = [d for d in dirnames if d not in WATCH_SKIP and not d.startswith(".")]
        for name in filenames:
            if name.endswith(WATCH_SUFFIXES):
                path = os.path.join(dirpath, name)
                try:
                    stamps[path] = os.stat(path).st_mtime_ns
                except OSError:
                    pass  # deleted between listing and stat
    return stamps


def _start(name: str, command: str, cwd: Path, env: dict[str, str], out=None) -> subprocess.Popen:
    """Run one part; its output goes to the console (or to `out`, a callable taking each line)."""
    kwargs = {} if os.name == "nt" else {"start_new_session": True}
    proc = subprocess.Popen(command, shell=True, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, encoding="utf-8", errors="replace", bufsize=1, **kwargs)

    def pump() -> None:
        for line in proc.stdout:
            if out:
                out(line.rstrip())
            else:
                print(f"[{name}] {line.rstrip()}", flush=True)
    threading.Thread(target=pump, daemon=True).start()
    return proc


def _stop(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":  # kill the whole tree: reloaders spawn children
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
    else:
        os.killpg(proc.pid, signal.SIGTERM)


def plan_native(root: Path, manifest: Manifest, router_port: int) -> tuple[list[Route], list[Proc], list[str]]:
    """What `helix dev` will run: routes, one Proc per service process, and notes."""
    secrets, missing = local_secrets(root), set()
    taken = {router_port}
    routes, procs, notes = [], [], []
    for name, svc in manifest.services.items():
        folder = (root / svc.path).resolve()
        stack = detect(folder, root, svc.build.type)
        if stack and stack.kind == "static" and not svc.dev and not stack.dev:
            site = folder / (svc.build.output or stack.output or ".") if svc.build.command or stack.build_command else folder
            if svc.route:
                routes.append(Route(svc.route, name, folder=site.resolve()))
            if not site.is_dir():
                notes.append(f"{name}: run its build first ({svc.build.command or stack.build_command}) or add a `dev:` command")
            continue
        port = _pick_port(svc.port or (stack.port if stack else 8000), taken)
        command = with_port(svc.dev or (stack.dev if stack else None) or svc.start or (stack.start if stack else None), port)
        if not command:
            notes.append(f"{name}: no dev or start command; add `dev:` to helix.yaml")
            continue
        if stack and stack.manager == "uv" and not command.startswith("uv "):
            command = f"uv run -- {command}"
        if stack and stack.kind in ("node", "nextjs", "static") and not (folder / "node_modules").exists():
            install = {"npm": "npm install", "pnpm": "pnpm install", "yarn": "yarn install"}[stack.manager]
            command = f"{install} && {command}"
        env = {**os.environ, **resolve_env(svc.env, secrets, missing), "PORT": str(port)}
        # Derived Python commands are restarted by helix on change; an explicit `dev:` is the developer's call.
        watch = bool(stack and stack.kind == "python" and not svc.dev and "streamlit" not in command)
        procs.append(Proc(name, command, folder, env, watch))
        if svc.route:
            routes.append(Route(svc.route, name, port=port))
        elif svc.port and port != svc.port:
            notes.append(f"{name}: port {svc.port} is busy, using {port}")
    # Same variables the platform sets, so service-to-service calls work unchanged locally and in the cloud.
    urls = {f"HELIX_SERVICE_{p.name.upper().replace('-', '_')}_URL": f"http://127.0.0.1:{p.env['PORT']}" for p in procs}
    for p in procs:
        p.env.update(urls, HELIX_APP=manifest.name, HELIX_ENV="local")
    for kind, parts in (("jobs", manifest.jobs), ("release steps", manifest.release)):
        if parts:
            notes.append(f"{kind} are not started by `helix dev`: {', '.join(parts)}")
    if missing:
        notes.append(f"secrets missing from {LOCAL_SECRETS}: {', '.join(sorted(missing))} (passed as empty)")
    return routes, procs, notes


def local_key(app_name: str) -> tuple[str | None, str, str]:
    """(key, gateway URL, note): one fresh local key from the signed-in platform (plan 5.1). Asking again replaces
    the previous local key, so a run asks once and shares it between its processes."""
    from .client import ApiError, Client

    try:
        client = Client()
        app = client.find_app(app_name)
        if app is None:
            return None, "", "LLM gateway: deploy the app once (`helix deploy`) to get a key for local runs"
        key = client.call("POST", f"/apps/{app['id']}/keys/local")["key"]
    except (ApiError, OSError) as exc:
        return None, "", f"LLM gateway not set up for this run ({exc})"
    base = f"{client.api}/api/llm/v1"
    return key, base, f"LLM gateway: {base} (HELIX_API_KEY, and OPENAI_BASE_URL / OPENAI_API_KEY where helix.yaml sets neither)"


def gateway_env(key: str | None, base: str, app_env: dict[str, str]) -> dict[str, str]:
    """The same variables the platform sets in Azure: OpenAI's only where helix.yaml does not set its own."""
    if not key:
        return {}
    env = {"HELIX_API_KEY": key, "HELIX_LLM_BASE_URL": base}
    if "OPENAI_BASE_URL" not in app_env and "OPENAI_API_KEY" not in app_env:
        env |= {"OPENAI_BASE_URL": base, "OPENAI_API_KEY": key}
    return env


def run_native(root: Path, router_port: int = 8080) -> int:
    manifest = load(root)
    routes, procs, notes = plan_native(root, manifest, router_port)
    if procs:
        key, base, note = local_key(manifest.name)
        for p in procs:
            p.env.update(gateway_env(key, base, manifest.services[p.name].env))
        notes.append(note)
    server = ThreadingHTTPServer(("127.0.0.1", router_port), make_handler(routes))
    running = {p.name: _start(p.name, p.command, p.cwd, p.env) for p in procs}
    stamps = {p.name: snapshot(p.cwd) for p in procs if p.watch}
    print(f"\nhelix dev: {manifest.name} on http://localhost:{router_port}")
    for r in sorted(routes, key=lambda r: r.prefix):
        target = f"port {r.port}" if r.port else f"files in {r.folder.relative_to(root.resolve()).as_posix()}"
        print(f"  {r.prefix:<12} -> {r.service} ({target})")
    for note in notes:
        print(f"  note: {note}")
    print("Press Ctrl+C to stop.\n", flush=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    by_name = {p.name: p for p in procs}
    try:
        while True:
            time.sleep(0.5)
            for name, before in stamps.items():
                now = snapshot(by_name[name].cwd)
                if now != before:
                    stamps[name] = now
                    print(f"[helix] change in {name}: restarting", flush=True)
                    _stop(running[name])
                    p = by_name[name]
                    running[name] = _start(name, p.command, p.cwd, p.env)
            dead = [n for n, proc in running.items() if proc.poll() is not None]
            if dead and not any(n in stamps for n in dead):
                print(f"helix dev: '{dead[0]}' stopped; shutting down", flush=True)
                return 1
            # a watched service that crashed stays down until the next edit restarts it
    except KeyboardInterrupt:
        return 0
    finally:
        server.shutdown()
        for proc in running.values():
            _stop(proc)


# ----------------------------------------------------------------------------- containers
def write_compose(root: Path, manifest: Manifest, router_port: int = 8080) -> Path:
    """`.helix/compose.yaml`: every service from the image the platform would build, behind an nginx router."""
    out = root / ".helix"
    (out / "dockerfiles").mkdir(parents=True, exist_ok=True)
    secrets, missing = local_secrets(root), set()
    services, locations = {}, []
    for name, svc in manifest.services.items():
        folder = root / svc.path
        context_dir = root / (svc.context or svc.path)
        own = folder / (svc.dockerfile or "Dockerfile")
        if not own.is_file():
            own = out / "dockerfiles" / f"{name}.Dockerfile"
            own.write_text(render(root, manifest, name), encoding="utf-8")
            (out / "dockerfiles" / f"{name}.Dockerfile.dockerignore").write_text(DOCKERIGNORE, encoding="utf-8")
        dockerfile = os.path.relpath(own, context_dir)  # Compose resolves dockerfile from the build context
        stack = detect(folder.resolve(), root, svc.build.type)
        port = svc.port or (stack.port if stack else 8000)
        context = os.path.relpath(context_dir, out)
        services[name] = {"build": {"context": context.replace(os.sep, "/"), "dockerfile": dockerfile.replace(os.sep, "/")},
                          "environment": {**resolve_env(svc.env, secrets, missing), "PORT": str(port)},
                          "expose": [str(port)]}
        if svc.route:
            locations.append((svc.route, name, port))
    conf = [f"server {{ listen {router_port};"]
    for prefix, name, port in sorted(locations, key=lambda l: len(l[0]), reverse=True):
        conf += [f"  location {prefix} {{ proxy_pass http://{name}:{port}; proxy_http_version 1.1;",
                 "    proxy_set_header Upgrade $http_upgrade; proxy_set_header Connection \"upgrade\";",
                 "    proxy_set_header X-Forwarded-Host $host; proxy_buffering off; }"]
    conf.append("}")
    (out / "router.conf").write_text("\n".join(conf) + "\n", encoding="utf-8")
    services["router"] = {"image": "nginx:1.27-alpine", "ports": [f"{router_port}:{router_port}"],
                          "volumes": ["./router.conf:/etc/nginx/conf.d/default.conf:ro"],
                          "depends_on": sorted(n for _, n, _ in locations)}
    compose = out / "compose.yaml"
    compose.write_text("# Generated by `helix dev --containers`. Do not edit; re-run instead.\n"
                       + yaml.safe_dump({"name": manifest.name, "services": services}, sort_keys=False),
                       encoding="utf-8")
    return compose


def run_containers(root: Path, router_port: int = 8080) -> int:
    compose = write_compose(root, load(root), router_port)
    print(f"helix dev --containers: wrote {compose.relative_to(root).as_posix()} (+ Dockerfiles, router)")
    docker = shutil.which("docker")
    if docker is None:
        print("Docker is not installed. Install Docker Desktop, then run:\n"
              f"  docker compose -f {compose.relative_to(root).as_posix()} up --build", file=sys.stderr)
        return 2
    return subprocess.call([docker, "compose", "-f", str(compose), "up", "--build"])
