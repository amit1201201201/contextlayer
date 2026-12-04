"""Deploy the whole Agent Helix product to Azure Container Apps. Never prints a secret.

    plan                    what gets created and what it costs; changes nothing
    infra   --confirm       identities and roles, the Helix file share, Postgres           (PAID: Postgres)
    db      --confirm       copy the laptop database into the cloud Postgres
    secrets                 the cloud signing key; secrets found in .env files go to Key Vault
    render  [name ...]      every app's settings, as deployed (secrets shown as Key Vault references)
    build   [name ...]      build images in the registry                                    (PAID: build time)
    apps    --confirm       every container app and the Helix migrate job                   (PAID: containers)
    status                  what runs, and the public address
    pause | resume          scale everything to zero and stop Postgres / bring it all back
    teardown --confirm      delete everything this created

Run from the repo root:
    uv run --no-project --with azure-identity --with azure-keyvault-secrets --with python-dotenv --with cryptography \
        python Manifest-ACA/deploy.py <command>
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import re
import secrets as pysecrets
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from urllib.parse import unquote, urlsplit

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
CAT = json.loads((HERE / "apps.json").read_text(encoding="utf-8"))
RG = CAT["resourceGroup"]
STATE = HERE / ".state.json"          # gitignored: image tags of the last build, replica counts before a pause
LOGS = HERE / ".logs"                 # gitignored: build logs
PG_BIN = Path(r"C:\Program Files\PostgreSQL\18\bin")
PG_ADMIN = "helixadmin"
PG_ADMIN_SECRET = "agenthelix-cloud-postgres-admin-password"
SIGNING_SECRET = "agenthelix-cloud-platform-signing-key"
LOCAL_DB_SECRET = "agenthelix-shared-postgres-url"       # what the laptop's services read
IDENTITIES = {"platform": "id-agenthelix-platform", "agentfabric": "id-agenthelix-agentfabric"}

LOCAL = re.compile(r"localhost|127\.0\.0\.1|^[A-Za-z]:[\\/]")
SECRETISH = re.compile(r"(KEY|SECRET|PASSWORD|PASSWD|TOKEN|CONNECTION_STRING|_PAT$|_SAS|CREDENTIAL)", re.I)
NOT_SECRET = re.compile(r"(_SECRET_NAME$|KEY_VAULT|_FILE$|ENTRA_OBJECT_ID$|_ENABLED$|^USE_|SCOPE$|_TTL|EXPIRE|"
                        r"TOKEN_AUDIENCE|_HEADER$|_PREFIX$|_SECONDS$|_ALGORITHM$|_MINUTES$|_DAYS$)", re.I)


# ----------------------------------------------------------------------------- helpers
def az(*args: str, cwd: Path | None = None, check: bool = True) -> str:
    r = subprocess.run([shutil.which("az") or "az", *args], capture_output=True, text=True, cwd=cwd)
    if check and r.returncode:
        raise SystemExit(f"az {' '.join(args[:4])} ... failed:\n{r.stderr.strip()[-2000:]}")
    return r.stdout.strip()


def az_json(*args: str):
    out = az(*args, "-o", "json")
    return json.loads(out) if out else None


def state() -> dict:
    return json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}


def save_state(**changes) -> None:
    STATE.write_text(json.dumps(state() | changes, indent=2), encoding="utf-8", newline="\n")


def need_confirm(args) -> None:
    if not args.confirm:
        raise SystemExit("This step creates paid resources. Re-run with --confirm once the cost is agreed.")


def vault():
    from azure.identity import AzureCliCredential
    from azure.keyvault.secrets import SecretClient

    return SecretClient(f"https://{CAT['vault']}.vault.azure.net/", AzureCliCredential())


def secret_get(name: str) -> str | None:
    from azure.core.exceptions import ResourceNotFoundError

    try:
        return vault().get_secret(name).value
    except ResourceNotFoundError:
        return None


def secret_set(name: str, value: str) -> bool:
    """Write the secret if it differs from what the vault holds. True when written."""
    if secret_get(name) == value:
        return False
    vault().set_secret(name, value)
    return True


def apps() -> list[dict]:
    """The catalog with `from:` resolved (an entry inherits everything but its build from the named one)."""
    by, out = {}, []
    for raw in CAT["apps"]:
        a = dict(by[raw["from"]]) | {"ownBuild": False} if "from" in raw else {"ownBuild": "build" in raw}
        a = a | {k: v for k, v in raw.items() if k != "from"}
        if "from" in raw:
            a["build"] = by[raw["from"]]["build"]
        a.setdefault("kind", "app")
        by[a["name"]] = a
        out.append(a)
    return out


def public_url() -> str:
    domain = az("containerapp", "env", "show", "-n", CAT["environment"], "-g", RG, "--query", "properties.defaultDomain",
                "-o", "tsv")
    return f"https://{CAT['publicApp']}.{domain}"


def context() -> dict:
    ids = {}
    for key, name in IDENTITIES.items():
        got = az_json("identity", "show", "-n", name, "-g", RG, "--query", "{clientId:clientId, principalId:principalId}")
        ids[key] = got
    domain = az("containerapp", "env", "show", "-n", CAT["environment"], "-g", RG, "--query", "properties.defaultDomain",
                "-o", "tsv")
    return {"ids": ids, "tenant": az("account", "show", "--query", "tenantId", "-o", "tsv"),
            "public": f"https://{CAT['publicApp']}.{domain}"}


def env_file(a: dict) -> dict[str, str]:
    from dotenv import dotenv_values

    if not a.get("envFile"):
        return {}
    return {k: (v or "") for k, v in dotenv_values(REPO / a["envFile"]).items()}


def render(a: dict, ctx: dict, write_secrets: bool = False) -> tuple[dict, list[str]]:
    """The app's Container Apps spec: env from its .env file, made right for the cloud, plus apps.json's changes."""
    file_env = env_file(a)
    only = a.get("only")
    env = dict(file_env) if only is None else {k: file_env[k] for k in only if k in file_env}
    generic, notes = only is None, []
    ident = ctx["ids"][a["identity"]]

    def fill(v: str) -> str:
        for k, val in (("{publicUrl}", ctx["public"]), ("{tenantId}", ctx["tenant"]), ("{dbSecret}", CAT["dbSecret"]),
                       ("{clientId}", ident["clientId"]), ("{principalId}", ident["principalId"])):
            v = v.replace(k, val)
        return re.sub(r"\{file:([A-Za-z0-9_]+)\}", lambda m: file_env.get(m.group(1), ""), v)

    if generic:
        for k in list(env):
            v = env[k]
            if k.endswith("_HOST") and v in ("127.0.0.1", "localhost"):
                env[k] = "0.0.0.0"
            elif k.endswith("ENTRA_OBJECT_ID"):
                env[k] = "{principalId}"            # Redis signs this app's identity in, not the laptop user
            elif k.endswith("_DATABASE_URL_SECRET_NAME"):
                env[k] = "{dbSecret}"
            elif LOCAL.search(v):
                del env[k]
                notes.append(f"dropped {k}: it points at this laptop")
        env |= {"AZURE_CLIENT_ID": "{clientId}", "AZURE_TENANT_ID": "{tenantId}", "PGSSLMODE": "require",
                "PYTHONUNBUFFERED": "1"}
    for k in a.get("drop", []):
        env.pop(k, None)
    env |= a.get("set", {})

    out_env, out_secrets = [], []
    for k, v in env.items():
        v = fill(v)
        if generic and v and SECRETISH.search(k) and not NOT_SECRET.search(k):
            name = f"aca-{a['name']}-{k}".lower().replace("_", "-")
            if write_secrets and secret_set(name, v):
                notes.append(f"stored {k} in Key Vault as {name}")
            out_secrets.append({"name": name, "kvSecret": name})
            out_env.append({"name": k, "secretRef": name})
        else:
            out_env.append({"name": k, "value": v})
    for k, kv in a.get("secretEnv", {}).items():
        name = k.lower().replace("_", "-")
        out_env = [e for e in out_env if e["name"] != k]
        out_secrets.append({"name": name, "kvSecret": fill(kv)})
        out_env.append({"name": k, "secretRef": name})

    tag = state().get("tags", {}).get(a["build"]["image"], "latest")
    spec = {"kind": a["kind"], "name": a["name"], "image": f"{a['build']['image']}:{tag}", "port": a.get("port", 0),
            "external": a.get("external", False), "cpu": a["cpu"], "memory": a["memory"], "min": a.get("min", 1),
            "max": a.get("max", 1), "args": a.get("args", []), "env": out_env, "secrets": out_secrets,
            "identity": a["identity"], "helixVar": a.get("helixVar", False)}
    return spec, notes


def deploy(params: dict, phase: str) -> dict:
    with tempfile.TemporaryDirectory() as d:     # holds the Postgres password on infra; removed on exit
        p = Path(d) / "params.json"
        p.write_text(json.dumps({"$schema": "https://schema.management.azure.com/schemas/2019-04-01/deploymentParameters.json#",
                                 "contentVersion": "1.0.0.0", "parameters": {k: {"value": v} for k, v in params.items()}}),
                     encoding="utf-8")
        out = az("deployment", "group", "create", "-g", RG, "-n", f"agenthelix-{phase}-{int(time.time())}",
                 "-f", str(HERE / "main.bicep"), "-p", f"@{p}", "--query", "properties.outputs", "-o", "json")
    return json.loads(out or "{}")


def pg_env(url: str) -> dict:
    u = urlsplit(url.replace("postgresql+psycopg://", "postgresql://"))
    return os.environ | {"PGHOST": u.hostname, "PGPORT": str(u.port or 5432), "PGUSER": unquote(u.username or ""),
                         "PGPASSWORD": unquote(u.password or ""), "PGDATABASE": u.path.lstrip("/") or "postgres",
                         "PGSSLMODE": "require" if "azure.com" in (u.hostname or "") else "prefer"}


def psql(url: str, sql: str) -> list[str]:
    r = subprocess.run([str(PG_BIN / "psql.exe"), "-At", "-v", "ON_ERROR_STOP=1", "-c", sql], capture_output=True,
                       text=True, env=pg_env(url))
    if r.returncode:
        raise SystemExit(f"psql failed: {r.stderr.strip()[-800:]}")
    return [line for line in r.stdout.splitlines() if line]


# ----------------------------------------------------------------------------- commands
RATES_INR = {"vcpu_active": 0.000024, "vcpu_idle": 0.000003, "gib": 0.000003}   # USD per second, Central India
USD_INR = 95.2287                                                                # Azure's own rate in the price list


def cmd_plan(args) -> None:
    days = args.days
    secs = days * 24 * 3600
    print(f"Resource group {RG}, environment {CAT['environment']}, registry {CAT['registry']}, vault {CAT['vault']}\n")
    print(f"{'app':18} {'kind':4} {'cpu':>5} {'mem':>6} {'min':>3}  image")
    on_cpu = on_mem = 0.0
    for a in apps():
        print(f"{a['name']:18} {a['kind']:4} {a['cpu']:>5} {a['memory']:>6} {a.get('min', 1) if a['kind'] == 'app' else '-':>3}  "
              f"{a['build']['image']}{'' if a['ownBuild'] else ' (same image)'}")
        if a["kind"] == "app" and a.get("min", 1) > 0:
            on_cpu += float(a["cpu"])
            on_mem += float(a["memory"].rstrip("Gi"))
    low = (on_cpu * secs * RATES_INR["vcpu_idle"] + on_mem * secs * RATES_INR["gib"]) * USD_INR
    high = (on_cpu * secs * RATES_INR["vcpu_active"] + on_mem * secs * RATES_INR["gib"]) * USD_INR
    pg = (0.098 * 24 * days + 32 * 0.131 * days / 30) * USD_INR
    print(f"\nAlways on: {on_cpu:g} vCPU / {on_mem:g} GiB. For {days} days (list price):")
    print(f"  containers  INR {low:,.0f} (idle) to {high:,.0f} (busy all the time)")
    print(f"  Postgres    INR {pg:,.0f}  (B2s + 32 GB)")
    print("  builds      INR <= 300;  Helix file share, Key Vault, logs: about INR 10-50")


def cmd_infra(args) -> None:
    need_confirm(args)
    pw = secret_get(PG_ADMIN_SECRET)
    if not pw:
        pw = pysecrets.token_urlsafe(24) + "Aa9!"                 # Azure wants 3 of: upper, lower, digit, symbol
        secret_set(PG_ADMIN_SECRET, pw)
    ip = urllib.request.urlopen("https://api.ipify.org", timeout=20).read().decode().strip()
    print("Deploying identities, roles, the Helix file share and Postgres (several minutes) ...")
    af = env_file(next(a for a in apps() if a["name"] == "ah-agentfabric"))
    containers = sorted({af[k] for k in ("AZURE_STORAGE_CONTAINER_NAME", "AZURE_RELEASE_DOCUMENTS_CONTAINER_NAME") if af.get(k)})
    out = deploy({"deployApps": False, "deployDb": True, "pgAdminPassword": pw, "clientIp": ip,
                  "afBlobContainers": containers, "pgLocation": CAT.get("pgLocation", "centralindia")}, "infra")
    host = out["pgHost"]["value"]
    from urllib.parse import quote

    secret_set(CAT["dbSecret"], f"postgresql+psycopg://{PG_ADMIN}:{quote(pw, safe='')}@{host}:5432/agentcore?sslmode=require")
    save_state(pgHost=host, pgServer=host.split(".")[0], helixFiles=out["helixFilesAccount"]["value"])
    grant_graph(out["agentfabricIdentity"]["value"]["principalId"])
    print(f"Done. Postgres {host}; its URL is in Key Vault as {CAT['dbSecret']}. Identities:")
    for k, v in out.items():
        if k.endswith("Identity"):
            print(f"  {k}: client {v['value']['clientId']}")


GRAPH_APP = "00000003-0000-0000-c000-000000000000"
GRAPH_ROLES = ("Application.ReadWrite.OwnedBy", "User.Read.All")


def grant_graph(principal_id: str) -> None:
    """What Agent Fabric's coded-app deploys ask of Microsoft Graph, as narrow as Graph allows: edit ONLY the apps it
    owns (made owner of the coded-apps sign-in app, for each app's callback URL), and read users (`helix access add`).
    Idempotent; gone with the identity at teardown. Bicep cannot grant Graph app roles, hence here."""
    graph_sp = az_json("ad", "sp", "show", "--id", GRAPH_APP, "--query", "{id:id, roles:appRoles[].{v:value, id:id}}")
    have = {a["appRoleId"] for a in (az_json("rest", "--method", "get", "--url",
            f"https://graph.microsoft.com/v1.0/servicePrincipals/{principal_id}/appRoleAssignments") or {}).get("value", [])}
    for role in (r for r in graph_sp["roles"] if r["v"] in GRAPH_ROLES and r["id"] not in have):
        az("rest", "--method", "post", "--url", f"https://graph.microsoft.com/v1.0/servicePrincipals/{principal_id}/appRoleAssignments",
           "--headers", "Content-Type=application/json",
           "--body", json.dumps({"principalId": principal_id, "resourceId": graph_sp["id"], "appRoleId": role["id"]}))
    sso = env_file(next(a for a in apps() if a["name"] == "ah-agentfabric")).get("CODED_APPS_SSO_CLIENT_ID")
    if sso:
        az("ad", "app", "owner", "add", "--id", sso, "--owner-object-id", principal_id, check=False)
    print(f"  Graph: {', '.join(GRAPH_ROLES)}; owner of the coded-apps sign-in app")


def cmd_db(args) -> None:
    need_confirm(args)
    local, cloud = secret_get(LOCAL_DB_SECRET), secret_get(CAT["dbSecret"])
    if not (local and cloud):
        raise SystemExit("Run `infra` first: the cloud database URL is not in Key Vault yet.")
    bypass = psql(cloud, "SELECT rolbypassrls FROM pg_roles WHERE rolname = current_user")[0]
    forced = psql(local, "SELECT count(*) FROM pg_class WHERE relkind = 'r' AND relforcerowsecurity")[0]
    print(f"Cloud admin can bypass row security: {bypass == 't'}; tables that force row security: {forced}")
    if psql(cloud, "SELECT count(*) FROM pg_tables WHERE schemaname = 'public'")[0] != "0" and not args.replace:
        raise SystemExit("The cloud database already has tables. Re-run with --replace to drop and copy again.")
    if args.replace:
        psql(cloud, "DROP SCHEMA public CASCADE; CREATE SCHEMA public")
    for role in psql(local, "SELECT rolname FROM pg_roles WHERE rolname !~ '^(pg_|azure)' "
                            "AND rolname NOT IN ('postgres', 'evil_squatter') ORDER BY 1"):
        psql(cloud, f"DO $$BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role}') THEN "
                    f"CREATE ROLE \"{role}\" NOLOGIN; END IF; END$$")
    for setting in psql(local, "SELECT unnest(setconfig) FROM pg_db_role_setting WHERE setrole = 0 AND setdatabase = "
                               "(SELECT oid FROM pg_database WHERE datname = current_database())"):
        name, value = setting.split("=", 1)
        psql(cloud, f"ALTER DATABASE agentcore SET {name} = '{value}'")
        print(f"  database setting {name} copied")
    with tempfile.TemporaryDirectory() as d:
        dump = Path(d) / "agentcore.dump"
        print("Dumping the laptop database ...")
        r = subprocess.run([str(PG_BIN / "pg_dump.exe"), "-Fc", "--no-owner", "--no-privileges", "-f", str(dump)],
                           capture_output=True, text=True, env=pg_env(local))
        if r.returncode:
            raise SystemExit(f"pg_dump failed: {r.stderr.strip()[-800:]}")
        print(f"  {dump.stat().st_size / 1e6:.1f} MB. Restoring into the cloud (one transaction) ...")
        r = subprocess.run([str(PG_BIN / "pg_restore.exe"), "--no-owner", "--no-privileges", "--no-comments",
                            "--single-transaction", "--exit-on-error", "-d", "agentcore", str(dump)],
                           capture_output=True, text=True, env=pg_env(cloud))
        if r.returncode:
            raise SystemExit(f"pg_restore failed, nothing was kept:\n{r.stderr.strip()[-1500:]}")
    counts = "SELECT (SELECT count(*) FROM pg_tables WHERE schemaname = 'public') || ' tables, ' || " \
             "(SELECT count(*) FROM agentcore_user) || ' users, ' || (SELECT count(*) FROM agentcore_agent) || ' agents'"
    print(f"  laptop: {psql(local, counts)[0]}\n  cloud:  {psql(cloud, counts)[0]}")
    if bypass != "t" and forced != "0":
        print("\nThe cloud admin cannot bypass row security, and the laptop's services never met it (they run as the "
              "superuser). Run `db --mirror-laptop-rls --confirm` to let the table owner through, as on the laptop.")
    if args.mirror_laptop_rls:
        tables = psql(cloud, "SELECT quote_ident(relname) FROM pg_class WHERE relkind = 'r' AND relforcerowsecurity")
        for t in tables:
            psql(cloud, f"ALTER TABLE public.{t} NO FORCE ROW LEVEL SECURITY")
        print(f"  {len(tables)} tables now let their owner through, as the laptop's superuser is let through.")
    host = state().get("pgServer")
    if host:
        az("postgres", "flexible-server", "firewall-rule", "delete", "-g", RG, "-n", host, "--rule-name",
           "deploying-machine", "--yes", check=False)
        print("  this machine's firewall opening is closed again")


def cmd_secrets(args) -> None:
    if not secret_get(SIGNING_SECRET):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import rsa

        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption()).decode()
        secret_set(SIGNING_SECRET, pem)
        print(f"created the cloud signing key ({SIGNING_SECRET})")
    ctx = context()
    for a in apps():
        _, notes = render(a, ctx, write_secrets=True)
        for n in notes:
            if n.startswith("stored"):
                print(f"{a['name']}: {n}")
    print("secrets are in Key Vault")


def cmd_render(args) -> None:
    ctx = context()
    for a in apps():
        if args.names and a["name"] not in args.names:
            continue
        spec, notes = render(a, ctx)
        print(f"== {a['name']} ({spec['image']}, {spec['cpu']} vCPU / {spec['memory']}, min {spec['min']})")
        for e in spec["env"]:
            print(f"   {e['name']} = " + (f"<Key Vault: {next(s['kvSecret'] for s in spec['secrets'] if s['name'] == e['secretRef'])}>"
                                       if "secretRef" in e else e["value"][:110]))
        for n in notes:
            print(f"   # {n}")


def cmd_build(args) -> None:
    rev = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, cwd=REPO).stdout.strip()
    dirty = subprocess.run(["git", "status", "--porcelain", "--", "Application"], capture_output=True, text=True,
                           cwd=REPO).stdout.strip()
    tag = f"{rev}{'-wip' if dirty else ''}-{time.strftime('%m%d%H%M')}"
    LOGS.mkdir(exist_ok=True)
    targets = [a for a in apps() if a["ownBuild"] and (not args.names or a["name"] in args.names)]
    ctx = {"public": public_url()} if any(a["build"].get("args") for a in targets) else None

    def one(a: dict) -> tuple[str, bool, str]:
        b = a["build"]
        dockerfile = "Dockerfile.aca" if b.get("dockerfileExtra") else b["dockerfile"]
        cmd = ["acr", "build", "-r", CAT["registry"], "-t", f"{b['image']}:{tag}", "-f", dockerfile,
               "--platform", "linux/amd64", "--timeout", "3600"]
        file_env = env_file(a)
        for k, v in b.get("args", {}).items():
            v = re.sub(r"\{file:([A-Za-z0-9_]+)\}", lambda m: file_env.get(m.group(1), ""), v)
            cmd += ["--build-arg", f"{k}={v.replace('{publicUrl}', ctx['public'])}"]
        log = LOGS / f"build-{a['name']}.log"
        src = REPO / b["context"]
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as staged:   # Windows may still hold a file
            # az walks every file to apply .dockerignore, and a node_modules of a few hundred thousand files kept
            # the frontend upload "packing" for over twenty minutes. Copy the folder without what is never sent.
            if (src / "node_modules").exists() or b.get("vendor") or b.get("dockerfileExtra"):
                ctx_dir = Path(staged) / "ctx"
                shutil.copytree(src, ctx_dir, ignore=shutil.ignore_patterns(
                    "node_modules", ".git", ".venv", "__pycache__", ".env", "*.env", ".env.*", "*.pem"))
                # Code from elsewhere in the repo the image needs (e.g. the SDK Agent Fabric reads helix.yaml with),
                # and the lines that put it in place: the service's own Dockerfile is left as the pipeline knows it.
                for dest, origin in b.get("vendor", {}).items():
                    shutil.copytree(REPO / origin, ctx_dir / dest, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
                if b.get("dockerfileExtra"):
                    base = (ctx_dir / b["dockerfile"]).read_text(encoding="utf-8").rstrip("\n")
                    (ctx_dir / dockerfile).write_text(base + "\n\n" + "\n".join(b["dockerfileExtra"]) + "\n",
                                                      encoding="utf-8", newline="\n")
                src = ctx_dir
            # UTF-8: az crashed printing a non-ASCII build-log line through cp1252 and reported a good build as failed.
            r = subprocess.run([shutil.which("az") or "az", *cmd, "."], capture_output=True, text=True, cwd=src,
                               encoding="utf-8", errors="replace",
                               env=os.environ | {"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"})
        log.write_text(r.stdout + r.stderr, encoding="utf-8")
        ok = r.returncode == 0
        # az on Windows can crash printing the build log (cp1252) while the build goes on in Azure: then wait for the
        # registry to have the image (up to 30 minutes) instead of calling a running build a failure.
        for _ in range(0 if ok else 120):
            if az("acr", "repository", "show-tags", "-n", CAT["registry"], "--repository", b["image"],
                  "--query", f"[?@=='{tag}'] | [0]", "-o", "tsv", check=False):
                ok = True
                break
            time.sleep(15)
        return a["name"], ok, str(log)

    print(f"Building {len(targets)} image(s) as tag {tag} (in parallel, in Azure) ...")
    tags, failed = dict(state().get("tags", {})), []
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        for name, ok, log in pool.map(one, targets):
            print(f"  {'ok  ' if ok else 'FAIL'} {name}  ({log})")
            if ok:
                tags[next(a for a in targets if a["name"] == name)["build"]["image"]] = tag
            else:
                failed.append(name)
    save_state(tags=tags)
    if failed:
        raise SystemExit(f"{len(failed)} build(s) failed: {', '.join(failed)}")


def cmd_apps(args) -> None:
    need_confirm(args)
    ctx = context()
    missing = [a["name"] for a in apps() if a["build"]["image"] not in state().get("tags", {})]
    if missing:
        raise SystemExit(f"No image built yet for: {', '.join(missing)}. Run `build` first.")
    specs = [render(a, ctx)[0] for a in apps()]
    print(f"Deploying {len(specs)} apps and jobs ...")
    deploy({"deployApps": True, "deployDb": False, "apps": specs}, "apps")
    print(f"Done. {ctx['public']}")


def cmd_status(args) -> None:
    rows = az_json("containerapp", "list", "-g", RG, "--query",
                   "[].{name:name, state:properties.runningStatus, rev:properties.latestRevisionName, "
                   "fqdn:properties.configuration.ingress.fqdn, min:properties.template.scale.minReplicas}") or []
    ours = {a["name"] for a in apps()}
    for r in sorted((r for r in rows if r["name"] in ours), key=lambda r: r["name"]):
        print(f"  {r['name']:18} {str(r['state']):10} min {r['min']}  {r['fqdn'] or '(no ingress)'}")
    s = state()
    if s.get("pgServer"):
        pg = az("postgres", "flexible-server", "show", "-g", RG, "-n", s["pgServer"], "--query", "state", "-o", "tsv",
                check=False)
        print(f"  Postgres {s['pgServer']}: {pg or 'not found'}")
    print(f"  public: https://{CAT['publicApp']}.{az('containerapp', 'env', 'show', '-n', CAT['environment'], '-g', RG, '--query', 'properties.defaultDomain', '-o', 'tsv')}")


def cmd_pause(args) -> None:
    mins = {}
    for a in apps():
        if a["kind"] == "app":
            mins[a["name"]] = a.get("min", 1)
            az("containerapp", "update", "-n", a["name"], "-g", RG, "--min-replicas", "0", "--max-replicas", "0" if a.get("port", 0) == 0 else "1", check=False)
    save_state(pausedMins=mins)
    if state().get("pgServer"):
        az("postgres", "flexible-server", "stop", "-g", RG, "-n", state()["pgServer"], check=False)
    print("Paused: every app at zero replicas, Postgres stopped (Azure restarts a stopped server after 7 days).")


def cmd_resume(args) -> None:
    if state().get("pgServer"):
        az("postgres", "flexible-server", "start", "-g", RG, "-n", state()["pgServer"], check=False)
    for a in apps():
        if a["kind"] == "app":
            az("containerapp", "update", "-n", a["name"], "-g", RG, "--min-replicas", str(a.get("min", 1)),
               "--max-replicas", str(a.get("max", 1)), check=False)
    print("Resumed.")


def cmd_teardown(args) -> None:
    need_confirm(args)
    s = state()
    for a in apps():
        kind = "job" if a["kind"] == "job" else "containerapp"
        az(kind, "delete", "-n", a["name"], "-g", RG, "--yes", check=False)
        print(f"  deleted {a['name']}")
    az("containerapp", "env", "storage", "remove", "-n", CAT["environment"], "-g", RG, "--storage-name", "helix-var",
       "--yes", check=False)
    if s.get("pgServer"):
        az("postgres", "flexible-server", "delete", "-g", RG, "-n", s["pgServer"], "--yes", check=False)
        print(f"  deleted Postgres {s['pgServer']}")
    if s.get("helixFiles"):
        az("storage", "account", "delete", "-g", RG, "-n", s["helixFiles"], "--yes", check=False)
        print(f"  deleted storage {s['helixFiles']}")
    for name in IDENTITIES.values():
        pid = az("identity", "show", "-n", name, "-g", RG, "--query", "principalId", "-o", "tsv", check=False)
        if pid:
            for rid in az_json("role", "assignment", "list", "--assignee", pid, "--all", "--query", "[].id") or []:
                az("role", "assignment", "delete", "--ids", rid, check=False)
            az("rest", "--method", "delete", "--url",
               f"https://management.azure.com/subscriptions/{az('account', 'show', '--query', 'id', '-o', 'tsv')}"
               f"/resourceGroups/helix-agentcore/providers/Microsoft.Cache/redisEnterprise/helix-agentcore/databases/"
               f"default/accessPolicyAssignments/{pid}?api-version=2025-07-01", check=False)
            az("identity", "delete", "-n", name, "-g", RG, check=False)
            print(f"  deleted identity {name} and its access")
    for repo in {a["build"]["image"] for a in apps()}:
        az("acr", "repository", "delete", "-n", CAT["registry"], "--repository", repo, "--yes", check=False)
    kv = vault()
    for p in kv.list_properties_of_secrets():
        if p.name.startswith(("aca-ah-", "aca-agenthelix-", "agenthelix-cloud-")):
            kv.begin_delete_secret(p.name)
    save_state(tags={}, pgServer=None, pgHost=None, helixFiles=None)
    print("Torn down. The code and this folder stay; `infra`, `db`, `secrets`, `build`, `apps` bring it back.")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", choices=["plan", "infra", "db", "secrets", "render", "build", "apps", "status", "pause",
                                       "resume", "teardown"])
    p.add_argument("names", nargs="*")
    p.add_argument("--confirm", action="store_true", help="agree to the cost of a paid step")
    p.add_argument("--replace", action="store_true", help="db: drop the cloud copy and copy again")
    p.add_argument("--mirror-laptop-rls", action="store_true", help="db: let table owners through row security")
    p.add_argument("--days", type=int, default=8, help="plan: how many days to price")
    args = p.parse_args()
    globals()[f"cmd_{args.command}"](args)


if __name__ == "__main__":
    sys.exit(main())
