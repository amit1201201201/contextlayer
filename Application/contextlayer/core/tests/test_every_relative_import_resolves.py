"""Every relative import must name a module that exists — including the lazy ones.

WHAT THIS CAUGHT, AND WHY NOTHING ELSE DID
------------------------------------------
`app/graph/ontology_engine/engine.py` contained::

    from ..model import pacing        # noqa: PLC0415

Two dots from `app.graph.ontology_engine.engine` is `app.graph`, so that names
`app.graph.model` — a package that does not exist. The correct depth is three.

It compiled. It passed `py_compile`. It passed the entire 2,968-test suite. It
failed the first time a user pressed a button, as::

    meaning:synthesize: No module named 'app.graph.model'

taking the whole Pulse refresh with it.

A FUNCTION-LEVEL IMPORT IS NOT CHECKED UNTIL THE FUNCTION RUNS. This codebase
uses them deliberately and heavily — `# noqa: PLC0415` appears throughout, to
break import cycles and to keep module import cheap — so the number of import
statements that no test exercises is large, and each is a latent `ModuleNotFound`
that surfaces in production rather than in CI.

Resolving them statically costs milliseconds and needs no database, no network
and no fixtures.

WHY PATHS AND NOT `find_spec`
-----------------------------
`importlib.util.find_spec` imports parent packages to find a child, which runs
their `__init__` — side effects, and a circular-import risk in exactly the
modules most likely to use a lazy import in the first place. Checking the file
system answers the same question and touches nothing.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

#: The package root — `app/`, beside this test's parent.
ROOT = pathlib.Path(__file__).resolve().parents[1]
APP = ROOT / "app"


def _module_of(path: pathlib.Path) -> str:
    """`app/graph/ontology_engine/engine.py` -> `app.graph.ontology_engine.engine`."""
    rel = path.relative_to(ROOT).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _package_of(path: pathlib.Path) -> list[str]:
    """The package a relative import inside `path` is resolved against.

    For a module that is its package's `__init__`, that is the package itself;
    for any other module it is the package containing it. This is the rule
    Python applies, and getting it wrong here would make the test disagree with
    the interpreter in exactly the cases it exists to check.
    """
    parts = _module_of(path).split(".")
    return parts if path.name == "__init__.py" else parts[:-1]


def _exists(dotted: str) -> bool:
    """Is there a module or package at this dotted name?"""
    base = ROOT.joinpath(*dotted.split("."))
    return base.with_suffix(".py").is_file() or (base / "__init__.py").is_file()


def _relative_imports():
    """Every `from ..x import y` in the package, with where it was written."""
    for path in sorted(APP.rglob("*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
        except SyntaxError as exc:            # a broken file is its own failure
            pytest.fail(f"{path}: {exc}")
        package = _package_of(path)
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom) or not node.level:
                continue
            # `level` counts the dots: 1 is the current package, 2 its parent.
            climb = node.level - 1
            base = package[: len(package) - climb] if climb else package
            if not base:
                yield path, node, None, "climbs above the package root"
                continue
            target = ".".join([*base, node.module] if node.module else base)
            yield path, node, target, None


def test_every_relative_import_names_a_real_module():
    """The failure is a one-character difference in the dots, and it is invisible
    to every other check in this repository."""
    broken: list[str] = []
    for path, node, target, why in _relative_imports():
        rel = path.relative_to(ROOT)
        if why:
            broken.append(f"{rel}:{node.lineno}  {why}")
        elif not _exists(target):
            names = ", ".join(a.name for a in node.names)
            broken.append(
                f"{rel}:{node.lineno}  "
                f"from {'.' * node.level}{node.module or ''} import {names}"
                f"   ->  {target}  DOES NOT EXIST"
            )
    assert not broken, (
        f"{len(broken)} relative import(s) name a module that does not exist:\n  "
        + "\n  ".join(broken)
    )


def test_an_imported_name_that_is_a_submodule_resolves_too():
    """`from ...model import pacing` may be importing a MODULE, not an attribute.

    When a file of that name exists the import is unambiguous and checkable; when
    it does not, the name is an attribute and only running the code can confirm
    it. This checks the half that can be checked.
    """
    broken: list[str] = []
    for path, node, target, why in _relative_imports():
        if why or not _exists(target):
            continue                          # the test above owns that failure
        for alias in node.names:
            if alias.name == "*":
                continue
            candidate = f"{target}.{alias.name}"
            directory = ROOT.joinpath(*target.split("."))
            # Only judge it when a directory of that name exists AND the name
            # looks like a module that is missing -- otherwise it is an
            # attribute, which is not decidable from the file system.
            if directory.is_dir() and (directory / alias.name).is_dir():
                if not _exists(candidate):
                    broken.append(
                        f"{path.relative_to(ROOT)}:{node.lineno}  {candidate}"
                    )
    assert not broken, "package imported with no __init__:\n  " + "\n  ".join(broken)


def test_the_check_would_have_caught_the_bug_it_was_written_for():
    """A guard nobody can see fail is a guard nobody can trust.

    `app.graph.model` was the exact wrong name that shipped; `app.model` is the
    right one. If `_exists` ever stops telling them apart, this test says so
    before the real one starts passing vacuously.
    """
    assert not _exists("app.graph.model"), (
        "the resolver now claims a non-existent module exists"
    )
    assert _exists("app.model"), "the resolver cannot find a module that is there"
    assert _exists("app.model.pacing")
    assert _exists("app.graph.ontology_engine.engine")
