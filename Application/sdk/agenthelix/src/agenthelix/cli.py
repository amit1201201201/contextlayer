"""`helix` command line."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__

LABEL = {"error": "ERROR", "warning": "WARN ", "info": "INFO "}


def cmd_validate(args: argparse.Namespace) -> int:
    from .validate import check

    root = Path(args.path).resolve()
    _, findings = check(root, env=args.env)
    print(f"helix validate  (env: {args.env})  {root}")
    for f in sorted(findings, key=lambda f: ["error", "warning", "info"].index(f.level)):
        print(f"  {LABEL[f.level]}  {f.where:<26} {f.message}")
        if f.fix:
            print(f"  {'':5}  {'':<26} fix: {f.fix}")
    errors = sum(f.level == "error" for f in findings)
    warnings = sum(f.level == "warning" for f in findings)
    if errors:
        verdict = "fix the errors before deploying"
    elif warnings:
        verdict = f"ready for {args.env.upper()}; the warnings will block PROD"
    else:
        verdict = "ready to deploy"
    print(f"Result: {errors} error(s), {warnings} warning(s) -> {verdict}")
    return 1 if errors else 0


def cmd_init(args: argparse.Namespace) -> int:
    from .init import init_repo, init_template

    root = Path(args.path).resolve()
    try:
        if args.template:
            for note in init_template(root, args.template, args.name):
                print(f"  {note}")
            print(f"Created {args.template} project in {root}")
        else:
            plan, written = init_repo(root, force=args.force)
            print(f"helix init  {root}  (from {plan.source})")
            for p in plan.parts:
                extra = "  ".join(f"{k}={v}" for k, v in p.fields.items() if k in ("route", "port", "context", "command"))
                print(f"  {p.kind[:-1] if p.kind != 'release' else 'release':<8} {p.name:<20} {p.path:<28} {extra}")
            for note in plan.notes:
                print(f"  note: {note}")
            print("Wrote: " + ", ".join(written))
    except (FileExistsError, ValueError) as exc:
        print(f"helix init: {exc}", file=sys.stderr)
        return 1
    print()
    return cmd_validate(argparse.Namespace(path=str(root), env="uat"))


def cmd_dockerfile(args: argparse.Namespace) -> int:
    from .dockerfile import NoTemplate, render, resolve
    from .spec import SpecError, load

    root = Path(args.path).resolve()
    try:
        manifest = load(root)
        _, part = resolve(manifest, args.name)
        own = root / part.path / (part.dockerfile or "Dockerfile")
        if own.is_file():
            print(f"'{args.name}' builds with its own Dockerfile: {own.relative_to(root).as_posix()}")
            return 0
        text = render(root, manifest, args.name)
    except (SpecError, KeyError, NoTemplate) as exc:
        print(f"helix dockerfile: {exc}", file=sys.stderr)
        return 1
    if args.write:
        own.write_text(text, encoding="utf-8")
        print(f"Wrote {own.relative_to(root).as_posix()}: it is now yours to edit, and AgentHelix will use it.")
    else:
        print(text, end="")
    return 0


def cmd_dev(args: argparse.Namespace) -> int:
    from .dev import run_containers, run_native
    from .spec import SpecError

    root = Path(args.path).resolve()
    try:
        return (run_containers if args.containers else run_native)(root, args.port)
    except SpecError as exc:
        print(f"helix dev: {exc}", file=sys.stderr)
        return 1


def cmd_test(args: argparse.Namespace) -> int:
    from .contract import run
    from .spec import SpecError

    print(f"helix test: starting {Path(args.path).resolve().name} on this machine and checking the deployment contract")
    try:
        return run(Path(args.path), args.port)
    except SpecError as exc:
        print(f"helix test: {exc}", file=sys.stderr)
        return 1


def cmd_schema(args: argparse.Namespace) -> int:
    from .spec import json_schema

    print(json.dumps(json_schema(), indent=2))
    return 0


# ----------------------------------------------------------------------------- platform commands
def _target(args: argparse.Namespace):
    """The signed-in client and the app named by --app or by ./helix.yaml."""
    from .client import ApiError, Client
    from .spec import load

    name = args.app or load(Path(".").resolve()).name
    client = Client()
    app = client.find_app(name, getattr(args, "org", None))
    if app is None:
        raise ApiError(404, f"'{name}' has not been deployed yet: run `helix deploy` first")
    return client, app


def _platform(fn):
    """Run a platform command, turning API and manifest problems into one readable line."""
    def run(args: argparse.Namespace) -> int:
        from .client import ApiError
        from .spec import SpecError

        try:
            return fn(args)
        except (ApiError, SpecError) as exc:
            print(f"helix {args.command}: {exc}", file=sys.stderr)
            return 1
    return run


@_platform
def cmd_login(args: argparse.Namespace) -> int:
    import getpass

    from .client import login

    # One address in the cloud: the frontend's nginx serves Agent Fabric (/api) and the sign-in (/platform) together.
    args.platform = args.platform or args.url or "http://localhost:8007"
    args.url = args.url or "http://localhost:7860"

    if args.device:
        import os

        from .client import device_login

        tenant = args.tenant or os.environ.get("HELIX_ENTRA_TENANT_ID", "")
        client_id = args.client_id or os.environ.get("HELIX_ENTRA_CLIENT_ID", "")
        if not (tenant and client_id):
            print("helix login --device: give --tenant and --client-id (or HELIX_ENTRA_TENANT_ID / "
                  "HELIX_ENTRA_CLIENT_ID): the platform's Entra app, with public client flows allowed",
                  file=sys.stderr)
            return 1
        creds = device_login(args.url, args.platform, tenant, client_id)
        print(f"Signed in as {creds['email'] or 'you'} to {creds['api']}")
        return 0
    email = args.email or input("Email: ").strip()
    creds = login(args.url, args.platform, email, getpass.getpass("Password: "))
    print(f"Signed in as {email} to {creds['api']}")
    return 0


def cmd_upgrade(args: argparse.Namespace) -> int:
    """Install the newest helix CLI and SDK from the platform, signed in as you."""
    import shutil
    import subprocess

    from .client import index_url

    import importlib.util

    url = index_url()
    if importlib.util.find_spec("pip") is None and shutil.which("uv"):   # helix lives in a uv tool environment
        cmd = ["uv", "tool", "install", "agenthelix", "--force", "--index-url", url]
    else:                                                               # the venv (or Python) helix runs from
        cmd = [sys.executable, "-m", "pip", "install", "--upgrade", "agenthelix", "--index-url", url]
    print(" ".join(cmd[:-1]) + " <your Agent Helix sign-in>")   # never print the token
    return subprocess.call(cmd)


@_platform
def cmd_deploy(args: argparse.Namespace) -> int:
    import time

    from .client import ApiError, Client, choose_project, pack
    from .validate import check

    root = Path(args.path).resolve()
    manifest, findings = check(root, env=args.env)
    errors = [f for f in findings if f.level == "error"]
    if errors:
        for f in errors:
            print(f"  ERROR  {f.where:<26} {f.message}")
        print("Fix these first; `helix validate` shows how.")
        return 1
    client = Client()
    app = client.find_app(manifest.name, args.org)
    if app is None:  # every app belongs to a project (decision D12)
        project = choose_project(client.call("GET", "/projects/"), args.project)
        app = client.call("POST", "/apps", {"name": manifest.name, "org_id": args.org, "project_id": project["id"]})
        print(f"Created app '{manifest.name}' in project '{project['name']}'")
    elif not app.get("project_id"):  # created before every app had a project
        if args.project:
            project = choose_project(client.call("GET", "/projects/"), args.project)
            client.call("PATCH", f"/apps/{app['id']}", {"project_id": project["id"]})
            print(f"Moved app '{manifest.name}' into project '{project['name']}'")
        else:
            print("note: this app isn't in a project yet. Add --project <name>, or move it from a project's "
                  "Coded Apps tab in Agent Fabric")
    archive = pack(root)
    _bind_uses(client, app, manifest.uses)
    version = client.call("POST", f"/apps/{app['id']}/versions", data=archive, content_type="application/gzip")
    print(f"Uploaded v{version['number']}  ({len(archive) / 1024:.0f} KB, sha256 {version['sha256'][:12]})")
    if args.upload_only:
        return 0
    dep = client.call("POST", f"/apps/{app['id']}/deployments", {"environment": args.env, "version": version["number"]})
    print(f"Deploying v{dep['version']} to {args.env.upper()}  (Ctrl+C stops watching; the deploy carries on)")
    after, hiccups = 0, 0
    while True:
        try:
            state = client.call("GET", f"/apps/{app['id']}/deployments/{dep['id']}?after={after}")
            hiccups = 0
        except ApiError as exc:   # a brief platform hiccup must not look like a failed deploy: it carries on
            hiccups += 1
            if hiccups > 5 or exc.status not in (403, 429, 500, 502, 503, 504):
                print(f"\nLost contact while watching ({exc}); the deploy carries on: `helix status` shows it.",
                      file=sys.stderr)
                return 1
            time.sleep(5)
            continue
        for line in state["events"]:
            print(line, flush=True)
        after = state["next"]
        if state["status"] != "deploying":
            break
        time.sleep(2)
    if state["status"] == "running":
        print(f"\nLive: {state['url']}" if state["url"] else "\nDeployed (no public route).")
        return 0
    print(f"\nDeploy failed: {state['detail']}", file=sys.stderr)
    return 1


@_platform
def cmd_status(args: argparse.Namespace) -> int:
    client, app = _target(args)
    info = client.call("GET", f"/apps/{app['id']}")
    print(f"{info['name']}  (org {info['org_id']})")
    latest, live = {}, {}
    for d in info["deployments"]:  # newest first
        latest.setdefault(d["environment"], d)
        if d["status"] in ("running", "paused"):
            live.setdefault(d["environment"], d)
    for env, last in latest.items():
        now = live.get(env)
        state = "stopped" if now and now["status"] == "paused" else "live"
        print(f"  {env.upper():<5} " + (f"v{now['version']} {state}  {now['url'] or ''}" if now else "nothing live"))
        if last is not now:  # a newer attempt that did not replace it
            print(f"        last deploy: v{last['version']} {last['status']}  {last['detail'] or ''}")
    for p in client.call("GET", f"/apps/{app['id']}/promotions")[:1]:
        print(f"  PROD request: v{p['version']} {p['status']}" + (f"  ({p['comments']})" if p["comments"] else ""))
    for v in info["versions"][:5]:
        print(f"  v{v['number']:<4} {v['status']:<9} {v['created_at'][:19]}  sha256 {v['sha256'][:12]}")
    return 0


@_platform
def cmd_promote(args: argparse.Namespace) -> int:
    """Ask for the version live in UAT to run in PROD; the approvers of agent promotion decide."""
    client, app = _target(args)
    emails = [e.strip() for e in args.access.split(",") if e.strip()] if args.access is not None else None
    r = client.call("POST", f"/apps/{app['id']}/promotions",
                    {"version": args.version, "justification": args.note, "emails": emails})
    print(f"Sent v{r['version']} for PROD approval to {r['approver']}. It deploys to PROD once approved in "
          "Agent Fabric (Review & Approval); `helix status` shows where it is.")
    return 0


@_platform
def cmd_rollback(args: argparse.Namespace) -> int:
    """Back to a version that already ran in the environment: no rebuild, and in PROD no new approval."""
    client, app = _target(args)
    body = {"environment": args.env, "version": args.version}
    r = client.call("POST", f"/apps/{app['id']}/rollback", body)
    print(f"Rolling {args.env.upper()} back from v{r['from']} to v{r['version']}; `helix status` shows when it is live.")
    return 0


@_platform
def cmd_stop_start(args: argparse.Namespace) -> int:
    client, app = _target(args)
    r = client.call("POST", f"/apps/{app['id']}/environments/{args.env}/{args.command}")
    print(f"{app['name']} {'stopped' if args.command == 'stop' else 'started'} in {args.env.upper()} "
          f"({', '.join(r['parts']) or 'nothing to change'})")
    return 0


@_platform
def cmd_delete(args: argparse.Namespace) -> int:
    """Remove the app from Azure everywhere; the name must be typed to confirm."""
    from urllib.parse import quote

    client, app = _target(args)
    if args.confirm != app["name"]:
        print(f"helix delete: this removes '{app['name']}' from every environment. Confirm with: "
              f"helix delete --app {app['name']} --confirm {app['name']}", file=sys.stderr)
        return 1
    r = client.call("DELETE", f"/apps/{app['id']}?confirm={quote(args.confirm)}")
    print(f"Deleted {r['deleted']}. Removed:")
    for item in r["removed"]:
        print(f"  {item}")
    return 0


@_platform
def cmd_activity(args: argparse.Namespace) -> int:
    client, app = _target(args)
    for a in client.call("GET", f"/apps/{app['id']}/audit?limit={args.limit}"):
        where = f"{(a['environment'] or '').upper():<5} " + (f"v{a['version']:<3}" if a["version"] else "    ")
        print(f"  {a['at'][:19].replace('T', ' ')}  {a['action']:<20} {where} {a['by'] or '':<28} {a['message'] or ''}")
    return 0


@_platform
def cmd_jobs(args: argparse.Namespace) -> int:
    client, app = _target(args)
    jobs = client.call("GET", f"/apps/{app['id']}/jobs?environment={args.env}")
    if not jobs:
        print(f"No jobs in {args.env.upper()}.")
    for job in jobs:
        print(f"  {job['name']:<20} {job['trigger']:<10} {job['detail']}")
        for run in job["runs"]:
            print(f"      {(run['started_at'] or '')[:19].replace('T', ' ')}  {run['status']:<10} {run['name']}")
    return 0


@_platform
def cmd_run(args: argparse.Namespace) -> int:
    client, app = _target(args)
    r = client.call("POST", f"/apps/{app['id']}/jobs/{args.job}/run?environment={args.env}")
    print(f"Started {r['job']} in {r['environment'].upper()} ({r['execution']}); `helix jobs` shows how it went.")
    return 0


@_platform
def cmd_secrets(args: argparse.Namespace) -> int:
    import getpass

    client, app = _target(args)
    base = f"/apps/{app['id']}/secrets"
    if args.action == "list":
        for s in client.call("GET", f"{base}?environment={args.env}"):
            print(f"  {s['name']:<40} updated {s['updated_at'][:19]}")
        return 0
    if not args.name:
        print(f"helix secrets {args.action}: name the secret", file=sys.stderr)
        return 1
    if args.action == "delete":
        client.call("DELETE", f"{base}/{args.env}/{args.name}")
        print(f"Deleted {args.name} from {args.env.upper()}")
        return 0
    # Never from the command line, where it would land in shell history.
    value = getpass.getpass(f"Value for {args.name}: ") if sys.stdin.isatty() else sys.stdin.read().rstrip("\n")
    result = client.call("PUT", f"{base}/{args.env}/{args.name}", {"value": value})
    print(f"Set {args.name} for {args.env.upper()}. {result['note']}")
    return 0


@_platform
def cmd_access(args: argparse.Namespace) -> int:
    client, app = _target(args)
    base = f"/apps/{app['id']}/access"
    if args.action == "list":
        for a in client.call("GET", f"{base}?environment={args.env}"):
            print(f"  {a['email']}")
        return 0
    if not args.email:
        print(f"helix access {args.action}: give an email", file=sys.stderr)
        return 1
    if args.action == "add":
        r = client.call("PUT", f"{base}/{args.env}", {"email": args.email})
        print(f"{r['email']} can sign in to {args.env.upper()} ({r['status']})")
    else:
        r = client.call("DELETE", f"{base}/{args.env}/{args.email}")
        print(f"{r['removed']} removed from {args.env.upper()} ({r['status']})")
    return 0


BIND_KINDS = {"mcp": ("mcp", "mcp", "tools"), "context-product": ("context_product", "context_products", "scopes"),
              "connector": ("connector", "connectors", "mode"),
              "knowledge-base": ("vector_db", "knowledge_bases", "embedding"), "graph": ("graph", "graphs", "embedding"),
              "agent": ("agent", "agents", None)}
LIST_FIELDS = {"tools", "scopes"}


def _csv(value: str | None) -> list[str]:
    return [v.strip() for v in (value or "").split(",") if v.strip()]


def _write_uses(root: Path, section: str, name: str, entry: dict | None) -> bool:
    """Update one entry of helix.yaml's `uses:` block (None removes it), leaving the rest of the file as written."""
    import re

    import yaml

    path = root / "helix.yaml"
    if not path.is_file():
        return False
    text = path.read_text(encoding="utf-8")
    uses = (yaml.safe_load(text) or {}).get("uses") or {}
    if entry is None:
        (uses.get(section) or {}).pop(name, None)
    else:
        uses.setdefault(section, {})[name] = entry
    uses = {k: v for k, v in uses.items() if v}
    block = yaml.safe_dump({"uses": uses}, sort_keys=False, allow_unicode=True) if uses else ""
    found = re.search(r"^uses:.*\n(?:(?:[ \t].*|#.*|)\n)*", text, re.M)
    if found:
        text = text[:found.start()] + block + text[found.end():]
    elif block:
        text = text.rstrip("\n") + "\n\n" + block
    path.write_text(text, encoding="utf-8")
    return True


