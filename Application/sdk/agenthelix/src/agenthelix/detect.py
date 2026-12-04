"""What a folder is, read from its project files: one answer for validate, init, dockerfile and dev."""
from __future__ import annotations

import json
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

#: Versions our templates support, newest first. Unpinned projects get the first.
PYTHON_VERSIONS = ["3.13", "3.12", "3.11"]
NODE_VERSIONS = ["24", "22", "20"]
DEFAULT_PORT = {"python": 8000, "node": 3000, "nextjs": 3000, "static": 8080}
PY_WEB = {"fastapi", "flask", "django", "streamlit", "uvicorn", "gunicorn", "starlette", "litestar", "aiohttp"}


@dataclass
class Stack:
    kind: str                       # python | node | nextjs | static
    manager: str                    # uv | poetry | pip | npm | pnpm | yarn | none
    lockfile: Path | None
    runtime: str | None             # pinned version, or None if not pinned
    runtime_source: str | None      # where the pin came from
    start: str | None = None        # derived start command (template builds)
    dev: str | None = None          # derived `helix dev` command
    build_command: str | None = None
    output: str | None = None
    has_server_entry: bool = False  # python: a web framework or app module was found

    @property
    def port(self) -> int:
        return DEFAULT_PORT[self.kind]


def with_port(command: str | None, port: int) -> str | None:
    """Derived commands carry a `{port}` placeholder; replace (not format) keeps other braces intact."""
    return command.replace("{port}", str(port)) if command else command


def _ver(text: str) -> tuple[int, int]:
    nums = [int(n) for n in re.findall(r"\d+", text)[:2]] + [0, 0]
    return nums[0], nums[1]


def _satisfies(version: str, spec: str) -> bool:
    """Tiny PEP 440 / semver-range check on major.minor: enough to pick a template version."""
    v = _ver(version)
    for clause in re.split(r"[,\s]+(?=[<>=!~^])|\s*\|\|\s*", spec.strip()):
        clause = clause.strip()
        m = re.match(r"(>=|<=|==|!=|~=|>|<|\^|~)?\s*v?([\d.x*]+)", clause)
        if not m:
            continue
        op, target = m.group(1) or "==", m.group(2).rstrip(".*x")
        t = _ver(target)
        exact_major = target.count(".") == 0
        ok = {
            ">=": v >= t, ">": v > t, "<=": v <= t, "<": v < t, "!=": v != t,
            "==": v[0] == t[0] if exact_major else v == t,
            "~=": v >= t and v[0] == t[0], "^": v >= t and v[0] == t[0], "~": v[0] == t[0] and v >= t,
        }[op]
        if not ok:
            return False
    return True


def pick_version(spec: str | None, supported: list[str]) -> str:
    if spec:
        for v in supported:
            if _satisfies(v, spec):
                return v
    return supported[0]


def _find_up(start: Path, root: Path, names: list[str]) -> Path | None:
    """First of `names` in start or a parent, stopping at the repo root (uv/pnpm workspaces)."""
    here = start.resolve()
    root = root.resolve()
    while True:
        for name in names:
            if (here / name).is_file():
                return here / name
        if here == root or root not in here.parents:
            return None
        here = here.parent


def _python(folder: Path, root: Path) -> Stack | None:
    pyproject = folder / "pyproject.toml"
    requirements = folder / "requirements.txt"
    if not (pyproject.is_file() or requirements.is_file()):
        return None
    deps_text, requires = "", None
    data: dict = {}
    if pyproject.is_file():
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        project = data.get("project", {})
        requires = project.get("requires-python")
        deps_text += " ".join(project.get("dependencies", []))
        deps_text += " ".join(map(str, data.get("tool", {}).get("poetry", {}).get("dependencies", {}).keys()))
        requires = requires or data.get("tool", {}).get("poetry", {}).get("dependencies", {}).get("python")
    if requirements.is_file():
        deps_text += " " + requirements.read_text(encoding="utf-8", errors="replace")
    deps = {re.split(r"[\[<>=~!; ]", d.strip().lower())[0] for d in re.split(r"[\s,]+", deps_text) if d.strip()}

    lock = _find_up(folder, root, ["uv.lock"]) or _find_up(folder, root, ["poetry.lock"])
    if lock is not None and lock.name == "uv.lock":
        manager = "uv"
    elif lock is not None:
        manager = "poetry"
    elif requirements.is_file():
        manager = "pip"
        pinned = all("==" in l for l in requirements.read_text(encoding="utf-8").splitlines()
                     if l.strip() and not l.strip().startswith(("#", "-")))
        lock = requirements if pinned else None
    else:
        manager = "uv"

    runtime, source = None, None
    pyver = _find_up(folder, root, [".python-version"])
    if pyver is not None:
        runtime, source = pyver.read_text(encoding="utf-8").strip().split()[0], ".python-version"
    elif requires:
        runtime, source = pick_version(requires, PYTHON_VERSIONS), "requires-python"

    stack = Stack("python", manager, lock, runtime, source, has_server_entry=bool(deps & PY_WEB))
    _python_start(folder, deps, stack)
    return stack


