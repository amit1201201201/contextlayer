"""Every AgentCore table is named agentcore_*. Decision 008.

    agentfabric/backend/.venv/Scripts/python -m pytest agentcore/tests -q

THE PREFIX IS NOT AUTOMATIC AND THAT IS THE WHOLE PROBLEM.

Nothing derives it. Each model types `__tablename__ = "agentcore_x"` by hand,
and the rename migration carries a HARDCODED LIST of 67 names. A table added
tomorrow gets the prefix only if the person adding it remembers.

Nothing would have caught them forgetting. check_table_refs.py finds
references to PRE-RENAME names -- but a brand-new table called `foo` was never
renamed, so it is not in the old-names list, and it sails through every
existing check. It would land unprefixed in the shared database and nobody
would notice until it collided with a Helix or platform_ table.

That matters because the three products SHARE ONE DATABASE. The prefix is not
tidiness; it is the namespace boundary. `platform_` tables are enforced by an
event trigger on the Postgres side. AgentCore has no such trigger, so this
test is the enforcement.

The `agentcore_` prefix, once, at the point where it is written.
"""

from __future__ import annotations

import ast
from pathlib import Path

MODELS = (Path(__file__).resolve().parents[1] / "backend" / "base" /
          "agentcore" / "services" / "database" / "models")

# alembic's own bookkeeping table. It is created and named by alembic, not by
# AgentCore, and renaming it would mean alembic could no longer find the record
# of which migrations have run.
EXEMPT = {"alembic_version"}

# Tables AgentCore MAPS but does not OWN -- named one at a time, with the
# reason, so the exemption stays an argument somebody can have rather than a
# hole in the guard.
#
# platform_model_registry: decision 009 R1 made it the single model registry
# for both products. Helix's registry was folded in when that decision was
# taken; AgentCore's followed in 0013/0014, which merged the two schemas and
# dropped agentcore_model_registry. Its shape is the platform lineage's to
# decide -- alembic/env.py excludes it from autogenerate for the same reason.
#: READ FROM alembic/env.py, NOT RESTATED HERE. This was a literal set, and it
#: went stale the moment `platform_organizations` joined the foreign-owned
#: tables: the model was correct, env.py was correct, and this test failed
#: against both. A copy of a list is a copy that drifts, and the drift shows up
#: as a false failure -- the kind that gets a test switched off rather than read.
def _foreign_owned() -> set[str]:
    """The set alembic/env.py excludes from autogenerate.

    Parsed rather than imported: importing env.py runs alembic configuration and
    wants a database, which this test deliberately does without.
    """
    import ast

    env_py = (Path(__file__).resolve().parents[1] / "backend" / "base" /
              "agentcore" / "alembic" / "env.py")
    tree = ast.parse(env_py.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if (isinstance(node, ast.Assign)
                and any(getattr(t, "id", None) == "FOREIGN_OWNED_TABLES"
                        for t in node.targets)):
            return set(ast.literal_eval(node.value))
    raise AssertionError(
        "FOREIGN_OWNED_TABLES is gone from alembic/env.py -- if it was renamed, "
        "this test must follow it rather than fall back to a stale literal")


FOREIGN_OWNED = _foreign_owned()


def _tablenames(path: Path) -> list[tuple[str, str]]:
    """(class, tablename) for every __tablename__ assigned a plain string.

    Read from SOURCE rather than by importing: importing a model pulls in the
    whole service registry, and a test that needs the application to boot is a
    test that stops running the first time boot breaks.
    """
    try:
        tree = ast.parse(path.read_text(encoding="utf-8-sig", errors="replace"))
    except SyntaxError:
        return []
    out = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        for stmt in node.body:
            targets = (stmt.targets if isinstance(stmt, ast.Assign)
                       else [stmt.target] if isinstance(stmt, ast.AnnAssign)
                       else [])
            for t in targets:
                if (isinstance(t, ast.Name) and t.id == "__tablename__"
                        and isinstance(stmt.value, ast.Constant)
                        and isinstance(stmt.value.value, str)):
                    out.append((node.name, stmt.value.value))
    return out


def test_every_model_table_is_prefixed() -> None:
    offenders, seen = [], 0
    for path in sorted(MODELS.rglob("*.py")):
        for cls, name in _tablenames(path):
            seen += 1
            if (name in EXEMPT or name in FOREIGN_OWNED
                    or name.startswith("agentcore_")):
                continue
            offenders.append(f"{path.relative_to(MODELS).as_posix()}::{cls} "
                             f"-> {name!r}")

    # Without this the test passes vacuously the day the models move: zero
    # files found, zero offenders, green.
    assert seen >= 60, (
        f"only {seen} __tablename__ declarations found under {MODELS}. The "
        f"models moved or the parse broke -- this test was about to pass by "
        f"finding nothing.")

    assert not offenders, (
        "a model declares an unprefixed table name. AgentCore, Helix and the "
        "control plane share ONE database; agentcore_ is the namespace "
        "boundary, not a convention. An unprefixed table can collide with a "
        "table owned by another product:\n  " + "\n  ".join(offenders))


def test_the_detector_actually_detects() -> None:
    """The guard must be capable of failing."""
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "m.py"
        p.write_text(
            'class Good:\n'
            '    __tablename__ = "agentcore_user"\n'
            'class Bad:\n'
            '    __tablename__ = "user"\n', encoding="utf-8")
        found = _tablenames(p)
        assert found == [("Good", "agentcore_user"), ("Bad", "user")], found
        assert [n for _, n in found if not n.startswith("agentcore_")] == ["user"]

        # A computed __tablename__ is not a string constant and is invisible
        # here. Say so rather than pretend otherwise -- none exist today, and
        # the count assertion above is what notices if the shape changes.
        p.write_text(
            'class C:\n    __tablename__ = "pre" + "fix"\n', encoding="utf-8")
        assert _tablenames(p) == []
