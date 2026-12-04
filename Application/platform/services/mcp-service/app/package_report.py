"""What this service has installed, for the platform console's Packages page.

THE SAME FILE IN EVERY PYTHON SERVICE (control plane, Helix core, the Agent Fabric sidecars, region-gateway); keep the
copies identical. It reads the service's own `pyproject.toml` (declared = "managed") and `uv.lock` (everything else it
pulls in = "transitive"), the same split the Agent Fabric backend has always reported, and sends it to
`POST /platform/v1/packages/report` with the service key.

Standard library only, and never fatal: a service must start even when the control plane is down, so reporting runs
on a background thread and logs a warning on failure.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import urllib.request
from pathlib import Path
from typing import Any

try:
    import tomllib
except ImportError:  # Python 3.10
    import toml as tomllib  # type: ignore[no-redef]

log = logging.getLogger(__name__)
_ENV = {"pyproject.toml": "PYPROJECT_PATH", "uv.lock": "UV_LOCK_PATH"}


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name.strip().lower())


def _load(path: Path) -> dict:
    return tomllib.loads(path.read_text(encoding="utf-8"))


def _find(filename: str, start: str) -> Path | None:
    if os.getenv(_ENV[filename]):
        return Path(os.environ[_ENV[filename]])
    for folder in [Path.cwd(), *Path(start).resolve().parents]:
        if (folder / filename).exists():
            return folder / filename
    return None


def collect(start: str = __file__) -> list[dict[str, Any]]:
    """[{name, version, version_spec, package_type, source, required_by, required_by_details}]"""
    pyproject, lock = _find("pyproject.toml", start), _find("uv.lock", start)
    if not pyproject or not lock:
        return []
    declared: dict[str, tuple[str, str | None]] = {}
    for dep in _load(pyproject).get("project", {}).get("dependencies", []):
        m = re.match(r"^([A-Za-z0-9_][A-Za-z0-9._-]*)(.*)", dep.split(";")[0].strip())
        if m:
            declared[_norm(m.group(1))] = (m.group(1).lower(), m.group(2).strip() or None)
    locked = {_norm(p["name"]): p for p in _load(lock).get("package", []) if p.get("name")}
    parents: dict[str, list[dict[str, str]]] = {}
    for p in locked.values():
        for d in p.get("dependencies", []):
            if d.get("name"):
                parents.setdefault(_norm(d["name"]), []).append({"name": p["name"], "version": str(p.get("version", "unknown"))})
    rows = [{"name": name, "version": str(locked.get(key, {}).get("version", "unknown")), "version_spec": spec,
             "package_type": "managed", "source": locked.get(key, {}).get("source")}
            for key, (name, spec) in declared.items()]
    for key, p in locked.items():
        source = p.get("source") or {}
        if key in declared or (isinstance(source, dict) and "editable" in source):
            continue
        rows.append({"name": p["name"], "version": str(p.get("version", "unknown")), "version_spec": None,
                     "package_type": "transitive", "source": source or None,
                     "required_by": [x["name"] for x in parents.get(key, [])] or None,
                     "required_by_details": parents.get(key) or None})
    return rows


def payload(app: str, service: str, start: str = __file__) -> dict[str, Any]:
    return {"app": app, "service_name": service, "packages": collect(start),
            "snapshot_id": os.getenv("PACKAGE_SNAPSHOT_ID") or None,
            "build_id": os.getenv("BUILD_BUILDID") or os.getenv("PACKAGE_BUILD_ID") or None,
            "commit_sha": os.getenv("BUILD_SOURCEVERSION") or os.getenv("PACKAGE_COMMIT_SHA") or None}


def report(app: str, service: str, start: str = __file__, base: str | None = None, key: str | None = None) -> None:
    """`base` / `key` when the service keeps them in its own settings; else the usual environment variables."""
    base = (base or next((os.environ[v] for v in ("PLATFORM_BASE_URL", "AGENTCORE_PLATFORM_BASE_URL",
                                                  "HELIX_PLATFORM_BASE_URL") if os.environ.get(v)), ""))
    base = base.rstrip("/").removesuffix("/platform/v1")
    key = (key or next((os.environ[v] for v in ("PLATFORM_SERVICE_KEY", "AGENTCORE_PLATFORM_SERVICE_KEY",
                                                 "HELIX_PLATFORM_SERVICE_KEY") if os.environ.get(v)), "")).strip()
    if not base or not key:
        log.info("package report skipped: no control plane URL or service key configured")
        return
    body = payload(app, service, start)
    if not body["packages"]:
        log.warning("package report skipped: no pyproject.toml / uv.lock found for %s", service)
        return
    req = urllib.request.Request(f"{base}/platform/v1/packages/report", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "X-Service-Key": key}, method="POST")
    with urllib.request.urlopen(req, timeout=20) as res:  # noqa: S310 -- our own control plane
        log.info("reported %d packages for %s/%s (%s)", len(body["packages"]), app, service, res.status)


def report_in_background(app: str, service: str, start: str = __file__, base: str | None = None,
                         key: str | None = None) -> None:
    def run() -> None:
        try:
            report(app, service, start, base, key)
        except Exception as exc:  # noqa: BLE001 -- never stops the service
            log.warning("could not report packages for %s/%s: %s", app, service, exc)

    threading.Thread(target=run, name="package-report", daemon=True).start()
