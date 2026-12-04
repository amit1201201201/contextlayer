"""Every surface a route can record must be a surface the database permits.

``helix_reconciliation_decisions.surface`` names where a human decision was
taken. It carries a CHECK constraint, which is right — "somewhere" is not an
audit trail. But the constraint and the routes that write it were maintained
independently, and they drifted:

* ``AnswerBody.surface`` (the "answer in your own words" door) defaults to
  ``'compose'``, and passes it straight through to ``reconcile.decide``. The
  CHECK permitted only ``'atlas'`` and ``'autopilot'``. So **every call to
  ``POST /reconciliation/{id}:answer`` that did not explicitly override the
  surface raised a CheckViolation** — a 500, after the model had already been
  paid to interpret the sentence. Verified against the running service.
* The same trap caught a new endpoint in the same week, which passed
  ``surface='atlas_approve'`` and failed identically.

Twice is a pattern, and the pattern is that neither side is visibly wrong on
its own. A reviewer reading ``AnswerBody`` sees a sensible default; a reviewer
reading the model sees a sensible constraint. Only the pair is wrong, and the
pair is not written down anywhere — so it is written down here.

Read from source rather than from a fixed list, because a list would drift in
exactly the way this test exists to catch.
"""
from __future__ import annotations

import re
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "app"


def _permitted_surfaces() -> set[str]:
    """The vocabulary the CHECK constraint allows, parsed from the model."""
    src = (APP / "models" / "reconcile.py").read_text(encoding="utf-8")
    m = re.search(r"surface IS NULL OR surface IN \(([^)]*)\)", src)
    assert m, "could not find the surface CHECK in app/models/reconcile.py"
    return set(re.findall(r"'([a-z_]+)'", m.group(1)))


def _surface_defaults() -> dict[str, str]:
    """Every `surface: str = Field(default=...)` a request model declares."""
    src = (APP / "api" / "reconcile_routes.py").read_text(encoding="utf-8")
    found: dict[str, str] = {}
    for m in re.finditer(
        r'surface:\s*str\s*=\s*Field\(\s*default\s*=\s*"([a-z_]+)"', src
    ):
        found[m.group(1)] = "Field default"
    return found


def _literal_surfaces() -> dict[str, str]:
    """Every `surface="..."` passed to a `reconcile.decide(...)` call.

    This is the half that caught the second occurrence: the value was not a
    Pydantic default at all, it was a literal handed to `reconcile.decide`.

    **Scoped to `reconcile.decide` deliberately.** A first version matched any
    `surface="..."` in the app and reported `pep.record_call(surface="mcp")` --
    which writes a DIFFERENT table with no such constraint. A guard that cries
    about a call it does not govern gets muted, and then it governs nothing.
    """
    found: dict[str, str] = {}
    for path in APP.rglob("*.py"):
        src = path.read_text(encoding="utf-8")
        if "reconcile.decide" not in src:
            continue
        # Walk each call's argument text, brace-matched, so a nested call
        # cannot truncate it.
        for m in re.finditer(r"reconcile\.decide\s*\(", src):
            depth, i = 0, m.end() - 1
            while i < len(src):
                if src[i] == "(":
                    depth += 1
                elif src[i] == ")":
                    depth -= 1
                    if depth == 0:
                        break
                i += 1
            args = src[m.end() : i]
            for lit in re.finditer(r'surface\s*=\s*"([a-z_]+)"', args):
                found.setdefault(lit.group(1), str(path.relative_to(APP)))
    return found


def test_the_check_constraint_is_parseable() -> None:
    """If this fails the other tests are asserting nothing."""
    permitted = _permitted_surfaces()
    assert "atlas" in permitted, permitted
    assert len(permitted) >= 2, permitted


def test_every_declared_surface_default_is_permitted() -> None:
    permitted = _permitted_surfaces()
    bad = {s: where for s, where in _surface_defaults().items() if s not in permitted}
    assert not bad, (
        f"request model(s) default to a surface the CHECK rejects: {bad}. "
        f"Permitted: {sorted(permitted)}. Every call that does not override the "
        "default will 500 on the INSERT."
    )


def test_every_literal_surface_passed_to_decide_is_permitted() -> None:
    permitted = _permitted_surfaces()
    bad = {s: where for s, where in _literal_surfaces().items() if s not in permitted}
    assert not bad, (
        f"reconcile.decide call site(s) pass a surface the CHECK rejects: {bad}. "
        f"Permitted: {sorted(permitted)}."
    )


def test_compose_is_permitted() -> None:
    """The product asks the identity questions in Compose. It must be able to
    record the answer there."""
    assert "compose" in _permitted_surfaces()
