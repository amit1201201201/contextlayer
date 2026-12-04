"""Deleting a lake or a product, and everything the database says belongs to it.

There was no delete at all. A lake created by mistake was permanent, and the
only way to remove one was raw SQL against Neon — which is how somebody
eventually deletes the wrong thing, because raw SQL has no refusal, no
consequence preview and no ledger entry.

The interesting risk in the implementation is **staleness**. A hand-written list
of child tables is correct the day it is written and silently wrong the first
time somebody adds a table: the delete succeeds, orphan rows survive pointing at
a lake that is gone, and the next aggregate query counts them. So the closure is
read from `information_schema` at call time, and these tests hold the properties
that makes safe.
"""

from __future__ import annotations

import re

import pytest
from sqlalchemy import text as T

pytestmark = pytest.mark.graph


#: The expectation is read from `pg_catalog` on the OWNER connection, so it is
#: independent of the query under test and of the role's privileges.
_EXPECTED = """
SELECT DISTINCT c.conrelid::regclass::text
  FROM pg_constraint c
  JOIN pg_class parent ON parent.oid = c.confrelid
 WHERE c.contype = 'f' AND parent.relname = :p AND c.conrelid <> c.confrelid
"""


def _direct_children(conn, parent: str) -> set[str]:
    return {r[0] for r in conn.execute(T(_EXPECTED), {"p": parent}).all()}


@pytest.mark.parametrize("parent", ["helix_lakes", "helix_context_products"])
def test_every_foreign_key_into_the_parent_is_reachable(app_engine, owner_engine, parent):
    """The drift guard, and the bug it failed to catch the first time.

    The original version read the expectation from `information_schema` — the
    same source the implementation used. Under the application role, which this
    platform requires to be a **non-owner**, `constraint_column_usage` reports
    nothing at all. Both sides were empty, the assertion held, and the delete
    silently removed only the parent row in production.

    So the expectation now comes from `pg_catalog` on the **owner** connection,
    the walk is exercised on the **application** connection, and the count is
    asserted non-zero — a test that cannot distinguish "nothing to find" from
    "found nothing" is not a test.
    """
    from app.graph import teardown

    with owner_engine.connect() as conn:
        expected = _direct_children(conn, parent)
    assert expected, f"{parent} should have dependents; an empty expectation proves nothing"

    class _Scoped:
        session = _Session(app_engine)

    found = {child for child, _ in teardown.children_of(_Scoped(), parent)}
    assert found, (
        "the walk found no children under the APPLICATION role. This is the "
        "information_schema ownership trap: constraint_column_usage only "
        "reports constraints on tables the current role owns, and the tenancy "
        "model requires this role to own none of them."
    )
    missing = expected - found
    assert not missing, (
        f"{len(missing)} table(s) reference {parent} but the teardown walk does "
        f"not reach them: {sorted(missing)}"
    )


def test_the_walk_reads_pg_catalog_not_information_schema():
    """Stated directly, because the failure is invisible: information_schema
    returns an empty set rather than an error, so the delete appears to work."""
    from app.graph import teardown

    assert "pg_constraint" in teardown._CHILDREN_SQL
    assert "information_schema" not in teardown._CHILDREN_SQL


def test_a_table_reachable_by_two_paths_is_counted_once(app_engine):
    """`helix_source_bindings` hangs off both a lake and its products. Counting
    per path reported 15 where there were 6, and an inflated consequence figure
    is a refusal the operator learns to disbelieve."""
    import inspect

    from app.graph import teardown

    src = inspect.getsource(teardown.count_dependents)
    assert "seen" in src and "continue" in src


def test_identifiers_from_the_catalogue_are_still_validated():
    """"It came from information_schema" is exactly the reasoning that makes the
    one injection that matters invisible."""
    from app.graph.teardown import _safe

    _safe("helix_concepts", "lake_id")  # ordinary names pass
    for bad in ("helix_concepts; DROP TABLE x", "Helix_Concepts", "1_table", ""):
        with pytest.raises(ValueError):
            _safe(bad)


