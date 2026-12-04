"""Every read of a type registry names the org explicitly.

RLS is the real boundary and it is on: both registry tables have
`ENABLE`/`FORCE ROW LEVEL SECURITY` with a `tenant_isolation` policy, so in a
correctly-deployed environment an unfiltered read cannot cross a tenant. This
test is not claiming otherwise.

It exists because **the environment we develop in is not that environment.**
Every local service connects as `postgres`, a superuser, and a superuser
bypasses RLS unconditionally. Locally an unfiltered read therefore sees every
tenant's rows, and the damage is oblique rather than loud.

The worst instance was `_allowed_verbs`. It handed the ontology engine every
org's vocabulary, so the engine judged verbs like `assigned_to` already legal
because ANOTHER tenant had registered them. Those relationships sailed through
verification, no predicate was proposed for them, and the write refused them at
accept time as unregistered. What the user saw was a product that modelled nine
entities and drew no arrows between them, with nothing anywhere naming the
registry as the reason.

The explicit predicate costs nothing under RLS and makes local behave like
production, which is the only way this stops being rediscovered one puzzled
build at a time.
"""

from __future__ import annotations

import pathlib
import re

APP = pathlib.Path(__file__).resolve().parents[2] / "app"

_REGISTRY_READ = re.compile(
    r"SELECT[^']{0,400}?FROM\s+helix_(?:edge|node)_type_registry", re.IGNORECASE
)


def _statements() -> list[tuple[pathlib.Path, str]]:
    """Every SQL string in `app/` that reads a type registry, with its window.

    The pattern deliberately allows quotes and newlines between SELECT and
    FROM. Python concatenates adjacent string literals, so one statement is
    routinely spelled across several quoted fragments -- and the first version
    of this file used `[^"']*`, which cannot leave the literal it started in.
    That is precisely how `_allowed_verbs` survived a sweep written to find it:
    the read was there in plain sight, split across two lines.
    """
    found = []
    for path in APP.rglob("*.py"):
        text = path.read_text(encoding="utf-8", errors="replace")
        for m in _REGISTRY_READ.finditer(text):
            # The predicate may sit several lines past the match -- a long
            # SELECT list pushes it well down -- so the window is generous. At
            # 400 characters this failed on two queries that were correctly
            # scoped, which is the failure mode that gets a test deleted
            # rather than believed.
            found.append((path, text[m.start(): m.start() + 1200]))
    return found


def test_every_type_registry_read_names_the_org() -> None:
    assert _statements(), "found no registry reads -- the pattern broke"

    unscoped = [
        f"{p.relative_to(APP)}: {w.splitlines()[0].strip()[:90]}"
        for p, w in _statements()
        if "helix_current_org()" not in w
        and "org_id = :o" not in w
        and "org_id=:o" not in w
    ]
    assert not unscoped, (
        "these registry reads are not org-scoped and can see another tenant's "
        "vocabulary:\n  " + "\n  ".join(unscoped)
    )


def test_the_sweep_can_see_across_concatenated_literals() -> None:
    """Guard the guard.

    Spanning literals is the whole reason this file catches what the first
    version missed. Written as a test rather than a comment because a later
    tidy-up that re-tightened the character class would silently restore the
    blind spot, and every assertion above would stay green while doing so.
    """
    split_across_lines = '''x = ("SELECT key "
         "  FROM helix_edge_type_registry")'''
    assert _REGISTRY_READ.search(split_across_lines), (
        "the pattern cannot see a statement split across two string literals, "
        "which is how the worst instance of this bug hid"
    )