def _python_start(folder: Path, deps: set[str], stack: Stack) -> None:
    port = "{port}"  # filled in with the service's real port by with_port()
    candidates = ["app/main.py", "main.py", "app.py", "src/app/main.py", "src/main.py", "server.py", "api/main.py"]
    for rel in candidates:
        f = folder / rel
        if not f.is_file():
            continue
        text = f.read_text(encoding="utf-8", errors="replace")
        module = rel.removesuffix(".py").removeprefix("src/").replace("/", ".")
        app_dir = " --app-dir src" if rel.startswith("src/") else ""
        # Dev commands have no framework reloader: `helix dev` restarts Python services itself on
        # file changes, the same way on every OS (uvicorn's Windows reload needs a console).
        if m := re.search(r"^(\w+)\s*=\s*FastAPI\(", text, re.M):
            stack.start = f"uvicorn {module}:{m.group(1)} --host 0.0.0.0 --port {port}{app_dir}"
            stack.dev = f"uvicorn {module}:{m.group(1)} --host 127.0.0.1 --port {port}{app_dir}"
        elif m := re.search(r"^(\w+)\s*=\s*Flask\(", text, re.M):
            stack.start = (f"gunicorn -b 0.0.0.0:{port} {module}:{m.group(1)}" if "gunicorn" in deps
                           else f"flask --app {module}:{m.group(1)} run --host 0.0.0.0 --port {port}")
            stack.dev = f"flask --app {module}:{m.group(1)} run --host 127.0.0.1 --port {port} --debug --no-reload"
        elif "streamlit" in deps and "import streamlit" in text:
            stack.start = f"streamlit run {rel} --server.port {port} --server.address 0.0.0.0"
            stack.dev = f"streamlit run {rel} --server.port {port} --server.address 127.0.0.1"
        else:
            continue
        stack.has_server_entry = True
        return


def _node(folder: Path, root: Path) -> Stack | None:
    pkg_file = folder / "package.json"
    if not pkg_file.is_file():
        return None
    pkg = json.loads(pkg_file.read_text(encoding="utf-8") or "{}")
    deps = {**pkg.get("dependencies", {}), **pkg.get("devDependencies", {})}
    scripts = pkg.get("scripts", {})

    lock = (_find_up(folder, root, ["pnpm-lock.yaml"]) or _find_up(folder, root, ["yarn.lock"])
            or _find_up(folder, root, ["package-lock.json"]))
    manager = {"pnpm-lock.yaml": "pnpm", "yarn.lock": "yarn"}.get(lock.name, "npm") if lock else "npm"
    run = {"npm": "npm run", "pnpm": "pnpm run", "yarn": "yarn"}[manager]

    runtime, source = None, None
    nvmrc = _find_up(folder, root, [".nvmrc", ".node-version"])
    engines = pkg.get("engines", {}).get("node")
    if nvmrc is not None:
        runtime, source = pick_version(nvmrc.read_text(encoding="utf-8").strip(), NODE_VERSIONS), nvmrc.name
    elif engines:
        runtime, source = pick_version(engines, NODE_VERSIONS), "package.json engines"

    if "next" in deps:
        stack = Stack("nextjs", manager, lock, runtime, source, build_command=f"{run} build")
        stack.start = f"{run} start"
        stack.dev = f"{run} dev"
        return stack
    frontend = next((tool for tool in ("vite", "react-scripts", "@angular/cli", "parcel") if tool in deps), None)
    server_start = scripts.get("start", "")
    if frontend and (not server_start or frontend.split("/")[-1].replace("-scripts", "") in server_start
                     or "react-scripts" in server_start or "ng serve" in server_start):
        output = {"vite": "dist", "react-scripts": "build", "parcel": "dist"}.get(frontend, "dist")
        stack = Stack("static", manager, lock, runtime, source, build_command=f"{run} build", output=output)
        if "dev" in scripts:
            # 127.0.0.1: Vite's "localhost" is IPv6-only on Windows, where helix dev's router can't reach it.
            stack.dev = f"{run} dev" + (" -- --port {port} --strictPort --host 127.0.0.1" if frontend == "vite" else "")
        elif "start" in scripts:
            stack.dev = f"{run} start"
        return stack
    stack = Stack("node", manager, lock, runtime, source)
    if "start" in scripts:
        stack.start = f"{run} start" if manager != "npm" else "npm start"
    elif pkg.get("main"):
        stack.start = f"node {pkg['main']}"
    stack.dev = f"{run} dev" if "dev" in scripts else stack.start
    return stack


def detect(folder: Path, root: Path, build_type: str = "auto") -> Stack | None:
    """The stack in `folder`, or None if AgentHelix cannot build it without a Dockerfile."""
    if build_type in ("auto", "python") and (s := _python(folder, root)):
        return s
    if build_type in ("auto", "node", "nextjs", "static") and (s := _node(folder, root)):
        if build_type == "static" and s.kind != "static":
            s.kind = "static"
        return s
    if build_type in ("auto", "static") and (folder / "index.html").is_file():
        return Stack("static", "none", None, None, None)
    return None