def _bind_uses(client, app: dict, uses) -> None:
    """At deploy: bind what `uses:` asks for and is not bound yet (the server checks each one)."""
    wanted = ([("mcp", n, {"tools": u.tools}) for n, u in uses.mcp.items()]
              + [("context_product", n, {"scopes": u.scopes}) for n, u in uses.context_products.items()]
              + [("connector", n, {"mode": u.mode}) for n, u in uses.connectors.items()]
              + [("vector_db", n, {"embedding": u.embedding}) for n, u in uses.knowledge_bases.items()]
              + [("graph", n, {"embedding": u.embedding}) for n, u in uses.graphs.items()]
              + [("agent", n, {}) for n in uses.agents])
    if not wanted:
        return
    bound = {(b["kind"], b["name"]) for b in client.call("GET", f"/apps/{app['id']}/bindings") if b["stage"] == "uat"}
    for kind, name, config in wanted:
        if (kind, name) not in bound:
            client.call("POST", f"/apps/{app['id']}/bindings", {"kind": kind, "name": name, **config})
            print(f"  bound {kind.replace('_', '-')} {name}")


@_platform
def cmd_bind(args: argparse.Namespace) -> int:
    from .client import ApiError

    kind, section, field = BIND_KINDS[args.kind]
    value = getattr(args, field, None) if field else None
    entry = {} if field is None else {field: _csv(value) if field in LIST_FIELDS else value or (
        "read" if field == "mode" else None)}
    try:
        client, app = _target(args)
    except ApiError as exc:
        if exc.status != 404 or not _write_uses(Path("."), section, args.name, entry):
            raise
        print(f"added {args.kind} {args.name} to helix.yaml; it is bound at the first `helix deploy`")
        return 0
    b = client.call("POST", f"/apps/{app['id']}/bindings", {"kind": kind, "name": args.name, **entry})
    _write_uses(Path("."), section, b["name"],
                {} if field is None else {field: b.get(field) or ([] if field in LIST_FIELDS else None)})
    pinned = f", version {b['pinned_version']}" if b.get("pinned_version") else ""
    print(f"bound {args.kind} {b['name']} for local, DEV and UAT{pinned}; PROD gets it with the next approved "
          f"promotion")
    return 0


