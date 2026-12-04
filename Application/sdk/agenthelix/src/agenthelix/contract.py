"""`helix test`: run the app on this machine the way `helix dev` does and check the deployment contract (plan 6.5),
so a deploy does not find out first.

    health      every routed service answers its health check
    agent       an `agent: true` service refuses a call without the app key, answers /invoke with it, and its
                /stream ends with an `end` event (orchestration chat relies on all three)
    evals       the declared evals pass against the running app
    shutdown    each service exits within 10 s when asked to stop (rule 10; checked on Linux and macOS)
"""
from __future__ import annotations

import json
import os
import secrets
import signal
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from .detect import detect
from .dev import _start, _stop, plan_native
from .spec import load

STARTUP_SECONDS = 90


@dataclass
class Result:
    check: str
    ok: bool | None          # None: skipped
    detail: str


def _get(url: str, timeout: float = 5) -> int:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:  # noqa: S310 -- localhost only
            return r.status
    except urllib.error.HTTPError as exc:
        return exc.code
    except (urllib.error.URLError, OSError):
        return 0


def _post(url: str, body: dict, key: str | None, timeout: float = 120) -> tuple[int, str]:
    headers = {"Content-Type": "application/json"} | ({"Authorization": f"Bearer {key}"} if key else {})
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 -- localhost only
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")
    except (urllib.error.URLError, OSError) as exc:
        return 0, str(exc)


def _wait_healthy(url: str) -> int:
    deadline, status = time.monotonic() + STARTUP_SECONDS, 0
    while time.monotonic() < deadline:
        status = _get(url)
        if status == 200:
            return status
        time.sleep(1)
    return status


def check_agent(base: str, key: str) -> list[Result]:
    """The agent contract at `base` (the service's own address)."""
    out = []
    body = {"input": "hello", "session_id": "helix-test"}
    status, _ = _post(f"{base}/invoke", body, None)
    out.append(Result("agent: /invoke without the key", status in (401, 403),
                      f"answered {status}" + ("" if status in (401, 403) else ": it must refuse calls without the app key")))
    status, text = _post(f"{base}/invoke", body, key)
    try:
        has_output = isinstance(json.loads(text), dict) and "output" in json.loads(text)
    except ValueError:
        has_output = False
    out.append(Result("agent: /invoke with the key", status == 200 and has_output,
                      "answered with an output" if status == 200 and has_output
                      else f"answered {status}: expected 200 with JSON {{\"output\": ...}}"))
    status, text = _post(f"{base}/stream", body, key)
    if status == 404:
        out.append(Result("agent: /stream", None, "not served: orchestration chat falls back to /invoke"))
    else:
        events = [line[5:].strip() for line in text.splitlines() if line.startswith("data:")]
        ended = any('"end"' in e for e in events)
        out.append(Result("agent: /stream", status == 200 and ended,
                          f"{len(events)} events, ending with 'end'" if status == 200 and ended
                          else f"answered {status}; the stream must end with {{\"type\": \"end\"}}"))
    return out


def run(root: Path, port: int = 8090, echo=print) -> int:
    root = root.resolve()
    manifest = load(root)
    routes, procs, notes = plan_native(root, manifest, port)
    key = f"hxa_test_{secrets.token_urlsafe(16)}"   # a throwaway key, only for this run
    logs: dict[str, list[str]] = {p.name: [] for p in procs}
    for p in procs:
        p.env.update({"HELIX_API_KEY": key, "HELIX_ENV": "test"})
    running = {p.name: _start(p.name, p.command, p.cwd, p.env, out=logs[p.name].append) for p in procs}
    results: list[Result] = [Result("start", None, n) for n in notes]
    try:
        for p in procs:
            svc = manifest.services[p.name]
            health = svc.health or "/health"
            status = _wait_healthy(f"http://127.0.0.1:{p.env['PORT']}{health}")
            results.append(Result(f"health: {p.name}{health}", status == 200,
                                  "200" if status == 200 else f"{status or 'no answer'} after {STARTUP_SECONDS} s"))
            if svc.agent and status == 200:
                results += check_agent(f"http://127.0.0.1:{p.env['PORT']}", key)
        if manifest.evals:
            results.append(run_evals(root, manifest, procs, key))
    finally:
        results += stop_all(running)
    width = max(len(r.check) for r in results) if results else 0
    for r in results:
        mark = "PASS" if r.ok else ("SKIP" if r.ok is None else "FAIL")
        echo(f"  {mark}  {r.check:<{width}}  {r.detail}")
    failed = [r for r in results if r.ok is False]
    if failed:
        for name, lines in logs.items():
            if lines:
                echo(f"\n  last output of {name}:\n    " + "\n    ".join(lines[-15:]))
    echo(f"\nResult: {len(failed)} failed, {sum(r.ok is True for r in results)} passed"
         + (" -> fix these before deploying" if failed else " -> the deployment contract holds"))
    return 1 if failed else 0


def run_evals(root: Path, manifest, procs, key: str) -> Result:
    evals = manifest.evals
    folder = (root / evals.path).resolve()
    stack = detect(folder, root, evals.build.type)
    command = evals.command
    if stack and stack.manager == "uv" and not command.startswith("uv "):
        command = f"uv run -- {command}"
    env = {**os.environ, "HELIX_API_KEY": key, "HELIX_ENV": "test",
           **{f"HELIX_SERVICE_{p.name.upper().replace('-', '_')}_URL": f"http://127.0.0.1:{p.env['PORT']}" for p in procs}}
    done = subprocess.run(command, shell=True, cwd=folder, env=env, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=600)
    tail = (done.stdout + done.stderr).strip().splitlines()[-5:]
    return Result("evals", done.returncode == 0,
                  ("passed" if done.returncode == 0 else f"exit {done.returncode}") + (": " + " | ".join(tail) if tail else ""))


def stop_all(running: dict[str, subprocess.Popen]) -> list[Result]:
    """Rule 10: a service stops cleanly when asked. Windows cannot send a polite stop to a console tree, so there
    each service is simply stopped and the check is skipped."""
    out = []
    for name, proc in running.items():
        if proc.poll() is not None:
            out.append(Result(f"shutdown: {name}", False, f"had already exited ({proc.returncode})"))
            continue
        if os.name == "nt":
            _stop(proc)
            out.append(Result(f"shutdown: {name}", None, "not checked on Windows (it is on Linux/macOS and in the cloud)"))
            continue
        os.killpg(proc.pid, signal.SIGTERM)
        try:
            proc.wait(timeout=10)
            out.append(Result(f"shutdown: {name}", True, "stopped within 10 s of SIGTERM"))
        except subprocess.TimeoutExpired:
            _stop(proc)
            os.killpg(proc.pid, signal.SIGKILL)
            out.append(Result(f"shutdown: {name}", False, "still running 10 s after SIGTERM: handle it and exit"))
    return out
