"""A signed-up person can enter Helix before an organisation exists.

    contextlayer/core/.venv/Scripts/python -m pytest \
        contextlayer/core/tests/test_unbound_can_sign_in.py -q

THE PROBLEM. A Helix role IS a `platform_role_bindings` row and `org_id` is
NOT NULL, so somebody who has signed up and not yet been placed in an
organisation has no Principal to resolve. `/me` is the FIRST call the shell
makes, it refused, and the product was unreachable — for a consumer, which is
the role most people arrive as.

WHY NOT MAKE `org_id` NULLABLE, which is the obvious fix. It fails at the
database, not in the application: the RLS policy on `platform_role_bindings` is
`org_id = app_current_org()` with FORCE, so a NULL row matches no policy and
would be invisible to every read — a permission nobody can see, which is worse
than none. The CHECK constraints also require `scope_type` and `scope_path`,
which mean nothing without an organisation.

WHAT WAS DONE INSTEAD, in two steps.

`/me` answers for them with the CONSUMER FLOOR and `unbound: true`, so the
product opens with what a consumer can see. And `get_scoped` hands them a
session over `EMPTY_TENANT` — a UUID owned by no organisation — so every query
returns zero rows and each page draws its own empty state. That is what
AgentCore shows the same person, whose org_id is simply NULL.

Serving only `/me` was the first attempt and it was not enough: every other page
answered 403, so the shell replaced all of them with one apology and the
dashboard showed nothing at all.

THE SAFETY PROPERTY IS NO LONGER "ONLY /ME ANSWERS". It is that the unbound
session is EMPTY and READ ONLY — enforced by `SET TRANSACTION READ ONLY` in
Postgres rather than by every future route remembering a `requires(...)`. An
empty tenant that accepted writes would collect rows under an organisation that
does not exist: invisible to every tenant and impossible to review.

The tenancy invariant is still untouched — no column changed, no policy
relaxed, `Principal.org_id` still required.
"""
from __future__ import annotations

import ast
import pathlib
import sys

import pytest

CORE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE))

DEPS = (CORE / "app" / "api" / "deps.py").read_text(encoding="utf-8-sig")
ROUTES = (CORE / "app" / "api" / "platform_routes.py").read_text(encoding="utf-8-sig")


def test_an_unbound_identity_is_not_a_principal() -> None:
    """Passing one where a Principal is expected must fail LOUDLY.

    The danger of a "person without a tenant" object is that it gets used as a
    principal and the tenant silently becomes the string "None". A separate
    type cannot: it has no `org_id` at all, so the failure is an AttributeError
    at the call site rather than a query against a tenant that does not exist.
    """
    from app.api.deps import UnboundIdentity

    ident = UnboundIdentity(person_id="p1", email="a@b.com")
    assert not hasattr(ident, "org_id"), (
        "UnboundIdentity has an org_id — it can now be mistaken for a "
        "Principal, which is the whole thing this type exists to prevent")
    assert not hasattr(ident, "scope_paths")


def test_an_unbound_session_is_an_EMPTY_tenant_and_READ_ONLY() -> None:
    """The invariant that replaced "only /me answers".

    THAT ONE IS GONE, DELIBERATELY. While `/me` alone served an unbound person,
    every page in the product answered 403 and the shell replaced all of them
    with one apology -- so the dashboard showed nothing, and a consumer could
    not even open the Copilot. AgentCore shows the same person a dashboard of
    zeros because its rows are org-scoped and their org is NULL.

    So `get_scoped` now serves them too, and the safety property moved with it:
    the session is over `EMPTY_TENANT`, which owns nothing, and it is READ ONLY.

    READ ONLY MATTERS MORE THAN THE EMPTY TENANT. An empty tenant that could be
    written to would collect rows under a UUID belonging to no organisation --
    invisible to every tenant, impossible to review, and reachable by any route
    added later without a `requires(...)`. `SET TRANSACTION READ ONLY` makes
    that impossible in Postgres, so it does not depend on every future route
    remembering a guard.
    """
    fn = next(n for n in ast.walk(ast.parse(DEPS))
              if isinstance(n, ast.FunctionDef) and n.name == "get_scoped")
    code = "\n".join(
        ast.get_source_segment(DEPS, stmt) or ""
        for stmt in fn.body
        if not (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant)
                and isinstance(stmt.value.value, str))
    )
    assert "EMPTY_TENANT" in code, (
        "an unbound person is not given the empty tenant, so either they are "
        "refused again or -- far worse -- they are given a real one")
    assert "read_only=True" in code, (
        "the unbound session is writable. An empty tenant that accepts writes "
        "collects rows under an organisation that does not exist")