@_platform
def cmd_unbind(args: argparse.Namespace) -> int:
    kind, section, _ = BIND_KINDS[args.kind]
    client, app = _target(args)
    stage = "prod" if args.prod else "uat"
    row = next((b for b in client.call("GET", f"/apps/{app['id']}/bindings")
                if b["kind"] == kind and b["stage"] == stage and args.name in (b["name"], b["resource_id"])), None)
    if row is None:
        print(f"helix unbind: no {stage.upper()} binding to {args.kind} {args.name}", file=sys.stderr)
        return 1
    client.call("DELETE", f"/apps/{app['id']}/bindings/{row['id']}")
    if stage == "uat":
        _write_uses(Path("."), section, row["name"], None)
    print(f"unbound {args.kind} {row['name']} in {stage.upper()}: its next call is refused")
    return 0


@_platform
def cmd_bindings(args: argparse.Namespace) -> int:
    client, app = _target(args)
    rows = client.call("GET", f"/apps/{app['id']}/bindings")
    if not rows:
        print("nothing bound: `helix bind mcp <server>` or `helix bind context-product <name>`")
    for b in rows:
        detail = b.get("tools") or b.get("scopes") or [x for x in (b.get("mode"), b.get("embedding")) if x]
        pinned = f"  version {b['pinned_version']}" if b.get("pinned_version") else ""
        print(f"  {b['stage'].upper():<5} {b['kind'].replace('_', '-'):<16} {b['name']:<32} "
              f"{', '.join(detail) or 'all'}{pinned}")
    return 0


