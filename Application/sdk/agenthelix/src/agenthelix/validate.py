"""`helix validate`: the manifest plus the repo, checked against the platform rules.

Rules that need a running app (4 disposable state, 6 stdout logs, 8 short requests,
10 clean shutdown) are checked by `helix test` against the running app, not here.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from .detect import detect
from .files import IGNORE_FILE, upload_files
from .spec import SECRET_REF, Manifest, Service, SpecError, load

UPLOAD_LIMIT_MB = 200
MAX_SERVICES = 6        # per app (decision D9)
# Base images a Dockerfile may start from (decision D9 / plan 4.3). The platform team adds more with
# HELIX_ALLOWED_BASES (comma-separated names or prefixes ending in "/").
APPROVED_BASES = ("python", "node", "nginxinc/nginx-unprivileged", "mcr.microsoft.com/")
FROM_LINE = re.compile(r"^\s*FROM\s+(?:--\S+\s+)*(\S+)(?:\s+AS\s+(\S+))?", re.I | re.M)
USER_LINE = re.compile(r"^\s*USER\s+(\S+)", re.I | re.M)
# High-signal shapes of real credentials; a match in a source file is a secret written in code (rule 3).
CODE_SECRETS = {
    "private key": re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |ENCRYPTED )?PRIVATE KEY-----"),
    "AWS access key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "GitHub token": re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b"),
    "OpenAI key": re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{32,}"),
    "Azure storage key": re.compile(r"AccountKey=[A-Za-z0-9+/]{60,}={0,2}"),
    "Slack token": re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    "Google API key": re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
}
SECRET_KEY = re.compile(r"PASSWORD|PASSWD|SECRET|TOKEN|API_?KEY|PRIVATE_?KEY|ACCESS_?KEY|CONNECTION_?STRING", re.I)
DSN_WITH_PASSWORD = re.compile(r"://[^/\s:@]+:[^/\s@]+@")


@dataclass
class Finding:
    level: str          # error | warning | info
    where: str
    message: str
    fix: str = ""


def _rel_to(path: Path, root: Path) -> str:
    return path.resolve().relative_to(root.resolve()).as_posix()


def _inside(path: Path, root: Path) -> bool:
    path, root = path.resolve(), root.resolve()
    return path == root or root in path.parents


def _approved(image: str) -> bool:
    name = image.split("@")[0]
    name = name.rsplit(":", 1)[0] if ":" in name.rsplit("/", 1)[-1] else name   # drop the tag, keep a registry port
    for prefix in ("docker.io/", "index.docker.io/"):
        name = name.removeprefix(prefix)
    name = name.removeprefix("library/")
    allowed = [*APPROVED_BASES, *(b.strip() for b in os.environ.get("HELIX_ALLOWED_BASES", "").split(",") if b.strip())]
    if registry := os.environ.get("HELIX_BASE_REGISTRY", ""):
        allowed.append(registry if registry.endswith("/") else registry + "/")
    return any(name.startswith(a) if a.endswith("/") else name == a for a in allowed)


def dockerfile_findings(text: str, where: str) -> list[Finding]:
    """A developer's own Dockerfile: approved bases only, and the final stage must not run as root (plan 4.3)."""
    out, stages = [], set()
    froms = FROM_LINE.findall(text)
    for image, alias in froms:
        if image.lower() in stages:   # FROM an earlier stage of this Dockerfile
            pass
        elif "$" in image:
            out.append(Finding("error", where, f"base image '{image}' uses a build argument",
                               "write the image name out so it can be checked"))
        elif not _approved(image):
            out.append(Finding("error", where, f"base image '{image}' is not an approved base",
                               "start from python, node, nginxinc/nginx-unprivileged or an mcr.microsoft.com "
                               "image, or ask the platform team to approve it"))
        if alias:
            stages.add(alias.lower())
    final_stage = text[list(FROM_LINE.finditer(text))[-1].start():] if froms else text
    users = USER_LINE.findall(final_stage)
    if not users or users[-1].split(":")[0].lower() in ("root", "0"):
        out.append(Finding("error", where, "the image runs as root",
                           "add `USER <non-root user or uid>` after the last FROM (e.g. USER 10001)"))
    return out


def secrets_in_code(root: Path) -> list[tuple[str, int, str]]:
    """(file, line, kind) for every credential-shaped string in the files that would be uploaded."""
    found = []
    for rel, size in upload_files(root):
        if size > 1024 * 1024:
            continue
        try:
            text = (root / rel).read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue   # binary
        for kind, pattern in CODE_SECRETS.items():
            for m in pattern.finditer(text):
                found.append((rel, text.count("\n", 0, m.start()) + 1, kind))
    return found


