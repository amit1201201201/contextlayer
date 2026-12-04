"""A real environment variable must beat a file on disk. DECO-01.1.

    agentfabric/backend/.venv/Scripts/python -m pytest agentcore/tests -q

Two settings modules called `load_dotenv(find_dotenv(), override=True)`, which
does not merely prefer `.env` -- it REWRITES os.environ from it. A value set by
the deployment was replaced by whatever the repository's `.env` happened to
say, and nothing logged that it had happened.

MEASURED, NOT REASONED ABOUT. Same script, same command, only the flag differs:

    DATABASE_URL=...\\bringup python t.py
    override=True   ->  before: bringup   after import: agentcore   <-- silent
    override absent ->  before: bringup   after import: bringup

WHY IT REACHES FURTHER THAN IT LOOKS. find_dotenv() walks up from the frame of
its CALLER -- settings/base.py -- not from the working directory. So the
repository's `.env` is found from any directory at all. There is no "only when
you run it from inside the repo".

It cost 190 migrations against the wrong database, and it blocked the
shared-database bring-up until it was changed.

THE OTHER THREE CALL SITES ALWAYS USED THE DEFAULT. main.py, deps.py and
alembic/env.py all call load_dotenv without override, so the codebase held both
answers at once and import order decided which won. These two clobbered those
three.

`.env` is still loaded and still supplies anything the environment does not
set -- verified: with no DATABASE_URL in the environment, Settings() still
resolves it from `.env`. This changes precedence, not whether the file is read.
"""

from __future__ import annotations

import ast
from pathlib import Path

BACKEND = (Path(__file__).resolve().parents[1] / "backend" / "base" /
           "agentcore")


def _override_calls(path: Path) -> list[int]:
    """Line numbers of load_dotenv(..., override=<truthy>) in one file."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8-sig", errors="replace"))
    except SyntaxError:
        return []
    out = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = (node.func.id if isinstance(node.func, ast.Name)
                else node.func.attr if isinstance(node.func, ast.Attribute)
                else "")
        if name != "load_dotenv":
            continue
        for kw in node.keywords:
            # A non-literal (override=SOME_FLAG) is reported too. It cannot be
            # evaluated here, and "it might rewrite os.environ" is exactly the
            # thing this test exists to keep out.
            if kw.arg == "override" and (
                    not isinstance(kw.value, ast.Constant) or kw.value.value):
                out.append(node.lineno)
    return out


def test_no_module_lets_dotenv_overwrite_the_environment() -> None:
    offenders, files = [], 0
    for path in sorted(BACKEND.rglob("*.py")):
        files += 1
        for line in _override_calls(path):
            offenders.append(f"{path.relative_to(BACKEND).as_posix()}:{line}")

    assert files >= 100, (
        f"only {files} python files scanned under {BACKEND} -- the tree moved "
        f"and this test was about to pass by looking at nothing")

    assert not offenders, (
        "load_dotenv(..., override=True) REWRITES os.environ from a file on "
        "disk, so the deployment's own configuration loses to a `.env` in the "
        "image -- including the database URL and the signing key. Drop the "
        "argument; the file is still read for anything the environment does "
        "not set:\n  " + "\n  ".join(offenders))


def test_the_detector_actually_detects() -> None:
    """The guard must be capable of failing."""
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "s.py"

        p.write_text("load_dotenv(find_dotenv(), override=True)\n",
                     encoding="utf-8")
        assert _override_calls(p) == [1]

        p.write_text("load_dotenv(find_dotenv())\n", encoding="utf-8")
        assert _override_calls(p) == []

        # override=False is the safe value and must not be reported.
        p.write_text("load_dotenv(find_dotenv(), override=False)\n",
                     encoding="utf-8")
        assert _override_calls(p) == []

        # dotenv.load_dotenv(...) -- called through the module, same hazard.
        p.write_text("dotenv.load_dotenv(p, override=True)\n", encoding="utf-8")
        assert _override_calls(p) == [1]

        # A variable is not evaluable here and is reported rather than assumed
        # safe.
        p.write_text("load_dotenv(p, override=FLAG)\n", encoding="utf-8")
        assert _override_calls(p) == [1]