@_platform
def cmd_policy(args: argparse.Namespace) -> int:
    client, app = _target(args)
    query = f"?environment={args.env}" + (f"&project={args.project}" if args.project else "")
    out = client.call("GET", f"/apps/{app['id']}/policy{query}")
    print(f"{app['name']} in {args.env.upper()}" + (f", as if in project {args.project}" if args.project else ""))
    for key in ("models", "embeddings", "guardrails"):
        print(f"  {key:<16} {', '.join(out[key]) or 'none'}")
    for b in out["bindings"]:
        verdict = "allowed" if b["allowed"] else f"refused: {b['reason']}"
        print(f"  {b['kind'].replace('_', '-'):<16} {b['name']:<32} {verdict}")
    if promotion := out.get("promotion"):
        if promotion["allowed"]:
            approver = "a super admin" if promotion["needs_super_admin"] else "an admin over the app"
            print(f"  next promotion: passes; {approver} approves it")
        else:
            print("  next promotion: refused")
            for error in promotion["errors"]:
                print(f"    {error}")
    return 0


@_platform
def cmd_keys(args: argparse.Namespace) -> int:
    client, app = _target(args)
    out = client.call("POST", f"/apps/{app['id']}/keys/{args.env}/rotate")
    restarted = ", ".join(out["restarted"]) or "nothing running"
    print(f"rotated the {args.env.upper()} key: the old one no longer works; restarted: {restarted}")
    return 0


