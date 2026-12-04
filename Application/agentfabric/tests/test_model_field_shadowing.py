"""No model may declare the same field twice. DECO-01.5.e.

    agentfabric/backend/.venv/Scripts/python -m pytest agentcore/tests -q

`User` declared `department_name` TWICE -- once plain, once with max_length=255
and an index. Python keeps the LAST binding, so the first line had never had
any effect whatsoever: the indexed 255-char column is the one that exists, and
always was.

WHY THAT MATTERS MORE THAN TIDINESS. A reader who wants to change the column's
length finds the first declaration, edits it, and nothing happens. Worse, the
two disagree about what the column IS -- one says unbounded, one says 255 --
so the file states two different truths and the database silently follows one.

This is exactly the kind of defect a rename or a migration reads as
authoritative. It is checked with `ast` rather than by importing, so a shadowed
field is caught in the SOURCE, where the ambiguity lives -- by the time the
class object exists, the duplicate is gone and there is nothing left to find.
"""

from __future__ import annotations

import ast
from pathlib import Path

MODELS = (Path(__file__).resolve().parents[1] / "backend" / "base" /
          "agentcore" / "services" / "database" / "models")


def _duplicate_fields(path: Path) -> list[tuple[str, str, list[int]]]:
    """(class, field, lines) for every field declared more than once."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8-sig", errors="replace"))
    except SyntaxError:
        return []
    out = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        seen: dict[str, list[int]] = {}
        for stmt in node.body:
            # Annotated assignments only: `name: type = ...`. A plain
            # reassignment inside a class body is a different thing.
            if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                seen.setdefault(stmt.target.id, []).append(stmt.lineno)
        for field, lines in seen.items():
            if len(lines) > 1:
                out.append((node.name, field, lines))
    return out


def test_no_model_declares_a_field_twice() -> None:
    offenders = []
    for path in sorted(MODELS.rglob("model.py")):
        for cls, field, lines in _duplicate_fields(path):
            offenders.append(
                f"{path.relative_to(MODELS).as_posix()}::{cls}.{field} "
                f"at lines {lines}")
    assert not offenders, (
        "a model declares the same field more than once. Python keeps the LAST "
        "binding, so every earlier declaration is dead -- and the two lines "
        "usually disagree about the column's type or length, which means the "
        "file states two truths and the database silently follows one:\n  "
        + "\n  ".join(offenders))


def test_the_detector_actually_detects() -> None:
    """The guard must be capable of failing."""
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "model.py"
        p.write_text(
            "class User:\n"
            "    name: str = Field(default=None)\n"
            "    name: str = Field(default=None, max_length=255)\n"
            "    other: int = 1\n", encoding="utf-8")
        dupes = _duplicate_fields(p)
        assert dupes == [("User", "name", [2, 3])], dupes

        p.write_text(
            "class User:\n"
            "    name: str = Field(default=None)\n"
            "    other: int = 1\n", encoding="utf-8")
        assert _duplicate_fields(p) == []

        # Two classes may each use the same field name -- that is not shadowing.
        p.write_text(
            "class A:\n    name: str = 1\nclass B:\n    name: str = 2\n",
            encoding="utf-8")
        assert _duplicate_fields(p) == []
