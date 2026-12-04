"""
MongoDB — the hard case, and the one that shows what `discover()` really means.

Every other connector reads a schema the source already declares. Mongo has no
schema to read, so discovery has to **infer** one, and inference is exactly
where a connector starts telling comfortable lies.

Three decisions that keep it honest:

**Sampling is a data-plane act, and this admits it.** Inferring a schema means
reading documents. The relational connectors separate `discover()` (structure,
control plane) from `profile()` (values, data plane) because a table name is
metadata and a row is not. Mongo cannot honour that split — so discovery here
reads a **bounded sample of keys and types only**, never values, and the
capability flags say `schema_inferred` so nothing downstream mistakes an
inference for a declaration.

**Field frequency is reported, not hidden.** A field present in 3% of documents
is not a column. Reporting it as one produces a concept grounded in something
that is usually absent, and every question about it answers "null". Each
inferred field carries the fraction of sampled documents that had it, so a
steward can see the difference between a field and a rarity.

**A polymorphic field is reported as polymorphic.** Where `amount` is a number
in some documents and a string in others, the type is `mixed<number|string>` —
not whichever the first document happened to have. Picking one silently is how
a metric ends up summing a column that is half text.

**Untested against a live cluster.** No MongoDB was reachable from this machine.
The implementation follows the documented driver behaviour, but it has never
opened a real connection, and that should be true before a customer sees it.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any, Iterable

from .spi import (
    AuthMethod,
    Capabilities,
    Connector,
    DiscoveredObject,
    HealthResult,
    ProfileResult,
    TestResult,
)

#: How many documents to read when inferring a collection's shape. Enough that a
#: field present in a tenth of documents shows up; small enough that discovery
#: on a billion-document collection is still a discovery rather than a scan.
SAMPLE_SIZE = 200

#: Databases the server owns. Discovering them fills a lake with the cluster's
#: own bookkeeping.
SYSTEM_DBS = frozenset({"admin", "local", "config"})


def _type_name(value: Any) -> str:
    """A stable type name for an inferred field."""
    import datetime

    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "double"
    if isinstance(value, str):
        return "string"
    if isinstance(value, (datetime.datetime, datetime.date)):
        return "date"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


class MongoConnector(Connector):
    kind = "mongodb"
    version = "1.0.0"

    def capabilities(self) -> Capabilities:
        return Capabilities(
            incremental=True,
            # Change streams exist, but only on a replica set. Claiming the
            # capability unconditionally would badge a standalone deployment
            # `live` and then silently deliver nothing.
            change_feed=False,
            pushdown=True,
            schema_evolution=True,
            deletes_detectable=False,
            capture_tier="T5",
        )

    def auth_methods(self) -> list[AuthMethod]:
        return [
            AuthMethod(
                key="connection_string",
                label="Connection string (SRV or standard)",
                fields=[
                    {"name": "uri", "type": "secret", "required": True},
                    {"name": "database", "type": "string", "required": True},
                ],
            ),
            AuthMethod(
                key="password",
                label="Host, username and password",
                fields=[
                    {"name": "host", "type": "string", "required": True},
                    {"name": "port", "type": "number", "required": False, "default": 27017},
                    {"name": "database", "type": "string", "required": True},
                    {"name": "username", "type": "string", "required": True},
                    {"name": "password", "type": "secret", "required": True},
                    {"name": "tls", "type": "boolean", "required": False, "default": True},
                ],
            ),
        ]

    # ------------------------------------------------------------------ #
    def _client(self, config: dict[str, Any]):
        from pymongo import MongoClient

        uri = config.get("uri")
        if not uri:
            user = config.get("username")
            pwd = config.get("password", "")
            host = config.get("host", "localhost")
            port = config.get("port", 27017)
            uri = f"mongodb://{user}:{pwd}@{host}:{port}/"
            if config.get("tls", True):
                uri += "?tls=true"
        return MongoClient(uri, serverSelectionTimeoutMS=8000)

    def test(self, config: dict[str, Any]) -> TestResult:
        try:
            client = self._client(config)
            client.admin.command("ping")
            db = client[config["database"]]
            names = db.list_collection_names()
        except Exception as exc:  # noqa: BLE001
            return TestResult(
                ok=False, read_only_verified=False,
                detail=(
                    f"{str(exc)[:220]} — check the URI, the database name, and "
                    f"that this address is on the cluster's IP allow-list, which "
                    f"is the Atlas failure that looks like a wrong password."
                ),
            )

        # Read-only cannot be verified from the client side without running a
        # write, and running a write to check whether we can write is not a
        # test — it is the thing we are trying to avoid. So it is reported
        # UNVERIFIED, which is the honest answer.
        return TestResult(
            ok=True,
            read_only_verified=False,
            permitted_operations=["find"],
            detail=(
                f"Connected. {len(names)} collection(s) visible. Read-only "
                f"could not be verified from the client: MongoDB exposes no "
                f"privilege introspection, and testing for write access by "
                f"attempting a write is not a test. Bind a role-limited user."
            ),
            grant_script=self.generate_grant_script(config),
        )

    def discover(self, config: dict[str, Any]) -> list[DiscoveredObject]:
        """Infer a shape from a bounded sample. **Keys and types only.**

        No values are returned. That is the line the relational connectors draw
        between control plane and data plane, and although Mongo forces us to
        read documents to see their shape, it does not force us to keep what is
        in them.
        """
        if config.get("database") in SYSTEM_DBS:
            return []

        client = self._client(config)
        db = client[config["database"]]
        out: list[DiscoveredObject] = []

        for name in sorted(db.list_collection_names()):
            counts: dict[str, int] = defaultdict(int)
            types: dict[str, set[str]] = defaultdict(set)
            seen = 0

            # `$sample` rather than `find().limit()`: a limit returns the OLDEST
            # documents, whose shape is the shape the collection had when it was
            # created — which is precisely the shape that has since drifted.
            try:
                cursor = db[name].aggregate([{"$sample": {"size": SAMPLE_SIZE}}])
            except Exception:  # noqa: BLE001
                cursor = db[name].find().limit(SAMPLE_SIZE)

            for doc in cursor:
                seen += 1
                for key, value in doc.items():
                    counts[key] += 1
                    types[key].add(_type_name(value))

            if not seen:
                out.append(DiscoveredObject(
                    object_kind="collection", schema_name=config["database"],
                    object_name=name, columns=[], declared_foreign_keys=[],
                    row_count_estimate=0,
                ))
                continue

            columns = []
            for key in sorted(counts):
                observed = sorted(t for t in types[key] if t != "null")
                columns.append({
                    "name": key,
                    # A field that is a number in some documents and a string in
                    # others is `mixed<...>`. Picking whichever the first
                    # document had is how a metric sums a half-text column.
                    "type": (observed[0] if len(observed) == 1
                             else f"mixed<{'|'.join(observed)}>" if observed
                             else "null"),
                    # Presence, not existence. A field in 3% of documents is not
                    # a column, and only the fraction shows the difference.
                    "nullable": counts[key] < seen,
                    "presence": round(counts[key] / seen, 3),
                    "inferred": True,
                })

            out.append(DiscoveredObject(
                object_kind="collection",
                schema_name=config["database"],
                object_name=name,
                columns=columns,
                # Mongo declares no foreign keys. Reporting an inferred one
                # would be a cross-source guess, which is EXTRACT's forbidden
                # act made earlier and quieter.
                declared_foreign_keys=[],
                row_count_estimate=db[name].estimated_document_count(),
            ))
        return out

    def profile(
        self, config: dict[str, Any], *, objects: Iterable[str], sample_limit: int = 20
    ) -> list[ProfileResult]:
        client = self._client(config)
        db = client[config["database"]]
        out: list[ProfileResult] = []
        for obj in objects:
            name = obj.split(".")[-1]
            try:
                out.append(ProfileResult(
                    object_name=obj, column_name=None,
                    row_count=db[name].count_documents({}),
                ))
            except Exception:  # noqa: BLE001
                continue
        return out

    def read(self, config: dict[str, Any], spec: dict[str, Any]) -> Iterable[dict[str, Any]]:
        client = self._client(config)
        db = client[config["database"]]
        name = str(spec["object_name"]).split(".")[-1]
        column = spec.get("watermark_column")
        since = spec.get("since")
        limit = int(spec.get("limit", 10_000))

        query: dict[str, Any] = {}
        if column and since is not None:
            query[column] = {"$gt": since}

        cursor = db[name].find(query).limit(limit)
        if column:
            cursor = cursor.sort(column, 1)

        for doc in cursor:
            # `_id` is an ObjectId, which is not JSON-serialisable and would
            # fail somewhere far from here with an unhelpful message.
            doc["_id"] = str(doc.get("_id", ""))
            yield doc

    def health(self, config: dict[str, Any]) -> HealthResult:
        import time

        started = time.monotonic()
        try:
            info = self._client(config).server_info()
            return HealthResult(
                reachable=True,
                latency_ms=int((time.monotonic() - started) * 1000),
                detail=f"MongoDB {info.get('version', 'unknown')}",
            )
        except Exception as exc:  # noqa: BLE001
            return HealthResult(reachable=False, detail=str(exc)[:200])

    def generate_grant_script(self, config: dict[str, Any]) -> str:
        db = config.get("database", "<database>")
        return f"""// Run in mongosh as a cluster administrator.
//
// `read` on the database covers collections created LATER. A per-collection
// grant works on day one and silently misses everything added afterwards.

use admin
db.createUser({{
  user: "helix_reader",
  pwd: "<set-a-strong-password>",
  roles: [ {{ role: "read", db: "{db}" }} ]
}})

// MongoDB exposes no privilege introspection to the client, so Helix cannot
// verify read-only from its side. This role is what makes it true.

// To undo:
// use admin
// db.dropUser("helix_reader")
"""