CATALOG = {  # kind -> the Agent Fabric list that page shows you, already filtered to what you may use
    "models": "/models/registry/?model_type=llm",
    "embeddings": "/models/registry/?model_type=embedding",
    "guardrails": "/guardrails-catalogue",
    "connectors": "/connector-catalogue",
    "knowledge-bases": "/vector-db-catalogue?environment=uat",
    "graphs": "/vector-db-catalogue?environment=uat&kind=graph",
}


@_platform
def cmd_catalog(args: argparse.Namespace) -> int:
    from .client import Client

    rows = Client().call("GET", CATALOG[args.kind])
    if not rows:
        print(f"no {args.kind} you may use")
        return 0
    for r in rows:
        name = r.get("display_name") or r.get("name")
        envs = "/".join(e.upper() for e in r.get("environments") or [r.get("environment") or "uat"])
        scope = (r.get("visibility_scope") or r.get("visibility") or "").lower()
        note = "  (private: yours only, not usable by apps)" if scope == "private" else ""
        print(f"  {name:<40} {r.get('provider') or r.get('framework') or '':<16} {envs}{note}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="helix", description="Agent Helix: deploy coded agents and apps.")
    parser.add_argument("--version", action="version", version=f"helix {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("validate", help="check helix.yaml and the repo against the platform rules")
    p.add_argument("path", nargs="?", default=".", help="repo root (default: current folder)")
    p.add_argument("--env", choices=["dev", "uat", "prod"], default="uat",
                   help="prod turns rule warnings into errors")
    p.set_defaults(func=cmd_validate)

    p = sub.add_parser("init", help="write helix.yaml for this repo, or start a new project from a template")
    p.add_argument("path", nargs="?", default=".", help="repo root, or the new project's folder with --template")
    p.add_argument("--template", choices=["python-api", "web-api", "langgraph-agent", "rag-app"],
                   help="start a new project from a template")
    p.add_argument("--name", help="app name for --template (default: folder name)")
    p.add_argument("--force", action="store_true", help="replace an existing helix.yaml")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("dockerfile", help="show the Dockerfile AgentHelix builds a part with")
    p.add_argument("name", help="service, job or release step name")
    p.add_argument("path", nargs="?", default=".", help="repo root")
    p.add_argument("--write", action="store_true", help="write it into the part's folder to customise")
    p.set_defaults(func=cmd_dockerfile)

    p = sub.add_parser("dev", help="run the whole app locally on one URL")
    p.add_argument("path", nargs="?", default=".", help="repo root")
    p.add_argument("--port", type=int, default=8080, help="local URL port (default 8080)")
    p.add_argument("--containers", action="store_true",
                   help="build and run the exact platform images with Docker instead of dev commands")
    p.set_defaults(func=cmd_dev)

    p = sub.add_parser("test", help="run the app locally and check the deployment contract (health, agent, evals)")
    p.add_argument("path", nargs="?", default=".", help="repo root")
    p.add_argument("--port", type=int, default=8090, help="router port for the run (default 8090)")
    p.set_defaults(func=cmd_test)

    p = sub.add_parser("bind", help="let the app use an MCP server or a context product "
                                    "(local, DEV, UAT; PROD on promotion)")
    p.add_argument("kind", choices=list(BIND_KINDS))
    p.add_argument("name", help="the server's or product's name, as `helix catalog` shows it")
    p.add_argument("--tools", help="mcp: comma-separated tools the app may call (default: every tool)")
    p.add_argument("--scopes", help="context-product: comma-separated grant scopes (default: answer:read,search:read)")
    p.add_argument("--mode", choices=["read", "write"], help="connector: write allows DML and Outlook send")
    p.add_argument("--embedding", help="knowledge-base/graph: the embedding model it was built with")
    p.add_argument("--app", help="app name (default: from ./helix.yaml)")
    p.set_defaults(func=cmd_bind)

    p = sub.add_parser("unbind", help="stop the app using an MCP server or a context product")
    p.add_argument("kind", choices=list(BIND_KINDS))
    p.add_argument("name")
    p.add_argument("--prod", action="store_true", help="remove the PROD binding (department admin or super admin)")
    p.add_argument("--app", help="app name (default: from ./helix.yaml)")
    p.set_defaults(func=cmd_unbind)

    p = sub.add_parser("policy", help="what the app may use in a stage, and why anything would be refused")
    p.add_argument("--env", choices=["dev", "uat", "prod"], default="uat")
    p.add_argument("--project", help="simulate the app in this project (its id) before moving it")
    p.add_argument("--app", help="app name (default: from ./helix.yaml)")
    p.set_defaults(func=cmd_policy)

    p = sub.add_parser("keys", help="rotate the app's platform key for an environment")
    p.add_argument("action", choices=["rotate"])
    p.add_argument("--env", choices=["dev", "uat", "prod"], required=True)
    p.add_argument("--app", help="app name (default: from ./helix.yaml)")
    p.set_defaults(func=cmd_keys)

    p = sub.add_parser("bindings", help="what the app is bound to, per stage")
    p.add_argument("--app", help="app name (default: from ./helix.yaml)")
    p.set_defaults(func=cmd_bindings)

    p = sub.add_parser("catalog", help="the models, embeddings or guardrails you may use (and in which stages)")
    p.add_argument("kind", nargs="?", choices=list(CATALOG), default="models")
    p.set_defaults(func=cmd_catalog)

    p = sub.add_parser("auth", aliases=["login"], help="sign in with your Agent Helix account")
    p.add_argument("--url", help="the platform's address (default: http://localhost:7860)")
    p.add_argument("--platform", help="the sign-in (control plane) address, when it is not --url's "
                                      "(default: --url, else http://localhost:8007)")
    p.add_argument("--email")
    p.add_argument("--device", action="store_true", help="sign in with a browser on any device (Entra device code)")
    p.add_argument("--tenant", help="--device: the Entra tenant (default: HELIX_ENTRA_TENANT_ID)")
    p.add_argument("--client-id", help="--device: the platform's Entra app id (default: HELIX_ENTRA_CLIENT_ID)")
    p.set_defaults(func=cmd_login)

    p = sub.add_parser("upgrade", help="install the newest helix CLI and SDK from the platform")
    p.set_defaults(func=cmd_upgrade)

    p = sub.add_parser("deploy", help="upload this repo, build it and deploy it")
    p.add_argument("path", nargs="?", default=".", help="repo root")
    p.add_argument("--env", choices=["dev", "uat"], default="uat", help="PROD goes through `helix promote`")
    p.add_argument("--org", help="organisation id, when you belong to several")
    p.add_argument("--project", help="project for a new app (name or id); not needed when you have only one")
    p.add_argument("--upload-only", action="store_true", help="create the version without building or deploying")
    p.set_defaults(func=cmd_deploy)

    p = sub.add_parser("status", help="versions and what runs where")
    p.add_argument("--app", help="app name (default: from ./helix.yaml)")
    p.add_argument("--org")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("promote", help="ask for the version live in UAT to run in PROD (needs approval)")
    p.add_argument("--version", type=int, help="the version to promote (default: the one live in UAT)")
    p.add_argument("--note", help="why: shown to the approver")
    p.add_argument("--access", help="comma-separated emails who may open it in PROD (default: the UAT list)")
    p.add_argument("--app", help="app name (default: from ./helix.yaml)")
    p.add_argument("--org")
    p.set_defaults(func=cmd_promote)

    p = sub.add_parser("rollback", help="go back to a version that already ran in an environment (no rebuild)")
    p.add_argument("--env", choices=["dev", "uat", "prod"], default="uat")
    p.add_argument("--version", type=int, help="default: the version that ran before the current one")
    p.add_argument("--app", help="app name (default: from ./helix.yaml)")
    p.add_argument("--org")
    p.set_defaults(func=cmd_rollback)

    for name, text in (("stop", "stop everything the app runs in an environment (it keeps its version and URL)"),
                       ("start", "start a stopped environment again")):
        p = sub.add_parser(name, help=text)
        p.add_argument("--env", choices=["dev", "uat", "prod"], default="uat")
        p.add_argument("--app", help="app name (default: from ./helix.yaml)")
        p.add_argument("--org")
        p.set_defaults(func=cmd_stop_start)

    p = sub.add_parser("delete", help="remove the app from Azure in every environment (keeps its audit trail)")
    p.add_argument("--confirm", default="", help="the app's name, to confirm")
    p.add_argument("--app", help="app name (default: from ./helix.yaml)")
    p.add_argument("--org")
    p.set_defaults(func=cmd_delete)

    p = sub.add_parser("activity", help="the app's audit trail: who did what, and when")
    p.add_argument("--limit", type=int, default=30)
    p.add_argument("--app", help="app name (default: from ./helix.yaml)")
    p.add_argument("--org")
    p.set_defaults(func=cmd_activity)

    p = sub.add_parser("jobs", help="the app's jobs: when each runs, and its last runs")
    p.add_argument("--env", choices=["dev", "uat", "prod"], default="uat")
    p.add_argument("--app", help="app name (default: from ./helix.yaml)")
    p.add_argument("--org")
    p.set_defaults(func=cmd_jobs)

    p = sub.add_parser("run", help="run a job now, whatever its schedule or queue")
    p.add_argument("job", help="job name from helix.yaml")
    p.add_argument("--env", choices=["dev", "uat", "prod"], default="uat")
    p.add_argument("--app", help="app name (default: from ./helix.yaml)")
    p.add_argument("--org")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("secrets", help="set, list or delete the app's secrets (stored in Key Vault)")
    p.add_argument("action", choices=["list", "set", "delete"])
    p.add_argument("name", nargs="?")
    p.add_argument("--env", choices=["dev", "uat", "prod"], default="uat")
    p.add_argument("--app", help="app name (default: from ./helix.yaml)")
    p.add_argument("--org")
    p.set_defaults(func=cmd_secrets)

    p = sub.add_parser("access", help="who may sign in to the app")
    p.add_argument("action", choices=["list", "add", "remove"])
    p.add_argument("email", nargs="?")
    p.add_argument("--env", choices=["dev", "uat", "prod"], default="uat")
    p.add_argument("--app", help="app name (default: from ./helix.yaml)")
    p.add_argument("--org")
    p.set_defaults(func=cmd_access)

    p = sub.add_parser("schema", help="print the JSON schema of helix.yaml (for editor autocomplete)")
    p.set_defaults(func=cmd_schema)
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):  # Windows consoles default to cp1252
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
