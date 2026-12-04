"""The isolation guarantee for the Neo4j method, asserted rather than reviewed.

Neo4j has no row-level security. The predicate that RLS would apply for us is
applied by `neo4j_store`, and the failure mode when it is missing is silent: a
query without it returns another tenant's concepts and looks like a successful
search. Nothing about the result says anything is wrong.

So the property is tested directly: **every statement that touches data carries
the scope**. The test drives a fake driver, records every Cypher string the
store emits, and fails if any of them reaches data without the predicate — which
means a future edit that adds an unscoped query fails here rather than in
production.

No Neo4j and no database are needed to run this, which is the point. A guarantee
that can only be checked against a deployed server is a guarantee nobody checks.
"""

from __future__ import annotations

import re
import uuid

import pytest

from app.compile import neo4j_store
from app.compile.neo4j_store import NODE_LABEL, Neo4jStore, rel_type, scope_key

LAKE = uuid.UUID("11111111-1111-1111-1111-111111111111")
PRODUCT = uuid.UUID("22222222-2222-2222-2222-222222222222")
OTHER_LAKE = uuid.UUID("33333333-3333-3333-3333-333333333333")

#: Statements that legitimately carry no scope, because they address the
#: instance rather than any tenant's data. Listed explicitly and matched
#: exactly — a new unscoped statement has to be added here deliberately, in a
#: diff a reviewer sees, rather than slipping past a loose pattern.
SCHEMA_ONLY = ("CREATE CONSTRAINT", "CREATE INDEX")


class _FakeSession:
    def __init__(self, log: list[tuple[str, dict]]) -> None:
        self._log = log

    def __enter__(self) -> "_FakeSession":
        return self

    def __exit__(self, *exc: object) -> bool:
        return False

    def run(self, cypher: str, **params: object) -> list:
        self._log.append((cypher, params))
        return []


class _FakeDriver:
    def __init__(self, log: list[tuple[str, dict]]) -> None:
        self._log = log
        self.databases: list[str | None] = []

    def session(self, database: str | None = None) -> _FakeSession:
        self.databases.append(database)
        return _FakeSession(self._log)

    def verify_connectivity(self) -> None:
        return None

    def close(self) -> None:
        return None


@pytest.fixture
def recorded(monkeypatch) -> tuple[Neo4jStore, list[tuple[str, dict]]]:
    log: list[tuple[str, dict]] = []
    store = Neo4jStore("bolt://unused:7687", database="testdb")
    monkeypatch.setattr(Neo4jStore, "_driver", lambda self: _FakeDriver(log))
    return store, log


GRAPH = "a-graph"

#: Methods that do not touch tenant data, and so are exempt from the scope
#: assertion. Listed EXPLICITLY: the coverage test below fails when a new public
#: method appears in neither this set nor the exercise, so a future method
#: cannot quietly escape the guarantee by being forgotten.
NOT_DATA_PATHS = frozenset(
    {
        "available",              # connectivity probe, no query
        "ensure_schema",          # DDL; instance-wide by nature
        "ensure_entity_schema",
        "ensure_context_schema",
        "ensure_instance_schema",
    }
)