def test_read_only_is_enforced_by_postgres_not_by_a_guard() -> None:
    """`SET TRANSACTION READ ONLY`, in the session, not a promise in a comment."""
    session = (CORE / "app" / "db" / "session.py").read_text(encoding="utf-8-sig")
    fn = next(n for n in ast.walk(ast.parse(session))
              if isinstance(n, ast.FunctionDef) and n.name == "request_session")
    # THE STATEMENTS, NOT THE DOCSTRING. Collecting every string constant in
    # the function includes the docstring, which explains READ ONLY at length --
    # so replacing the actual `session.execute(...)` with `pass` left this
    # green. That mutation passed once; this is the fix for it.
    body = [st for st in fn.body
            if not (isinstance(st, ast.Expr) and isinstance(st.value, ast.Constant)
                    and isinstance(st.value.value, str))]
    literals = {c.value for st in body for c in ast.walk(st)
                if isinstance(c, ast.Constant) and isinstance(c.value, str)}
    assert any("READ ONLY" in v for v in literals), (
        "request_session never issues SET TRANSACTION READ ONLY, so `read_only` "
        "is a parameter nothing acts on")


def test_the_empty_tenant_belongs_to_nobody() -> None:
    """It has to match no organisation, or it is somebody's data.

    The all-zeros UUID is not special to Postgres -- it is only safe because no
    organisation has it. A value chosen from real data would silently make one
    tenant visible to every unplaced person.
    """
    from app.db.session import EMPTY_TENANT

    assert str(EMPTY_TENANT) == "00000000-0000-0000-0000-000000000000"


def test_the_fallback_is_narrow() -> None:
    """It must catch the ENTITLEMENT refusal and nothing else.

    Widening to `except HelixError` would make `/me` answer a revoked session,
    a malformed token or a synthetic principal — turning an identity endpoint
    into one that answers anybody.
    """
    fn = next(n for n in ast.walk(ast.parse(DEPS))
              if isinstance(n, ast.FunctionDef)
              and n.name == "get_principal_or_identity")
    body = ast.get_source_segment(DEPS, fn) or ""
    code = "\n".join(
        ast.get_source_segment(DEPS, stmt) or ""
        for stmt in fn.body
        if not (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant)
                and isinstance(stmt.value.value, str))
    )
    assert 'exc.code != "identity.no_product_access"' in code, (
        "the fallback does not check WHICH refusal it caught — every "
        "authentication failure now resolves to an identity")
    assert "raise" in code, "it must re-raise anything else"


