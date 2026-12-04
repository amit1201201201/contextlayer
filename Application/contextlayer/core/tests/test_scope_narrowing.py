"""Layer 3: a workspace binding must not read another workspace's lake.

    contextlayer/core/.venv/Scripts/python -m pytest \
        contextlayer/core/tests/test_scope_narrowing.py -q

HELIX-RBAC-PLAN Part 5, Phase 3 item 10, whose own wording was the warning:
"role tests pass trivially when everything is org-scoped."

WHAT VERIFYING IT FOUND. `db/session.py` opens by calling workspace scoping
mandatory and spelling out why RLS cannot do it:

    "RLS alone would let a Finance creator read an HR lake **inside the same
    org**, because both rows carry the same org_id and RLS has no opinion
    beyond that."

`visible_scopes()` was written to supply that predicate. **It had no callers.**
Not one query in the product filtered on it, and no test noticed, because the
only real binding in the deployment is org-scoped -- exactly the trivial pass
the plan predicted.

WHAT THESE TESTS PIN. The predicate itself (ancestry, so an org binding still
covers everything beneath it), that the two lake read paths apply it, and --
deliberately -- that an EMPTY scope set does not narrow. That last one is a
compatibility branch, not the safe default: fail-closed would return zero rows
to every principal whose binding carries no path, which is how a security fix
gets reverted instead of kept. It is asserted here so it is a visible decision
with a test naming it, rather than an omission somebody discovers later.
"""
from __future__ import annotations

import pathlib
import sys
import uuid

import pytest

CORE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE))


def _principal(*scopes: str):
    from app.db.session import Principal

    return Principal(user_id=uuid.uuid4(), org_id=uuid.uuid4(), scope_paths=scopes)


# --------------------------------------------------------------------------
# The predicate
# --------------------------------------------------------------------------

def test_a_workspace_binding_narrows() -> None:
    from app.db.session import scope_clause

    where, params = scope_clause(_principal("org.acme.finance"))
    assert "<@" in where, "the predicate is not an ltree ancestry test"
    assert ":_scopes" in where, "the scope paths are not a bound parameter"
    assert params["_scopes"] == "{org.acme.finance}"


def test_the_paths_are_bound_never_interpolated() -> None:
    """An ltree literal from a binding must not reach SQL text.

    `tests/conformance/test_bound_parameters.py` exists because that was
    already done once elsewhere in this codebase.
    """
    from app.db.session import scope_clause

    where, _ = scope_clause(_principal("org.acme.finance", "org.acme.hr"))
    assert "org.acme" not in where, f"a scope path was interpolated into {where!r}"


def test_an_org_binding_still_covers_everything_beneath_it() -> None:
    """Ancestry is why this is ltree and not string equality.

    Without it a `super_admin` at `org.pwc` would need an exemption to read
    `org.pwc.default.finance` -- and an exemption for the most privileged role
    is a bypass that grows.
    """
    from app.db.session import scope_clause

    where, params = scope_clause(_principal("org.pwc"))
    assert params["_scopes"] == "{org.pwc}"
    assert "<@" in where


def test_an_empty_scope_set_does_not_narrow_and_that_is_deliberate() -> None:
    """THE COMPATIBILITY BRANCH, asserted so it is a decision and not a gap.

    Fail-closed is the correct direction and it would return zero lakes to
    every principal the control plane answers without `scope_paths` -- the dev
    header path among them. Closing it is a second, deliberate step; this test
    is what makes that step visible rather than a surprise.
    """
    from app.db.session import scope_clause

    where, params = scope_clause(_principal())
    assert where == "TRUE"
    assert params == {}


# --------------------------------------------------------------------------
# The read paths that must apply it
# --------------------------------------------------------------------------

@pytest.mark.parametrize("fn", ["list_lakes", "lake_overview"])
def test_the_lake_reads_call_the_predicate(fn) -> None:
    """PARSED, NOT GREPPED.

    `scope_clause` is named in this module's docstrings and in comments
    explaining it. A substring check would pass against a version where the
    call had been deleted and only the prose survived -- which is how two
    guards in this codebase passed against a mutation that removed them.
    """
    import ast

    src = (CORE / "app" / "api" / "platform_routes.py").read_text(encoding="utf-8-sig")
    node = next(n for n in ast.walk(ast.parse(src))
                if isinstance(n, ast.FunctionDef) and n.name == fn)
    calls = [c for c in ast.walk(node)
             if isinstance(c, ast.Call) and getattr(c.func, "id", None) == "scope_clause"]
    assert calls, (
        f"{fn} no longer calls scope_clause; it returns every lake in the org "
        f"to a workspace-scoped binding again")


def test_the_narrowing_is_in_the_query_not_applied_afterwards() -> None:
    """Filtering in Python means the database already returned the rows.

    `visible_scopes`'s own docstring says this: "never applied afterwards in
    Python -- filtering after the fact means the database already returned rows
    the caller may not see, and any bug between the two is a leak."
    """
    src = (CORE / "app" / "api" / "platform_routes.py").read_text(encoding="utf-8-sig")
    body = src[src.index("def list_lakes"):src.index("def lake_overview")]
    # `({where}) AND l.deleted_at IS NULL` since deletion plan D4: still the predicate, in the SQL.
    assert "WHERE ({where})" in body, "the predicate is no longer in the SQL"


