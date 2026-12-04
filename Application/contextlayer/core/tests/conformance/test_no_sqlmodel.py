"""Condition 2 of the shared-database contract, as a build failure.

`infra_decisions.md` §3 — *"the over-helpful housekeeper"*. On boot AgentCore
creates every table on a single global list built from whatever code was loaded
into **that running process**. That list comes from ``SQLModel.metadata``.

So the rule has teeth: Helix is forbidden from using the metadata registry
AgentCore uses, and the library that produces it is banned outright from this
unit's dependency list, so a developer cannot reintroduce it by accident.

Two failure modes, and they are not equally loud:

* If Helix registered its tables on SQLModel's metadata, AgentCore would create
  Helix's tables at boot **outside Helix's migrations**, then its own schema
  check would find the database no longer matches expectations and **halt
  start-up** — for customers who do not use Helix.
* And ``include_object`` does not help here. It is an Alembic hook with no
  effect on ``create_all``, and AgentCore calls ``create_all`` *before*
  migrations run. The Alembic filter and the private ``MetaData()`` defend
  different doors; both are required.

These tests need no database.
"""
from __future__ import annotations

import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

pytestmark = pytest.mark.conformance

CORE_ROOT = Path(__file__).resolve().parents[2]


def test_sqlmodel_is_not_a_declared_dependency() -> None:
    data = tomllib.loads((CORE_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    declared = list(data["project"].get("dependencies", []))
    for extras in data["project"].get("optional-dependencies", {}).values():
        declared.extend(extras)

    offenders = [d for d in declared if d.lower().replace("-", "_").startswith("sqlmodel")]
    assert offenders == [], (
        f"sqlmodel is declared as a dependency of helix-core: {offenders}. "
        "It is banned outright so that no Helix model can land on the metadata "
        "registry AgentCore's create_all() walks at boot."
    )


def test_importing_the_app_does_not_pull_in_sqlmodel() -> None:
    """A transitive import is just as fatal as a direct one.

    Run in a subprocess so this assertion is about the *package*, not about
    whatever the test session happened to import already.
    """
    code = (
        "import sys, importlib;"
        "importlib.import_module('app.db.base');"
        "importlib.import_module('app.db.session');"
        "sys.exit(1 if 'sqlmodel' in sys.modules else 0)"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code], cwd=CORE_ROOT, capture_output=True, text=True
    )
    assert proc.returncode == 0, (
        "importing helix-core pulled sqlmodel into sys.modules. "
        f"stderr: {proc.stderr[-2000:]}"
    )


def test_helix_metadata_is_private() -> None:
    """Helix's tables must live on Helix's own registry, and nobody else's."""
    sys.path.insert(0, str(CORE_ROOT))
    try:
        from app.db.base import HelixBase, helix_metadata
    finally:
        sys.path.pop(0)

    assert HelixBase.metadata is helix_metadata
    assert "sqlmodel" not in sys.modules, "sqlmodel reachable from app.db.base"


def test_every_table_carries_the_helix_prefix() -> None:
    """The prefix is a contract, not a convention.

    The grant reconciler, the CI assertion views and AgentCore's
    ``include_object`` deny-list all key off the name, so an unprefixed table is
    unprotected by all three at once.
    """
    sys.path.insert(0, str(CORE_ROOT))
    try:
        from app.db.base import TABLE_PREFIX, helix_metadata
        import app.models  # noqa: F401 — registers every mapper
    except ModuleNotFoundError:
        pytest.skip("app.models not present yet")
    finally:
        sys.path.pop(0)

    offenders = [t for t in helix_metadata.tables if not t.startswith(TABLE_PREFIX)]
    assert offenders == [], f"tables missing the {TABLE_PREFIX!r} prefix: {offenders}"