def _exercise_every_data_path(store: Neo4jStore, scope: str) -> None:
    """Call everything on the store that reaches data.

    Kept as one helper so the scope assertions and the coverage assertion below
    are driven by the same list and cannot drift apart.
    """
    node = {
        "path": "a", "title": "A", "description": "", "namespace": "n",
        "node_type": "Entity", "lifecycle": "active", "sensitivity": "low",
    }
    entity = {
        "entity_type": "Customer", "name": "Customer", "name_key": "customer",
        "properties": {"label": "Customer"}, "mentions": 0,
    }
    instance = {**entity, "name": "Acme", "name_key": "acme", "evidence": []}
    source = {
        "source_key": "sales.customers", "connection": "wh", "schema": "sales",
        "table": "customers", "kind": "table", "row_estimate": 10,
        "column_count": 3, "purpose": "", "grain": "", "update_pattern": "",
        "caveats": [], "column_semantics": "{}",
    }

    # -- the concept projection --------------------------------------------
    store.replace_scope(scope, [node], [{"from_path": "a", "to_path": "a",
                                         "edge_type": "part_of"}])
    store.read_nodes(scope, 10)
    store.read_edges(scope)
    store.count(scope)
    store.seed(scope, ["term"], 10)
    store.expand(scope, ["a"], hops=3, limit=10)

    # -- the context layer --------------------------------------------------
    store.merge_entities(scope, GRAPH, [entity])
    store.merge_sources(scope, GRAPH, [source])
    store.merge_grounding(scope, GRAPH, [{"entity_type": "Customer",
                                          "entity_key": "customer",
                                          "source_key": "sales.customers",
                                          "columns": ["id"]}])
    store.merge_context_relationships(scope, GRAPH, [{
        "rel_type": "PLACES", "from_type": "Customer", "from_key": "customer",
        "to_type": "Customer", "to_key": "customer", "join_left": "",
        "join_right": "", "origin": "inferred", "description": "",
    }])

    # -- the records layer ---------------------------------------------------
    store.merge_instances(scope, GRAPH, [instance])
    store.merge_instance_relationships(scope, GRAPH, [{
        "rel_type": "PARTNERED_WITH", "from_type": "Customer", "from_key": "acme",
        "to_type": "Customer", "to_key": "acme", "evidence": [],
    }])

    # -- reading it back -----------------------------------------------------
    store.entity_graph(scope, GRAPH, limit=10)
    store.counts(scope, GRAPH)
    store.search_context(scope, GRAPH, ["term"], limit=10)
    # The unfiltered read. It takes no terms, so nothing about the QUERY
    # narrows it — the scope predicate is the only thing standing between
    # this and every tenant's graph.
    store.overview(scope, GRAPH, limit=10)
    store.joins_between(scope, GRAPH, ["Customer"])
    store.walk(scope, GRAPH, "Customer", hops=2, limit=10)

    # -- targeted removal, the incremental path ------------------------------
    #
    # These DELETE, which makes the scope predicate matter more here than
    # anywhere else in this file: an unscoped read returns another tenant's
    # data and is recoverable, an unscoped delete is not.
    store.source_keys(scope, GRAPH)
    store.delete_sources(scope, GRAPH, ["sales.customers"])
    store.delete_entities(scope, GRAPH, [{"entity_type": "Customer",
                                          "name_key": "customer"}])
    store.delete_instances(scope, GRAPH, [{"entity_type": "Customer",
                                           "name_key": "acme"}])
    store.delete_instances_from(scope, GRAPH, ["context/documents/a.md"])
    store.delete_context_relationships(scope, GRAPH, [{
        "rel_type": "PLACES", "from_type": "Customer", "from_key": "customer",
        "to_type": "Customer", "to_key": "customer",
    }])

    # -- releasing and tearing down -----------------------------------------
    store.snapshot_graph(scope, GRAPH, f"{GRAPH}@1.0.0")
    store.drop_graph(scope, GRAPH)
    store.drop_scope(scope)
    store.drop_everything_in_scope(scope)


def test_every_public_method_is_either_exercised_or_declared_exempt() -> None:
    """A new method cannot escape the scope guarantee by being forgotten.

    The isolation test can only prove something about statements it caused, so a
    method nobody calls is a method nobody has checked — and the failure that
    creates is silent, because an unscoped query returns another tenant's data
    and looks like a successful search.

    So coverage itself is asserted. Add a public method and this fails until it
    is either exercised above or named in `NOT_DATA_PATHS`, which is a decision
    somebody makes in a diff a reviewer can see.
    """
    import inspect

    public = {
        name
        for name, _ in inspect.getmembers(Neo4jStore, inspect.isfunction)
        if not name.startswith("_")
    }
    source = inspect.getsource(_exercise_every_data_path)
    exercised = {name for name in public if f"store.{name}(" in source}
    missed = public - exercised - NOT_DATA_PATHS
    assert not missed, (
        "these store methods reach data and no test proves they carry the "
        f"tenant scope: {sorted(missed)}"
    )


def test_every_data_statement_carries_the_scope(recorded) -> None:
    store, log = recorded
    scope = scope_key(LAKE, None)
    _exercise_every_data_path(store, scope)

    assert log, "the fake driver recorded nothing — the test proves nothing"

    unscoped: list[str] = []
    for cypher, params in log:
        if cypher.lstrip().startswith(SCHEMA_ONLY):
            continue
        # Both halves matter. The parameter alone would pass a statement that
        # accepts `$scope` and never uses it; the text alone would pass one
        # that names the property and binds nothing to it.
        if "$scope" not in cypher or "scope" not in params:
            unscoped.append(cypher)

    assert not unscoped, (
        "these statements reach data without a scope predicate:\n  "
        + "\n  ".join(unscoped)
    )


def test_traversal_scopes_both_endpoints(recorded) -> None:
    """A walk constrained only at its start leaves the tenant on hop one.

    This is the specific cross-tenant read the design exists to prevent, and it
    is invisible at runtime: the extra nodes simply appear in the answer.
    """
    store, log = recorded
    scope = scope_key(LAKE, None)
    store.expand(scope, ["a"], hops=3, limit=10)

    cypher = log[-1][0]
    scoped_matches = re.findall(rf"{NODE_LABEL} \{{scope: \$scope", cypher)
    assert len(scoped_matches) >= 2, (
        "expand() must constrain the destination as well as the origin; "
        f"found {len(scoped_matches)} scoped node pattern(s) in:\n{cypher}"
    )


