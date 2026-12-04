"""`helix init`: describe an existing repo in helix.yaml, or start a new one from a template.

It only ADDS files (helix.yaml, AGENTS.md, .helixignore). It never moves or rewrites code.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from importlib.resources import files as package_files
from pathlib import Path

import yaml

from .detect import Stack, detect
from .files import IGNORE_FILE
from .spec import MANIFEST, MAX_APP_PLUS_SERVICE, parse
from .validate import DSN_WITH_PASSWORD, SECRET_KEY

TEMPLATES = ("python-api", "web-api", "langgraph-agent", "rag-app")
COMPOSE_FILES = ("docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml")
#: Folders that never hold a deployable part.
SKIP = {"node_modules", "venv", "__pycache__", "dist", "build", "docs", "doc", "tests", "test", "evals",
        "infra", "infrastructure", "deployment", "deploy", "terraform", "kubernetes", "k8s", "helm",
        "scripts", "migrations", "coverage"}
API_NAMES = ("api", "backend", "server", "app", "service")
#: Containers we don't run: databases and brokers belong in managed services (decision D6).
MANAGED = {"postgres": "Azure Database for PostgreSQL", "mysql": "Azure Database for MySQL",
           "mariadb": "Azure Database for MySQL", "mssql": "Azure SQL", "sqlserver": "Azure SQL",
           "redis": "Azure Managed Redis", "mongo": "Azure Cosmos DB for MongoDB",
           "rabbitmq": "Azure Service Bus", "kafka": "Azure Event Hubs", "minio": "Azure Blob Storage",
           "elasticsearch": "Azure AI Search", "opensearch": "Azure AI Search", "qdrant": "a managed vector store",
           "weaviate": "a managed vector store", "milvus": "a managed vector store", "chroma": "a managed vector store"}


@dataclass
class Part:
    kind: str                      # services | jobs | release
    name: str
    path: str
    fields: dict = field(default_factory=dict)
    stack: Stack | None = None
    has_dockerfile: bool = False


@dataclass
class Plan:
    name: str
    source: str
    parts: list[Part] = field(default_factory=list)
    secrets: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _slug(text: str, limit: int) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    s = re.sub(r"^[^a-z]+", "", s)[:limit].strip("-")
    return s or "app"


def _rel(path: Path, root: Path) -> str:
    rel = path.resolve().relative_to(root.resolve()).as_posix()
    return rel or "."


def _secret_name(key: str) -> str:
    return _slug(key.replace("_", "-"), 63)


def _env_entry(plan: Plan, key: str, value: str | None) -> str | None:
    """Keep plain settings; turn anything secret-looking into a ${secret:} reference. Never copy secret values."""
    value = "" if value is None else str(value)
    from_host = re.fullmatch(r"\$\{?\w+\}?", value) is not None
    if SECRET_KEY.search(key) or DSN_WITH_PASSWORD.search(value) or from_host:
        name = _secret_name(key)
        if name not in plan.secrets:
            plan.secrets.append(name)
        return f"${{secret:{name}}}"
    return value or None


def _dockerfile_port(dockerfile: Path) -> int | None:
    m = re.search(r"^\s*EXPOSE\s+(\d+)", dockerfile.read_text(encoding="utf-8", errors="replace"), re.M | re.I)
    return int(m.group(1)) if m else None


def _script(folder: Path) -> str | None:
    for name in ("worker.py", "job.py", "run.py", "main.py", "__main__.py", "cli.py"):
        if (folder / name).is_file():
            return f"python {name}"
    return None


def _migration_command(folder: Path) -> str | None:
    if (folder / "alembic.ini").is_file():
        return "alembic upgrade head"
    for ini in folder.glob("*/alembic.ini"):
        return f"alembic -c {ini.relative_to(folder).as_posix()} upgrade head"
    return None


def _classify(folder: Path, root: Path, plan: Plan, libraries: list[str]) -> Part | None:
    has_df = (folder / "Dockerfile").is_file()
    stack = detect(folder, root)
    if not has_df and stack is None:
        return None
    rel = _rel(folder, root)
    name = folder.name if rel != "." else "app"
    if stack and stack.kind == "python" and not has_df and not stack.has_server_entry:
        migrate = _migration_command(folder)
        if migrate:
            return Part("release", "migrate", rel, {"command": migrate}, stack)
        script = _script(folder)
        if script:
            return Part("jobs", name, rel, {"command": script}, stack)
        libraries.append(rel)
        return None
    part = Part("services", name, rel, {}, stack, has_df)
    if has_df and (port := _dockerfile_port(folder / "Dockerfile")):
        part.fields["port"] = port
    return part


def scan(root: Path) -> Plan:
    plan = Plan(name="", source="folder scan")
    libraries: list[str] = []
    found: list[Part] = []

    def walk(folder: Path, depth: int) -> None:
        part = _classify(folder, root, plan, libraries) if folder != root else None
        if part:
            found.append(part)
            return  # a part's subfolders belong to it
        if depth == 3:
            return
        for child in sorted(p for p in folder.iterdir() if p.is_dir()):
            if child.name.startswith(".") or child.name.lower() in SKIP:
                continue
            walk(child, depth + 1)

    walk(root, 0)
    if not found and (detect(root, root) or (root / "Dockerfile").is_file()):
        part = _classify(root, root, plan, libraries)  # single-folder repo
        found += [part] if part else []
    plan.parts = found
    if libraries:
        plan.notes.append("shared code (not deployed on its own): " + ", ".join(libraries)
                          + " -> parts that import it build with `context: .`")
    for p in found:
        if p.has_dockerfile:
            continue  # their Dockerfile decides its own context
        lock = p.stack.lockfile if p.stack else None
        lock_above = lock is not None and lock.parent.resolve() != (root / p.path).resolve()
        if (libraries and p.kind != "release") or lock_above:
            p.fields["context"] = "."
    return plan


def from_compose(root: Path, compose: Path) -> Plan:
    plan = Plan(name="", source=compose.name)
    data = yaml.safe_load(compose.read_text(encoding="utf-8")) or {}
    for name, svc in (data.get("services") or {}).items():
        svc = svc or {}
        build = svc.get("build")
        if not build:
            image = str(svc.get("image", "?"))
            base = image.rsplit("/", 1)[-1].split(":")[0].lower()
            managed = next((v for k, v in MANAGED.items() if k in base), None)
            plan.notes.append(f"'{name}' ({image}) is not deployed: "
                              + (f"use {managed} and store its connection string with `helix secrets set`"
                                 if managed else "deploy it separately, or give it a build: in compose"))
            continue
        context, dockerfile = (build, None) if isinstance(build, str) else (build.get("context", "."),
                                                                            build.get("dockerfile"))
        folder = (compose.parent / context).resolve()
        part = Part("services", name, _rel(folder, root), {}, detect(folder, root),
                    (folder / (dockerfile or "Dockerfile")).is_file())
        if dockerfile and dockerfile != "Dockerfile":
            part.fields["dockerfile"] = dockerfile
        ports = svc.get("ports") or svc.get("expose") or []
        if part.stack and part.stack.kind == "static" and not part.has_dockerfile:
            ports = []  # compose's port is the dev server's; the built site is served by our template
        if ports:
            first = ports[0]
            target = first.get("target") if isinstance(first, dict) else str(first).split("/")[0].split(":")[-1]
            if str(target).isdigit():
                part.fields["port"] = int(target)
        env = svc.get("environment") or {}
        if isinstance(env, list):
            env = dict(item.split("=", 1) if "=" in item else (item, None) for item in env)
        kept = {k: v for k, v in ((k, _env_entry(plan, k, v)) for k, v in env.items()) if v is not None}
        if kept:
            part.fields["env"] = kept
        if svc.get("env_file"):
            plan.notes.append(f"'{name}' uses env_file: its values are not copied; set the ones it needs "
                              "with `helix secrets set` (secrets) or under env: (plain settings)")
        plan.parts.append(part)
        if (migrate := _migration_command(folder)) and not any(p.kind == "release" for p in plan.parts):
            plan.parts.append(Part("release", "migrate", part.path, {"command": migrate}))
    if any(svc and svc.get("depends_on") for svc in (data.get("services") or {}).values()):
        plan.notes.append("depends_on is not needed on the platform: services reach each other by name")
    return plan


def _assign_routes(plan: Plan) -> None:
    services = [p for p in plan.parts if p.kind == "services"]
    frontends = [p for p in services if p.stack and p.stack.kind in ("static", "nextjs")]
    others = [p for p in services if p not in frontends]
    if frontends:
        frontends[0].fields["route"] = "/"
        for extra in frontends[1:]:
            plan.notes.append(f"'{extra.name}' looks like a second UI: give it a route such as /{extra.name}")
    api = next((p for n in API_NAMES for p in others if n in p.name.lower()), others[0] if others else None)
    if api:
        api.fields["route"] = "/api" if frontends else "/"
    private = [p.name for p in others if p is not api]
    if private:
        plan.notes.append("private services (reachable by name, no route): " + ", ".join(private))


def _fit_names(plan: Plan, root: Path) -> None:
    longest = max((len(p.name) for p in plan.parts), default=4)
    app = _slug(root.resolve().name, max(4, min(16, MAX_APP_PLUS_SERVICE - min(longest, 10))))
    plan.name = app if len(app) >= 2 else f"app-{app}"
    seen: set[tuple[str, str]] = set()
    for p in plan.parts:
        base = _slug(p.name, MAX_APP_PLUS_SERVICE - len(plan.name))
        name, n = base, 2
        while (p.kind, name) in seen:
            name, n = f"{base[:MAX_APP_PLUS_SERVICE - len(plan.name) - 2]}-{n}", n + 1
        seen.add((p.kind, name))
        p.name = name


def _q(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    text = str(value)
    plain = re.fullmatch(r"[A-Za-z0-9_./-]+", text) and text.lower() not in ("true", "false", "null", "yes", "no", "on", "off")
    return text if plain else json.dumps(text)


def render(plan: Plan) -> str:
    lines = [f"# helix.yaml - written by `helix init` from {plan.source}.",
             "# Review it, then run `helix validate`. Every setting: `helix schema`.",
             f"name: {plan.name}",
             "auth: platform-sso            # sign-in in front of the app; 'none' for a public app"]
    for kind in ("services", "jobs", "release"):
        parts = [p for p in plan.parts if p.kind == kind]
        if not parts:
            continue
        lines += ["", f"{kind}:"]
        for p in parts:
            lines += [f"  {p.name}:", f"    path: {_q(p.path)}"]
            for key in ("context", "dockerfile", "route", "port", "command"):
                if key in p.fields:
                    lines.append(f"    {key}: {_q(p.fields[key])}")
            if p.stack and kind == "services" and not p.has_dockerfile and p.stack.start:
                lines.append(f"    # start (detected): {p.stack.start.replace('{port}', str(p.fields.get('port', p.stack.port)))}")
            if kind == "jobs":
                lines.append("    # runs on demand; add schedule: \"0 2 * * *\" or scale-on: \"queue:<name>\"")
            if env := p.fields.get("env"):
                lines.append("    env:")
                lines += [f"      {k}: {_q(v)}" for k, v in env.items()]
    if plan.secrets:
        lines += ["", f"secrets: [{', '.join(plan.secrets)}]   # set values: helix secrets set <name>"]
    return "\n".join(lines) + "\n"


def _write_once(path: Path, content: str) -> bool:
    if path.exists():
        return False
    path.write_text(content, encoding="utf-8")
    return True


def _support_files(root: Path) -> list[str]:
    written = []
    templates = package_files("agenthelix") / "templates"
    if _write_once(root / "AGENTS.md", (templates / "AGENTS.md").read_text(encoding="utf-8")):
        written.append("AGENTS.md")
    if _write_once(root / IGNORE_FILE, (templates / "helixignore").read_text(encoding="utf-8")):
        written.append(IGNORE_FILE)
    return written


def init_repo(root: Path, force: bool = False) -> tuple[Plan, list[str]]:
    """Describe an existing repo. Returns the plan and the files written."""
    if (root / MANIFEST).exists() and not force:
        raise FileExistsError(f"{MANIFEST} already exists (use --force to replace it)")
    compose = next((root / f for f in COMPOSE_FILES if (root / f).is_file()), None)
    plan = from_compose(root, compose) if compose else scan(root)
    if not plan.parts:
        raise ValueError("found nothing to deploy: start from a template with `helix init --template web-api`")
    _fit_names(plan, root)
    _assign_routes(plan)
    text = render(plan)
    parse(text)  # what init writes must always pass the spec
    (root / MANIFEST).write_text(text, encoding="utf-8")
    return plan, [MANIFEST] + _support_files(root)


def init_template(dest: Path, template: str, name: str | None = None) -> list[str]:
    """Create a new project from a starter template. Returns notes for the user."""
    if template not in TEMPLATES:
        raise ValueError(f"unknown template '{template}' (choose from: {', '.join(TEMPLATES)})")
    if dest.exists() and any(dest.iterdir()):
        raise FileExistsError(f"{dest} is not empty")
    app = _slug(name or dest.resolve().name, 16)
    app = app if len(app) >= 2 else f"app-{app}"
    src = package_files("agenthelix") / "templates" / template

    def copy(node, target: Path) -> None:
        for child in node.iterdir():
            if child.name == "__pycache__":
                continue
            if child.is_dir():
                (target / child.name).mkdir(parents=True, exist_ok=True)
                copy(child, target / child.name)
            else:
                (target / child.name).write_text(child.read_text(encoding="utf-8").replace("__APP__", app),
                                                 encoding="utf-8")

    dest.mkdir(parents=True, exist_ok=True)
    copy(src, dest)
    _support_files(dest)
    notes = []
    uv = shutil.which("uv")
    for pyproject in dest.rglob("pyproject.toml"):
        if uv:
            done = subprocess.run([uv, "lock", "--quiet"], cwd=pyproject.parent, capture_output=True, text=True)
            notes.append(f"locked {pyproject.parent.relative_to(dest).as_posix()}/uv.lock" if done.returncode == 0
                         else f"could not run `uv lock` in {pyproject.parent.name}: {done.stderr.strip()[:200]}")
        else:
            notes.append(f"install uv and run `uv lock` in {pyproject.parent.relative_to(dest).as_posix()} "
                         "(lockfiles are required for PROD)")
    parse((dest / MANIFEST).read_text(encoding="utf-8"))
    return notes