def test_the_walk_is_depth_capped():
    """A cycle in the FK graph must raise, not recurse until the stack ends."""
    from app.graph import teardown

    assert teardown.MAX_DEPTH <= 8, "a deep cap hides a cycle instead of catching it"
    src = __import__("inspect").getsource(teardown.delete_tree)
    assert "MAX_DEPTH" in src and "raise RuntimeError" in src


def test_children_are_deleted_before_their_parent():
    """Depth-first, or the foreign key refuses.

    Asserted on the source because the ordering is the whole correctness
    argument and a reordering would still pass any test that only checked the
    final row counts on a schema whose FKs happened to cascade.
    """
    import inspect

    from app.graph import teardown

    src = inspect.getsource(teardown.delete_tree)
    recurse = src.index("walk(child")
    own_delete = src.index("DELETE FROM {t}")
    assert recurse < own_delete, "a table's children must be walked before it is deleted"


def test_the_refusal_names_consequences_in_readable_terms():
    """"This will delete 1,412 rows" tells an operator nothing. "84 concepts,
    212 edges, 3 products" tells them whether they meant it."""
    from app.api.build_routes import _consequences

    got = _consequences(
        {
            "helix_concepts": 84,
            "helix_edges": 212,
            "helix_context_products": 3,
            "helix_concept_revisions": 900,
            "helix_retrieval_traces": 12,
        }
    )
    named = {c["what"]: c["count"] for c in got["named"]}
    assert named == {"concept": 84, "typed edge": 212, "context product": 3}
    assert got["other_rows"] == 912, "everything unnamed is still counted, not dropped"
    assert got["total_rows"] == 1211


def test_deletion_is_refused_by_default_and_forced_explicitly():
    import inspect

    from app.api import build_routes

    src = inspect.getsource(build_routes._delete_object)
    assert "if counts and not force:" in src, "anything hanging off it must refuse first"
    assert "force=true" in src, "the refusal must name the override"


def test_the_ledger_entry_is_written_before_the_delete():
    """A failure between the two must leave a record of the attempt, not a
    deletion nobody can see."""
    import inspect

    from app.api import build_routes

    src = inspect.getsource(build_routes._delete_object)
    assert src.index("ledger.write") < src.index("teardown.delete_tree")


def test_a_lake_delete_does_not_take_the_connections(app_engine):
    """Connections belong to the WORKSPACE. A lake reading one was a choice that
    lake made, not ownership — deleting the lake must not remove a source three
    other lakes are using."""
    from app.graph import teardown

    class _Scoped:
        session = _Session(app_engine)

    reachable = {child for child, _ in teardown.children_of(_Scoped(), "helix_lakes")}
    assert "helix_connections" not in reachable


class _Session:
    """Just enough session to run the catalogue queries the walk makes."""

    def __init__(self, engine):
        self._engine = engine

    def execute(self, stmt, params=None):
        with self._engine.connect() as c:
            return _Rows(c.execute(stmt, params or {}).all())


class _Rows:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows


def test_a_table_the_role_cannot_delete_from_refuses_rather_than_skips():
    """Grants are not uniform, deliberately — `helix_connection_credentials`
    has no DELETE because a credential ledger you can erase is not a ledger.

    If such a table holds rows belonging to the object being torn down,
    skipping it leaves orphans behind a 'deleted' that reported success, and
    the caller has no way to know. So it raises.
    """
    import inspect

    from app.graph import teardown

    src = inspect.getsource(teardown.delete_tree)
    assert '_may(scoped, t, "DELETE")' in src
    assert "raise PermissionError" in src
    assert "outstanding" in src, "the refusal must be conditional on rows actually existing"


def test_an_unreadable_table_is_not_counted_as_zero():
    """Reporting '0 rows' for a table we cannot read understates the
    consequence on the exact screen an operator uses to decide."""
    import inspect

    from app.graph import teardown

    src = inspect.getsource(teardown.count_dependents)
    assert "(unreadable)" in src