def test_relationship_write_scopes_both_endpoints(recorded) -> None:
    store, log = recorded
    scope = scope_key(LAKE, None)
    store.replace_scope(
        scope,
        [{"path": "a", "title": "A", "description": "", "namespace": "",
          "node_type": "Entity", "lifecycle": "active", "sensitivity": "low"},
         {"path": "b", "title": "B", "description": "", "namespace": "",
          "node_type": "Entity", "lifecycle": "active", "sensitivity": "low"}],
        [{"from_path": "a", "to_path": "b", "edge_type": "part_of"}],
    )
    rel_stmts = [c for c, _ in log if "CREATE (a)-[" in c]
    assert rel_stmts, "no relationship statement was emitted"
    for cypher in rel_stmts:
        assert len(re.findall(r"\{scope: \$scope", cypher)) >= 2, (
            "a relationship must match both endpoints inside the scope, or it "
            f"can link across tenants:\n{cypher}"
        )


def test_scopes_are_distinct_per_lake_and_product() -> None:
    """Two tenants, and a product overlay, must never collide on one key."""
    assert scope_key(LAKE, None) != scope_key(OTHER_LAKE, None)
    assert scope_key(LAKE, None) != scope_key(LAKE, PRODUCT)
    assert scope_key(LAKE, PRODUCT) != scope_key(OTHER_LAKE, PRODUCT)
    # Built from ids, so a rename cannot orphan or merge a subgraph.
    assert str(LAKE) in scope_key(LAKE, None)


def test_named_database_is_honoured(monkeypatch) -> None:
    """An Enterprise deployment isolating by database must actually get it."""
    log: list[tuple[str, dict]] = []
    driver = _FakeDriver(log)
    store = Neo4jStore("bolt://unused:7687", database="tenant_a")
    monkeypatch.setattr(Neo4jStore, "_driver", lambda self: driver)
    store.count(scope_key(LAKE, None))
    assert driver.databases == ["tenant_a"]


@pytest.mark.parametrize(
    "hostile",
    ["x;DROP ALL", "MATCH(n)", "a`b", "x]->(y)", "1leading", "", "a" * 70],
)
def test_relationship_types_reject_anything_but_an_identifier(hostile: str) -> None:
    """The one value interpolated into a statement, so the one to prove safe."""
    with pytest.raises(ValueError):
        rel_type(hostile)


def test_relationship_types_normalise_the_registry_forms() -> None:
    assert rel_type("part_of") == "PART_OF"
    assert rel_type("instance-of") == "INSTANCE_OF"
    # Trailing whitespace is stripped, not smuggled into the statement: in
    # Python `$` matches before a trailing newline, so a `$`-anchored guard
    # would have let "PART_OF\n" through into interpolated Cypher.
    assert rel_type("part_of\n") == "PART_OF"


def test_hop_count_is_clamped(recorded) -> None:
    """An unbounded walk on a dense graph returns most of it. The bound is a
    contract, so a caller cannot widen it by passing a larger number."""
    store, log = recorded
    store.expand(scope_key(LAKE, None), ["a"], hops=99, limit=10)
    cypher = log[-1][0]
    hop_range = re.search(r"\*1\.\.(\d+)", cypher)
    assert hop_range and int(hop_range.group(1)) <= 5, cypher


class _FakeScoped:
    """A session that returns one registered connection row."""

    def __init__(self, row: dict) -> None:
        self._row = row
        self.session = self

    def execute(self, *_a, **_k):  # noqa: ANN001, ANN201
        row = self._row

        class _R:
            @staticmethod
            def mappings():
                class _M:
                    @staticmethod
                    def first():
                        return row

                return _M()

        return _R()


def test_credentials_are_assembled_from_config_AND_vault(monkeypatch) -> None:
    """The username lives in `config`, the password in the vault. Both are read.

    This is the regression that shipped: the username was read from the vault
    only, so `auth` was None and the driver connected with no auth token —
    while `:test` kept passing, because the test route merges the vault into
    config before calling the connector and this function does not.

    A connection reporting Healthy while the method reports itself unavailable
    is the exact symptom, and neither side says anything about credentials.
    """
    from app.connect import vault

    monkeypatch.setattr(vault, "get", lambda *_a, **_k: {"password": "pw-from-vault"})
    scoped = _FakeScoped(
        {
            "id": uuid.uuid4(),
            "config": {"uri": "neo4j+s://x.databases.neo4j.io", "username": "user-from-config"},
            "credential_ref": "ref-123",
        }
    )

    store = neo4j_store.open_store(scoped)
    assert store is not None
    assert store.auth == ("user-from-config", "pw-from-vault"), (
        "auth must combine the config-held username with the vault-held password; "
        f"got {store.auth!r}"
    )


def test_open_store_returns_none_when_nothing_is_registered() -> None:
    """`available()` must be able to explain, so the lookup must not raise."""

    class _NoTable:
        class session:  # noqa: N801 - stands in for a session object
            @staticmethod
            def execute(*_a, **_k):
                raise RuntimeError("relation helix_connections does not exist")

    assert neo4j_store.open_store(_NoTable()) is None
