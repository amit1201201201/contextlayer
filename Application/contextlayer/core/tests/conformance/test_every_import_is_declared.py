"""Every third-party module `app/` imports is a declared dependency.

**The failure this prevents.** A package that happens to be installed on a
developer's machine works there and is absent from a clean deployment. The
service starts, serves most routes, and answers `ModuleNotFoundError` on the
first request that touches the feature — which reads as a broken feature rather
than as a missing package. `requirements.txt` already exists to stop the list
being maintained twice; this stops it being incomplete.

It has happened here before, in both directions: `openai`, `PyJWT` and
`cryptography` were required by `pyproject.toml` and missing from a
hand-maintained `requirements.txt`, so signed-in requests failed on a deployment
that had installed cleanly.

Import roots and distribution names differ often enough that the mapping is
explicit below. Guessing — stripping hyphens, lower-casing — passes for `httpx`
and quietly excuses `yaml`, `jwt` and every namespace package.
"""
from __future__ import annotations

import ast
import pathlib
import sys
import tomllib

import pytest

CORE = pathlib.Path(__file__).resolve().parents[2]
APP = CORE / "app"
PYPROJECT = CORE / "pyproject.toml"

#: Import root -> the distribution that provides it, where the two differ.
#: Namespace packages are the common case: `import azure.storage.blob` is
#: satisfied by `azure-storage-blob`, and nothing called `azure` is ever
#: installed on its own.
PROVIDED_BY: dict[str, str] = {
    "yaml": "PyYAML",
    "jwt": "PyJWT",
    "dateutil": "python-dateutil",
    "multipart": "python-multipart",
    "sse_starlette": "sse-starlette",
    "docx": "python-docx",
    "pkg_resources": "setuptools",
    "sqlalchemy": "SQLAlchemy",
    "azure": "azure-storage-blob",
    "google": "google-auth",
    "dotenv": "python-dotenv",
    "PIL": "pillow",
    "bs4": "beautifulsoup4",
    # `app/connect/databricks.py` imports both `databricks.sdk` (from
    # `databricks-sdk`) and `databricks.sql` (from `databricks-sql-connector`)
    # -- same import root, two distributions. Either declared package
    # satisfies this check; both are declared regardless.
    "databricks": "databricks-sdk",
    "snowflake": "snowflake-connector-python",
}

#: Roots that are ours, or are provided by the interpreter/test runner rather
#: than by a dependency.
OURS = {"app", "tests", "scripts", "alembic"}


def _normalise(name: str) -> str:
    for sep in ("[", ">", "<", "=", "!", "~", ";", " "):
        name = name.split(sep)[0]
    return name.strip().lower().replace("_", "-")


def _declared() -> set[str]:
    data = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    project = data.get("project", {})
    specs = list(project.get("dependencies") or [])
    for extra in (project.get("optional-dependencies") or {}).values():
        specs.extend(extra)
    return {_normalise(s) for s in specs}


def _imported() -> dict[str, list[str]]:
    """Every non-stdlib import root in `app/`, with where it came from."""
    stdlib = set(sys.stdlib_module_names)
    roots: dict[str, list[str]] = {}
    for path in sorted(APP.rglob("*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:  # pragma: no cover - a broken file fails elsewhere
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [a.name.split(".")[0] for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                if node.level:                 # relative — ours by definition
                    continue
                names = [(node.module or "").split(".")[0]]
            else:
                continue
            for name in names:
                if not name or name in stdlib or name in OURS:
                    continue
                roots.setdefault(name, []).append(
                    str(path.relative_to(CORE)).replace("\\", "/")
                )
    return roots


def test_every_third_party_import_is_a_declared_dependency():
    declared = _declared()
    undeclared: list[str] = []
    for root, files in sorted(_imported().items()):
        dist = _normalise(PROVIDED_BY.get(root, root))
        if dist not in declared:
            undeclared.append(
                f"{root!r} (provided by {dist!r}) imported in "
                f"{len(files)} file(s), e.g. {files[0]}"
            )
    assert not undeclared, (
        "These are imported by app/ and not declared in pyproject.toml. A clean "
        "deployment installs without them and fails at request time:\n  "
        + "\n  ".join(undeclared)
    )


@pytest.mark.parametrize(
    "dist",
    [
        # The orchestration and the model client. Named individually because
        # they are the two most recently added and the two whose absence would
        # be reported as "the agents found nothing" rather than as an import
        # error — the readers run inside a `try` that reports a degraded batch.
        "langgraph",
        "openai",
        # Authentication. Its absence used to present as a broken session.
        "pyjwt",
        "cryptography",
        # The document stack. Absent, every PDF is catalogued and none is read.
        "pypdf",
        "openpyxl",
    ],
)
def test_a_load_bearing_dependency_is_declared(dist: str):
    assert dist in _declared(), f"{dist} is not declared in pyproject.toml"


def test_requirements_txt_does_not_fork_the_dependency_list():
    """One list, in the file that owns it.

    A second hand-maintained copy drifts, and the drift is invisible until a
    deployment installed from the wrong one is missing something.
    """
    text = (CORE / "requirements.txt").read_text(encoding="utf-8")
    lines = [
        l.strip() for l in text.splitlines()
        if l.strip() and not l.strip().startswith("#")
    ]
    assert lines == ["-e ."], (
        "requirements.txt lists packages again instead of installing from "
        f"pyproject.toml: {lines}"
    )