# --------------------------------------------------------------------------
# Against a real database, which is the only place ltree ancestry is real
# --------------------------------------------------------------------------

def _conn():
    import os
    import re

    dsn = None
    for var in ("HELIX_DATABASE_URL", "DATABASE_URL", "PLATFORM_DATABASE_URL"):
        if os.getenv(var):
            dsn = os.environ[var]
            break
    if not dsn:
        for env in (CORE / ".env", CORE.parents[1] / "agentfabric" / "backend" / ".env"):
            if env.exists():
                m = re.search(r'DATABASE_URL="?([^"\n]+)', env.read_text(encoding="utf-8"))
                if m:
                    dsn = m.group(1)
                    break
    if not dsn:
        return None
    try:
        import psycopg
        return psycopg.connect(
            dsn.replace("postgresql+psycopg://", "postgresql://"), connect_timeout=5)
    except Exception:
        return None


@pytest.mark.parametrize("scope,path,visible", [
    ("org.pwc",                    "org.pwc.default.finance", True),   # ancestor
    ("org.pwc.default",            "org.pwc.default.finance", True),   # nearer ancestor
    ("org.pwc.default.finance",    "org.pwc.default.finance", True),   # itself
    ("org.pwc.default.hr",         "org.pwc.default.finance", False),  # THE CASE
    ("org.acme.finance",           "org.pwc.default.finance", False),  # another org
    ("org.pwc.default.finance.x",  "org.pwc.default.finance", False),  # descendant
])
def test_postgres_agrees_with_the_intended_reading(scope, path, visible) -> None:
    """`<@` semantics decided in Postgres, not in my head.

    Getting the operator backwards is the single easiest mistake here and it
    fails OPEN: `@>` would make a workspace binding an ancestor of the org and
    hand it everything. Only the database settles which way round it goes.
    """
    from app.db.session import scope_clause

    con = _conn()
    if con is None:
        pytest.skip("no reachable database")
    where, params = scope_clause(_principal(scope))
    sql = where.replace(":_scopes", "%(_scopes)s")
    with con, con.cursor() as q:
        q.execute(
            "SELECT EXISTS (SELECT 1 FROM (SELECT CAST(%(p)s AS ltree) AS scope_path) t"
            f" WHERE {sql})",
            {"p": path, **params},
        )
        assert q.fetchone()[0] is visible, (
            f"a binding at {scope} {'should' if visible else 'must not'} reach a "
            f"lake at {path}")


# --------------------------------------------------------------------------
# Writes, which the read-path tests did not cover
# --------------------------------------------------------------------------

def test_every_scoped_route_touching_a_lake_narrows() -> None:
    """AUDITED, not listed. The list is what missed `update_lake`.

    The original test named two functions and checked those two. `update_lake`
    was not among them, and it said `WHERE id = :id` and nothing else -- so a
    workspace-scoped binding could reassign the owner and steward of a lake in
    a DIFFERENT workspace. RLS compares `org_id` and both lakes carry the same
    one, so nothing stopped it.

    Deriving the list from the source instead means a NEW route that reads or
    writes a lake is covered the day it is written, rather than the day
    somebody remembers to add it here.
    """
    import ast

    src = (CORE / "app" / "api" / "platform_routes.py").read_text(encoding="utf-8-sig")
    tree = ast.parse(src)

    offenders = []
    for fn in [n for n in ast.walk(tree)
               if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]:
        seg = ast.get_source_segment(src, fn) or ""
        if "get_scoped" not in seg:
            continue                       # not a tenant route at all
        if "helix_lakes" not in seg:
            continue                       # does not touch a lake
        narrows = any(
            isinstance(c, ast.Call) and getattr(c.func, "id", None) == "scope_clause"
            for c in ast.walk(fn)
        )
        if not narrows:
            offenders.append(fn.name)

    assert not offenders, (
        f"these routes read or write `helix_lakes` without scope_clause: "
        f"{offenders}. Row-level security compares org_id only, so a "
        f"workspace-scoped binding reaches every workspace in the org")


def test_the_lake_write_refuses_out_of_scope_rows_by_ROWCOUNT() -> None:
    """A narrowed UPDATE that matches nothing must be a refusal, not a success.

    `UPDATE ... WHERE id = :id AND <scope>` silently affects zero rows when the
    lake is out of scope. Returning 200 there would tell the caller the
    stewardship changed when it did not -- and the ledger entry below it would
    record a change that never happened, which is worse than the leak this
    predicate was added to close.
    """
    import ast

    src = (CORE / "app" / "api" / "platform_routes.py").read_text(encoding="utf-8-sig")
    fn = next(n for n in ast.walk(ast.parse(src))
              if isinstance(n, ast.FunctionDef) and n.name == "update_lake")
    code = "\n".join(
        ast.get_source_segment(src, stmt) or ""
        for stmt in fn.body
        if not (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant)
                and isinstance(stmt.value.value, str))
    )
    assert ".rowcount" in code, (
        "the narrowed UPDATE does not check how many rows it changed, so an "
        "out-of-scope lake returns success and writes a ledger entry for a "
        "change that did not happen")
    assert "not_found" in code, (
        "an out-of-scope lake must be 404, not 403 -- a 403 confirms the lake "
        "is real and in this organisation, which is the fact being withheld")
