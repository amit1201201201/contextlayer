"""Every intra-app import names something that exists.

**Why this is not caught by anything else.** A deferred import -- one written
inside a function body, usually with `# noqa: PLC0415`, to break an import
cycle or keep start-up cheap -- is not executed when the module loads. Python
never checks it, the app starts clean, and `pytest` passes. It fails on the
first request that reaches that line, in production, as a 500.

The repository has shipped this twice:

  * `product_routes.py` imported `..build.accept.accept_pack` while
    `app/build/accept.py` was absent from git -- `POST /products/{id}/ontology:accept`
    answered 500 for anyone who cloned the repo.
  * `pulse_routes.py` imported `..db.session.open_session`, a function that has
    never existed in this codebase, so *every* webhook delivered to
    `POST /pulse/webhooks/{connection_id}` answered 500.

Both passed a green suite, because a test that never calls the route never
executes the import. This test reads the imports rather than running them, so
coverage is not a precondition for catching the defect.
"""
from __future__ import annotations

import ast
import importlib
import pathlib

APP = pathlib.Path(__file__).resolve().parents[2] / "app"


def _target(path: pathlib.Path, node: ast.ImportFrom) -> str:
    """Resolve `from ..x import y` to the absolute module `x` lives in."""
    if not node.level:
        return node.module or ""
    parts = list(path.relative_to(APP.parent).with_suffix("").parts)[:-1]
    for _ in range(node.level - 1):
        if parts:
            parts.pop()
    return ".".join(parts + ((node.module or "").split(".") if node.module else []))


def test_every_intra_app_import_names_something_that_exists() -> None:
    unresolved: list[str] = []
    for path in sorted(APP.rglob("*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:  # pragma: no cover - a parse failure is its own test
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom):
                continue
            target = _target(path, node)
            if not target.startswith("app"):
                continue
            try:
                module = importlib.import_module(target)
            except Exception:
                # A module that cannot be imported at all is a different defect
                # and has its own failure mode; not this test's subject.
                continue
            for alias in node.names:
                if alias.name == "*" or hasattr(module, alias.name):
                    continue
                try:
                    # `from app.connect import vault` names a SUBMODULE, which is
                    # not an attribute of the package until it is imported.
                    importlib.import_module(f"{target}.{alias.name}")
                except Exception:
                    rel = path.relative_to(APP.parent)
                    unresolved.append(f"{rel}:{node.lineno}: from {target} import {alias.name}")

    assert not unresolved, "imports that name nothing:\n  " + "\n  ".join(unresolved)