def test_the_unbound_answer_is_the_consumer_floor_and_no_more() -> None:
    """The floor, so the product OPENS — and nothing above it.

    This first returned empty actions and empty areas, which rendered a bare
    takeover: signed in, nothing to look at, nowhere to go. What a person
    expects on first sign-in is the product with whatever a consumer can see.

    So the floor is returned. What must NOT drift is its SIZE: `product.consume`
    and `ledger.read` are read-only and reach nothing, while a single write
    action here would light up controls the API then refuses — the exact defect
    `useGuard` was added to remove, reintroduced at the source.

    NO ORGANISATION, still. `org_id` and `scope_paths` stay empty because there
    genuinely is no tenant; the floor says what they may do, not where.
    """
    fn = next(n for n in ast.walk(ast.parse(ROUTES))
              if isinstance(n, ast.FunctionDef) and n.name == "me")
    src = ast.get_source_segment(ROUTES, fn) or ""
    branch = src[src.index("UnboundIdentity"):src.index("resolved = ")]

    for empty in ('"org_id": None', '"scope_paths": []'):
        assert empty in branch, (
            f"the unbound answer is missing {empty} — there is no tenant, and "
            f"claiming one would put a scope on a person who has none")

    assert '"role": "consumer"' in branch, "the floor is the consumer role"
    assert '"unbound": True' in branch, (
        "the shell branches on this flag; without it, an unbound person is "
        "indistinguishable from a binding that resolved to nothing")

    # THE FLOOR IS READ-ONLY. Parsed from the list, not grepped: `lake.compile`
    # appears in prose elsewhere in this file.
    floor_node = next(
        n for n in ast.walk(ast.parse(ROUTES))
        if isinstance(n, ast.Assign)
        and any(getattr(t, "id", None) == "floor" for t in n.targets)
    )
    floor = {c.value for c in ast.walk(floor_node)
             if isinstance(c, ast.Constant) and isinstance(c.value, str)}
    assert floor == {"helix.product.consume", "helix.ledger.read"}, (
        f"the unbound floor is {sorted(floor)} — anything beyond consume and "
        f"ledger.read enables a control the API will refuse")


def test_the_areas_are_derived_from_the_floor_it_returns() -> None:
    """Same actions in, same actions out — the D3 invariant.

    Deriving areas from one list while REPORTING another is the defect this
    codebase spent a phase removing: the navigation and the permission model
    stop being the same answer, and only disagree in the cases nobody tests.
    """
    fn = next(n for n in ast.walk(ast.parse(ROUTES))
              if isinstance(n, ast.FunctionDef) and n.name == "me")
    src = ast.get_source_segment(ROUTES, fn) or ""
    branch = src[src.index("UnboundIdentity"):src.index("resolved = ")]
    assert '"actions": floor' in branch, "the floor itself must be reported"
    assert "_areas_for(floor" in branch, (
        "areas must be derived from the same `floor` that is returned, not "
        "from a second list")


def test_the_shell_renders_instead_of_redirecting() -> None:
    """Redirecting is the loop: they are already signed in."""
    shell = (CORE.parents[1] / "frontend" / "src" / "contextlayer" / "shell"
             / "AppShell.tsx")
    if not shell.exists():
        pytest.skip("frontend not present in this checkout")
    src = shell.read_text(encoding="utf-8")
    assert "me?.unbound" in src, (
        "the shell has no branch for an unbound person, so it falls through "
        "to the anonymous path and redirects to sign-in")
    line = next(ln for ln in src.splitlines()
                if "status !== 'anonymous'" in ln and "return" in ln)
    assert "unbound" not in line, "the sign-in redirect fires for unbound"


def test_tenancy_was_not_relaxed_to_achieve_this() -> None:
    """`Principal.org_id` stays REQUIRED. The alternative fix, refused.

    If this ever becomes optional, every tenant-scoped query can be reached
    with no tenant and the RLS policy compares against NULL. The endpoint above
    exists precisely so this line never has to change.
    """
    session = (CORE / "app" / "db" / "session.py").read_text(encoding="utf-8-sig")
    cls = next(n for n in ast.walk(ast.parse(session))
               if isinstance(n, ast.ClassDef) and n.name == "Principal")
    ann = {
        t.target.id: ast.unparse(t.annotation)
        for t in cls.body if isinstance(t, ast.AnnAssign)
        and isinstance(t.target, ast.Name)
    }
    assert ann.get("org_id") == "UUID", (
        f"Principal.org_id is {ann.get('org_id')!r} — making it optional puts "
        f"a NULL tenant into the RLS comparison, and a binding with a NULL "
        f"org_id is invisible to every read under FORCE row-level security")
