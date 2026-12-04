"""A Neo4j instance Helix can talk to, and the one place a scope is enforced.

**Isolation is by scope property, applied structurally.** Neo4j has no
row-level security, so the predicate that RLS would apply for us has to be
applied by us — on every read, every write and every delete. Getting that
"mostly right" is indistinguishable from getting it wrong, because the failure
is silent: a query that forgets the predicate returns another tenant's
concepts and looks like a successful search.

So the guarantee here is **structural, not disciplinary**:

* :func:`scope_key` is the only place a scope string is built;
* no caller ever writes Cypher. Every statement in the product lives in this
  module, takes ``scope`` as a required argument, and injects it itself. A
  caller cannot omit a predicate it never writes.

That is the same shape ``rdf_store.graph_iri()`` uses for named graphs, chosen
for the same reason.

**Per-database isolation is supported and not required.** A connection whose
config names a ``database`` gets that database — which is what an Enterprise
deployment wanting hard separation should do. Community offers one database, so
the scope property is what makes the method work there at all, and it stays
applied in both cases. Two tenants in one database is the case the predicate
has to survive; two tenants in two databases is the case where it costs
nothing.

**Configuration comes from a registered connection, never the environment.** An
env var would put one customer's graph in a process-wide global, which is the
single thing a multi-tenant deployment cannot survive. Several Neo4j
connections may be registered at once; :func:`open_store` takes the one a
product is bound to, and falls back to the oldest active connection while that
binding does not exist yet.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession

#: The single label every projected concept carries. Ontology-derived labels
#: are additive on top of this one (see `_labels`), never a replacement for it:
#: teardown and the scope predicate both match on it, so a node that lost it
#: would become unreachable to this module while remaining in the database.
NODE_LABEL = "HelixConcept"

#: The common label on every EXTRACTED entity, carried alongside its ontology
#: type (`:HelixEntity:Company`). Two labels rather than one because they answer
#: different questions: the ontology type is what a reader browses by, and this
#: one is what scoping, counting and teardown match on. Matching on the ontology
#: type instead would mean teardown had to know every type an ontology ever
#: defined — including the ones removed from it since.
ENTITY_LABEL = "HelixEntity"

#: A table, file or endpoint an entity is grounded in. Its own label so a
#: teardown, a count and an explorer query can all address "the sources in this
#: graph" without enumerating entity types — and so a reader in Neo4j Browser
#: can see the meaning layer and the physical layer as two distinct things,
#: which is the distinction a context layer exists to draw.
SOURCE_LABEL = "HelixSource"

#: An extracted RECORD — `Acme Ltd`, not `Customer`. Its own label because a
#: type and an instance of it are different things and a graph that stored them
#: under one label could not answer either question cleanly: "what does this
#: estate mean" would return Acme Ltd, and "which customers are named" would
#: return the word Customer.
#:
#: Three layers, and each source kind contributes what it honestly can:
#:
#:   (:HelixEntity:Customer)                      the meaning — from the ontology
#:     -[:GROUNDED_IN]-> (:HelixSource)           the physical — from a database
#:   (:HelixInstance:Customer {name:'Acme Ltd'})  the records — from documents
#:     -[:INSTANCE_OF]-> (:HelixEntity:Customer)
#:
#: A database contributes the first two and never the third: its records stay in
#: the database, which is the whole point of a context layer. Documents
#: contribute the third, because a document has no schema to ground and its
#: content IS the evidence.
INSTANCE_LABEL = "HelixInstance"

CONNECTOR_KIND = "neo4j"

#: Relationship types are written as real Neo4j types rather than a property on
#: a single generic type, because the graph is meant to be legible in Neo4j
#: Browser to somebody who does not know Helix — `(:HelixConcept)-[:PART_OF]->`
#: reads; `-[:REL {edge_type:'part_of'}]->` does not.
#:
#: That means the type is interpolated into the statement, which Cypher cannot
#: parameterise. It is therefore validated against this pattern and nothing
#: else is ever interpolated anywhere in this module. Types originate in
#: `helix_edge_type_registry`, so this rejects corruption rather than user
#: input — but it rejects it at the point of use, which is where an injection
#: would land.
#:
#: `\Z` and not `$`: in Python `$` also matches immediately before a trailing
#: newline, so `"AB\n"` satisfied a `$`-anchored pattern and would have been
#: interpolated into a statement with a line break inside the relationship
#: type. Harmless there by luck rather than by design, and exactly the kind of
#: near-miss an injection guard must not depend on.
_SAFE_TYPE = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]{0,63}\Z")

#: How many rows go to the server per round trip. Large enough that a real lake
#: is a handful of trips, small enough that one statement never carries a
#: multi-megabyte parameter map.
BATCH = 1000


def scope_key(lake_id: uuid.UUID, product_id: uuid.UUID | None) -> str:
    """The one place a scope value is constructed.

    Built from ids rather than names so a rename cannot orphan a subgraph, and
    product-scoped nodes are distinct from the lake's shared ones — the same
    overlay boundary every other store enforces.
    """
    return f"lake/{lake_id}" + (f"/product/{product_id}" if product_id else "/shared")


def node_label(entity_type: str) -> str:
    """An ontology entity key as a Neo4j label, or a refusal.

    The same guard as `rel_type` and for the same reason — a label is
    interpolated into the statement because Cypher cannot parameterise one. The
    ontology validates its keys when a person edits them, so this rejects
    corruption rather than input; it rejects it at the point of use, which is
    where an injection would land.

    Not upper-cased, unlike a relationship type: Neo4j labels are conventionally
    PascalCase and the ontology already stores them that way, so `Company` stays
    `Company` and reads correctly in Browser.
    """
    key = (entity_type or "").strip().replace("-", "_").replace(" ", "_")
    if not _SAFE_TYPE.match(key):
        msg = f"unsafe entity label from the ontology: {entity_type!r}"
        raise ValueError(msg)
    return key


def rel_type(edge_type: str) -> str:
    """A registry edge key as a Neo4j relationship type, or a refusal.

    Returns the safe upper-case form. Raises on anything that is not a plain
    identifier rather than sanitising it into something that silently means
    something else.
    """
    key = (edge_type or "").strip().upper().replace("-", "_").replace(" ", "_")
    if not _SAFE_TYPE.match(key):
        msg = f"unsafe relationship type from the edge registry: {edge_type!r}"
        raise ValueError(msg)
    return key


@dataclass
class StoreResult:
    rows: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


class Neo4jStore:
    """One registered Neo4j instance, scoped to one lake or product.

    Holds no driver at construction. `available()` is asked to render a picker
    and must answer `False` rather than raise when the driver is missing or the
    server is unreachable — the same lesson `InProcessStore` records, where
    building the backend in `__init__` made `available()` unreachable on exactly
    the deployment whose answer mattered.
    """

    def __init__(
        self,
        uri: str,
        *,
        auth: tuple[str, str] | None = None,
        database: str | None = None,
        connection_id: uuid.UUID | None = None,
    ) -> None:
        self.uri = uri
        self.auth = auth
        #: None means the server's default database. Naming one is how an
        #: Enterprise deployment gets per-tenant separation; the scope predicate
        #: is applied either way.
        self.database = database or None
        self.connection_id = connection_id

    # ----------------------------------------------------------- driver
    def _driver(self) -> Any:
        """Lazily import and connect.

        Imported inside the function, like every other optional dependency in
        this service, so that a deployment which never uses Neo4j does not carry
        the driver and this module still imports for the registry.
        """
        import neo4j  # noqa: PLC0415

        return neo4j.GraphDatabase.driver(self.uri, auth=self.auth)

    def available(self) -> tuple[bool, str | None]:
        """`(usable, why not)`. Never raises — this renders a picker."""
        try:
            import neo4j  # noqa: F401,PLC0415
        except ImportError:
            return False, (
                'The neo4j driver is not installed. Install the "neo4j" extra '
                "to use this method."
            )
        try:
            drv = self._driver()
            try:
                drv.verify_connectivity()
            finally:
                drv.close()
        except Exception as exc:  # noqa: BLE001
            return False, f"Cannot reach Neo4j at {self.uri}: {exc}"
        return True, None

    def _run(self, cypher: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        drv = self._driver()
        try:
            with drv.session(database=self.database) as s:
                return [r.data() for r in s.run(cypher, **params)]
        finally:
            drv.close()

    # ----------------------------------------------------------- schema
    def ensure_schema(self) -> None:
        """Constraints and indexes this projection relies on. Idempotent.

        The uniqueness constraint is on `(scope, path)` rather than `path`
        alone. Path is unique within a lake, not across the instance, and a
        constraint on path alone would make the second tenant's compile fail
        with a constraint violation on a concept that is legitimately theirs.
        """
        self._run(
            f"CREATE CONSTRAINT helix_concept_scope_path IF NOT EXISTS "
            f"FOR (c:{NODE_LABEL}) REQUIRE (c.scope, c.path) IS UNIQUE",
            {},
        )
        self._run(
            f"CREATE INDEX helix_concept_scope IF NOT EXISTS "
            f"FOR (c:{NODE_LABEL}) ON (c.scope)",
            {},
        )

    # ----------------------------------------------------------- write
    def replace_scope(
        self, scope: str, nodes: list[dict[str, Any]], edges: list[dict[str, Any]]
    ) -> tuple[int, int]:
        """Swap this scope's subgraph for the one described. Returns counts.

        A replace rather than a merge-on-top, so a recompile that removed a
        concept actually removes it. Appending would leave retired concepts
        answering questions forever, which is the failure the bundle method
        avoids by writing the archive whole.

        **Not a single transaction, deliberately.** A lake of any size exceeds
        what one transaction should hold, and the alternative — a partial
        commit that leaves half a graph — is guarded by the caller instead: the
        projection is only ever entered after the spine has committed, and it
        is safe to re-run because it starts by clearing the scope.
        """
        self.ensure_schema()
        self.drop_scope(scope)

        written = 0
        for i in range(0, len(nodes), BATCH):
            chunk = nodes[i : i + BATCH]
            self._run(
                f"UNWIND $rows AS row "
                f"CREATE (c:{NODE_LABEL}) "
                f"SET c = row, c.scope = $scope",
                {"rows": chunk, "scope": scope},
            )
            written += len(chunk)

        # Grouped by type because the type cannot be parameterised, so one
        # statement per distinct type keeps the interpolation to a validated
        # constant and still batches the rows underneath it.
        by_type: dict[str, list[dict[str, Any]]] = {}
        for e in edges:
            by_type.setdefault(rel_type(e["edge_type"]), []).append(e)

        related = 0
        for rtype, rows in by_type.items():
            for i in range(0, len(rows), BATCH):
                chunk = rows[i : i + BATCH]
                self._run(
                    f"UNWIND $rows AS row "
                    f"MATCH (a:{NODE_LABEL} {{scope: $scope, path: row.from_path}}) "
                    f"MATCH (b:{NODE_LABEL} {{scope: $scope, path: row.to_path}}) "
                    f"CREATE (a)-[r:{rtype}]->(b) "
                    f"SET r.scope = $scope, r.edge_type = row.edge_type",
                    {"rows": chunk, "scope": scope},
                )
                related += len(chunk)

        return written, related

    def drop_everything_in_scope(self, scope: str) -> int:
        """Remove EVERY layer this module writes for a scope. Idempotent.

        What `teardown` needs, and what `drop_scope` is not: that one clears the
        concept projection alone, so a product leaving this method kept its
        whole context graph — meaning, sources and records — live in an instance
        nothing would ever read again. The SPI calls that out as the exact
        failure teardown exists to prevent: a second answer to every question,
        sitting in a store somebody will eventually query.

        Matched on the labels rather than on a graph id, because teardown is
        asked to remove this method's representation for a SCOPE and a scope may
        hold more than one graph — including snapshots a released version pinned.
        Leaving those behind would be the same bug with a longer fuse.
        """
        rows = self._run(
            f"MATCH (n) WHERE n.scope = $scope AND "
            f"  (n:{NODE_LABEL} OR n:{ENTITY_LABEL} OR n:{SOURCE_LABEL} "
            f"   OR n:{INSTANCE_LABEL}) "
            f"WITH n LIMIT 500000 DETACH DELETE n RETURN count(n) AS n",
            {"scope": scope},
        )
        return int(rows[0]["n"]) if rows else 0

    def drop_scope(self, scope: str) -> int:
        """Remove everything in this scope. Idempotent, and counts what it did.

        `DETACH DELETE` so relationships go with their nodes — a relationship
        whose endpoints were deleted is not merely orphaned in Neo4j, it makes
        the delete fail.
        """
        rows = self._run(
            f"MATCH (c:{NODE_LABEL} {{scope: $scope}}) "
            f"WITH c LIMIT 100000 DETACH DELETE c RETURN count(c) AS n",
            {"scope": scope},
        )
        return int(rows[0]["n"]) if rows else 0

    # ----------------------------------------------------------- read
    def read_nodes(self, scope: str, limit: int) -> list[dict[str, Any]]:
        return self._run(
            f"MATCH (c:{NODE_LABEL} {{scope: $scope}}) "
            f"RETURN c.path AS path, c.title AS title, c.namespace AS namespace, "
            f"       c.node_type AS node_type, c.lifecycle AS lifecycle, "
            f"       c.sensitivity AS sensitivity "
            f"ORDER BY c.path LIMIT $limit",
            {"scope": scope, "limit": int(limit)},
        )

    def read_edges(self, scope: str, limit: int = 4000) -> list[dict[str, Any]]:
        return self._run(
            f"MATCH (a:{NODE_LABEL} {{scope: $scope}})-[r]->(b:{NODE_LABEL} {{scope: $scope}}) "
            f"RETURN a.path AS from_path, b.path AS to_path, "
            f"       coalesce(r.edge_type, type(r)) AS edge_type LIMIT $limit",
            {"scope": scope, "limit": int(limit)},
        )

    def count(self, scope: str) -> int:
        rows = self._run(
            f"MATCH (c:{NODE_LABEL} {{scope: $scope}}) RETURN count(c) AS n",
            {"scope": scope},
        )
        return int(rows[0]["n"]) if rows else 0

    def seed(self, scope: str, terms: list[str], limit: int) -> list[dict[str, Any]]:
        """Concepts whose title or description mentions any term.

        Lexical, on purpose, for the first cut: the vector seed lives in
        pgvector where the embeddings already are, and duplicating them into a
        projection would make a second copy of something that is not this
        store's to own. This is the fallback for when no embedding is available.
        """
        return self._run(
            f"MATCH (c:{NODE_LABEL} {{scope: $scope}}) "
            f"WITH c, [t IN $terms WHERE toLower(coalesce(c.title,'') + ' ' + "
            f"    coalesce(c.description,'')) CONTAINS t] AS hits "
            f"WHERE size(hits) > 0 "
            f"RETURN c.path AS path, c.title AS title, c.node_type AS node_type, "
            f"       size(hits) AS score "
            f"ORDER BY score DESC, c.path LIMIT $limit",
            {"scope": scope, "terms": [t.lower() for t in terms], "limit": int(limit)},
        )

    def expand(
        self, scope: str, paths: list[str], *, hops: int, limit: int
    ) -> list[dict[str, Any]]:
        """Neighbours of the seed set, out to `hops`, with the path that got there.

        **This is the whole argument for the method** — the reachable set, and
        the route, in one query. The hop bound is interpolated because Cypher
        cannot parameterise a range quantifier; it is coerced to an int and
        clamped by the caller, and it is the only other interpolation in this
        module.

        Both endpoints carry the scope predicate. A traversal that constrained
        only the starting node would walk out of the tenant on the first hop,
        which is precisely the silent cross-tenant read this design exists to
        prevent.
        """
        h = max(1, min(int(hops), 5))
        return self._run(
            f"MATCH (s:{NODE_LABEL} {{scope: $scope}}) WHERE s.path IN $paths "
            f"MATCH p = (s)-[*1..{h}]-(n:{NODE_LABEL} {{scope: $scope}}) "
            f"WHERE n.path <> s.path "
            f"WITH n, s, min(length(p)) AS hops, "
            f"     head([rel IN relationships(p) | coalesce(rel.edge_type, type(rel))]) AS via "
            f"RETURN n.path AS path, n.title AS title, n.node_type AS node_type, "
            f"       hops, via, s.path AS from_path "
            f"ORDER BY hops, n.path LIMIT $limit",
            {"scope": scope, "paths": paths, "limit": int(limit)},
        )

    # ------------------------------------------------- the extracted entity graph
    #
    # A SECOND SHAPE IN THE SAME STORE, and deliberately not a second store.
    #
    # `replace_scope` above projects committed CONCEPTS — the semantic layer, one
    # node per concept path. The methods below write the graph the Neo4j pipeline
    # EXTRACTS from documents: instances, labelled with the frozen ontology's own
    # entity types, so `(:Company)-[:PARTNERED_WITH]->(:Company)` reads in Neo4j
    # Browser to somebody who has never heard of Helix.
    #
    # They share this class because they must share the scope chokepoint. A
    # separate module would be a second place that builds Cypher, and the
    # guarantee this file exists to provide — that no statement can omit the
    # tenant predicate — is only worth anything while there is exactly one.
    #
    # `graph_id` is the operator's own name for a graph and is carried on every
    # node, but it is NOT the boundary: `scope` still is. Two products that
    # choose the same graph name write into the same Neo4j instance and must
    # still not see each other, so every statement below matches on both.

    def ensure_entity_schema(self, scope: str) -> None:
        """Constraints for the extracted graph. Idempotent.

        Uniqueness on `(scope, graph_id, entity_type, name)` is what makes the
        build idempotent: re-running MERGEs onto the same nodes instead of
        doubling the graph. Without it a second build silently produces two of
        everything, which reads as a much richer graph than the corpus supports.
        """
        self._run(
            f"CREATE CONSTRAINT helix_entity_identity IF NOT EXISTS "
            f"FOR (e:{ENTITY_LABEL}) "
            f"REQUIRE (e.scope, e.graph_id, e.entity_type, e.name_key) IS UNIQUE",
            {},
        )
        self._run(
            f"CREATE INDEX helix_entity_graph IF NOT EXISTS "
            f"FOR (e:{ENTITY_LABEL}) ON (e.scope, e.graph_id)",
            {},
        )

    def merge_entities(
        self, scope: str, graph_id: str, rows: list[dict[str, Any]]
    ) -> int:
        """Upsert extracted entities. Returns how many were written.

        Grouped by type so the ontology's entity key becomes a real Neo4j label
        — the type cannot be parameterised, so one validated constant is
        interpolated per group and every row underneath it is still bound.

        `ON CREATE` / `ON MATCH` are split so a re-run enriches rather than
        overwrites: a later mention that carries a property the first did not
        adds it, and one that carries nothing does not blank what is there.
        """
        by_type: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            by_type.setdefault(node_label(r["entity_type"]), []).append(r)

        written = 0
        for label, group in by_type.items():
            for i in range(0, len(group), BATCH):
                chunk = group[i : i + BATCH]
                # APOC IS NOT ASSUMED. `apoc.map.mergeMaps` would be the natural
                # way to merge properties server-side, and it is absent on Aura
                # Free and on any instance nobody has installed it into — which
                # is precisely the deployment most likely to be a first trial.
                # Properties are merged in Python before they reach here, so
                # plain Cypher is enough and the build runs anywhere.
                self._run(
                    f"UNWIND $rows AS row "
                    f"MERGE (e:{ENTITY_LABEL}:{label} {{scope: $scope, graph_id: $gid, "
                    f"        entity_type: row.entity_type, name_key: row.name_key}}) "
                    f"ON CREATE SET e.name = row.name, e.created_at = datetime() "
                    f"SET e += row.properties, "
                    f"    e.mentions = coalesce(e.mentions, 0) + row.mentions, "
                    f"    e.updated_at = datetime()",
                    {"rows": chunk, "scope": scope, "gid": graph_id},
                )
                written += len(chunk)
        return written

    # ------------------------------------------------------ the context layer
    #
    # WHERE MEANING MEETS THE SOURCE. These write the half of the graph that
    # makes it a context layer rather than a vocabulary: the tables and columns
    # each entity is realised by, and the joins that realise each relationship.
    #
    # No row data passes through here. A source node describes a table — its
    # name, its column count, its row ESTIMATE — and never its contents, which
    # is what keeps a billion-row table exactly as large in this graph as a
    # ten-row one.

    def ensure_context_schema(self, scope: str) -> None:
        """Constraints for source nodes. Idempotent."""
        self._run(
            f"CREATE CONSTRAINT helix_source_identity IF NOT EXISTS "
            f"FOR (s:{SOURCE_LABEL}) "
            f"REQUIRE (s.scope, s.graph_id, s.source_key) IS UNIQUE",
            {},
        )

    def merge_sources(self, scope: str, graph_id: str, rows: list[dict[str, Any]]) -> int:
        """Upsert the tables an ontology is grounded in."""
        if not rows:
            return 0
        seen: dict[str, dict[str, Any]] = {r["source_key"]: r for r in rows}
        written = 0
        batch = list(seen.values())
        for i in range(0, len(batch), BATCH):
            chunk = batch[i : i + BATCH]
            self._run(
                f"UNWIND $rows AS row "
                f"MERGE (s:{SOURCE_LABEL} {{scope: $scope, graph_id: $gid, "
                f"        source_key: row.source_key}}) "
                f"SET s.connection = row.connection, s.schema = row.schema, "
                f"    s.table = row.table, s.kind = row.kind, "
                f"    s.row_estimate = row.row_estimate, "
                f"    s.column_count = row.column_count, "
                # The derived semantics. `coalesce` on the way in so a table the
                # enrichment could not describe keeps whatever it had rather than
                # having its prose blanked by a partial run.
                f"    s.purpose = coalesce(row.purpose, s.purpose), "
                f"    s.grain = coalesce(row.grain, s.grain), "
                f"    s.update_pattern = coalesce(row.update_pattern, s.update_pattern), "
                f"    s.caveats = row.caveats, "
                f"    s.column_semantics = coalesce(row.column_semantics, s.column_semantics), "
                f"    s.updated_at = datetime()",
                {"rows": chunk, "scope": scope, "gid": graph_id},
            )
            written += len(chunk)
        return written

    def merge_grounding(self, scope: str, graph_id: str, rows: list[dict[str, Any]]) -> int:
        """Link each entity to the table and columns that realise it.

        `columns` on the edge rather than the node, because the same table can
        ground two entities through different columns — and an edge that said
        only "these are related" would lose the part a reader actually needs.
        """
        if not rows:
            return 0
        written = 0
        for i in range(0, len(rows), BATCH):
            chunk = rows[i : i + BATCH]
            res = self._run(
                f"UNWIND $rows AS row "
                f"MATCH (e:{ENTITY_LABEL} {{scope: $scope, graph_id: $gid, "
                f"       entity_type: row.entity_type, name_key: row.entity_key}}) "
                f"MATCH (s:{SOURCE_LABEL} {{scope: $scope, graph_id: $gid, "
                f"       source_key: row.source_key}}) "
                f"MERGE (e)-[g:GROUNDED_IN]->(s) "
                f"SET g.scope = $scope, g.graph_id = $gid, g.columns = row.columns "
                f"RETURN count(g) AS n",
                {"rows": chunk, "scope": scope, "gid": graph_id},
            )
            written += int(res[0]["n"]) if res else 0
        return written

    def merge_context_relationships(
        self, scope: str, graph_id: str, rows: list[dict[str, Any]]
    ) -> int:
        """Relationships between entity TYPES, carrying how they are realised.

        `origin` separates a foreign key the database declares from a join a
        model inferred. Both are useful and they are not the same claim, so a
        reader can weigh them — and a query planner can prefer the declared one.
        """
        if not rows:
            return 0
        by_type: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            by_type.setdefault(rel_type(r["rel_type"]), []).append(r)

        written = 0
        for rtype, group in by_type.items():
            for i in range(0, len(group), BATCH):
                chunk = group[i : i + BATCH]
                res = self._run(
                    f"UNWIND $rows AS row "
                    f"MATCH (a:{ENTITY_LABEL} {{scope: $scope, graph_id: $gid, "
                    f"       entity_type: row.from_type, name_key: row.from_key}}) "
                    f"MATCH (b:{ENTITY_LABEL} {{scope: $scope, graph_id: $gid, "
                    f"       entity_type: row.to_type, name_key: row.to_key}}) "
                    f"MERGE (a)-[r:{rtype}]->(b) "
                    f"SET r.scope = $scope, r.graph_id = $gid, r.rel_type = row.rel_type, "
                    f"    r.join_left = row.join_left, r.join_right = row.join_right, "
                    f"    r.origin = row.origin, r.description = row.description "
                    f"RETURN count(r) AS n",
                    {"rows": chunk, "scope": scope, "gid": graph_id},
                )
                written += int(res[0]["n"]) if res else 0
        return written

    # ------------------------------------------------------- extracted records
    #
    # Only documents reach here. A database's records are not copied into the
    # graph — the context layer above says which table holds them, and the query
    # goes there.

    def ensure_instance_schema(self, scope: str) -> None:
        self._run(
            f"CREATE CONSTRAINT helix_instance_identity IF NOT EXISTS "
            f"FOR (i:{INSTANCE_LABEL}) "
            f"REQUIRE (i.scope, i.graph_id, i.entity_type, i.name_key) IS UNIQUE",
            {},
        )
        self._run(
            f"CREATE INDEX helix_instance_graph IF NOT EXISTS "
            f"FOR (i:{INSTANCE_LABEL}) ON (i.scope, i.graph_id)",
            {},
        )

    def merge_instances(
        self, scope: str, graph_id: str, rows: list[dict[str, Any]]
    ) -> int:
        """Upsert extracted records and link each to its type.

        `INSTANCE_OF` is created only where the type node exists — which it
        always does, because the ontology is projected before extraction runs.
        Using MERGE on the type instead would let a garbled extraction invent a
        type the frozen ontology never contained.
        """
        by_type: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            by_type.setdefault(node_label(r["entity_type"]), []).append(r)

        written = 0
        for label, group in by_type.items():
            for i in range(0, len(group), BATCH):
                chunk = group[i : i + BATCH]
                self._run(
                    f"UNWIND $rows AS row "
                    f"MERGE (i:{INSTANCE_LABEL}:{label} {{scope: $scope, graph_id: $gid, "
                    f"        entity_type: row.entity_type, name_key: row.name_key}}) "
                    f"ON CREATE SET i.name = row.name, i.created_at = datetime() "
                    f"SET i += row.properties, "
                    f"    i.mentions = coalesce(i.mentions, 0) + row.mentions, "
                    f"    i.evidence = row.evidence, i.updated_at = datetime() "
                    f"WITH i, row "
                    f"MATCH (t:{ENTITY_LABEL} {{scope: $scope, graph_id: $gid, "
                    f"       entity_type: row.entity_type}}) "
                    f"MERGE (i)-[o:INSTANCE_OF]->(t) "
                    f"SET o.scope = $scope, o.graph_id = $gid",
                    {"rows": chunk, "scope": scope, "gid": graph_id},
                )
                written += len(chunk)
        return written

    def merge_instance_relationships(
        self, scope: str, graph_id: str, rows: list[dict[str, Any]]
    ) -> int:
        """Relationships between extracted records, carrying their evidence."""
        if not rows:
            return 0
        by_type: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            by_type.setdefault(rel_type(r["rel_type"]), []).append(r)

        written = 0
        for rtype, group in by_type.items():
            for i in range(0, len(group), BATCH):
                chunk = group[i : i + BATCH]
                res = self._run(
                    f"UNWIND $rows AS row "
                    f"MATCH (a:{INSTANCE_LABEL} {{scope: $scope, graph_id: $gid, "
                    f"       entity_type: row.from_type, name_key: row.from_key}}) "
                    f"MATCH (b:{INSTANCE_LABEL} {{scope: $scope, graph_id: $gid, "
                    f"       entity_type: row.to_type, name_key: row.to_key}}) "
                    f"MERGE (a)-[r:{rtype}]->(b) "
                    f"ON CREATE SET r.scope = $scope, r.graph_id = $gid, "
                    f"              r.rel_type = row.rel_type, r.created_at = datetime() "
                    f"SET r.mentions = coalesce(r.mentions, 0) + 1, "
                    f"    r.evidence = row.evidence "
                    f"RETURN count(r) AS n",
                    {"rows": chunk, "scope": scope, "gid": graph_id},
                )
                written += int(res[0]["n"]) if res else 0
        return written

    # ------------------------------------------------------- reading it back
    def search_context(
        self, scope: str, graph_id: str, terms: list[str], limit: int = 12
    ) -> dict[str, list[dict[str, Any]]]:
        """What in this graph bears on a question, across all three layers.

        Searched over the SEMANTICS as well as the names — an entity's
        description, a table's purpose and grain, a column's meaning. That is
        the difference this graph exists to make: "where do we keep churn" finds
        a table called `cust_lifecycle` because somebody wrote down what it
        holds, not because the word appears in its name.

        Returned as three lists rather than one ranked set, because they answer
        different halves of a question — the types say what the estate MEANS,
        the sources say where to go, and the records are what documents actually
        stated. Collapsing them would make an answer that cannot separate "we
        model this" from "we have this written down".
        """
        low = [t.lower() for t in terms if t]
        if not low:
            return {"entities": [], "sources": [], "instances": []}

        entities = self._run(
            f"MATCH (e:{ENTITY_LABEL} {{scope: $scope, graph_id: $gid}}) "
            f"WITH e, toLower(coalesce(e.name,'') + ' ' + coalesce(e.description,'') + ' ' "
            f"     + coalesce(e.label,'')) AS hay "
            f"WITH e, [t IN $terms WHERE hay CONTAINS t] AS hits "
            f"WHERE size(hits) > 0 "
            f"RETURN e.entity_type AS entity_type, e.name AS name, "
            f"       e.description AS description, e.property_names AS properties, "
            f"       size(hits) AS score "
            f"ORDER BY score DESC LIMIT $limit",
            {"scope": scope, "gid": graph_id, "terms": low, "limit": int(limit)},
        )

        sources = self._run(
            f"MATCH (e:{ENTITY_LABEL} {{scope: $scope, graph_id: $gid}})"
            f"-[g:GROUNDED_IN]->(s:{SOURCE_LABEL} {{scope: $scope, graph_id: $gid}}) "
            f"WITH e, g, s, toLower(coalesce(s.table,'') + ' ' + coalesce(s.purpose,'') "
            f"     + ' ' + coalesce(s.grain,'') + ' ' + coalesce(e.name,'') + ' ' "
            f"     + coalesce(s.column_semantics,'')) AS hay "
            f"WITH e, g, s, [t IN $terms WHERE hay CONTAINS t] AS hits "
            f"WHERE size(hits) > 0 "
            f"RETURN s.connection AS connection, s.table AS table, s.schema AS schema, "
            f"       s.purpose AS purpose, s.grain AS grain, "
            f"       s.update_pattern AS update_pattern, s.caveats AS caveats, "
            f"       s.row_estimate AS row_estimate, e.entity_type AS realises, "
            f"       g.columns AS columns, size(hits) AS score "
            f"ORDER BY score DESC LIMIT $limit",
            {"scope": scope, "gid": graph_id, "terms": low, "limit": int(limit)},
        )

        instances = self._run(
            f"MATCH (i:{INSTANCE_LABEL} {{scope: $scope, graph_id: $gid}}) "
            # NAME **AND TYPE**. A record is found by what it is called and by
            # what it IS — "which company is discussed here" names no company,
            # it names a TYPE, and matching on the name alone returned nothing
            # while `TechNova Solutions` sat in the graph as a Company. The
            # answer then told the reader to query a table that does not exist,
            # because the entity layer matched and the record layer did not.
            f"WITH i, toLower(coalesce(i.name,'') + ' ' + coalesce(i.entity_type,'')) AS hay "
            f"WITH i, [t IN $terms WHERE hay CONTAINS t] AS hits "
            f"WHERE size(hits) > 0 "
            f"RETURN i.entity_type AS entity_type, i.name AS name, "
            f"       coalesce(i.mentions, 1) AS mentions, size(hits) AS score "
            f"ORDER BY score DESC, mentions DESC LIMIT $limit",
            {"scope": scope, "gid": graph_id, "terms": low, "limit": int(limit)},
        )
        return {"entities": entities, "sources": sources, "instances": instances}

    def overview(
        self, scope: str, graph_id: str, limit: int = 12
    ) -> dict[str, list[dict[str, Any]]]:
        """What this graph holds, without being asked about anything in particular.

        **The answer to "what is this about".** `search_context` matches terms
        against names and descriptions, which is right for "where do we keep
        churn" and useless for a question about the corpus as a whole: "what is
        this document about" yields the term `document`, no node is called that,
        and a graph full of the answer reports nothing.

        A question with no lexical purchase is not a question the graph cannot
        answer — it is a question about the graph's SHAPE. So this returns that
        shape in the same three lists `search_context` uses, letting the caller
        substitute one for the other without the model or the screen learning a
        second format.

        Ranked by significance rather than relevance, because there is no query
        to be relevant to: entity types that are actually grounded or populated
        first, sources by how much they carry, and records by how often the
        documents mentioned them — which is the closest thing a corpus has to
        saying what it is mostly about.
        """
        entities = self._run(
            f"MATCH (e:{ENTITY_LABEL} {{scope: $scope, graph_id: $gid}}) "
            f"OPTIONAL MATCH (e)-[:GROUNDED_IN]->(s:{SOURCE_LABEL} {{scope: $scope, graph_id: $gid}}) "
            f"OPTIONAL MATCH (i:{INSTANCE_LABEL} {{scope: $scope, graph_id: $gid}}) "
            f"  WHERE i.entity_type = e.entity_type "
            f"WITH e, count(DISTINCT s) AS grounded, count(DISTINCT i) AS records "
            f"RETURN e.entity_type AS entity_type, e.name AS name, "
            f"       e.description AS description, e.property_names AS properties, "
            f"       grounded + records AS score "
            f"ORDER BY score DESC, e.name LIMIT $limit",
            {"scope": scope, "gid": graph_id, "limit": int(limit)},
        )

        sources = self._run(
            f"MATCH (e:{ENTITY_LABEL} {{scope: $scope, graph_id: $gid}})"
            f"-[g:GROUNDED_IN]->(s:{SOURCE_LABEL} {{scope: $scope, graph_id: $gid}}) "
            f"RETURN s.connection AS connection, s.table AS table, s.schema AS schema, "
            f"       s.purpose AS purpose, s.grain AS grain, "
            f"       s.update_pattern AS update_pattern, s.caveats AS caveats, "
            f"       s.row_estimate AS row_estimate, e.entity_type AS realises, "
            f"       g.columns AS columns, coalesce(s.row_estimate, 0) AS score "
            f"ORDER BY score DESC, s.table LIMIT $limit",
            {"scope": scope, "gid": graph_id, "limit": int(limit)},
        )

        instances = self._run(
            f"MATCH (i:{INSTANCE_LABEL} {{scope: $scope, graph_id: $gid}}) "
            f"RETURN i.entity_type AS entity_type, i.name AS name, "
            f"       coalesce(i.mentions, 1) AS mentions, "
            f"       coalesce(i.mentions, 1) AS score "
            f"ORDER BY mentions DESC, i.name LIMIT $limit",
            {"scope": scope, "gid": graph_id, "limit": int(limit)},
        )
        return {"entities": entities, "sources": sources, "instances": instances}

    def snapshot_graph(self, scope: str, source_graph: str, target_graph: str) -> dict[str, int]:
        """Copy a graph under a new name, so a released version cannot drift.

        **Why a copy, when freezing a version elsewhere needs none.** Concepts
        are bitemporal: a freeze records one timestamp and reading "as of" it
        reconstructs exactly what was approved, which is why `versions:freeze`
        is instant and why its own comment says there is nothing to drift. Neo4j
        has no such thing. A node updated after a freeze is simply updated, and
        a consumer promoted to UAT would read a graph that had moved on from the
        one somebody approved — silently, because nothing about the node says
        when it changed.

        So the graph is duplicated under a version-scoped name and the released
        version reads that. Dev keeps rebuilding into the live name; UAT and
        prod read a graph nothing can write to again.

        **Labels are copied per type, not dynamically.** `apoc.create.node` would
        do this in one statement and APOC is absent on Aura Free — the
        deployment most likely to be a first trial. So the distinct types are
        read first and each is copied under its own validated label, which is
        plain Cypher and works everywhere.
        """
        self.ensure_entity_schema(scope)
        self.ensure_context_schema(scope)
        self.ensure_instance_schema(scope)

        # A re-freeze of the same version must not double the snapshot.
        self.drop_graph(scope, target_graph)

        copied = {"entities": 0, "sources": 0, "instances": 0, "relationships": 0}

        for label_const, bucket in ((ENTITY_LABEL, "entities"), (INSTANCE_LABEL, "instances")):
            types = [
                r["t"]
                for r in self._run(
                    f"MATCH (n:{label_const} {{scope: $scope, graph_id: $gid}}) "
                    f"RETURN DISTINCT n.entity_type AS t",
                    {"scope": scope, "gid": source_graph},
                )
                if r.get("t")
            ]
            for raw in types:
                try:
                    label = node_label(raw)
                except ValueError:
                    # A type the ontology can no longer express is not copied
                    # into a release. Skipping it is safer than interpolating it.
                    continue
                res = self._run(
                    f"MATCH (n:{label_const}:{label} {{scope: $scope, graph_id: $src}}) "
                    f"CREATE (c:{label_const}:{label}) "
                    f"SET c = properties(n), c.graph_id = $dst "
                    f"RETURN count(c) AS n",
                    {"scope": scope, "src": source_graph, "dst": target_graph},
                )
                copied[bucket] += int(res[0]["n"]) if res else 0

        res = self._run(
            f"MATCH (n:{SOURCE_LABEL} {{scope: $scope, graph_id: $src}}) "
            f"CREATE (c:{SOURCE_LABEL}) SET c = properties(n), c.graph_id = $dst "
            f"RETURN count(c) AS n",
            {"scope": scope, "src": source_graph, "dst": target_graph},
        )
        copied["sources"] = int(res[0]["n"]) if res else 0

        # Relationships, once both endpoints exist. Matched on the identity the
        # constraints already enforce, so a copy cannot attach to the wrong node.
        rel_types = [
            r["t"]
            for r in self._run(
                f"MATCH ({{scope: $scope, graph_id: $gid}})-[r]->({{scope: $scope, graph_id: $gid}}) "
                f"RETURN DISTINCT type(r) AS t",
                {"scope": scope, "gid": source_graph},
            )
            if r.get("t")
        ]
        for raw in rel_types:
            try:
                rtype = rel_type(raw)
            except ValueError:
                continue
            res = self._run(
                f"MATCH (a {{scope: $scope, graph_id: $src}})-[r:{rtype}]->"
                f"(b {{scope: $scope, graph_id: $src}}) "
                f"MATCH (ca {{scope: $scope, graph_id: $dst}}) "
                f"WHERE coalesce(ca.name_key, ca.source_key) = coalesce(a.name_key, a.source_key) "
                f"  AND coalesce(ca.entity_type,'') = coalesce(a.entity_type,'') "
                f"MATCH (cb {{scope: $scope, graph_id: $dst}}) "
                f"WHERE coalesce(cb.name_key, cb.source_key) = coalesce(b.name_key, b.source_key) "
                f"  AND coalesce(cb.entity_type,'') = coalesce(b.entity_type,'') "
                f"CREATE (ca)-[c:{rtype}]->(cb) "
                f"SET c = properties(r), c.graph_id = $dst "
                f"RETURN count(c) AS n",
                {"scope": scope, "src": source_graph, "dst": target_graph},
            )
            copied["relationships"] += int(res[0]["n"]) if res else 0

        return copied

    def walk(
        self, scope: str, graph_id: str, start: str, *, hops: int = 2, limit: int = 40
    ) -> list[dict[str, Any]]:
        """Paths out from a starting point, carrying the relationships traversed.

        **Returns the ROUTE, not just the destination.** "A connects to D" is
        almost useless on its own; "A —[PLACES]→ B —[FULFILLED_BY]→ D" is the
        answer, and it is the one thing a flattened concept list can never give.

        Starts from either layer — an entity TYPE or an extracted RECORD — because
        a consumer asking about "Customer" and one asking about "Acme Ltd" are
        asking the same shape of question at different altitudes.

        The hop bound is interpolated because Cypher cannot parameterise a range
        quantifier; it is coerced and clamped here, and it is the only value in
        this method that is not bound.
        """
        h = max(1, min(int(hops), 4))
        needle = (start or "").strip().lower()
        if not needle:
            return []
        return self._run(
            f"MATCH (s) WHERE s.scope = $scope AND s.graph_id = $gid "
            f"  AND (s:{ENTITY_LABEL} OR s:{INSTANCE_LABEL}) "
            f"  AND (toLower(coalesce(s.name,'')) CONTAINS $needle "
            f"       OR toLower(coalesce(s.entity_type,'')) CONTAINS $needle) "
            f"MATCH p = (s)-[*1..{h}]-(e) "
            f"WHERE e.scope = $scope AND e.graph_id = $gid AND e <> s "
            f"WITH s, e, p, length(p) AS hops "
            f"ORDER BY hops "
            f"WITH s, e, head(collect(p)) AS shortest, min(hops) AS hops "
            f"RETURN s.name AS from_name, "
            f"       coalesce(s.entity_type,'Source') AS from_type, "
            f"       coalesce(e.name, e.table) AS to_name, "
            f"       coalesce(e.entity_type,'Source') AS to_type, "
            f"       hops, "
            f"       [r IN relationships(shortest) | coalesce(r.rel_type, type(r))] AS via "
            f"ORDER BY hops, to_name LIMIT $limit",
            {"scope": scope, "gid": graph_id, "needle": needle, "limit": int(limit)},
        )

    def joins_between(
        self, scope: str, graph_id: str, types: list[str], limit: int = 40
    ) -> list[dict[str, Any]]:
        """How the entities in play connect — the part a query planner needs.

        Both endpoints must be in the set, so this returns the joins RELEVANT to
        a question rather than the whole schema. `origin` travels with each one:
        a declared foreign key is a fact to plan on, an inferred join is a
        suggestion to check.
        """
        if not types:
            return []
        return self._run(
            f"MATCH (a:{ENTITY_LABEL} {{scope: $scope, graph_id: $gid}})"
            f"-[r]->(b:{ENTITY_LABEL} {{scope: $scope, graph_id: $gid}}) "
            f"WHERE a.entity_type IN $types AND b.entity_type IN $types "
            f"RETURN a.entity_type AS from_type, b.entity_type AS to_type, "
            f"       coalesce(r.rel_type, type(r)) AS rel_type, "
            f"       r.join_left AS join_left, r.join_right AS join_right, "
            f"       coalesce(r.origin,'inferred') AS origin, "
            f"       r.description AS description LIMIT $limit",
            {"scope": scope, "gid": graph_id, "types": types, "limit": int(limit)},
        )

    def drop_graph(self, scope: str, graph_id: str) -> int:
        """Remove one named graph inside this scope. Idempotent.

        Scoped by BOTH, so clearing a graph in one product cannot touch a graph
        of the same name that another product owns on the same instance. Two
        teams will choose the same obvious name eventually, and the tenant
        boundary must not depend on them not doing so.
        """
        # BOTH LABELS. A teardown that removed only the meaning layer would
        # leave every source node behind, unreferenced and invisible — and the
        # next build would MERGE onto those orphans, so a graph rebuilt after an
        # ontology change would still carry tables the new ontology never
        # mentions.
        rows = self._run(
            f"MATCH (n) WHERE (n:{ENTITY_LABEL} OR n:{SOURCE_LABEL} OR n:{INSTANCE_LABEL}) "
            f"  AND n.scope = $scope AND n.graph_id = $gid "
            f"WITH n LIMIT 500000 DETACH DELETE n RETURN count(n) AS n",
            {"scope": scope, "gid": graph_id},
        )
        return int(rows[0]["n"]) if rows else 0

    # ------------------------------------------------------- targeted removal
    #
    # WHY THESE EXIST AT ALL. Every other write in this module is a MERGE, which
    # is exactly right for a pipeline that clears the graph first and then only
    # adds. An INCREMENTAL update has no such clear, so without a way to remove
    # one thing, a table dropped from a source stays in the graph forever —
    # answering questions about a table that is not there, with no error
    # anywhere and a node that looks as current as its neighbours.
    #
    # SCOPE AND GRAPH ARE NON-NEGOTIABLE. Every statement below matches on BOTH
    # `scope` and `graph_id`, for the same reason `drop_graph` does: two teams
    # will eventually choose the same obvious graph name on one instance, and a
    # delete that forgot the predicate would cross the tenant boundary. That is
    # the one bug in this file that could not be undone.
    #
    # EMPTY IN, ZERO OUT. Each takes a list and returns a count. A caller that
    # computed "nothing to remove" must be able to call these unconditionally
    # without a round trip, because the alternative is a caller-side `if` that
    # someone eventually forgets.

    def delete_sources(self, scope: str, graph_id: str, source_keys: list[str]) -> int:
        """Remove source nodes by key. Returns how many were deleted.

        `DETACH DELETE`, so the `GROUNDED_IN` edges pointing at each table go
        with it. Deleting the node and leaving the edges would not be possible
        in Neo4j anyway — but the entity on the other end is deliberately LEFT
        STANDING. An entity is defined by the frozen ontology, not by the table
        that happened to realise it, so a dropped table makes an entity
        *ungrounded*, not wrong. `graph_context.build` already treats an entity
        whose grounding does not resolve as a reportable finding rather than as
        rubbish to sweep up, and this keeps that judgement in one place.
        """
        if not source_keys:
            return 0
        removed = 0
        keys = list(dict.fromkeys(source_keys))
        for i in range(0, len(keys), BATCH):
            chunk = keys[i : i + BATCH]
            rows = self._run(
                f"UNWIND $keys AS k "
                f"MATCH (s:{SOURCE_LABEL} {{scope: $scope, graph_id: $gid, source_key: k}}) "
                f"WITH s LIMIT 100000 DETACH DELETE s RETURN count(s) AS n",
                {"keys": chunk, "scope": scope, "gid": graph_id},
            )
            removed += int(rows[0]["n"]) if rows else 0
        return removed

    def delete_entities(self, scope: str, graph_id: str, keys: list[dict[str, Any]]) -> int:
        """Remove entity-type nodes. `keys` are `{entity_type, name_key}`.

        For an ontology that stopped asserting a type. NOT for a source that
        went away — see `delete_sources`.

        Matched on `ENTITY_LABEL` and the two key properties rather than on the
        ontology-derived label, because that label is the one thing about a node
        that may legitimately have changed since it was written; the common
        label and the key are what teardown has always matched on.
        """
        if not keys:
            return 0
        removed = 0
        for i in range(0, len(keys), BATCH):
            chunk = keys[i : i + BATCH]
            rows = self._run(
                f"UNWIND $keys AS k "
                f"MATCH (e:{ENTITY_LABEL} {{scope: $scope, graph_id: $gid, "
                f"       entity_type: k.entity_type, name_key: k.name_key}}) "
                f"WITH e LIMIT 100000 DETACH DELETE e RETURN count(e) AS n",
                {"keys": chunk, "scope": scope, "gid": graph_id},
            )
            removed += int(rows[0]["n"]) if rows else 0
        return removed

    def delete_instances(self, scope: str, graph_id: str, keys: list[dict[str, Any]]) -> int:
        """Remove extracted records. `keys` are `{entity_type, name_key}`.

        The delta path uses this to retract what a document used to state before
        re-extracting it, which is what stops a re-read from double-counting
        into `mentions`.
        """
        if not keys:
            return 0
        removed = 0
        for i in range(0, len(keys), BATCH):
            chunk = keys[i : i + BATCH]
            rows = self._run(
                f"UNWIND $keys AS k "
                f"MATCH (i:{INSTANCE_LABEL} {{scope: $scope, graph_id: $gid, "
                f"       entity_type: k.entity_type, name_key: k.name_key}}) "
                f"WITH i LIMIT 100000 DETACH DELETE i RETURN count(i) AS n",
                {"keys": chunk, "scope": scope, "gid": graph_id},
            )
            removed += int(rows[0]["n"]) if rows else 0
        return removed

    def delete_instances_from(self, scope: str, graph_id: str, documents: list[str]) -> int:
        """Remove every record whose evidence names one of `documents`.

        THE RETRACTION HALF OF A DOCUMENT RE-READ. A changed document may no
        longer state what it used to, and a MERGE cannot express "and this is
        gone" — so the records it contributed are withdrawn first and its new
        reading is merged in after.

        `evidence` is matched with `CONTAINS` because it is stored as the
        citation text the extractor produced, which carries the document
        reference inside it rather than as a separate property. That makes this
        a scan of the instance layer for this graph, which is bounded by
        document volume and runs on the delta path only.
        """
        if not documents:
            return 0
        removed = 0
        for doc in dict.fromkeys(documents):
            rows = self._run(
                f"MATCH (i:{INSTANCE_LABEL} {{scope: $scope, graph_id: $gid}}) "
                f"WHERE i.evidence IS NOT NULL AND toString(i.evidence) CONTAINS $doc "
                f"WITH i LIMIT 100000 DETACH DELETE i RETURN count(i) AS n",
                {"scope": scope, "gid": graph_id, "doc": doc},
            )
            removed += int(rows[0]["n"]) if rows else 0
        return removed

    def delete_context_relationships(
        self, scope: str, graph_id: str, rows: list[dict[str, Any]]
    ) -> int:
        """Remove relationships between entity types that no longer hold.

        For a foreign key the database stopped declaring. `rel_type` goes
        through the same `rel_type()` guard every write uses, so a corrupted
        registry key is refused here exactly as it would be on the way in.
        """
        if not rows:
            return 0
        by_type: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            by_type.setdefault(rel_type(r["rel_type"]), []).append(r)

        removed = 0
        for rtype, group in by_type.items():
            for i in range(0, len(group), BATCH):
                chunk = group[i : i + BATCH]
                res = self._run(
                    f"UNWIND $rows AS row "
                    f"MATCH (a:{ENTITY_LABEL} {{scope: $scope, graph_id: $gid, "
                    f"       entity_type: row.from_type, name_key: row.from_key}}) "
                    f"      -[r:{rtype}]-> "
                    f"      (b:{ENTITY_LABEL} {{scope: $scope, graph_id: $gid, "
                    f"       entity_type: row.to_type, name_key: row.to_key}}) "
                    f"WITH r LIMIT 100000 DELETE r RETURN count(r) AS n",
                    {"rows": chunk, "scope": scope, "gid": graph_id},
                )
                removed += int(res[0]["n"]) if res else 0
        return removed

    def source_keys(self, scope: str, graph_id: str) -> list[str]:
        """Every source key currently in this graph.

        The delta needs to know what the graph BELIEVES exists in order to
        notice what has gone — a change event says a table was removed, but the
        authority on whether the graph still carries it is the graph.
        """
        rows = self._run(
            f"MATCH (s:{SOURCE_LABEL} {{scope: $scope, graph_id: $gid}}) "
            f"RETURN s.source_key AS k",
            {"scope": scope, "gid": graph_id},
        )
        return [r["k"] for r in rows if r.get("k")]

    def entity_graph(
        self, scope: str, graph_id: str, limit: int = 400
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Read the whole graph back for the explorer — all three layers.

        Entities, the sources grounding them, and the records documents stated,
        in one result with a `layer` on every node. Drawing only the entity
        types would hide the thing this graph exists to show: that `Customer`
        IS `sales.customers`, and which of it came from a schema versus from
        prose. Each layer is bounded separately so a corpus with ten thousand
        extracted records cannot crowd the meaning layer off the canvas.
        """
        per = max(1, int(limit) // 2)
        nodes = self._run(
            f"MATCH (e:{ENTITY_LABEL} {{scope: $scope, graph_id: $gid}}) "
            f"RETURN e.name AS name, e.name_key AS name_key, "
            f"       e.entity_type AS entity_type, 'meaning' AS layer, "
            f"       coalesce(e.description, '') AS detail "
            f"ORDER BY e.name LIMIT $per "
            f"UNION ALL "
            f"MATCH (s:{SOURCE_LABEL} {{scope: $scope, graph_id: $gid}}) "
            f"RETURN s.table AS name, s.source_key AS name_key, "
            f"       'Source' AS entity_type, 'source' AS layer, "
            f"       coalesce(s.purpose, '') AS detail "
            f"ORDER BY name LIMIT $per "
            f"UNION ALL "
            f"MATCH (i:{INSTANCE_LABEL} {{scope: $scope, graph_id: $gid}}) "
            f"RETURN i.name AS name, i.name_key AS name_key, "
            f"       i.entity_type AS entity_type, 'record' AS layer, "
            f"       '' AS detail "
            f"ORDER BY coalesce(i.mentions, 0) DESC, name LIMIT $per",
            {"scope": scope, "gid": graph_id, "per": per},
        )
        edges = self._run(
            f"MATCH (a)-[r]->(b) "
            f"WHERE a.scope = $scope AND a.graph_id = $gid "
            f"  AND b.scope = $scope AND b.graph_id = $gid "
            f"  AND (a:{ENTITY_LABEL} OR a:{INSTANCE_LABEL}) "
            f"  AND (b:{ENTITY_LABEL} OR b:{SOURCE_LABEL} OR b:{INSTANCE_LABEL}) "
            f"RETURN coalesce(a.entity_type, 'Source') AS from_type, "
            f"       coalesce(a.name_key, a.source_key) AS from_key, "
            f"       coalesce(b.entity_type, 'Source') AS to_type, "
            f"       coalesce(b.name_key, b.source_key) AS to_key, "
            f"       coalesce(r.rel_type, type(r)) AS rel_type "
            f"LIMIT $limit",
            {"scope": scope, "gid": graph_id, "limit": int(limit) * 6},
        )
        return nodes, edges

    def counts(self, scope: str, graph_id: str) -> dict[str, int]:
        """What this graph holds. Counted separately, because they differ.

        Entities and sources are the two halves of a context layer and a single
        total hides the ratio between them — which is the first thing that says
        whether an ontology is actually grounded or merely declared.
        """
        rows = self._run(
            f"MATCH (n) WHERE (n:{ENTITY_LABEL} OR n:{SOURCE_LABEL} OR n:{INSTANCE_LABEL}) "
            f"  AND n.scope = $scope AND n.graph_id = $gid "
            f"OPTIONAL MATCH (n)-[r]->() WHERE r.graph_id = $gid "
            f"RETURN count(DISTINCT n) AS nodes, "
            f"       count(DISTINCT CASE WHEN n:{ENTITY_LABEL} THEN n END) AS entities, "
            f"       count(DISTINCT CASE WHEN n:{SOURCE_LABEL} THEN n END) AS sources, "
            f"       count(DISTINCT CASE WHEN n:{INSTANCE_LABEL} THEN n END) AS instances, "
            f"       count(r) AS relationships",
            {"scope": scope, "gid": graph_id},
        )
        if not rows:
            return {"nodes": 0, "entities": 0, "sources": 0, "instances": 0,
                    "relationships": 0}
        r0 = rows[0]
        return {
            "nodes": int(r0.get("nodes") or 0),
            "entities": int(r0.get("entities") or 0),
            "sources": int(r0.get("sources") or 0),
            "instances": int(r0.get("instances") or 0),
            "relationships": int(r0.get("relationships") or 0),
        }


def open_store(
    scoped: "TenantSession", *, connection_id: uuid.UUID | None = None
) -> Neo4jStore | None:
    """The Neo4j connection this scope should use, or None if none is registered.

    Returns None rather than raising: the caller is usually `available()`, whose
    contract is to explain rather than fail. There is no in-process fallback —
    unlike an RDF store there is no embeddable Neo4j, and pretending otherwise
    by writing to a stub would make an evaluation measure the stub.
    """
    from sqlalchemy import text as sqltext  # noqa: PLC0415

    sql = (
        "SELECT id, config, credential_ref FROM helix_connections "
        " WHERE connector_kind = :kind AND status = 'active' "
    )
    params: dict[str, Any] = {"kind": CONNECTOR_KIND}
    if connection_id is not None:
        sql += " AND id = :cid "
        params["cid"] = connection_id
    sql += " ORDER BY created_at LIMIT 1"

    try:
        row = scoped.session.execute(sqltext(sql), params).mappings().first()
    except Exception:  # noqa: BLE001 - table shape is not this module's to assert
        row = None
    if row is None:
        return None

    cfg = dict(row["config"] or {})
    secret: dict[str, Any] = {}
    if row["credential_ref"]:
        from ..connect import vault  # noqa: PLC0415

        try:
            secret = vault.get(scoped, row["credential_ref"])
        except Exception:  # noqa: BLE001 - a missing secret is "unavailable", not a crash
            secret = {}

    # THE CREDENTIAL IS SPLIT ACROSS BOTH HALVES, so both are read.
    #
    # The connection form declares `username` as a plain string and `password`
    # as a secret, and the wizard routes fields to the vault on that type alone
    # — so the username lands in `config` and only the password reaches the
    # vault. Reading the username from the vault alone (which is what the RDF
    # store does, because its form declares both as secret) found nothing, left
    # `auth` as None, and the driver then connected with NO auth token at all.
    #
    # That failure does not look like a credential problem from either side.
    # Neo4j answers "Unsupported authentication token, missing key `scheme`",
    # and `POST /connections/{id}:test` still PASSED throughout — because the
    # test route merges the vault material into config before calling the
    # connector, so `test()` saw a complete credential while this function did
    # not. A connection that tests healthy and a method that reports itself
    # unavailable, from the same stored row.
    auth: tuple[str, str] | None = None
    username = cfg.get("username") or secret.get("username")
    password = secret.get("password") or cfg.get("password")
    if username:
        auth = (str(username), str(password or ""))

    return Neo4jStore(
        uri=cfg.get("uri") or cfg.get("endpoint") or cfg.get("host") or "bolt://localhost:7687",
        auth=auth,
        database=cfg.get("database"),
        connection_id=row["id"],
    )