def check(root: Path, env: str = "uat") -> tuple[Manifest | None, list[Finding]]:
    out: list[Finding] = []

    def gated(where: str, message: str, fix: str) -> None:
        """Allowed in UAT, blocks PROD."""
        out.append(Finding("error" if env == "prod" else "warning", where, message, fix))

    try:
        manifest = load(root)
    except SpecError as exc:
        return None, [Finding("error", loc, msg) for loc, msg in exc.problems]

    used_secrets: set[str] = set()
    for kind, name, part in manifest.parts():
        where = f"{kind}.{name}"
        folder = (root / part.path).resolve()
        if not folder.is_dir() or not _inside(folder, root):
            out.append(Finding("error", where, f"path '{part.path}' is not a folder inside the repo",
                               "point path at the folder holding this part's code"))
            continue
        if part.context is not None:
            ctx = (root / part.context).resolve()
            if not ctx.is_dir() or not _inside(ctx, root):
                out.append(Finding("error", where, f"context '{part.context}' is not a folder inside the repo"))
            elif not _inside(folder, ctx):
                out.append(Finding("error", where, f"path '{part.path}' must be inside context '{part.context}'"))

        dockerfile = folder / (part.dockerfile or "Dockerfile")
        if part.dockerfile and not dockerfile.is_file():
            out.append(Finding("error", where, f"dockerfile '{part.dockerfile}' not found in '{part.path}'"))
        if dockerfile.is_file():
            out += dockerfile_findings(dockerfile.read_text(encoding="utf-8", errors="replace"),
                                       f"{where}.dockerfile")
        if not dockerfile.is_file():
            stack = detect(folder, root, part.build.type)
            if stack is None:
                out.append(Finding("error", where, "AgentHelix can't tell how to build this folder",
                                   "add a Dockerfile, or a pyproject.toml / requirements.txt / package.json "
                                   "(or index.html for a plain static site)"))
            else:
                ctx_dir = (root / (part.context or part.path)).resolve()
                if stack.lockfile is not None and not _inside(stack.lockfile, ctx_dir):
                    out.append(Finding("error", where, f"lockfile '{_rel_to(stack.lockfile, root)}' is outside the "
                                       "build context, so the build cannot see it", "set `context: .`"))
                if stack.manager != "none" and stack.lockfile is None:
                    lock = {"uv": "uv.lock (run `uv lock`)", "poetry": "poetry.lock", "pip": "pinned requirements.txt (pkg==x.y.z)",
                            "npm": "package-lock.json", "pnpm": "pnpm-lock.yaml", "yarn": "yarn.lock"}[stack.manager]
                    gated(where, "no lockfile: builds are not reproducible (rule 7)", f"commit {lock}")
                pin = part.python if stack.kind == "python" else part.node
                if stack.manager != "none" and not (pin or stack.runtime):
                    hint = ("add requires-python to pyproject.toml, a .python-version file, or `python:`"
                            if stack.kind == "python" else "add engines.node, an .nvmrc file, or `node:`")
                    gated(where, f"{'Python' if stack.kind == 'python' else 'Node'} version not pinned (rule 7)", hint)
                command = part.start if isinstance(part, Service) else getattr(part, "command", None)
                derived = stack.start if isinstance(part, Service) else None
                needs_command = stack.kind in ("python", "node") or kind != "services"
                if needs_command and not (command or derived):
                    field = "start" if kind == "services" else "command"
                    out.append(Finding("error", where, f"no {field} command found",
                                       f"add `{field}:` (e.g. 'uvicorn app.main:app --host 0.0.0.0 --port 8000')"))

        for key, value in part.env.items():
            used_secrets.update(SECRET_REF.findall(value))
            if value and not SECRET_REF.search(value) and (SECRET_KEY.search(key) or DSN_WITH_PASSWORD.search(value)):
                gated(f"{where}.env.{key}", "looks like a secret written in plain text (rule 3)",
                      f"store it with `helix secrets set` and use \"${{secret:<name>}}\"")
        if any(f.name.startswith(".env") and f.name != ".env.example" for f in folder.iterdir() if f.is_file()):
            out.append(Finding("info", where, ".env files are never uploaded",
                               "cloud: `helix secrets set`; local: put values in .env.local"))
        if kind == "services" and not manifest.release and (
                (folder / "alembic.ini").is_file() or (folder / "migrations").is_dir()):
            out.append(Finding("info", where, "has database migrations but no `release:` step (rule 9)",
                               "add release: { migrate: { path: ..., command: ... } } so they run before deploy"))
        if isinstance(part, Service) and part.websocket and part.min_replicas == 0:
            out.append(Finding("warning", where, "websocket service can scale to zero: live connections "
                               "would drop on a cold start", "set min-replicas: 1"))

    if len(manifest.services) > MAX_SERVICES:
        out.append(Finding("error", "services", f"{len(manifest.services)} services; an app has at most {MAX_SERVICES}",
                           "merge small services, or split the app in two"))
    for rel, line, kind in secrets_in_code(root):
        gated(f"{rel}:{line}", f"{kind} written in the code (rule 3)",
              "move it to `helix secrets set` and read it from an environment variable")

    for secret in manifest.secrets:
        if secret.startswith("helix-"):
            out.append(Finding("error", "secrets", f"'{secret}': names starting with 'helix-' are reserved for the platform",
                               "rename the secret"))
    for secret in sorted(set(manifest.secrets) - used_secrets):
        out.append(Finding("info", "secrets", f"'{secret}' is declared but no env value uses it",
                           "fine if the app reads it another way; otherwise remove it"))

    total = sum(size for _, size in upload_files(root))
    if total > UPLOAD_LIMIT_MB * 1024 * 1024:
        out.append(Finding("error", "repo", f"upload would be {total / 2**20:.0f} MB (limit {UPLOAD_LIMIT_MB} MB)",
                           f"exclude large files or data in {IGNORE_FILE}"))
    if not (root / IGNORE_FILE).is_file():
        out.append(Finding("info", "repo", f"no {IGNORE_FILE}: defaults apply (node_modules, .venv, .env* ...)"))
    return manifest, out
